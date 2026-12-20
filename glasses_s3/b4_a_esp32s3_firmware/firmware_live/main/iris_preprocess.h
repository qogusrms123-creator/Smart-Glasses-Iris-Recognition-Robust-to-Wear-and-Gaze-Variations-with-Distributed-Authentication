#pragma once

#include <stdint.h>
#include "iris_model_config.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Source is native 512x64 GRAY8. Destination has space for that many floats. */
void iris_normalize_sheet(const uint8_t *source, float *destination);

#ifdef __cplusplus
}
#endif
