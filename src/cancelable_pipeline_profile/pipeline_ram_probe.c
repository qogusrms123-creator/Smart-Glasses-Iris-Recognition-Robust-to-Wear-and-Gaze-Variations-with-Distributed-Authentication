#include "pipeline_ram_probe.h"

#include <inttypes.h>
#include <stdio.h>

#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const uint32_t internal_caps = MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT;
static const uint32_t psram_caps = MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT;

static const char *const phase_names[IRIS_RAM_PHASE_COUNT] = {
    [IRIS_RAM_CAPTURED] = "captured",
    [IRIS_RAM_PREPROCESSED] = "preprocessed",
    [IRIS_RAM_INFERRED] = "inferred",
    [IRIS_RAM_PROTECTED] = "protected",
    [IRIS_RAM_SENT] = "sent",
};

static iris_ram_pools free_bytes(void)
{
    return (iris_ram_pools) {
        .internal = heap_caps_get_free_size(internal_caps),
        .psram = heap_caps_get_free_size(psram_caps),
    };
}

esp_err_t iris_ram_begin(iris_ram_probe *probe)
{
    if (probe == NULL) {
        return ESP_ERR_INVALID_ARG;
    }
    if (probe->active) {
        return ESP_ERR_INVALID_STATE;
    }
    esp_err_t status = heap_caps_monitor_local_minimum_free_size_start();
    if (status != ESP_OK) {
        return status;
    }
    // Take the baseline after the IDF monitor has reserved its bookkeeping.
    probe->phase_mask = 0;
    probe->start_free = free_bytes();
    probe->elapsed_us = esp_timer_get_time();
    probe->active = true;
    return ESP_OK;
}

void iris_ram_mark(iris_ram_probe *probe, iris_ram_phase phase)
{
    if (probe == NULL || !probe->active || (unsigned)phase >= IRIS_RAM_PHASE_COUNT) {
        return;
    }
    probe->phase_free[phase] = free_bytes();
    probe->phase_mask |= 1U << phase;
}

esp_err_t iris_ram_finish(iris_ram_probe *probe)
{
    if (probe == NULL || !probe->active) {
        return ESP_ERR_INVALID_STATE;
    }
    probe->elapsed_us = esp_timer_get_time() - probe->elapsed_us;
    probe->min_free.internal = heap_caps_get_minimum_free_size(internal_caps);
    probe->min_free.psram = heap_caps_get_minimum_free_size(psram_caps);
    probe->end_free = free_bytes();
    probe->end_largest_block.internal = heap_caps_get_largest_free_block(internal_caps);
    probe->end_largest_block.psram = heap_caps_get_largest_free_block(psram_caps);

    esp_err_t status = heap_caps_monitor_local_minimum_free_size_stop();
    probe->active = false;
    probe->task_stack_min_free = uxTaskGetStackHighWaterMark(NULL);
    return status;
}

static size_t free_drop(size_t start, size_t minimum)
{
    return minimum < start ? start - minimum : 0;
}

void iris_ram_print(const iris_ram_probe *probe, const char *group, esp_err_t request_status)
{
    printf("IRIS_RAM group=%s status=%d elapsed_us=%" PRId64
           " internal_start_free=%zu internal_min_free=%zu internal_drop_bound=%zu"
           " psram_start_free=%zu psram_min_free=%zu psram_drop_bound=%zu"
           " internal_end_free=%zu psram_end_free=%zu"
           " internal_end_largest=%zu psram_end_largest=%zu task_stack_min_free=%zu\n",
           group, (int)request_status, probe->elapsed_us,
           probe->start_free.internal, probe->min_free.internal,
           free_drop(probe->start_free.internal, probe->min_free.internal),
           probe->start_free.psram, probe->min_free.psram,
           free_drop(probe->start_free.psram, probe->min_free.psram),
           probe->end_free.internal, probe->end_free.psram,
           probe->end_largest_block.internal, probe->end_largest_block.psram,
           probe->task_stack_min_free);

    for (unsigned phase = 0; phase < IRIS_RAM_PHASE_COUNT; ++phase) {
        if (probe->phase_mask & (1U << phase)) {
            printf("IRIS_RAM_PHASE group=%s phase=%s internal_free=%zu psram_free=%zu\n",
                   group, phase_names[phase], probe->phase_free[phase].internal,
                   probe->phase_free[phase].psram);
        }
    }
}
