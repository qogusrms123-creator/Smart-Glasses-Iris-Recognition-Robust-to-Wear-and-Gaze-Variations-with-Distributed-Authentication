#include "iris_security.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

#if defined(__APPLE__)
#include <CommonCrypto/CommonHMAC.h>
#else
#include <openssl/hmac.h>
#endif

typedef struct {
    unsigned random_counter, sent, captures;
    bool released;
    unsigned reject_recipient;
    uint64_t now;
    uint64_t inference_delay_ms, send_delay_ms;
    float embedding[IRIS_INPUT_BYTES];
    iris_share_set received;
} fixture;

static int test_hmac(const uint8_t *key, const uint8_t *input, size_t size, uint8_t *digest)
{
#if defined(__APPLE__)
    CCHmac(kCCHmacAlgSHA256, key, IRIS_KEY_BYTES, input, size, digest);
    return 0;
#else
    return HMAC(EVP_sha256(), key, IRIS_KEY_BYTES, input, size, digest, NULL) ? 0 : -1;
#endif
}

static int random_stub(void *context, uint8_t *out, size_t bytes)
{
    fixture *f = context;
    while (bytes-- != 0) *out++ = (uint8_t)++f->random_counter;
    return 0;
}

static int random_fail(void *context, uint8_t *out, size_t bytes)
{
    (void)context;
    memset(out, 0xa5, bytes);
    return -1;
}

static int key_stub(void *context, uint32_t version, uint8_t *out)
{
    (void)context;
    if (version > 2) return -1;
    memset(out, 0x51, IRIS_KEY_BYTES);
    return 0;
}

static bool zeroed(const void *bytes, size_t count)
{
    const uint8_t *p = bytes;
    while (count-- != 0) if (*p++ != 0) return false;
    return true;
}

static void issue(iris_request_gate *gate, iris_request *request, fixture *f)
{
    const uint8_t scope[IRIS_SCOPE_BYTES] = {5};
    assert(iris_issue(gate, request, scope, 1, IRIS_VERIFY, f->now, 1000, random_stub, f) == IRIS_SEC_OK);
}

static void request_test(void)
{
    fixture f = {.now = 1};
    iris_request_gate gate = {0};
    iris_request request;
    issue(&gate, &request, &f);
    assert(iris_issue(&gate, &request, request.scope, 1, IRIS_VERIFY, 2, 1000, random_stub, &f) == IRIS_SEC_REQUEST);
    iris_request modified = request;
    modified.operation = IRIS_ENROLL;
    assert(iris_consume(&gate, &modified, 2) == IRIS_SEC_REQUEST);
    modified = request;
    modified.scope[0] ^= 1;
    assert(iris_consume(&gate, &modified, 2) == IRIS_SEC_REQUEST);
    assert(iris_consume(&gate, &request, 2) == IRIS_SEC_OK);
    assert(iris_consume(&gate, &request, 2) == IRIS_SEC_REQUEST);
    issue(&gate, &request, &f);
    assert(iris_consume(&gate, &request, 1001) == IRIS_SEC_REQUEST);
}

static void capture_test(void)
{
    iris_frame_status f = {.captured_at_ms = 100, .measured_quality_ok = true};
    assert(iris_check_frame(&f, 100, 500, false) == IRIS_SEC_OK);
    assert(iris_check_frame(&f, 100, 500, true) == IRIS_SEC_POLICY);
    f.pad = IRIS_PAD_PASS;
    assert(iris_check_frame(&f, 100, 500, true) == IRIS_SEC_OK);
    assert(iris_check_frame(&f, 600, 500, true) == IRIS_SEC_CAPTURE);
    f.pad = IRIS_PAD_REJECT;
    assert(iris_check_frame(&f, 100, 500, false) == IRIS_SEC_POLICY);
}

static void make_embedding(float *embedding)
{
    for (unsigned i = 0; i < IRIS_INPUT_BYTES; ++i) embedding[i] = ((float)i - 64.0f) / 512.0f;
}

