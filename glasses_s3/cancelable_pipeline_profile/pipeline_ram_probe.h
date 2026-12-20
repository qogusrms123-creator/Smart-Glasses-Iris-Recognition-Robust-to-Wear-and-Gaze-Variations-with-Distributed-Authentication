#ifndef IRIS_PIPELINE_RAM_PROBE_H
#define IRIS_PIPELINE_RAM_PROBE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    IRIS_RAM_CAPTURED,
    IRIS_RAM_PREPROCESSED,
    IRIS_RAM_INFERRED,
    IRIS_RAM_PROTECTED,
    IRIS_RAM_SENT,
    IRIS_RAM_PHASE_COUNT,
} iris_ram_phase;

typedef struct {
    size_t internal;
    size_t psram;
} iris_ram_pools;

typedef struct {
    iris_ram_pools start_free;
    iris_ram_pools phase_free[IRIS_RAM_PHASE_COUNT];
    iris_ram_pools min_free;
    iris_ram_pools end_free;
    iris_ram_pools end_largest_block;
    size_t task_stack_min_free;
    int64_t elapsed_us;
    unsigned phase_mask;
    bool active;
} iris_ram_probe;

// Zero-initialize the probe. ESP-IDF uses a global monitor, so serialize
// requests with the existing pipeline lock and avoid other local heap monitors.
// Begin, mark and finish from the same task. Always finish after a successful
// begin, including on errors, after request resources are cleaned up.
esp_err_t iris_ram_begin(iris_ram_probe *probe);
void iris_ram_mark(iris_ram_probe *probe, iris_ram_phase phase);
esp_err_t iris_ram_finish(iris_ram_probe *probe);

// Call after a successful finish. Use a fixed trial name and include no
// request data in group. An unsuccessful request still has a valid profile.
void iris_ram_print(const iris_ram_probe *probe, const char *group, esp_err_t request_status);

#ifdef __cplusplus
}
#endif

#endif
