#include "iris_preprocess.h"
#include "model_contract.h"
#include "iris_camera.h"
#include "iris_selftest_expected.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_heap_caps.h"
#include "esp_psram.h"
#include "esp_flash.h"
#include "esp_partition.h"
#include "esp_image_format.h"
#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <cstdio>

#if defined(IRIS_SECURITY_PRODUCT)
void iris_product_run(IrisModel &model, const IrisBuffers &buffers);
#ifdef IRIS_V10CAM
#include "iris_v10cam.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#endif
#else
extern const uint8_t selftest_output_fp32[] asm("_binary_expected_selftest_fp32_bin_start");
extern const uint8_t selftest_jpeg[] asm("_binary_eye_sensor_1024x768_jpg_start");
extern const uint8_t selftest_jpeg_end[] asm("_binary_eye_sensor_1024x768_jpg_end");
extern const uint8_t selftest_sheet[] asm("_binary_expected_sheet_gray8_bin_start");
#endif
#ifdef IRIS_SECURITY_LAB
void iris_run_security_fixture(IrisModel &model, const IrisBuffers &buffers, const uint8_t *jpeg, size_t bytes);
#endif
IrisSelfTest iris_selftest;
IrisModelTest iris_model_test;
static const char *TAG = "IRIS_S3";

IrisMemoryReport iris_memory;

