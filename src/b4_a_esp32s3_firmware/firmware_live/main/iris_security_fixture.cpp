#include <cstdio>
#include <cstring>
#include "esp_timer.h"
#include "iris_camera.h"
#include "iris_model_config.h"
#include "iris_security_esp.h"
#include "iris_selftest_expected.h"
#include "fp32_model_program.h"
#include "pipeline_ram_probe.h"
#ifdef IRIS_SECURITY_RADIO_LAB
#include "esp_camera.h"
void iris_start_lab_camera_radio();
#endif

namespace {
struct Fixture {
    IrisModel &model;
    const IrisBuffers &buffers;
    const uint8_t *jpeg;
    size_t jpeg_size;
#ifdef IRIS_SECURITY_RADIO_LAB
    camera_fb_t *camera_frame = nullptr;
    bool live_input = false;
    bool fresh_frame = false;
    size_t camera_jpeg_bytes = 0;
#endif
    IrisStageTimes times{};
    int extract_code = 0;
    iris_ram_probe probe{};
    unsigned next_byte = 0;
    unsigned sent = 0;
    bool sensitive_released = false;
};

uint64_t now_ms(void *) { return static_cast<uint64_t>(esp_timer_get_time()) / 1000; }

// Deterministic fixture providers, linked only into the isolated test build.
int lab_random(void *context, uint8_t *out, size_t bytes)
{
    auto &lab = *static_cast<Fixture *>(context);
    while (bytes-- != 0) *out++ = static_cast<uint8_t>(++lab.next_byte);
    return 0;
}

int lab_key(void *, uint32_t version, uint8_t *out)
{
    if (version != 1) return -1;
    std::memset(out, 0x51, IRIS_KEY_BYTES);
    return 0;
}

int capture_fixture(void *context, iris_frame_status *frame)
{
    auto &lab = *static_cast<Fixture *>(context);
#ifdef IRIS_SECURITY_RADIO_LAB
    if (lab.live_input) {
        // Release the camera's queued frame before requesting a new one.
        camera_fb_t *queued = esp_camera_fb_get();
        if (!queued) return -1;
        iris_secure_clear(queued->buf, queued->len);
        esp_camera_fb_return(queued);
        lab.camera_frame = esp_camera_fb_get();
        if (!lab.camera_frame) return -1;
        const camera_fb_t *f = lab.camera_frame;
        lab.fresh_frame = f->format == PIXFORMAT_JPEG && f->width == IRIS_SENSOR_WIDTH &&
                          f->height == IRIS_SENSOR_HEIGHT && f->len > 0;
        lab.camera_jpeg_bytes = f->len;
        *frame = {now_ms(context), lab.fresh_frame, IRIS_PAD_UNAVAILABLE};
        return 0;
    }
#endif
    *frame = {now_ms(context), lab.jpeg_size == IRIS_SELFTEST_JPEG_BYTES, IRIS_PAD_UNAVAILABLE};
    return 0;
}

int run_model(void *context, const float **embedding, size_t *count)
{
    auto &lab = *static_cast<Fixture *>(context);
    const int search[] = {IRIS_SELFTEST_SEARCH_X, IRIS_SELFTEST_SEARCH_Y,
                          IRIS_SELFTEST_SEARCH_W, IRIS_SELFTEST_SEARCH_H};
    IrisGeometry geometry{};
    int valid = 0;
    const uint8_t *jpeg = lab.jpeg;
    size_t bytes = lab.jpeg_size;
#ifdef IRIS_SECURITY_RADIO_LAB
    if (lab.camera_frame) {
        jpeg = lab.camera_frame->buf;
        bytes = lab.camera_frame->len;
    }
#endif
    lab.extract_code = iris_extract(lab.model, lab.buffers, jpeg, bytes, search, geometry, valid, lab.times);
    if (lab.extract_code != 1) return -1;
    *embedding = lab.model.output();
    *count = IRIS_OUTPUT_DIM;
    return 0;
}

void release_sensitive(void *context)
{
    auto &lab = *static_cast<Fixture *>(context);
#ifdef IRIS_SECURITY_RADIO_LAB
    if (lab.camera_frame) {
        iris_secure_clear(lab.camera_frame->buf, lab.camera_frame->len);
        esp_camera_fb_return(lab.camera_frame);
        lab.camera_frame = nullptr;
    }
#endif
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
    lab.sensitive_released = true;
}

int mock_send(void *context, const iris_request *, unsigned recipient, const uint8_t *)
{
    auto &lab = *static_cast<Fixture *>(context);
    if (!lab.sensitive_released || lab.sent != recipient) return -1;
    ++lab.sent;
    return 0;
}

void mark(void *context, iris_sec_phase phase)
{
    auto &lab = *static_cast<Fixture *>(context);
    static constexpr iris_ram_phase phases[] = {
        IRIS_RAM_CAPTURED, IRIS_RAM_INFERRED, IRIS_RAM_PROTECTED, IRIS_RAM_SENT,
    };
    iris_ram_mark(&lab.probe, phases[phase]);
}

void print_stages(const Fixture &lab, const char *group)
{
    const auto &t = lab.times;
    std::printf("IRIS_LAB_STAGES group=%s extract=%d decode_us=%lld detect_us=%lld unwrap_us=%lld "
                "preprocess_us=%lld inference_us=%lld\n",
                group, lab.extract_code, (long long)t.decode_us, (long long)t.detect_us,
                (long long)t.unwrap_us, (long long)t.preprocess_us, (long long)t.inference_us);
}

bool run_protected(Fixture &lab, const char *group)
{
    iris_request_gate gate{};
    iris_request request{};
    static iris_auth_workspace workspace;
    const uint8_t scope[IRIS_SCOPE_BYTES] = {0x42, 0x34, 0x41};
    const iris_auth_ops ops = {
        &lab, now_ms, capture_fixture, run_model, release_sensitive, mark,
        lab_key, iris_esp_hmac, lab_random, mock_send, 12000, false,
    };
    ESP_ERROR_CHECK(iris_ram_begin(&lab.probe));
    iris_sec_status status = iris_issue(&gate, &request, scope, 1, IRIS_VERIFY,
                                         now_ms(&lab), 12000, lab_random, &lab);
    if (status == IRIS_SEC_OK) status = iris_authenticate(&gate, &request, &ops, &workspace);
    ESP_ERROR_CHECK(iris_ram_finish(&lab.probe));
    const bool rejected_replay = iris_consume(&gate, &request, now_ms(&lab)) == IRIS_SEC_REQUEST;
    const bool passed = status == IRIS_SEC_OK && rejected_replay && lab.sent == IRIS_SHARE_COUNT;
    iris_ram_print(&lab.probe, group, passed ? ESP_OK : ESP_FAIL);
    print_stages(lab, group);
    std::printf("IRIS_SECURITY_FIXTURE group=%s result=%s status=%d shares=%u replay_rejected=%d fixed_workspace=%zu transport=mock\n",
                group, passed ? "PASS" : "FAIL", static_cast<int>(status), lab.sent, rejected_replay, sizeof workspace);
    return passed;
}
}

