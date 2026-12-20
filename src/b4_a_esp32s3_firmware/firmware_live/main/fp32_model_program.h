// Selects the generated FP32 model program. The CMake option IRIS_MODEL (A, C or C2)
// defines IRIS_MODEL_C / IRIS_MODEL_C2; the weights and self-test reference follow the
// same option in main/CMakeLists.txt. Programs: tools/fp32_model_export.py --variant.
// C2 has C's layers; its own header carries its weight hash.
#pragma once
#if defined(IRIS_MODEL_C2)
#include "fp32_model_program_c2.h"
#elif defined(IRIS_MODEL_C)
#include "fp32_model_program_c.h"
#else
#include "fp32_model_program_a.h"
#endif
