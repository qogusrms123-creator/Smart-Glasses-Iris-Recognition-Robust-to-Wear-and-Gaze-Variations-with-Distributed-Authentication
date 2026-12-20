#include "iris_security.h"

typedef struct {
    const iris_auth_ops *ops;
    uint64_t issued_at;
    uint64_t lifetime;
    bool expired;
} live_delivery;

static bool request_is_live(const live_delivery *delivery)
{
    uint64_t now = delivery->ops->now_ms(delivery->ops->context);
    return now >= delivery->issued_at && now - delivery->issued_at < delivery->lifetime;
}

static int send_before_deadline(void *context, const iris_request *request, unsigned recipient,
                                const uint8_t share[IRIS_TEMPLATE_BYTES])
{
    live_delivery *delivery = context;
    const uint64_t now = delivery->ops->now_ms(delivery->ops->context);
    if (now < delivery->issued_at || now - delivery->issued_at >= delivery->lifetime) {
        delivery->expired = true;
        return -1;
    }
    if (delivery->ops->send_within) {
        const uint64_t remaining = delivery->lifetime - (now - delivery->issued_at);
        return delivery->ops->send_within(delivery->ops->context, request, recipient, share, remaining);
    }
    return delivery->ops->send(delivery->ops->context, request, recipient, share);
}

static bool capture_ops_ready(const iris_auth_ops *ops)
{
    return ops && ops->now_ms && ops->capture && ops->infer && ops->release_sensitive &&
           ops->load_key && ops->hmac && ops->maximum_frame_age_ms;
}

// Consume, capture, infer, protect and release. The request must still be live
// after the sensitive buffers are released, or the template is discarded.
static iris_sec_status capture_protect(iris_request_gate *gate, const iris_request *request,
                                       const iris_auth_ops *ops, const live_delivery *delivery,
                                       iris_template_workspace *transform,
                                       uint8_t out[IRIS_TEMPLATE_BYTES])
{
    void *context = ops->context;
    iris_sec_status status = iris_consume(gate, request, ops->now_ms(context));
    if (status != IRIS_SEC_OK) return status;

    iris_frame_status frame = {0};
    const float *embedding = NULL;
    size_t count = 0;
    status = IRIS_SEC_CAPTURE;
    if (ops->capture(context, &frame) != 0 || frame.captured_at_ms < delivery->issued_at) goto release;
    status = iris_check_frame(&frame, ops->now_ms(context), ops->maximum_frame_age_ms, ops->require_pad);
    if (status != IRIS_SEC_OK) goto release;
    if (!request_is_live(delivery)) {
        status = IRIS_SEC_REQUEST;
        goto release;
    }
    if (ops->mark) ops->mark(context, IRIS_SEC_CAPTURED);
    status = IRIS_SEC_INFERENCE;
    if (ops->infer(context, &embedding, &count) != 0) goto release;
    if (ops->mark) ops->mark(context, IRIS_SEC_INFERRED);
    status = iris_protect(embedding, count, request, ops->load_key, context, ops->hmac, transform, out);
    if (status == IRIS_SEC_OK && ops->mark) ops->mark(context, IRIS_SEC_PROTECTED);
release:
    ops->release_sensitive(context);
    if (status == IRIS_SEC_OK && !request_is_live(delivery)) status = IRIS_SEC_REQUEST;
    if (status != IRIS_SEC_OK) iris_secure_clear(out, IRIS_TEMPLATE_BYTES);
    return status;
}

iris_sec_status iris_capture_protect(iris_request_gate *gate, const iris_request *request,
                                     const iris_auth_ops *ops, iris_template_workspace *workspace,
                                     uint8_t out[IRIS_TEMPLATE_BYTES])
{
    if (!workspace || !out) return IRIS_SEC_ARGUMENT;
    iris_secure_clear(workspace, sizeof *workspace);
    iris_secure_clear(out, IRIS_TEMPLATE_BYTES);
    if (!capture_ops_ready(ops)) return IRIS_SEC_ARGUMENT;
    const live_delivery delivery = {
        .ops = ops, .issued_at = gate ? gate->issued_at_ms : 0, .lifetime = gate ? gate->lifetime_ms : 0,
    };
    iris_sec_status status = capture_protect(gate, request, ops, &delivery, workspace, out);
    iris_secure_clear(workspace, sizeof *workspace);
    return status;
}

iris_sec_status iris_authenticate(iris_request_gate *gate, const iris_request *request,
                                  const iris_auth_ops *ops, iris_auth_workspace *workspace)
{
    if (!workspace) return IRIS_SEC_ARGUMENT;
    iris_secure_clear(workspace, sizeof *workspace);
    if (!capture_ops_ready(ops) || !ops->random || (!ops->send && !ops->send_within)) return IRIS_SEC_ARGUMENT;
    live_delivery delivery = {
        .ops = ops, .issued_at = gate ? gate->issued_at_ms : 0, .lifetime = gate ? gate->lifetime_ms : 0,
    };
    iris_sec_status status = capture_protect(gate, request, ops, &delivery, &workspace->transform,
                                             workspace->protected_template);
    if (status == IRIS_SEC_OK) {
        status = iris_split(workspace->protected_template, ops->random, ops->context, workspace->shares);
        iris_secure_clear(workspace->protected_template, sizeof workspace->protected_template);
    }
    if (status == IRIS_SEC_OK) {
        status = iris_send_shares(request, workspace->shares, send_before_deadline, &delivery);
        if (delivery.expired) status = IRIS_SEC_REQUEST;
        if (status == IRIS_SEC_OK && ops->mark) ops->mark(ops->context, IRIS_SEC_SENT);
    }
    iris_secure_clear(workspace, sizeof *workspace);
    return status;
}
