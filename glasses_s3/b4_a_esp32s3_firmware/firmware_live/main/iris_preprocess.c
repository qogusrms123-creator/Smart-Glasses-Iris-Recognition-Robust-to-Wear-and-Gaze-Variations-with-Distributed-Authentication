#include "iris_preprocess.h"

void iris_normalize_sheet(const uint8_t *source, float *destination)
{
    for (int i = 0; i < IRIS_MODEL_INPUT_PIXELS; ++i) {
        destination[i] = ((float)source[i] / 255.0f - 0.5f) / 0.5f;
    }
}
