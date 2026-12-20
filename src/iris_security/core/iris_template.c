#include "iris_security.h"
#include <string.h>

iris_sec_status iris_protect(const float *embedding, size_t count, const iris_request *request,
                             iris_key_fn load_key, void *key_context, iris_hmac_sha256 hmac,
                             iris_template_workspace *workspace, uint8_t out[IRIS_TEMPLATE_BYTES])
{
    static const uint8_t label[] = "iris/template-key/v1";
    if (!out) return IRIS_SEC_ARGUMENT;
    iris_secure_clear(out, IRIS_TEMPLATE_BYTES);
    if (!workspace) return IRIS_SEC_ARGUMENT;
    iris_sec_status status = IRIS_SEC_ARGUMENT;
    uint8_t root[IRIS_KEY_BYTES] = {0};
    uint8_t context[sizeof label + 4 + IRIS_SCOPE_BYTES];
    if (!request || !request->key_version || !load_key || !hmac) goto cleanup;
    status = IRIS_SEC_TEMPLATE;
    if (iris_fp32_to_int8(embedding, count, workspace->quantized) != 0) goto cleanup;
    status = IRIS_SEC_KEY;
    if (load_key(key_context, request->key_version, root) != 0) goto cleanup;
    memcpy(context, label, sizeof label);
    for (unsigned i = 0; i < 4; ++i) {
        context[sizeof label + i] = (uint8_t)(request->key_version >> (24 - 8 * i));
    }
    memcpy(context + sizeof label + 4, request->scope, IRIS_SCOPE_BYTES);
    if (hmac(root, context, sizeof context, workspace->key) != 0) goto cleanup;
    iris_secure_clear(root, sizeof root);
    status = IRIS_SEC_TEMPLATE;
    if (iris_sparse_project(workspace->quantized, sizeof workspace->quantized,
                            workspace->key, sizeof workspace->key,
                            out, &workspace->projection, hmac) == IRIS_SPARSE_OK) status = IRIS_SEC_OK;
cleanup:
    iris_secure_clear(root, sizeof root);
    iris_secure_clear(context, sizeof context);
    iris_secure_clear(workspace, sizeof *workspace);
    return status;
}
