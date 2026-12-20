#ifndef IRIS_SPARSE_PROJECTION_H
#define IRIS_SPARSE_PROJECTION_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    IRIS_INPUT_BYTES = 128,
    IRIS_KEY_BYTES = 32,
    IRIS_TEMPLATE_BYTES = 16,
    IRIS_STREAM_MESSAGE_BYTES = 22
};

/* The provider returns zero on success and writes the 32-byte HMAC-SHA256. */
typedef int (*iris_hmac_sha256)(const uint8_t key[IRIS_KEY_BYTES],
                               const uint8_t *message, size_t message_len,
                               uint8_t digest[IRIS_KEY_BYTES]);

/* One workspace per concurrent call. Allocate it in the caller's chosen RAM. */
typedef struct {
    uint8_t coordinates[IRIS_INPUT_BYTES];
    uint8_t derived_key[IRIS_KEY_BYTES];
    uint8_t digest[IRIS_KEY_BYTES];
    uint8_t message[IRIS_STREAM_MESSAGE_BYTES];
} iris_sparse_workspace;

enum iris_sparse_status {
    IRIS_SPARSE_OK = 0,
    IRIS_SPARSE_INVALID_INPUT = -1,
    IRIS_SPARSE_HMAC_ERROR = -2
};

/*
 * Experimental port of iris-cancelable-lab-v1/sparse_projection.
 * input contains signed INT8 bytes in their raw representation.
 * The input, key, output, and workspace must not overlap.
 * Workspace is wiped on return. A failed call clears output if output is valid.
 * The caller owns the input, key, and output lifetimes.
 */
enum iris_sparse_status iris_sparse_project(
    const uint8_t *input, size_t input_len,
    const uint8_t *master_key, size_t key_len,
    uint8_t output[IRIS_TEMPLATE_BYTES],
    iris_sparse_workspace *workspace, iris_hmac_sha256 hmac_sha256);

#ifdef __cplusplus
}
#endif

#endif
