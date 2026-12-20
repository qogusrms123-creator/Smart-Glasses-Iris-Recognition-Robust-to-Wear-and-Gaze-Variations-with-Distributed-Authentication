#include "sparse_projection.h"

static const uint8_t key_domain[] = "iris-cancelable-lab-v1/sparse_projection";
static const uint8_t stream_domain[] = "sparse-projection/";

enum { PROJECTION_WIDTH = 16, DOMAIN_LEN = sizeof stream_domain - 1 };
_Static_assert(DOMAIN_LEN + 4 == IRIS_STREAM_MESSAGE_BYTES, "stream message layout");

static void clear_bytes(void *address, size_t len)
{
    volatile unsigned char *bytes = address;
    while (len > 0) {
        *bytes++ = 0;
        --len;
    }
}

/* Consume the same HMAC blocks and big-endian counter as the Python reference. */
static int stream_byte(iris_sparse_workspace *ws, iris_hmac_sha256 hmac_sha256,
                       uint32_t *counter, unsigned *cursor)
{
    if (*cursor == IRIS_KEY_BYTES) {
        uint32_t block = (*counter)++;
        ws->message[DOMAIN_LEN] = (uint8_t)(block >> 24);
        ws->message[DOMAIN_LEN + 1] = (uint8_t)(block >> 16);
        ws->message[DOMAIN_LEN + 2] = (uint8_t)(block >> 8);
        ws->message[DOMAIN_LEN + 3] = (uint8_t)block;
        if (hmac_sha256(ws->derived_key, ws->message, sizeof ws->message, ws->digest) != 0) {
            return -1;
        }
        *cursor = 0;
    }
    return ws->digest[(*cursor)++];
}

static int project_bits(const uint8_t input[IRIS_INPUT_BYTES],
                        uint8_t output[IRIS_TEMPLATE_BYTES],
                        iris_sparse_workspace *ws, iris_hmac_sha256 hmac_sha256)
{
    uint32_t counter = 0;
    unsigned cursor = IRIS_KEY_BYTES;
    for (unsigned bit = 0; bit < IRIS_TEMPLATE_BYTES * 8; ++bit) {
        for (unsigned i = 0; i < IRIS_INPUT_BYTES; ++i) {
            ws->coordinates[i] = (uint8_t)i;
        }
        for (unsigned i = 0; i < PROJECTION_WIDTH; ++i) {
            const unsigned choices = IRIS_INPUT_BYTES - i;
            const unsigned limit = 256u - 256u % choices;
            int byte;
            do {
                byte = stream_byte(ws, hmac_sha256, &counter, &cursor);
                if (byte < 0) {
                    return -1;
                }
            } while ((unsigned)byte >= limit);
            const unsigned j = i + (unsigned)byte % choices;
            const uint8_t first = ws->coordinates[i];
            ws->coordinates[i] = ws->coordinates[j];
            ws->coordinates[j] = first;
        }

        int sum = 0;
        int signs = 0;
        for (unsigned i = 0; i < PROJECTION_WIDTH; ++i) {
            if (i % 8 == 0) {
                signs = stream_byte(ws, hmac_sha256, &counter, &cursor);
                if (signs < 0) {
                    return -1;
                }
            }
            const int raw = input[ws->coordinates[i]];
            const int value = raw < 128 ? raw : raw - 256;
            sum += (signs & (128 >> (i % 8))) ? value : -value;
        }
        if (sum >= 0) {
            output[bit / 8] |= (uint8_t)(128u >> (bit % 8));
        }
    }
    return 0;
}

enum iris_sparse_status iris_sparse_project(
    const uint8_t *input, size_t input_len,
    const uint8_t *master_key, size_t key_len,
    uint8_t output[IRIS_TEMPLATE_BYTES],
    iris_sparse_workspace *ws, iris_hmac_sha256 hmac_sha256)
{
    enum iris_sparse_status status = IRIS_SPARSE_INVALID_INPUT;
    if (output != NULL) {
        clear_bytes(output, IRIS_TEMPLATE_BYTES);
    }
    if (input == NULL || input_len != IRIS_INPUT_BYTES || master_key == NULL ||
        key_len != IRIS_KEY_BYTES || output == NULL || ws == NULL || hmac_sha256 == NULL) {
        goto done;
    }
    uint8_t nonzero = 0;
    for (unsigned i = 0; i < IRIS_INPUT_BYTES; ++i) {
        nonzero |= input[i];
    }
    if (nonzero == 0) {
        goto done;
    }

    status = IRIS_SPARSE_HMAC_ERROR;
    if (hmac_sha256(master_key, key_domain, sizeof key_domain - 1, ws->derived_key) != 0) {
        goto done;
    }
    for (unsigned i = 0; i < DOMAIN_LEN; ++i) {
        ws->message[i] = stream_domain[i];
    }
    if (project_bits(input, output, ws, hmac_sha256) != 0) {
        clear_bytes(output, IRIS_TEMPLATE_BYTES);
        goto done;
    }
    status = IRIS_SPARSE_OK;

done:
    if (ws != NULL) {
        clear_bytes(ws, sizeof *ws);
    }
    return status;
}
