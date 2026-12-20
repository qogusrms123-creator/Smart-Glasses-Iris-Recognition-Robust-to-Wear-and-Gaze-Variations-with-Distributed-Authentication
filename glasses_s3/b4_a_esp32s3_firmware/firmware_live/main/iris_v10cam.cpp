// V10 camera pipeline in the product image. See iris_v10cam.h.
// The pipeline code (v10cam/v6_*.c, c2_preproc.c) and the three INT8 models are the team's
// iris_v10_camera_test sources, unchanged. This file only drives them for one request and
// wipes what they leave behind. No image, geometry or vector is logged.
#include "iris_v10cam.h"

#include "v10cam/v6_flow.h"
#include "v10cam/v6_jpeg.h"
#include "v10cam/v6_models.h"
#include "v10cam/v6_selftest.h"
#include "v10cam/v6_selftest_expected.h"

#include "esp_camera.h"
#include "esp_heap_caps.h"
#include "sdkconfig.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "mbedtls/sha256.h"
#include "iris_security.h"

#include <cmath>
#include <cstdlib>
#include <cstring>

camera_fb_t *iris_camera_take_fresh();
void iris_camera_park(camera_fb_t *frame);

extern const uint8_t v10cam_s1_start[] asm("_binary_crop1_pupil_int8_espdl_start");
extern const uint8_t v10cam_s1_end[] asm("_binary_crop1_pupil_int8_espdl_end");
extern const uint8_t v10cam_s2_start[] asm("_binary_s2lite_int8_espdl_start");
extern const uint8_t v10cam_s2_end[] asm("_binary_s2lite_int8_espdl_end");
extern const uint8_t v10cam_c2_start[] asm("_binary_c2_int8_espdl_start");
extern const uint8_t v10cam_c2_end[] asm("_binary_c2_int8_espdl_end");

namespace {
const char *TAG = "IRIS_V10CAM";
constexpr int SENSOR_W = 1024, SENSOR_H = 768;
constexpr size_t GRAY_CAP = (size_t)(SENSOR_W / 2) * (SENSOR_H / 2);   // half-size decode, as the team firmware
constexpr int FRAMES = V6_STREAM_LIMIT;                                // 3

uint8_t *gray, *s2_mask, *sheet, *valid, *ln_buf;
float *s1_in, *s1_out, *s2_in, *c2_in, *c2_out, *acc;
void *jpeg_pool;
V6ModelInfo minfo[V6_MODEL_COUNT];

void *ps_alloc(size_t n) { return heap_caps_calloc(1, n, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT); }
long long ms(int64_t us) { return us / 1000; }

int hexval(char c) { return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1; }

bool digest_ok(const uint8_t *start, const uint8_t *end, const char *hex)
{
    uint8_t d[32];
    if (end <= start || std::strlen(hex) != 64) return false;
    if (mbedtls_sha256(start, static_cast<size_t>(end - start), d, 0) != 0) return false;
    unsigned diff = 0;
    for (int i = 0; i < 32; ++i) {
        const int hi = hexval(hex[2 * i]), lo = hexval(hex[2 * i + 1]);
        if (hi < 0 || lo < 0) return false;
        diff |= d[i] ^ static_cast<unsigned>(hi * 16 + lo);
    }
    return diff == 0;
}

double cos_u8(const float *a, const uint8_t *b, int n)
{
    double d = 0, na = 0, nb = 0;
    for (int i = 0; i < n; i++) {
        const double x = a[i], y = b[i] / 255.0;
        d += x * y; na += x * x; nb += y * y;
    }
    return na > 0 && nb > 0 ? d / std::sqrt(na * nb) : 0;
}

// The team firmware's boot self-test on synthetic images (not an eye), against the FP32 ONNX outputs.
bool selftest()
{
    uint8_t *img = static_cast<uint8_t *>(ps_alloc(V6_S2 * V6_S2));
    float *in = static_cast<float *>(ps_alloc(sizeof(float) * V6_SHEET_N));
    float *out = static_cast<float *>(ps_alloc(sizeof(float) * 4 * V6_S2 * V6_S2));
    float *lg = static_cast<float *>(ps_alloc(sizeof(float) * V6_S2 * V6_S2));
    bool pass = img && in && out && lg;
    double c[3] = {0, 0, 0};
    long long run[3] = {-1, -1, -1};
    if (pass) {
        v6_st_s1_image(img);
        for (int i = 0; i < V6_S1_W * V6_S1_H; i++) in[i] = ((float)img[i] / 255.0f - 0.5f) / 0.5f;
        run[0] = v6_model_run(V6_MODEL_S1, in, out);
        c[0] = cos_u8(out, V6_ST_S1_EXPECTED, 2 * V6_S1_OW * V6_S1_OH);

        v6_st_s2_image(img);
        for (int i = 0; i < V6_S2 * V6_S2; i++) in[i] = ((float)img[i] / 255.0f - 0.5f) / 0.5f;
        run[1] = v6_model_run(V6_MODEL_S2, in, lg);
        if (run[1] >= 0) {
            v6_upsample2x_linear(lg, 4, minfo[1].out_h, minfo[1].out_w, out);
            for (int i = 0; i < 4 * V6_S2 * V6_S2; i++) out[i] = 1.0f / (1.0f + expf(-out[i]));
            c[1] = cos_u8(out, V6_ST_S2_EXPECTED, 4 * V6_S2 * V6_S2);
        }

        v6_st_sheet(sheet, valid);
        v6_c2_input(sheet, valid, in, nullptr);
        run[2] = v6_model_run(V6_MODEL_C2, in, out);
        if (run[2] >= 0) {
            v6_l2_normalize(out, V6_EMB_DIM);
            for (int i = 0; i < V6_EMB_DIM; i++) c[2] += (double)out[i] * V6_ST_C2_EXPECTED[i];
        }
        for (int i = 0; i < 3; i++) pass = pass && run[i] >= 0 && c[i] > 0.90;
    }
    ESP_LOGW(TAG, "IRIS_V10CAM selftest %s s1 cos=%.4f %lld ms, s2 cos=%.4f %lld ms, c2 cos=%.4f %lld ms (synthetic image)",
             pass ? "PASS" : "FAIL", c[0], ms(run[0]), c[1], ms(run[1]), c[2], ms(run[2]));
    if (img) iris_secure_clear(img, V6_S2 * V6_S2);
    if (in) iris_secure_clear(in, sizeof(float) * V6_SHEET_N);
    if (out) iris_secure_clear(out, sizeof(float) * 4 * V6_S2 * V6_S2);
    if (lg) iris_secure_clear(lg, sizeof(float) * V6_S2 * V6_S2);
    free(img); free(in); free(out); free(lg);
    iris_secure_clear(sheet, V6_SHEET_N);
    iris_secure_clear(valid, V6_SHEET_N);
    return pass;
}
}  // namespace