static void template_test(void)
{
    float embedding[IRIS_INPUT_BYTES];
    make_embedding(embedding);
    iris_template_workspace w;
    iris_request request = {.key_version = 1, .operation = IRIS_ENROLL};
    uint8_t first[IRIS_TEMPLATE_BYTES], current[IRIS_TEMPLATE_BYTES];
    assert(iris_protect(embedding, IRIS_INPUT_BYTES, &request, key_stub, NULL, test_hmac, &w, first) == IRIS_SEC_OK);
    assert(zeroed(&w, sizeof w));
    request.nonce[0] = 19;
    request.operation = IRIS_VERIFY;
    assert(iris_protect(embedding, IRIS_INPUT_BYTES, &request, key_stub, NULL, test_hmac, &w, current) == IRIS_SEC_OK);
    assert(!memcmp(first, current, sizeof first));
    ++request.key_version;
    assert(iris_protect(embedding, IRIS_INPUT_BYTES, &request, key_stub, NULL, test_hmac, &w, current) == IRIS_SEC_OK);
    assert(memcmp(first, current, sizeof first));
    request.key_version = 1;
    request.scope[0] = 1;
    assert(iris_protect(embedding, IRIS_INPUT_BYTES, &request, key_stub, NULL, test_hmac, &w, current) == IRIS_SEC_OK);
    assert(memcmp(first, current, sizeof first));
    assert(iris_protect(embedding, 127, &request, key_stub, NULL, test_hmac, &w, current) == IRIS_SEC_TEMPLATE);
    assert(zeroed(current, sizeof current) && zeroed(&w, sizeof w));
    request.key_version = 10;
    assert(iris_protect(embedding, 128, &request, key_stub, NULL, test_hmac, &w, current) == IRIS_SEC_KEY);
    assert(zeroed(current, sizeof current) && zeroed(&w, sizeof w));
}

static void shares_test(void)
{
    fixture f = {0};
    uint8_t input[IRIS_TEMPLATE_BYTES] = {0x31};
    iris_share_set first, second;
    assert(iris_split(input, random_stub, &f, first) == IRIS_SEC_OK);
    assert(iris_split(input, random_stub, &f, second) == IRIS_SEC_OK);
    assert(memcmp(first, second, sizeof first));
    for (size_t i = 0; i < sizeof input; ++i) {
        assert((first[0][i] ^ first[1][i] ^ first[2][i]) == input[i]);
    }
    assert(iris_split(input, random_fail, &f, first) == IRIS_SEC_RANDOM && zeroed(first, sizeof first));
}

static uint64_t now_ms(void *context) { return ((fixture *)context)->now; }

static int capture_stub(void *context, iris_frame_status *frame)
{
    fixture *f = context;
    ++f->captures;
    *frame = (iris_frame_status){.captured_at_ms = f->now, .measured_quality_ok = true};
    return 0;
}

static int infer_stub(void *context, const float **embedding, size_t *count)
{
    fixture *f = context;
    f->now += f->inference_delay_ms;
    *embedding = f->embedding;
    *count = IRIS_INPUT_BYTES;
    return 0;
}

static void release_stub(void *context)
{
    fixture *f = context;
    iris_secure_clear(f->embedding, sizeof f->embedding);
    f->released = true;
}

static int send_stub(void *context, const iris_request *request, unsigned recipient, const uint8_t *share)
{
    fixture *f = context;
    assert(f->released && request->key_version == 1 && f->sent == recipient);
    assert(zeroed(f->embedding, sizeof f->embedding));
    if (recipient == f->reject_recipient) return -1;
    memcpy(f->received[recipient], share, IRIS_TEMPLATE_BYTES);
    ++f->sent;
    f->now += f->send_delay_ms;
    return 0;
}

static void flow_test(void)
{
    fixture f = {.now = 11, .reject_recipient = IRIS_SHARE_COUNT};
    iris_auth_ops ops = {
        .context = &f, .now_ms = now_ms, .capture = capture_stub, .infer = infer_stub,
        .release_sensitive = release_stub, .load_key = key_stub, .hmac = test_hmac,
        .random = random_stub, .send = send_stub, .maximum_frame_age_ms = 1000,
    };
    iris_request_gate gate = {0};
    iris_request request;
    iris_auth_workspace w;
    make_embedding(f.embedding);
    issue(&gate, &request, &f);
    uint8_t expected[IRIS_TEMPLATE_BYTES];
    assert(iris_protect(f.embedding, IRIS_INPUT_BYTES, &request, key_stub, NULL, test_hmac,
                        &w.transform, expected) == IRIS_SEC_OK);
    assert(iris_authenticate(&gate, &request, &ops, &w) == IRIS_SEC_OK);
    assert(f.captures == 1 && f.sent == IRIS_SHARE_COUNT && zeroed(&w, sizeof w));
    for (size_t i = 0; i < sizeof expected; ++i) {
        assert((f.received[0][i] ^ f.received[1][i] ^ f.received[2][i]) == expected[i]);
    }
    assert(iris_authenticate(&gate, &request, &ops, &w) == IRIS_SEC_REQUEST && f.captures == 1);

    f.sent = 0;
    f.released = false;
    f.reject_recipient = 1;
    make_embedding(f.embedding);
    issue(&gate, &request, &f);
    assert(iris_authenticate(&gate, &request, &ops, &w) == IRIS_SEC_TRANSPORT);
    assert(f.sent == 1 && f.released && zeroed(&w, sizeof w));
    assert(iris_authenticate(&gate, &request, &ops, &w) == IRIS_SEC_REQUEST);
}

