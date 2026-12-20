#include "iris_camera.h"
#include "iris_crop.h"
#include "iris_preprocess.h"
#include "model_contract.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static_assert(IRIS_SHEET_WIDTH == IRIS_MODEL_INPUT_WIDTH && IRIS_SHEET_HEIGHT == IRIS_MODEL_INPUT_HEIGHT,
              "B4 input must use the native sheet dimensions");

bool iris_allocate_buffers(IrisBuffers &b)
{
    const uint32_t caps = MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT;
    b.workspace_bytes = iris_crop_workspace_bytes();
    b.gray = static_cast<uint8_t *>(heap_caps_malloc((size_t)IRIS_VIEW_WIDTH * IRIS_VIEW_HEIGHT, caps));
    b.workspace = heap_caps_aligned_alloc(4, b.workspace_bytes, caps);
    b.sheet = static_cast<uint8_t *>(heap_caps_malloc(IRIS_SHEET_BYTES, caps));
    b.mask = static_cast<uint8_t *>(heap_caps_malloc(IRIS_MASK_BYTES, caps));
#ifdef IRIS_SECURITY_HARDENED
    b.shot_jpeg = nullptr;      // the hardened build keeps no copy of a captured JPEG
    const bool shot_ok = true;
#else
    b.shot_jpeg = static_cast<uint8_t *>(heap_caps_malloc(IRIS_SHOT_JPEG_CAPACITY, caps));
    const bool shot_ok = b.shot_jpeg != nullptr;
#endif
    b.jpeg_pool = heap_caps_aligned_alloc(4, IRIS_JPEG_POOL_BYTES, caps);
    return b.gray && b.workspace && b.sheet && b.mask && shot_ok && b.jpeg_pool;
}

int iris_extract(IrisModel &model, const IrisBuffers &b,
                 const uint8_t *jpeg, size_t jpeg_bytes, const int search[4],
                 IrisGeometry &geometry, int &valid_pixels, IrisStageTimes &times)
{
    times = IrisStageTimes();
    valid_pixels = 0;
    int64_t mark = esp_timer_get_time();
    int rc = iris_jpeg_to_gray_ccw90(jpeg, jpeg_bytes, IRIS_SENSOR_WIDTH, IRIS_SENSOR_HEIGHT,
                                     b.gray, b.jpeg_pool, IRIS_JPEG_POOL_BYTES);
    times.decode_us = esp_timer_get_time() - mark;
    if (rc != 0) return -10 + rc;
    vTaskDelay(1);      // let lower-priority tasks run between the long stages

    mark = esp_timer_get_time();
    rc = iris_locate(b.gray, IRIS_VIEW_WIDTH, IRIS_VIEW_HEIGHT, search[0], search[1], search[2], search[3],
                     b.workspace, b.workspace_bytes, &geometry);
    times.detect_us = esp_timer_get_time() - mark;
    if (rc < 0) return -20;
    if (rc == 0) return 0;          // uncertain: no unwrap, no inference
    vTaskDelay(1);

    mark = esp_timer_get_time();
    rc = iris_unwrap(b.gray, IRIS_VIEW_WIDTH, IRIS_VIEW_HEIGHT, &geometry, b.sheet, b.mask, &valid_pixels);
    times.unwrap_us = esp_timer_get_time() - mark;
    if (rc != 0) return -30 + rc;
    vTaskDelay(1);

    mark = esp_timer_get_time();
    iris_normalize_sheet(b.sheet, model.input());
    times.preprocess_us = esp_timer_get_time() - mark;
    vTaskDelay(1);

    mark = esp_timer_get_time();
    rc = iris_model_run(model);
    times.inference_us = esp_timer_get_time() - mark;
    return rc == 0 ? 1 : -50;
}