static bool init_models_and_buffers();

bool iris_v10cam_models_intact()
{
    return digest_ok(v10cam_s1_start, v10cam_s1_end, IRIS_V10CAM_S1_SHA256) &&
           digest_ok(v10cam_s2_start, v10cam_s2_end, IRIS_V10CAM_S2_SHA256) &&
           digest_ok(v10cam_c2_start, v10cam_c2_end, IRIS_V10CAM_C2_SHA256);
}

bool iris_v10cam_init()
{
    // ESP-DL makes many small allocations while it parses the models. Left to the default rule they land in
    // internal RAM and split it so that the radio cannot start (seen on the board 2026-12-20: largest block
    // 31.7 KB). Everything allocated by loading and the self-test goes to PSRAM first; the default rule
    // (CONFIG_SPIRAM_MALLOC_ALWAYSINTERNAL) is restored before the radio starts.
    heap_caps_malloc_extmem_enable(0);
    const bool ready = init_models_and_buffers();
    heap_caps_malloc_extmem_enable(CONFIG_SPIRAM_MALLOC_ALWAYSINTERNAL);
    return ready;
}

static bool init_models_and_buffers()
{
    const bool loaded = v6_models_init(minfo);
    for (int i = 0; i < V6_MODEL_COUNT; i++) {
        ESP_LOGW(TAG, "IRIS_V10CAM model %s in=%dx%dx%d out=%dx%dx%d load=%lld ms psram=%u", v6_model_name(i), minfo[i].in_h,
                 minfo[i].in_w, minfo[i].in_c, minfo[i].out_c, minfo[i].out_h, minfo[i].out_w, ms(minfo[i].load_us),
                 static_cast<unsigned>(minfo[i].psram_bytes));
    }
    if (!loaded || minfo[V6_MODEL_C2].out_c != IRIS_V10CAM_DIM) return false;
    gray = static_cast<uint8_t *>(ps_alloc(GRAY_CAP));
    s1_in = static_cast<float *>(ps_alloc(sizeof(float) * V6_S1_W * V6_S1_H));
    s1_out = static_cast<float *>(ps_alloc(sizeof(float) * 2 * V6_S1_OW * V6_S1_OH));
    s2_in = static_cast<float *>(ps_alloc(sizeof(float) * V6_S2 * V6_S2));
    s2_mask = static_cast<uint8_t *>(ps_alloc(4 * V6_S2 * V6_S2));
    c2_in = static_cast<float *>(ps_alloc(sizeof(float) * V6_SHEET_N));
    c2_out = static_cast<float *>(ps_alloc(sizeof(float) * V6_EMB_DIM));
    acc = static_cast<float *>(ps_alloc(sizeof(float) * V6_EMB_DIM));
    sheet = static_cast<uint8_t *>(ps_alloc(V6_SHEET_N));
    valid = static_cast<uint8_t *>(ps_alloc(V6_SHEET_N));
    ln_buf = static_cast<uint8_t *>(ps_alloc(V6_SHEET_N));
    jpeg_pool = ps_alloc(V6_JPEG_POOL_BYTES);   // PSRAM: internal RAM is kept for the radio and TLS
    if (!v6_flow_crop()) jpeg_pool = nullptr;
    if (!gray || !s1_in || !s1_out || !s2_in || !s2_mask || !c2_in || !c2_out || !acc || !sheet || !valid || !ln_buf ||
        !jpeg_pool) {
        ESP_LOGE(TAG, "IRIS_V10CAM buffer allocation failed");
        return false;
    }
    return selftest();
}