static void deadline_test(void)
{
    fixture f = {.now = 11, .reject_recipient = IRIS_SHARE_COUNT, .inference_delay_ms = 1000};
    const iris_auth_ops ops = {
        .context = &f, .now_ms = now_ms, .capture = capture_stub, .infer = infer_stub,
        .release_sensitive = release_stub, .load_key = key_stub, .hmac = test_hmac,
        .random = random_stub, .send = send_stub, .maximum_frame_age_ms = 1000,
    };
    iris_request_gate gate = {0};
    iris_request request;
    iris_auth_workspace w;
    make_embedding(f.embedding);
    issue(&gate, &request, &f);
    assert(iris_authenticate(&gate, &request, &ops, &w) == IRIS_SEC_REQUEST);
    assert(f.sent == 0 && f.released && zeroed(&w, sizeof w));

    f.released = false;
    f.inference_delay_ms = 0;
    f.send_delay_ms = 1000;
    make_embedding(f.embedding);
    issue(&gate, &request, &f);
    assert(iris_authenticate(&gate, &request, &ops, &w) == IRIS_SEC_REQUEST);
    assert(f.sent == 1 && f.released && zeroed(&w, sizeof w));
    assert(iris_authenticate(&gate, &request, &ops, &w) == IRIS_SEC_REQUEST);
}

static int infer_missing(void *context, const float **embedding, size_t *count)
{
    (void)context; (void)embedding; (void)count;
    return -1;  // no iris detected: the model does not produce an embedding
}

static void protect_only_test(void)
{
    fixture f = {.now = 11};
    iris_auth_ops ops = {
        .context = &f, .now_ms = now_ms, .capture = capture_stub, .infer = infer_stub,
        .release_sensitive = release_stub, .load_key = key_stub, .hmac = test_hmac,
        .maximum_frame_age_ms = 1000,
    };
    iris_request_gate gate = {0};
    iris_request request;
    iris_template_workspace w;
    uint8_t out[IRIS_TEMPLATE_BYTES], expected[IRIS_TEMPLATE_BYTES];
    make_embedding(f.embedding);
    issue(&gate, &request, &f);
    assert(iris_protect(f.embedding, IRIS_INPUT_BYTES, &request, key_stub, NULL, test_hmac, &w, expected) == IRIS_SEC_OK);
    // Random and send are not needed for the device-only path.
    assert(iris_capture_protect(&gate, &request, &ops, &w, out) == IRIS_SEC_OK);
    assert(!memcmp(out, expected, sizeof out) && f.released && zeroed(&w, sizeof w));
    assert(zeroed(f.embedding, sizeof f.embedding));
    assert(iris_capture_protect(&gate, &request, &ops, &w, out) == IRIS_SEC_REQUEST && zeroed(out, sizeof out));
    assert(f.captures == 1);

    // Expiry during inference discards the template after releasing the buffers.
    f.released = false;
    f.inference_delay_ms = 1000;
    make_embedding(f.embedding);
    issue(&gate, &request, &f);
    assert(iris_capture_protect(&gate, &request, &ops, &w, out) == IRIS_SEC_REQUEST);
    assert(f.released && zeroed(out, sizeof out) && zeroed(&w, sizeof w));

    // No detection: release runs and no template is produced.
    f.released = false;
    f.inference_delay_ms = 0;
    ops.infer = infer_missing;
    issue(&gate, &request, &f);
    assert(iris_capture_protect(&gate, &request, &ops, &w, out) == IRIS_SEC_INFERENCE);
    assert(f.released && zeroed(out, sizeof out) && zeroed(&w, sizeof w));

    // Missing required capture ops are rejected before any work.
    ops.release_sensitive = NULL;
    issue(&gate, &request, &f);
    assert(iris_capture_protect(&gate, &request, &ops, &w, out) == IRIS_SEC_ARGUMENT);
}

