#pragma once
#include "iris_model.h"
#include "iris_board_pipeline.h"
#include <cstddef>
#include <cstdint>

// Sensor frame (as delivered by the camera) and the display orientation the
// PC shows it in (sensor rotated 90 degrees counter-clockwise).
constexpr int IRIS_SENSOR_WIDTH = 1024, IRIS_SENSOR_HEIGHT = 768;
constexpr int IRIS_VIEW_WIDTH = IRIS_SENSOR_HEIGHT, IRIS_VIEW_HEIGHT = IRIS_SENSOR_WIDTH;
constexpr size_t IRIS_SHOT_JPEG_CAPACITY = 512 * 1024;   // same as the camera JPEG buffer
constexpr int IRIS_PROTOCOL = 13;      // B4 A native input and single native-sheet payload

// PSRAM work buffers, allocated once at boot and reused for every SHOT.
struct IrisBuffers {
    uint8_t *gray = nullptr;        // IRIS_VIEW_WIDTH x IRIS_VIEW_HEIGHT GRAY8
    void *workspace = nullptr;      // detector scratch
    size_t workspace_bytes = 0;
    uint8_t *sheet = nullptr;       // IRIS_SHEET_BYTES Rubber Sheet GRAY8
    uint8_t *mask = nullptr;        // IRIS_MASK_BYTES validity bits
    uint8_t *shot_jpeg = nullptr;   // IRIS_SHOT_JPEG_CAPACITY, the frame returned by /capture
    void *jpeg_pool = nullptr;      // IRIS_JPEG_POOL_BYTES decoder scratch
};

struct IrisStageTimes {
    int64_t decode_us = 0, detect_us = 0, unwrap_us = 0, preprocess_us = 0, inference_us = 0;
};

// Boot self-test of decode -> detect -> unwrap against host-generated values.
struct IrisSelfTest {
    const char *status = "not_run";     // "pass", "warn" or "fail"
    int code = 0;                       // iris_extract() result
    bool decode_exact = false;          // decoded GRAY8 CRC equals the host value
    double geometry_error = 0;          // largest centre/radius difference in pixels
    int sheet_mismatches = 0, sheet_max_diff = 0;
    double embedding_cosine = 0, embedding_max_diff = 0;   // FP32 output vs onnxruntime on the PC
    IrisStageTimes times;
};

// Inference result for the native sheet produced by the boot self-test.
struct IrisModelTest {
    const char *status = "not_run";     // "pass" or "warn"
    bool preprocess_exact = false;      // Native GRAY8 sheet equals the PC reference
    double cosine = 0, max_diff = 0;    // embedding vs onnxruntime
    int64_t inference_us = 0;
};
extern IrisModelTest iris_model_test;
extern IrisSelfTest iris_selftest;

// RAM / flash measurements taken on the board, reported by /status so the PC app
// can write them to reports/memory_log.txt. Heap figures are bytes.
struct IrisMemoryPhase { const char *name = nullptr; size_t psram_free = 0, psram_min_free = 0, psram_largest = 0, internal_free = 0, internal_min_free = 0; };
struct IrisMemoryReport {
    size_t flash_bytes = 0, app_bytes = 0, partition_bytes = 0, model_bytes = 0;
    size_t psram_total = 0, internal_total = 0;
    // FP32 model: weights read in place from flash, activations in one PSRAM arena.
    size_t model_total_psram = 0, model_total_internal = 0, model_total_flash = 0;
    size_t model_variable_psram = 0, model_variable_internal = 0;     // activations (tensors between layers)
    size_t model_parameter_psram = 0, model_parameter_internal = 0, model_parameter_flash = 0;   // weights
    IrisMemoryPhase phases[6];
    int phase_count = 0;
};
extern IrisMemoryReport iris_memory;

bool iris_allocate_buffers(IrisBuffers &buffers);

// The only way pixels reach the model for a captured frame:
//   JPEG -> GRAY8 (display orientation) -> iris boundaries inside search[x,y,w,h]
//   -> native Rubber Sheet -> normalization -> FP32 model.
// Returns 1 when a vector was extracted (model output is valid), 0 when no iris
// was found (the model is not run), negative on a stage error:
//   -1x JPEG decode (x = decoder code), -20 invalid search area,
//   -3x unwrap, -40 model preprocessing, -50 model run.
int iris_extract(IrisModel &model, const IrisBuffers &buffers,
                 const uint8_t *jpeg, size_t jpeg_bytes, const int search[4],
                 IrisGeometry &geometry, int &valid_pixels, IrisStageTimes &times);

// Runs in app_main after the self-tests. Model and buffers remain alive.
void iris_camera_loop(IrisModel &model, const IrisBuffers &buffers);
