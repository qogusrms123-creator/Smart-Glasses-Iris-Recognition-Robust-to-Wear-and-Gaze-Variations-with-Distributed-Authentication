#pragma once
// B4 A FP32 embedding model.
// Weights stay in flash (memory-mapped through the cache, not copied); activations,
// depthwise scratch and a one-layer weight cache use PSRAM allocated once at boot, so a
// SHOT allocates nothing. Each layer is split across both CPU cores.
#include <cstddef>
#include <cstdint>
#include "fp32_engine.h"

struct IrisModel {
    fp32_model_t engine = {};
    size_t weight_bytes = 0, arena_bytes = 0;     // arena_bytes: all PSRAM the model holds
    bool dual_core = false;             // false: the worker tasks could not start, layers run on one core
    bool weights_in_flash = true;       // false only if the embedded blob was misaligned and had to be copied
    float *input() const { return fp32_input(&engine); }              // 1x1x64x512, (g/255-0.5)/0.5
    const float *output() const { return fp32_output(&engine); }      // 128 FP32, L2-normalised
    int64_t layer_us(int type) const { return engine.op_us[type]; }
};

bool iris_model_init(IrisModel &model);     // false: weights or arena unavailable
int iris_model_run(IrisModel &model);       // 0 on success