static void limiter_test(void)
{
    iris_attempt_limiter limit = {.max_failures = 3, .lockout_ms = 30000};
    assert(iris_attempt_allowed(&limit, 0) == IRIS_SEC_OK);
    iris_attempt_record(&limit, IRIS_SEC_INFERENCE, 1);
    iris_attempt_record(&limit, IRIS_SEC_OK, 2);  // success resets the count
    iris_attempt_record(&limit, IRIS_SEC_CAPTURE, 3);
    iris_attempt_record(&limit, IRIS_SEC_INFERENCE, 4);
    assert(iris_attempt_allowed(&limit, 5) == IRIS_SEC_OK);
    iris_attempt_record(&limit, IRIS_SEC_REQUEST, 6);
    assert(iris_attempt_allowed(&limit, 7) == IRIS_SEC_POLICY);
    assert(iris_attempt_allowed(&limit, 30005) == IRIS_SEC_POLICY);
    assert(iris_attempt_allowed(&limit, 30006) == IRIS_SEC_OK);
    const iris_attempt_limiter unset = {0};
    assert(iris_attempt_allowed(&unset, 0) == IRIS_SEC_ARGUMENT);
}

static uint64_t budgets[IRIS_SHARE_COUNT];

static int send_within_stub(void *context, const iris_request *request, unsigned recipient,
                            const uint8_t *share, uint64_t remaining_ms)
{
    budgets[recipient] = remaining_ms;
    return send_stub(context, request, recipient, share);
}

// The transport receives the time the request has left, which shrinks with each share
// and never reaches zero; an expired request is not sent at all.
static void send_budget_test(void)
{
    fixture f = {.now = 11, .reject_recipient = IRIS_SHARE_COUNT, .inference_delay_ms = 100,
                 .send_delay_ms = 250};
    const iris_auth_ops ops = {
        .context = &f, .now_ms = now_ms, .capture = capture_stub, .infer = infer_stub,
        .release_sensitive = release_stub, .load_key = key_stub, .hmac = test_hmac,
        .random = random_stub, .maximum_frame_age_ms = 1000, .send_within = send_within_stub,
    };
    iris_request_gate gate = {0};
    iris_request request;
    iris_auth_workspace w;
    make_embedding(f.embedding);
    issue(&gate, &request, &f);           // lifetime 1000 ms
    assert(iris_authenticate(&gate, &request, &ops, &w) == IRIS_SEC_OK && f.sent == IRIS_SHARE_COUNT);
    assert(budgets[0] == 900 && budgets[1] == 650 && budgets[2] == 400);

    // Third share would start at 1000 ms: the request expires before it is handed over.
    f.sent = 0;
    f.released = false;
    f.send_delay_ms = 450;
    memset(budgets, 0, sizeof budgets);
    make_embedding(f.embedding);
    issue(&gate, &request, &f);
    assert(iris_authenticate(&gate, &request, &ops, &w) == IRIS_SEC_REQUEST);
    assert(f.sent == 2 && budgets[0] == 900 && budgets[1] == 450 && budgets[2] == 0);

    // Neither send nor send_within: rejected before any work.
    iris_auth_ops none = ops;
    none.send_within = NULL;
    issue(&gate, &request, &f);
    assert(iris_authenticate(&gate, &request, &none, &w) == IRIS_SEC_ARGUMENT && f.captures == 2);
}