void iris_run_security_fixture(IrisModel &model, const IrisBuffers &buffers, const uint8_t *jpeg, size_t bytes)
{
#ifdef IRIS_SECURITY_RADIO_LAB
    iris_start_lab_camera_radio();
    Fixture live{model, buffers, jpeg, bytes};
    live.live_input = true;
    const bool live_protected = run_protected(live, "b4_live_camera_radio_mock");
    std::printf("IRIS_CAMERA_LAB captured=%d jpeg_bytes=%zu live_extract=%d protected=%d\n",
                live.fresh_frame, live.camera_jpeg_bytes, live.extract_code, live_protected);

    Fixture baseline{model, buffers, jpeg, bytes};
    ESP_ERROR_CHECK(iris_ram_begin(&baseline.probe));
    iris_frame_status frame{};
    capture_fixture(&baseline, &frame);
    const float *embedding = nullptr;
    size_t length = 0;
    mark(&baseline, IRIS_SEC_CAPTURED);
    const bool baseline_pass = run_model(&baseline, &embedding, &length) == 0;
    if (baseline_pass) mark(&baseline, IRIS_SEC_INFERRED);
    release_sensitive(&baseline);
    ESP_ERROR_CHECK(iris_ram_finish(&baseline.probe));
    iris_ram_print(&baseline.probe, "b4_reference_radio_baseline", baseline_pass ? ESP_OK : ESP_FAIL);
    print_stages(baseline, "b4_reference_radio_baseline");

    Fixture reference{model, buffers, jpeg, bytes};
    const bool protected_pass = run_protected(reference, "b4_reference_radio_protected");
    std::printf("IRIS_SECURITY_RADIO_DONE captured=%d baseline=%d protected=%d tls=off\n",
                live.fresh_frame, baseline_pass, protected_pass);
#else
    Fixture lab{model, buffers, jpeg, bytes};
    run_protected(lab, "b4_fixture_mock_transport");
#endif
}
