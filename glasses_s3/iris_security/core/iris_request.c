#include "iris_security.h"
#include <string.h>

void iris_secure_clear(void *data, size_t bytes)
{
    volatile uint8_t *cursor = data;
    while (bytes-- != 0) *cursor++ = 0;
}

static bool is_live(const iris_request_gate *gate, uint64_t now_ms)
{
    return gate->pending && now_ms >= gate->issued_at_ms &&
           now_ms - gate->issued_at_ms < gate->lifetime_ms;
}

iris_sec_status iris_issue(iris_request_gate *gate, iris_request *request,
                           const uint8_t scope[IRIS_SCOPE_BYTES], uint32_t version,
                           iris_operation operation, uint64_t now_ms, uint64_t lifetime_ms,
                           iris_random_fn random, void *random_context)
{
    if (!gate || !request || !scope || !random || !version || !lifetime_ms ||
        (operation != IRIS_ENROLL && operation != IRIS_VERIFY)) return IRIS_SEC_ARGUMENT;
    if (is_live(gate, now_ms)) return IRIS_SEC_REQUEST;
    iris_request next = {.key_version = version, .operation = operation};
    if (random(random_context, next.nonce, sizeof next.nonce) != 0) {
        gate->pending = false;
        return IRIS_SEC_RANDOM;
    }
    memcpy(next.scope, scope, sizeof next.scope);
    *gate = (iris_request_gate) {
        .issued = next, .issued_at_ms = now_ms, .lifetime_ms = lifetime_ms, .pending = true,
    };
    *request = next;
    return IRIS_SEC_OK;
}

iris_sec_status iris_consume(iris_request_gate *gate, const iris_request *request, uint64_t now_ms)
{
    if (!gate || !request) return IRIS_SEC_ARGUMENT;
    if (!is_live(gate, now_ms)) {
        gate->pending = false;
        return IRIS_SEC_REQUEST;
    }
    const iris_request *issued = &gate->issued;
    if (request->operation != issued->operation || request->key_version != issued->key_version ||
        memcmp(request->scope, issued->scope, sizeof issued->scope) != 0 ||
        memcmp(request->nonce, issued->nonce, sizeof issued->nonce) != 0) return IRIS_SEC_REQUEST;
    gate->pending = false;
    return IRIS_SEC_OK;
}

iris_sec_status iris_check_frame(const iris_frame_status *frame, uint64_t now_ms,
                                 uint64_t maximum_age_ms, bool require_pad)
{
    if (!frame || !maximum_age_ms) return IRIS_SEC_ARGUMENT;
    if (!frame->measured_quality_ok || now_ms < frame->captured_at_ms ||
        now_ms - frame->captured_at_ms >= maximum_age_ms) return IRIS_SEC_CAPTURE;
    if (frame->pad == IRIS_PAD_REJECT ||
        (require_pad && frame->pad != IRIS_PAD_PASS)) return IRIS_SEC_POLICY;
    return IRIS_SEC_OK;
}

iris_sec_status iris_attempt_allowed(const iris_attempt_limiter *limiter, uint64_t now_ms)
{
    if (!limiter || !limiter->max_failures || !limiter->lockout_ms) return IRIS_SEC_ARGUMENT;
    return now_ms < limiter->locked_until_ms ? IRIS_SEC_POLICY : IRIS_SEC_OK;
}

void iris_attempt_record(iris_attempt_limiter *limiter, iris_sec_status result, uint64_t now_ms)
{
    if (!limiter || !limiter->max_failures) return;
    if (result == IRIS_SEC_OK) {
        limiter->failures = 0;
        return;
    }
    if (++limiter->failures >= limiter->max_failures) {
        limiter->failures = 0;
        limiter->locked_until_ms = now_ms + limiter->lockout_ms;
    }
}

void iris_attempt_save(const iris_attempt_limiter *limiter, uint64_t now_ms, iris_attempt_saved *out)
{
    if (!out) return;
    *out = (iris_attempt_saved){0};
    if (!limiter) return;
    out->failures = limiter->failures;
    out->locked = now_ms < limiter->locked_until_ms;
}

iris_sec_status iris_attempt_restore(iris_attempt_limiter *limiter, const iris_attempt_saved *saved,
                                     uint64_t now_ms)
{
    if (!limiter || !limiter->max_failures || !limiter->lockout_ms) return IRIS_SEC_ARGUMENT;
    const bool valid = saved && saved->locked <= 1 && saved->failures < limiter->max_failures;
    limiter->failures = valid ? saved->failures : 0;
    limiter->locked_until_ms = !valid || saved->locked ? now_ms + limiter->lockout_ms : 0;
    return limiter->locked_until_ms ? IRIS_SEC_POLICY : IRIS_SEC_OK;
}
