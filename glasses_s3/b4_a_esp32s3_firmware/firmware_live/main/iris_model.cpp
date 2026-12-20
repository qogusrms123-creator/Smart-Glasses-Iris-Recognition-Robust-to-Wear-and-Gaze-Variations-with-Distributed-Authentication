#include "iris_model.h"
#include "iris_model_config.h"
#include "fp32_model_program.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include <cstring>

extern const uint8_t iris_fp32_weights_start[] asm("iris_fp32_weights_start");
extern const uint8_t iris_fp32_weights_end[] asm("iris_fp32_weights_end");

static int64_t clock_us() { return esp_timer_get_time(); }

// Two worker tasks, one pinned to each core. Every layer is split into FP32_PARTS
// parts; part i runs on core i and the caller waits until both are done.
struct Workers {
    TaskHandle_t task[FP32_PARTS] = {};
    SemaphoreHandle_t start[FP32_PARTS] = {}, done = nullptr;
    fp32_task_fn fn = nullptr;
    void *ctx = nullptr;
};
static Workers workers;
struct WorkerArg { int part; };
static WorkerArg worker_args[FP32_PARTS];

static void worker(void *arg)
{
    const int part = static_cast<WorkerArg *>(arg)->part;
    for (;;) {
        xSemaphoreTake(workers.start[part], portMAX_DELAY);
        workers.fn(workers.ctx, part, FP32_PARTS);
        xSemaphoreGive(workers.done);
    }
}

static void run_parallel(void *, fp32_task_fn fn, void *ctx)
{
    workers.fn = fn;
    workers.ctx = ctx;
    for (int p = 0; p < FP32_PARTS; ++p) xSemaphoreGive(workers.start[p]);
    for (int p = 0; p < FP32_PARTS; ++p) xSemaphoreTake(workers.done, portMAX_DELAY);
}

static bool start_workers()
{
    workers.done = xSemaphoreCreateCounting(FP32_PARTS, 0);
    if (!workers.done) return false;
    for (int p = 0; p < FP32_PARTS; ++p) {
        workers.start[p] = xSemaphoreCreateBinary();
        worker_args[p].part = p;
        // Same priority as the HTTP task that runs a SHOT; Wi-Fi (higher priority) still preempts.
        if (!workers.start[p] || xTaskCreatePinnedToCore(worker, p ? "fp32_core1" : "fp32_core0", 8192, &worker_args[p], 5,
                                                         &workers.task[p], p) != pdPASS) return false;
    }
    return true;
}

bool iris_model_init(IrisModel &m)
{
    m.weight_bytes = (size_t)(iris_fp32_weights_end - iris_fp32_weights_start);
    if (m.weight_bytes != (size_t)FP32_MODEL_WEIGHT_FLOATS * sizeof(float)) return false;
    const float *weights = reinterpret_cast<const float *>(iris_fp32_weights_start);
    m.weights_in_flash = ((uintptr_t)iris_fp32_weights_start & 3) == 0;
    if (!m.weights_in_flash) {       // the build aligns the blob, so this is only a safety net
        auto *copy = static_cast<float *>(heap_caps_aligned_alloc(16, m.weight_bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
        if (!copy) return false;
        memcpy(copy, iris_fp32_weights_start, m.weight_bytes);
        weights = copy;
    }
    const uint32_t caps = MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT;
    const size_t arena_bytes = (size_t)FP32_MODEL_ARENA_FLOATS * sizeof(float);
    const size_t scratch_bytes = (size_t)FP32_MODEL_SCRATCH_FLOATS * sizeof(float);
    const size_t wcache_bytes = (size_t)FP32_MODEL_WCACHE_FLOATS * sizeof(float);
    auto *arena = static_cast<float *>(heap_caps_aligned_alloc(16, arena_bytes, caps));
    auto *wcache = static_cast<float *>(heap_caps_aligned_alloc(16, wcache_bytes, caps));
    if (!arena || !wcache) return false;
    memset(arena, 0, arena_bytes);
    for (int p = 0; p < FP32_PARTS; ++p) {
        m.engine.scratch[p] = static_cast<float *>(heap_caps_aligned_alloc(16, scratch_bytes, caps));
        if (!m.engine.scratch[p]) return false;
    }
    m.arena_bytes = arena_bytes + FP32_PARTS * scratch_bytes + wcache_bytes;    // everything the model holds in PSRAM
    m.engine.ops = fp32_model_ops; m.engine.n_ops = FP32_MODEL_OPS;
    m.engine.tensor_size = fp32_model_tensor_size; m.engine.tensor_offset = fp32_model_tensor_offset;
    m.engine.n_tensors = FP32_MODEL_TENSORS; m.engine.input = FP32_MODEL_INPUT; m.engine.output = FP32_MODEL_OUTPUT;
    m.engine.weights = weights; m.engine.arena = arena; m.engine.wcache = wcache; m.engine.clock_us = clock_us;
    m.dual_core = start_workers();
    if (m.dual_core) { m.engine.parallel = run_parallel; m.engine.parallel_user = nullptr; }
    return fp32_model_tensor_size[FP32_MODEL_INPUT] == IRIS_MODEL_INPUT_PIXELS &&
           fp32_model_tensor_size[FP32_MODEL_OUTPUT] == IRIS_OUTPUT_DIM;
}

int iris_model_run(IrisModel &m) { return fp32_run(&m.engine); }
