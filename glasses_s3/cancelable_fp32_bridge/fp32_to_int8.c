#include "fp32_to_int8.h"

#include <math.h>

int iris_fp32_to_int8(const float *input, size_t input_len,
                      uint8_t output[IRIS_INPUT_BYTES])
{
    if (output == NULL) {
        return -1;
    }

    float peak = 0.0f;
    if (input != NULL && input_len == IRIS_INPUT_BYTES) {
        for (size_t i = 0; i < IRIS_INPUT_BYTES; ++i) {
            if (!isfinite(input[i])) {
                peak = 0.0f;
                break;
            }
            const float magnitude = fabsf(input[i]);
            if (magnitude > peak) {
                peak = magnitude;
            }
        }
    }

    if (peak == 0.0f) {
        for (size_t i = 0; i < IRIS_INPUT_BYTES; ++i) {
            output[i] = 0;
        }
        return -1;
    }

    for (size_t i = 0; i < IRIS_INPUT_BYTES; ++i) {
        /* Dividing before multiplying keeps the intermediate in [-1, 1]. */
        const float scaled = (input[i] / peak) * 127.0f;
        const int value = (int)(scaled >= 0.0f ? scaled + 0.5f : scaled - 0.5f);
        output[i] = (uint8_t)value;
    }
    return 0;
}
