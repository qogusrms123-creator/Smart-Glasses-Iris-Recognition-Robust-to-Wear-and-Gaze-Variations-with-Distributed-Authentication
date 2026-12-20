#include "iris_security.h"

iris_sec_status iris_split(const uint8_t value[IRIS_TEMPLATE_BYTES], iris_random_fn random,
                           void *random_context, iris_share_set out)
{
    if (!out) return IRIS_SEC_ARGUMENT;
    if (!value || !random) {
        iris_secure_clear(out, sizeof(iris_share_set));
        return IRIS_SEC_ARGUMENT;
    }
    if (random(random_context, out[0], IRIS_TEMPLATE_BYTES) != 0 ||
        random(random_context, out[1], IRIS_TEMPLATE_BYTES) != 0) {
        iris_secure_clear(out, sizeof(iris_share_set));
        return IRIS_SEC_RANDOM;
    }
    for (size_t i = 0; i < IRIS_TEMPLATE_BYTES; ++i) out[2][i] = value[i] ^ out[0][i] ^ out[1][i];
    return IRIS_SEC_OK;
}

iris_sec_status iris_send_shares(const iris_request *request, const iris_share_set shares,
                                 iris_send_fn send, void *send_context)
{
    if (!request || !shares || !send) return IRIS_SEC_ARGUMENT;
    for (unsigned i = 0; i < IRIS_SHARE_COUNT; ++i) {
        if (send(send_context, request, i, shares[i]) != 0) return IRIS_SEC_TRANSPORT;
    }
    return IRIS_SEC_OK;
}