// Limiter state across a reboot: counts survive, a running lockout restarts in full,
// and anything out of range restores as locked.
static void lockout_persist_test(void)
{
    iris_attempt_limiter limit = {.max_failures = 3, .lockout_ms = 30000};
    iris_attempt_saved saved;
    iris_attempt_record(&limit, IRIS_SEC_CAPTURE, 10);
    iris_attempt_record(&limit, IRIS_SEC_TRANSPORT, 20);
    iris_attempt_save(&limit, 21, &saved);
    assert(saved.failures == 2 && saved.locked == 0);

    iris_attempt_limiter booted = {.max_failures = 3, .lockout_ms = 30000};
    assert(iris_attempt_restore(&booted, &saved, 5) == IRIS_SEC_OK);
    assert(iris_attempt_allowed(&booted, 5) == IRIS_SEC_OK);
    iris_attempt_record(&booted, IRIS_SEC_INFERENCE, 6);      // third failure after the reboot
    assert(iris_attempt_allowed(&booted, 7) == IRIS_SEC_POLICY);

    // Saved 1 ms before the lockout ends, restored after a reboot: a full lockout again.
    iris_attempt_save(&booted, 30005, &saved);
    assert(saved.failures == 0 && saved.locked == 1);
    iris_attempt_limiter again = {.max_failures = 3, .lockout_ms = 30000};
    assert(iris_attempt_restore(&again, &saved, 2) == IRIS_SEC_POLICY);
    assert(iris_attempt_allowed(&again, 30001) == IRIS_SEC_POLICY);
    assert(iris_attempt_allowed(&again, 30002) == IRIS_SEC_OK);
    iris_attempt_save(&again, 30002, &saved);
    assert(saved.locked == 0);

    const iris_attempt_saved corrupt[] = {{.failures = 3}, {.failures = 0xffffffffu}, {.locked = 2}};
    for (unsigned i = 0; i < sizeof corrupt / sizeof corrupt[0]; ++i) {
        iris_attempt_limiter l = {.max_failures = 3, .lockout_ms = 30000};
        assert(iris_attempt_restore(&l, &corrupt[i], 100) == IRIS_SEC_POLICY);
        assert(l.failures == 0 && iris_attempt_allowed(&l, 30099) == IRIS_SEC_POLICY);
    }
    iris_attempt_limiter l = {.max_failures = 3, .lockout_ms = 30000};
    assert(iris_attempt_restore(&l, NULL, 100) == IRIS_SEC_POLICY);
    const iris_attempt_limiter unset_limit = {0};
    iris_attempt_limiter unset = unset_limit;
    assert(iris_attempt_restore(&unset, &saved, 0) == IRIS_SEC_ARGUMENT);
    iris_attempt_save(NULL, 0, &saved);
    assert(saved.failures == 0 && saved.locked == 0);
}

static void endpoint_test(void)
{
    const char *host = NULL, *name = NULL;
    uint16_t port = 0;
    char full[] = "mpc0.example.org 8443 mpc0.iris.test";
    assert(iris_parse_endpoint(full, &host, &port, &name) == 0);
    assert(!strcmp(host, "mpc0.example.org") && port == 8443 && !strcmp(name, "mpc0.iris.test"));
    char two[] = "  192.168.4.2   443 ";
    assert(iris_parse_endpoint(two, &host, &port, &name) == 0);
    assert(!strcmp(host, "192.168.4.2") && port == 443 && name == host);
    const char *bad[] = {"", "host", "host 0", "host 65536", "host 99999999999", "host 44x",
                         "host 443 name extra", "ho/st 443", "host 443 na_me", "host -1"};
    for (unsigned i = 0; i < sizeof bad / sizeof bad[0]; ++i) {
        char text[40];
        snprintf(text, sizeof text, "%s", bad[i]);
        assert(iris_parse_endpoint(text, &host, &port, &name) == -1);
    }
    assert(iris_parse_endpoint(NULL, &host, &port, &name) == -1);
}

int main(int argc, char **argv)
{
    const char *selected = argc == 2 ? argv[1] : "all";
    const struct { const char *name; void (*test)(void); } cases[] = {
        {"request", request_test}, {"capture", capture_test}, {"template", template_test},
        {"shares", shares_test}, {"flow", flow_test}, {"deadline", deadline_test},
        {"protect_only", protect_only_test}, {"limiter", limiter_test}, {"endpoint", endpoint_test},
        {"send_budget", send_budget_test}, {"lockout_persist", lockout_persist_test},
    };
    unsigned ran = 0;
    for (unsigned i = 0; i < sizeof cases / sizeof cases[0]; ++i) {
        if (!strcmp(selected, "all") || !strcmp(selected, cases[i].name)) {
            cases[i].test();
            printf("%s PASS\n", cases[i].name);
            ++ran;
        }
    }
    return ran && argc <= 2 ? 0 : 2;
}
