// Hardened local-security lab: capture -> B4 A FP32 -> cancelable template, with
// every device-side control enabled and no network service. Built only with
// IRIS_SECURITY_HARDENED. Results are printed as single tagged lines; no pixel,
// feature, key or template value is ever printed.
#include <alloca.h>
#include <cstdio>
#include <cstring>
#include "esp_camera.h"
#include "esp_flash_encrypt.h"
#include "esp_memory_utils.h"
#include "esp_secure_boot.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "iris_camera.h"
#include "iris_model_config.h"
#include "iris_security_esp.h"
#include "iris_selftest_expected.h"
#include "fp32_model_program.h"
#include "pipeline_ram_probe.h"
#include "iris_hardened_lab.h"

// TEST-ONLY: the XTS key of the iris_secrets partition. Production derives it from
// flash encryption or an eFuse HMAC key, so it never sits in the application image.
extern const uint8_t lab_nvs_xts_start[] asm("_binary_nvs_xts_keys_bin_start");
extern const uint8_t lab_nvs_xts_end[] asm("_binary_nvs_xts_keys_bin_end");

namespace iris_lab {
constexpr int REFERENCE_RUNS = 3;

iris_esp_keys keys{};
bool entropy_active = false;
iris_attempt_limiter limiter{3, 30000, 0, 0};

uint64_t now_ms(void *) { return static_cast<uint64_t>(esp_timer_get_time()) / 1000; }

Pools pools()
{
    return {heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
            heap_caps_get_free_size(MALLOC_CAP_SPIRAM)};
}

int key_read(void *, uint32_t version, uint8_t *out) { return iris_esp_key_read(&keys, version, out); }
int hw_random(void *, uint8_t *out, size_t bytes) { return iris_esp_random(&entropy_active, out, bytes); }

int capture(void *context, iris_frame_status *frame)
{
    auto &lab = *static_cast<Lab *>(context);
    if (lab.live_camera) {
        const int64_t start = esp_timer_get_time();
        lab.frame = iris_camera_take_fresh();
        lab.resume_us = esp_timer_get_time() - start;
        if (!lab.frame) return -1;
        const camera_fb_t *f = lab.frame;
        lab.fresh_frame = f->format == PIXFORMAT_JPEG && f->width == IRIS_SENSOR_WIDTH &&
                          f->height == IRIS_SENSOR_HEIGHT && f->len > 0;
        lab.camera_jpeg_bytes = f->len;
        *frame = {now_ms(context), lab.fresh_frame, IRIS_PAD_UNAVAILABLE};
        return 0;
    }
    *frame = {now_ms(context), lab.fixture_bytes == IRIS_SELFTEST_JPEG_BYTES, IRIS_PAD_UNAVAILABLE};
    return 0;
}

int infer(void *context, const float **embedding, size_t *count)
{
    auto &lab = *static_cast<Lab *>(context);
    const int search[] = {IRIS_SELFTEST_SEARCH_X, IRIS_SELFTEST_SEARCH_Y,
                          IRIS_SELFTEST_SEARCH_W, IRIS_SELFTEST_SEARCH_H};
    IrisGeometry geometry{};
    int valid = 0;
    const uint8_t *jpeg = lab.frame ? lab.frame->buf : lab.fixture;
    const size_t bytes = lab.frame ? lab.frame->len : lab.fixture_bytes;
    lab.extract_code = iris_extract(lab.model, lab.buffers, jpeg, bytes, search, geometry, valid, lab.times);
    iris_secure_clear(&geometry, sizeof geometry);
    if (lab.extract_code != 1) return -1;
    *embedding = lab.model.output();
    *count = IRIS_OUTPUT_DIM;
    return 0;
}

// Every buffer that held pixels, geometry, activations or the FP32 output.
void release(void *context)
{
    auto &lab = *static_cast<Lab *>(context);
    iris_camera_park(lab.frame);
    lab.frame = nullptr;
    const IrisBuffers &b = lab.buffers;
    iris_secure_clear(b.gray, IRIS_VIEW_WIDTH * IRIS_VIEW_HEIGHT);
    iris_secure_clear(b.sheet, IRIS_SHEET_BYTES);
    iris_secure_clear(b.mask, IRIS_MASK_BYTES);
    iris_secure_clear(b.workspace, b.workspace_bytes);
    iris_secure_clear(b.jpeg_pool, IRIS_JPEG_POOL_BYTES);
    iris_secure_clear(lab.model.engine.arena, FP32_MODEL_ARENA_FLOATS * sizeof(float));
    for (float *scratch : lab.model.engine.scratch) {
        iris_secure_clear(scratch, FP32_MODEL_SCRATCH_FLOATS * sizeof(float));
    }
    lab.released = true;
}

void mark(void *context, iris_sec_phase phase)
{
    static constexpr iris_ram_phase phases[] = {
        IRIS_RAM_CAPTURED, IRIS_RAM_INFERRED, IRIS_RAM_PROTECTED, IRIS_RAM_SENT,
    };
    iris_ram_mark(&static_cast<Lab *>(context)->probe, phases[phase]);
}

size_t nonzero(const void *data, size_t bytes)
{
    const auto *p = static_cast<const volatile uint8_t *>(data);
    size_t count = 0;
    for (size_t i = 0; i < bytes; ++i) count += p[i] != 0;
    return count;
}

// Scan every sensitive region after a request. Returns the number of nonzero bytes.
size_t residue(const Lab &lab, size_t &checked)
{
    const IrisBuffers &b = lab.buffers;
    struct Region { const void *p; size_t n; } regions[8] = {
        {b.gray, (size_t)IRIS_VIEW_WIDTH * IRIS_VIEW_HEIGHT}, {b.sheet, IRIS_SHEET_BYTES},
        {b.mask, IRIS_MASK_BYTES}, {b.workspace, b.workspace_bytes}, {b.jpeg_pool, IRIS_JPEG_POOL_BYTES},
        {lab.model.engine.arena, FP32_MODEL_ARENA_FLOATS * sizeof(float)},
    };
    size_t count = 6, parked_bytes = 0, ring_bytes = 0;
    const uint8_t *parked = iris_camera_parked(&parked_bytes);
    if (parked) regions[count++] = {parked, parked_bytes};
    const uint8_t *ring = esp_camera_dma_ring(&ring_bytes);
    if (ring) regions[count++] = {ring, ring_bytes};
    size_t found = 0;
    checked = 0;
    for (size_t i = 0; i < count; ++i) {
        found += nonzero(regions[i].p, regions[i].n);
        checked += regions[i].n;
    }
    for (float *scratch : lab.model.engine.scratch) {
        found += nonzero(scratch, FP32_MODEL_SCRATCH_FLOATS * sizeof(float));
        checked += FP32_MODEL_SCRATCH_FLOATS * sizeof(float);
    }
    return found;
}

// Refill the unused part of this task's stack with the FreeRTOS fill pattern.
// That erases values left by deeper calls and keeps the high-water mark valid.
__attribute__((noinline)) size_t scrub_stack()
{
    auto *start = pxTaskGetStackStart(nullptr);
    auto *frame = static_cast<uint8_t *>(__builtin_frame_address(0));
    if (!start || frame <= start + 1024) return 0;
    const size_t bytes = static_cast<size_t>(frame - start) - 768;
    auto *area = static_cast<volatile uint8_t *>(alloca(bytes));
    for (size_t i = 0; i < bytes; ++i) area[i] = 0xa5;
    return bytes;
}

void print_stages(const Lab &lab, const char *group)
{
    const auto &t = lab.times;
    std::printf("IRIS_LAB_STAGES group=%s extract=%d decode_us=%lld detect_us=%lld unwrap_us=%lld "
                "preprocess_us=%lld inference_us=%lld\n",
                group, lab.extract_code, (long long)t.decode_us, (long long)t.detect_us,
                (long long)t.unwrap_us, (long long)t.preprocess_us, (long long)t.inference_us);
}

// One hardened request. On success the template is compared with `reference`
// (the first successful run) and then cleared; it never leaves this function.
bool run_hardened(Lab &lab, const char *group, uint8_t reference[IRIS_TEMPLATE_BYTES], bool &have_reference,
                  bool &stable)
{
    static iris_template_workspace workspace;
    uint8_t out[IRIS_TEMPLATE_BYTES] = {0};
    iris_request_gate gate{};
    iris_request request{};
    static const uint8_t scope[IRIS_SCOPE_BYTES] = {'i', 'r', 'i', 's', '/', 'b', '4', 'a', '/', 'l', 'a', 'b'};
    const iris_auth_ops ops = {
        &lab, now_ms, capture, infer, release, mark,
        key_read, iris_esp_hmac, hw_random, nullptr, FRAME_MAX_AGE_MS, false,
    };
    ESP_ERROR_CHECK(iris_ram_begin(&lab.probe));
    iris_sec_status status = iris_attempt_allowed(&limiter, now_ms(&lab));
    if (status == IRIS_SEC_OK) {
        status = iris_issue(&gate, &request, scope, 1, IRIS_VERIFY, now_ms(&lab), REQUEST_LIFETIME_MS,
                            hw_random, &lab);
    }
    if (status == IRIS_SEC_OK) status = iris_capture_protect(&gate, &request, &ops, &workspace, out);
    iris_attempt_record(&limiter, status, now_ms(&lab));
    ESP_ERROR_CHECK(iris_ram_finish(&lab.probe));
    if (!lab.released) release(&lab);   // also runs when the request was refused early

    const bool replay_rejected = iris_capture_protect(&gate, &request, &ops, &workspace, out) == IRIS_SEC_REQUEST;
    bool matches = false;
    if (status == IRIS_SEC_OK && !have_reference) {
        std::memcpy(reference, out, IRIS_TEMPLATE_BYTES);
        have_reference = matches = true;
    } else if (status == IRIS_SEC_OK) {
        matches = std::memcmp(reference, out, IRIS_TEMPLATE_BYTES) == 0;
        stable = stable && matches;
    }
    iris_secure_clear(out, sizeof out);
    iris_secure_clear(&request, sizeof request);
    iris_secure_clear(&gate, sizeof gate);

    size_t checked = 0;
    const size_t left = residue(lab, checked);
    const size_t scrubbed = scrub_stack();
    iris_ram_print(&lab.probe, group, status == IRIS_SEC_OK ? ESP_OK : ESP_FAIL);
    print_stages(lab, group);
    std::printf("IRIS_HARDENED group=%s status=%d template=%d template_matches_first=%d replay_rejected=%d "
                "residue_nonzero=%zu residue_checked=%zu stack_scrubbed=%zu workspace=%zu\n",
                group, static_cast<int>(status), status == IRIS_SEC_OK, matches, replay_rejected,
                left, checked, scrubbed, sizeof workspace);
    return status == IRIS_SEC_OK && replay_rejected && left == 0;
}

// Capture and inference only, with no protection, as the comparison point.
void run_baseline(Lab &lab, const char *group)
{
    ESP_ERROR_CHECK(iris_ram_begin(&lab.probe));
    iris_frame_status frame{};
    capture(&lab, &frame);
    mark(&lab, IRIS_SEC_CAPTURED);
    const float *embedding = nullptr;
    size_t count = 0;
    const bool ok = infer(&lab, &embedding, &count) == 0;
    if (ok) mark(&lab, IRIS_SEC_INFERRED);
    ESP_ERROR_CHECK(iris_ram_finish(&lab.probe));
    release(&lab);
    scrub_stack();
    iris_ram_print(&lab.probe, group, ok ? ESP_OK : ESP_FAIL);
    print_stages(lab, group);
}

bool open_keys(Pools &before, Pools &after, bool &key_present)
{
    before = pools();
    nvs_sec_cfg_t cfg{};
    static_assert(sizeof cfg == 64, "XTS key layout");
    bool keys_ok = static_cast<size_t>(lab_nvs_xts_end - lab_nvs_xts_start) == sizeof cfg;
    if (keys_ok) {
        std::memcpy(&cfg, lab_nvs_xts_start, sizeof cfg);
        keys_ok = iris_esp_keys_open(&keys, &cfg) == ESP_OK;
    }
    iris_secure_clear(&cfg, sizeof cfg);
    uint8_t probe_key[IRIS_KEY_BYTES];
    key_present = keys_ok && iris_esp_key_read(&keys, 1, probe_key) == 0 &&
                  nonzero(probe_key, sizeof probe_key) != 0;
    iris_secure_clear(probe_key, sizeof probe_key);
    after = pools();
    return keys_ok;
}
}  // namespace iris_lab