void iris_v10cam_wipe()
{
    if (!gray) return;
    iris_secure_clear(gray, GRAY_CAP);
    iris_secure_clear(s1_in, sizeof(float) * V6_S1_W * V6_S1_H);
    iris_secure_clear(s1_out, sizeof(float) * 2 * V6_S1_OW * V6_S1_OH);
    iris_secure_clear(s2_in, sizeof(float) * V6_S2 * V6_S2);
    iris_secure_clear(s2_mask, 4 * V6_S2 * V6_S2);
    iris_secure_clear(c2_in, sizeof(float) * V6_SHEET_N);
    iris_secure_clear(c2_out, sizeof(float) * V6_EMB_DIM);
    iris_secure_clear(acc, sizeof(float) * V6_EMB_DIM);
    iris_secure_clear(sheet, V6_SHEET_N);
    iris_secure_clear(valid, V6_SHEET_N);
    iris_secure_clear(ln_buf, V6_SHEET_N);
    iris_secure_clear(jpeg_pool, V6_JPEG_POOL_BYTES);
    v6_flow_wipe_scratch();
}

int iris_v10cam_extract(bool enroll, float out[IRIS_V10CAM_DIM], IrisV10camStats *stats)
{
    IrisV10camStats st{};
    const int64_t t0 = esp_timer_get_time();
    std::memset(acc, 0, sizeof(float) * V6_EMB_DIM);
    for (int f = 0; f < FRAMES; ++f) {
        camera_fb_t *fb = iris_camera_take_fresh();
        st.frames++;
        if (!fb) { st.status[f] = V6_ERR_MEMORY; continue; }
        int w = 0, h = 0, rc = -1;
        int64_t t = esp_timer_get_time();
        if (fb->format == PIXFORMAT_JPEG && fb->width == SENSOR_W && fb->height == SENSOR_H && fb->len > 0) {
            rc = v6_jpeg_gray_ccw(fb->buf, fb->len, 1, gray, GRAY_CAP, &w, &h, jpeg_pool, V6_JPEG_POOL_BYTES);
        }
        iris_camera_park(fb);                       // frame wiped and the camera paused before any model runs
        st.decode_ms += ms(esp_timer_get_time() - t);
        if (rc != 0) { st.status[f] = V6_ERR_MEMORY; continue; }

        v6_letterbox_t lb;
        v6_det_t d{};
        t = esp_timer_get_time();
        if (v6_s1_input(gray, w, h, s1_in, &lb) == 0 && v6_model_run(V6_MODEL_S1, s1_in, s1_out) >= 0) {
            v6_s1_decode(s1_out, &lb, &d);
        }
        st.s1_ms += ms(esp_timer_get_time() - t);
        if (!d.has_center) { st.status[f] = V6_NO_EYE; continue; }

        float M[6];
        double k = 0;
        v6_ellipse_t pe, ie;
        v6_quality_t q;
        t = esp_timer_get_time();
        v6_s2_input(gray, w, h, &d, s2_in, M, &k);
        const int64_t t2 = v6_model_run_mask(V6_MODEL_S2, s2_in, s2_mask);
        int status = t2 < 0 ? V6_ERR_MEMORY
                            : v6_s2_finish_seg(gray, w, h, 2, s2_mask, M, k, &pe, &ie, sheet, valid, &q);
        st.s2_ms += ms(esp_timer_get_time() - t);
        iris_secure_clear(&pe, sizeof pe);
        iris_secure_clear(&ie, sizeof ie);
        iris_secure_clear(&q, sizeof q);
        iris_secure_clear(&d, sizeof d);
        iris_secure_clear(M, sizeof M);
        if (status == V6_OK) {
            t = esp_timer_get_time();
            if (v6_c2_input(sheet, valid, c2_in, ln_buf) != 0 || v6_model_run(V6_MODEL_C2, c2_in, c2_out) < 0) {
                status = V6_ERR_MEMORY;
            } else {
                v6_l2_normalize(c2_out, V6_EMB_DIM);
                for (int i = 0; i < V6_EMB_DIM; i++) acc[i] += c2_out[i];
                st.ok++;
            }
            st.c2_ms += ms(esp_timer_get_time() - t);
        }
        st.status[f] = status;
    }
    // Team V10 policy: enroll needs all three frames, verify at least one; average, then normalize.
    const bool ok = enroll ? st.ok == FRAMES : st.ok >= V6_MIN_OK;
    if (ok) {
        for (int i = 0; i < V6_EMB_DIM; i++) out[i] = acc[i] / st.ok;
        v6_l2_normalize(out, V6_EMB_DIM);
    }
    iris_secure_clear(acc, sizeof(float) * V6_EMB_DIM);
    st.total_ms = ms(esp_timer_get_time() - t0);
    if (stats) *stats = st;
    return ok ? 0 : -1;
}