static void memory(const char *phase)
{
    const uint32_t caps = MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT;
    const size_t total = heap_caps_get_total_size(caps);
    const size_t available = heap_caps_get_free_size(caps);
    if (iris_memory.phase_count < (int)(sizeof(iris_memory.phases) / sizeof(iris_memory.phases[0]))) {
        IrisMemoryPhase &p = iris_memory.phases[iris_memory.phase_count++];
        p.name = phase; p.psram_free = available;
        p.psram_min_free = heap_caps_get_minimum_free_size(caps);
        p.psram_largest = heap_caps_get_largest_free_block(caps);
        p.internal_free = heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
        p.internal_min_free = heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    }
    iris_memory.psram_total = total;
    iris_memory.internal_total = heap_caps_get_total_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    ESP_LOGI(TAG, "MEMORY phase=%s psram_total=%u psram_used=%u psram_free=%u psram_min_free=%u psram_largest=%u internal_free=%u",
        phase, (unsigned)total, (unsigned)(total-available), (unsigned)available,
        (unsigned)heap_caps_get_minimum_free_size(caps), (unsigned)heap_caps_get_largest_free_block(caps),
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
}

#if !defined(IRIS_SECURITY_PRODUCT) && !defined(IRIS_SECURITY_LAB)
// FP32 embedding vs the onnxruntime reference produced on the PC (tools/fp32_model_export.py).
static void compare_embedding(const float *out, const uint8_t *reference, double &cosine, double &max_diff)
{
    float expected[IRIS_OUTPUT_DIM];
    memcpy(expected, reference, sizeof(expected));
    double dot = 0, na = 0, nb = 0; max_diff = 0;
    for (int i = 0; i < IRIS_OUTPUT_DIM; ++i) {
        dot += (double)out[i] * expected[i]; na += (double)out[i] * out[i]; nb += (double)expected[i] * expected[i];
        max_diff = std::max(max_diff, (double)std::fabs(out[i] - expected[i]));
    }
    cosine = na > 0 && nb > 0 ? dot / std::sqrt(na * nb) : 0;
}

// Board pipeline self-test: a 4:2:2 colour JPEG fixture goes through the exact SHOT path
// (decode -> detect -> Rubber Sheet -> model). Expected values were produced on the host
// from the same C sources. Integer stages must match exactly; floating-point stages may
// differ in the last bits between libm implementations, so they use small tolerances.
// Results are logged and reported by /status; a mismatch never blocks the camera.
static void crop_selftest(IrisModel &model, const IrisBuffers &buffers)
{
    const int search[4] = {IRIS_SELFTEST_SEARCH_X, IRIS_SELFTEST_SEARCH_Y, IRIS_SELFTEST_SEARCH_W, IRIS_SELFTEST_SEARCH_H};
    const size_t jpeg_bytes = selftest_jpeg_end - selftest_jpeg;
    IrisGeometry g = {};
    int valid = 0;
    IrisSelfTest &t = iris_selftest;
    t = IrisSelfTest();
    if (jpeg_bytes != IRIS_SELFTEST_JPEG_BYTES) ESP_LOGW(TAG, "CROP SELF TEST fixture size %u != %u", (unsigned)jpeg_bytes, (unsigned)IRIS_SELFTEST_JPEG_BYTES);
    t.code = iris_extract(model, buffers, selftest_jpeg, jpeg_bytes, search, g, valid, t.times);
    const uint32_t gray_crc = iris_crc32(buffers.gray, (size_t)IRIS_VIEW_WIDTH * IRIS_VIEW_HEIGHT);
    t.decode_exact = t.code > -10 && gray_crc == IRIS_SELFTEST_GRAY_CRC32;
    ESP_LOGI(TAG, "CROP SELF TEST decode=%s gray_crc32=%08x expected=%08x decode_us=%lld",
        t.decode_exact ? "EXACT" : "DIFFERENT", (unsigned)gray_crc, (unsigned)IRIS_SELFTEST_GRAY_CRC32, (long long)t.times.decode_us);
    if (t.code != 1) {
        t.status = "fail";
        ESP_LOGE(TAG, "CROP SELF TEST FAIL code=%d (1=ok, 0=iris not detected, <0=stage error)", t.code);
        return;
    }
    const double expected[5] = {IRIS_SELFTEST_CX, IRIS_SELFTEST_CY, IRIS_SELFTEST_PUPIL_RADIUS, IRIS_SELFTEST_RX, IRIS_SELFTEST_RY};
    const double actual[5] = {g.cx, g.cy, g.pupil_radius, g.rx, g.ry};
    for (int i = 0; i < 5; ++i) t.geometry_error = std::max(t.geometry_error, std::abs(actual[i] - expected[i]));
    for (int i = 0; i < IRIS_SHEET_BYTES; ++i) {
        const int difference = std::abs((int)buffers.sheet[i] - (int)selftest_sheet[i]);
        t.sheet_mismatches += difference != 0;
        t.sheet_max_diff = std::max(t.sheet_max_diff, difference);
    }
    const bool exact = t.decode_exact && t.sheet_mismatches == 0;
    const bool close = t.geometry_error <= 0.05 && t.sheet_mismatches <= IRIS_SHEET_BYTES / 200 && t.sheet_max_diff <= 2;
    t.status = exact || (t.decode_exact && close) ? "pass" : "warn";
    ESP_LOGI(TAG, "CROP SELF TEST geometry cx=%.4f cy=%.4f pupil=%.4f rx=%.4f ry=%.4f angle=%.5f confidence=%.4f max_error_px=%.5f angle_error=%.6f",
        g.cx, g.cy, g.pupil_radius, g.rx, g.ry, g.angle, g.confidence, t.geometry_error, std::abs(g.angle - IRIS_SELFTEST_ANGLE));
    ESP_LOGI(TAG, "CROP SELF TEST sheet=%dx%d mismatches=%d max_abs_diff=%d valid_pixels=%d expected_valid=%d sheet_crc32=%08x",
        IRIS_SHEET_WIDTH, IRIS_SHEET_HEIGHT, t.sheet_mismatches, t.sheet_max_diff, valid, IRIS_SELFTEST_VALID_PIXELS,
        (unsigned)iris_crc32(buffers.sheet, IRIS_SHEET_BYTES));
    ESP_LOGI(TAG, "CROP SELF TEST timing decode_us=%lld detect_us=%lld unwrap_us=%lld preprocess_us=%lld inference_us=%lld",
        (long long)t.times.decode_us, (long long)t.times.detect_us, (long long)t.times.unwrap_us, (long long)t.times.preprocess_us, (long long)t.times.inference_us);
    compare_embedding(model.output(), selftest_output_fp32, t.embedding_cosine, t.embedding_max_diff);
    // Tiny sheet differences (float detector) move the embedding slightly; exact sheets give ~1e-7.
    const bool embedding_ok = exact ? t.embedding_cosine > 0.99999 && t.embedding_max_diff < 1e-4 : t.embedding_cosine > 0.999;
    if (!embedding_ok) t.status = "warn";
    ESP_LOGI(TAG, "CROP SELF TEST embedding fp32 cosine=%.7f max_abs_diff=%.3g (vs onnxruntime)", t.embedding_cosine, t.embedding_max_diff);
    if (!strcmp(t.status, "pass")) ESP_LOGI(TAG, "CROP SELF TEST PASS%s", exact ? " (bit-exact)" : " (within tolerance)");
    else ESP_LOGW(TAG, "CROP SELF TEST WARN: board results differ from the host reference beyond tolerance (continuing)");
}

#endif  // demo build only

#ifdef IRIS_VIRTUAL_BOARD
// Image length as esp_image_verify() reports it: header, segments (8-byte header + data), the
// checksum byte padded to 16 bytes, then the appended SHA-256 if present.
static esp_err_t virtual_image_length(const esp_partition_t *part, uint32_t &length)
{
    esp_image_header_t header = {};
    esp_err_t rc = esp_partition_read(part, 0, &header, sizeof(header));
    if (rc != ESP_OK) return rc;
    if (header.magic != ESP_IMAGE_HEADER_MAGIC || header.segment_count > ESP_IMAGE_MAX_SEGMENTS) return ESP_ERR_IMAGE_INVALID;
    uint32_t offset = sizeof(header);
    for (int i = 0; i < header.segment_count; ++i) {
        esp_image_segment_header_t segment = {};
        rc = esp_partition_read(part, offset, &segment, sizeof(segment));
        if (rc != ESP_OK) return rc;
        offset += sizeof(segment) + segment.data_len;
        if (offset > part->size) return ESP_ERR_IMAGE_INVALID;
    }
    offset = (offset + 1 + 15) & ~15u;
    if (header.hash_appended) offset += 32;
    length = offset;
    return ESP_OK;
}
#endif

extern "C" void app_main(void)
{
#if defined(IRIS_SECURITY_PRODUCT)
    static constexpr char firmware_name[] = "iris_s3_b4_a_product";
#elif defined(IRIS_SECURITY_TLS_LAB)
    static constexpr char firmware_name[] = "iris_s3_b4_a_tls_lab";
#elif defined(IRIS_SECURITY_HARDENED)
    static constexpr char firmware_name[] = "iris_s3_b4_a_hardened_lab";
#elif defined(IRIS_SECURITY_RADIO_LAB)
    static constexpr char firmware_name[] = "iris_s3_b4_a_radio_lab";
#elif defined(IRIS_SECURITY_LAB)
    static constexpr char firmware_name[] = "iris_s3_b4_a_lab";
#else
    static constexpr char firmware_name[] = "iris_s3_b4_a";
#endif
    // B4_A_FP32_NATIVE names the board protocol (13), kept for the PC client; model= is the B4 variant.
    ESP_LOGI(TAG, "FIRMWARE=%s; B4_A_FP32_NATIVE protocol=%d input=%dx%d model=B4_%s pipeline=%s model_sha256=%s", firmware_name,
        IRIS_PROTOCOL, IRIS_MODEL_INPUT_WIDTH, IRIS_MODEL_INPUT_HEIGHT, FP32_MODEL_VARIANT, IRIS_PIPELINE, IRIS_MODEL_SHA256);
    uint32_t flash_size = 0;
    ESP_ERROR_CHECK(esp_flash_get_size(nullptr, &flash_size));
    ESP_LOGI(TAG, "FLASH physical_bytes=%u model_bytes=%u", (unsigned)flash_size, (unsigned)(FP32_MODEL_WEIGHT_FLOATS * sizeof(float)));
    if (flash_size < 8*1024*1024 || !esp_psram_is_initialized() || esp_psram_get_size() < 8*1024*1024) {
        ESP_LOGE(TAG, "This configuration requires at least 8MB Flash and initialized 8MB PSRAM"); abort();
    }
    const auto *part = esp_partition_find_first(ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_APP_FACTORY, nullptr);
    if (!part) abort();
    esp_image_metadata_t image = {};
#ifdef IRIS_VIRTUAL_BOARD
    // QEMU virtual board: esp_image_verify() maps flash at addresses Espressif QEMU 9.2.2 does not
    // back (reads return 0xDEADBEEF and the stack is corrupted). Read the same length from the image
    // and segment headers instead; the virtual board needs it only for the memory report.
    ESP_ERROR_CHECK(virtual_image_length(part, image.image_len));
#else
    const esp_partition_pos_t pos = {part->address, part->size};
    ESP_ERROR_CHECK(esp_image_verify(ESP_IMAGE_VERIFY_SILENT, &pos, &image));
#endif
    iris_memory.flash_bytes = flash_size; iris_memory.app_bytes = image.image_len;
    iris_memory.partition_bytes = part->size; iris_memory.model_bytes = FP32_MODEL_WEIGHT_FLOATS * sizeof(float);
    ESP_LOGI(TAG, "FLASH app_bytes=%u partition_bytes=%u partition_free=%u psram_physical_bytes=%u",
        (unsigned)image.image_len, (unsigned)part->size, (unsigned)(part->size-image.image_len), (unsigned)esp_psram_get_size());
    memory("before_model");
#ifdef IRIS_V10CAM
    // V10 camera pipeline (ESP-DL INT8, three models): checked against the build-time digests before loading,
    // then loaded and self-tested on synthetic images. The FP32 engine and its buffers are not used.
    {
        static IrisModel unused_model;
        static IrisBuffers unused_buffers;
        const bool intact = iris_v10cam_models_intact();
        const bool ready = intact && iris_v10cam_init();
        memory("after_v10cam_models");
        ESP_LOGW(TAG, "IRIS_PRODUCT ram after_v10cam_models internal_free=%u largest=%u psram_free=%u",
                 (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
                 (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
                 (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
        if (!ready) {
            ESP_LOGE(TAG, "IRIS_PRODUCT refused reason=%s", intact ? "v10cam_models" : "model_weights");
            while (true) vTaskDelay(portMAX_DELAY);
        }
        iris_product_run(unused_model, unused_buffers);
        return;
    }
#endif
    // FP32 model: weights read in place from flash, activations in one PSRAM arena.
    static IrisModel model;
    if (!iris_model_init(model)) { ESP_LOGE(TAG, "FP32 MODEL INIT FAIL (weights %u bytes, arena %u bytes)", (unsigned)model.weight_bytes, (unsigned)model.arena_bytes); abort(); }
    iris_memory.model_parameter_flash = model.weights_in_flash ? model.weight_bytes : 0;
    iris_memory.model_parameter_psram = model.weights_in_flash ? 0 : model.weight_bytes;
    iris_memory.model_variable_psram = model.arena_bytes;
    iris_memory.model_total_psram = iris_memory.model_parameter_psram + iris_memory.model_variable_psram;
    iris_memory.model_total_flash = iris_memory.model_parameter_flash;
    ESP_LOGI(TAG, "FP32 MODEL layers=%d weights=%u bytes (%s) psram=%u bytes (activations, scratch, weight cache) cores=%d output=%d x FP32",
        FP32_MODEL_OPS, (unsigned)model.weight_bytes, model.weights_in_flash ? "flash, read in place" : "copied to PSRAM",
        (unsigned)model.arena_bytes, model.dual_core ? 2 : 1, IRIS_OUTPUT_DIM);
    memory("after_model");
    static IrisBuffers buffers;
    if (!iris_allocate_buffers(buffers)) { ESP_LOGE(TAG, "PIPELINE BUFFER ALLOCATION FAILED"); abort(); }
    memory("after_pipeline_buffers");
#if defined(IRIS_SECURITY_PRODUCT)
    iris_product_run(model, buffers);
    return;
#elif defined(IRIS_SECURITY_LAB)
    iris_run_security_fixture(model, buffers, selftest_jpeg, selftest_jpeg_end - selftest_jpeg);
    return;
#else
    IrisModelTest &mt = iris_model_test;
    crop_selftest(model, buffers);
    // The crop self-test ran the model once on the self-test Rubber Sheet: that is the model self-test.
    mt.preprocess_exact = iris_selftest.code == 1 && iris_selftest.decode_exact && iris_selftest.sheet_mismatches == 0;
    mt.cosine = iris_selftest.embedding_cosine; mt.max_diff = iris_selftest.embedding_max_diff;
    mt.inference_us = iris_selftest.times.inference_us;
    mt.status = iris_selftest.code == 1 && mt.cosine > 0.99999 && mt.max_diff < 1e-4 ? "pass" : "warn";
    ESP_LOGI(TAG, "inference_us=%lld inference_ms=%.3f cores=%d", (long long)mt.inference_us, mt.inference_us / 1000.0, model.dual_core ? 2 : 1);
    static const char *LAYER[FP32_OP_COUNT] = {"conv", "depthwise", "pointwise_fc", "avgpool", "se_scale", "add", "l2norm", "mean_height"};
    for (int k = 0; k < FP32_OP_COUNT; ++k)
        ESP_LOGI(TAG, "FP32 LAYER %s count=%d ms=%.1f", LAYER[k], model.engine.op_count[k], model.layer_us(k) / 1000.0);
    ESP_LOGI(TAG, "OUTPUT %s fp32 cosine=%.7f max_abs_diff=%.3g (vs onnxruntime)", !strcmp(mt.status, "pass") ? "PASS" : "WARN", mt.cosine, mt.max_diff);
    if (strcmp(mt.status, "pass")) ESP_LOGW(TAG, "AI OUTPUT differs from the PC reference beyond tolerance - continuing");
    memory("after_crop_selftest");
    ESP_LOGI(TAG, "FIXTURE TESTS COMPLETE; starting live camera input");
    iris_camera_loop(model, buffers);
#endif
}
