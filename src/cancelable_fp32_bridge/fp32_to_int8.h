#ifndef IRIS_FP32_TO_INT8_H
#define IRIS_FP32_TO_INT8_H

#include "sparse_projection.h"

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Symmetric per-vector quantization for the sparse projection's 128-byte input.
 * Scale by max(abs(input)) to the signed [-127, 127] range and round ties away
 * from zero. Both buffers have 128 elements and must not overlap.
 * Returns -1 and clears valid output for a zero or non-finite embedding.
 */
int iris_fp32_to_int8(const float *input, size_t input_len,
                      uint8_t output[IRIS_INPUT_BYTES]);

#ifdef __cplusplus
}
#endif

#endif