#ifndef IRIS_SECURITY_TLS_LAB
using namespace iris_lab;

void iris_run_security_fixture(IrisModel &model, const IrisBuffers &buffers, const uint8_t *jpeg, size_t bytes)
{
    const bool secure_boot = esp_secure_boot_enabled(), flash_encryption = esp_flash_encryption_enabled();
    const bool stack_internal = esp_ptr_internal(__builtin_frame_address(0));
    std::printf("IRIS_PLATFORM secure_boot=%d flash_encryption=%d protected=%d lab_override=1 "
                "stack_internal=%d shot_buffer=%d trigger=lab_automation pad=unavailable\n",
                secure_boot, flash_encryption, iris_esp_platform_protected(), stack_internal,
                buffers.shot_jpeg != nullptr);
    // Production refuses to issue requests here unless the platform is protected.

    Pools before_keys{}, after_keys{};
    bool key_present = false;
    const bool keys_ok = open_keys(before_keys, after_keys, key_present);
    std::printf("IRIS_KEYS encrypted_nvs=%d key_v1=%d internal_before=%zu internal_after=%zu "
                "psram_before=%zu psram_after=%zu\n", keys_ok, key_present, before_keys.internal,
                after_keys.internal, before_keys.psram, after_keys.psram);

    const esp_err_t radio = iris_hardened_radio_start(&entropy_active);
    const Pools after_radio = pools();
    std::printf("IRIS_RADIO rc=%d entropy=%d internal_free=%zu psram_free=%zu\n",
                static_cast<int>(radio), entropy_active, after_radio.internal, after_radio.psram);
    if (!keys_ok || !key_present || radio != ESP_OK || !entropy_active) {
        std::printf("IRIS_HARDENED_DONE result=FAIL setup=1\n");
        return;
    }

    uint8_t reference[IRIS_TEMPLATE_BYTES] = {0};
    bool have_reference = false, stable = true;

    Lab live{model, buffers, jpeg, bytes};
    live.live_camera = true;
    run_hardened(live, "hardened_live_camera", reference, have_reference, stable);
    std::printf("IRIS_CAMERA_LAB captured=%d jpeg_bytes=%zu live_extract=%d resume_to_frame_us=%lld dma_ring_scrubbed=%zu\n",
                live.fresh_frame, live.camera_jpeg_bytes, live.extract_code, (long long)live.resume_us,
                iris_camera_dma_scrubbed());
    // A second live request checks that capture resumes after a pause.
    Lab again{model, buffers, jpeg, bytes};
    again.live_camera = true;
    run_hardened(again, "hardened_live_camera_2", reference, have_reference, stable);
    std::printf("IRIS_CAMERA_LAB2 captured=%d jpeg_bytes=%zu live_extract=%d resume_to_frame_us=%lld\n",
                again.fresh_frame, again.camera_jpeg_bytes, again.extract_code, (long long)again.resume_us);

    Lab baseline{model, buffers, jpeg, bytes};
    run_baseline(baseline, "baseline_reference_unprotected");

    int passed = 0;
    for (int i = 0; i < REFERENCE_RUNS; ++i) {
        char group[40];
        std::snprintf(group, sizeof group, "hardened_reference_%d", i + 1);
        Lab lab{model, buffers, jpeg, bytes};
        passed += run_hardened(lab, group, reference, have_reference, stable);
    }
    iris_secure_clear(reference, sizeof reference);
    const Pools end = pools();
    std::printf("IRIS_HARDENED_DONE result=%s reference_pass=%d/%d template_stable=%d internal_free=%zu psram_free=%zu "
                "stack_min_free=%u\n", passed == REFERENCE_RUNS && stable ? "PASS" : "FAIL", passed, REFERENCE_RUNS,
                stable, end.internal, end.psram, static_cast<unsigned>(uxTaskGetStackHighWaterMark(nullptr)));
    iris_esp_keys_close(&keys);
}
#endif  // !IRIS_SECURITY_TLS_LAB
