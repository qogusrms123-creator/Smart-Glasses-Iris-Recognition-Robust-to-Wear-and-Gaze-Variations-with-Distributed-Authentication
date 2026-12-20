/* ESP-DL 로 V6 INT8 모델 실행. 입력 float -> int8 (모델 입력 지수), 출력 int8 -> float (출력 지수).
 * ESP-DL 텐서는 NHWC 이므로 평면(CHW)으로 바꿔서 돌려준다. */
#include "v6_models.h"
#include "v6_flow.h"
#include "dl_model_base.hpp"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_heap_caps.h"
#include <cmath>

extern const uint8_t s1_espdl[] asm("_binary_crop1_pupil_int8_espdl_start");
extern const uint8_t s2_espdl[] asm("_binary_s2lite_int8_espdl_start");
extern const uint8_t c2_espdl[] asm("_binary_c2_int8_espdl_start");

static const char *TAG = "V6_MODEL";
static dl::Model *models[V6_MODEL_COUNT];
static V6ModelInfo infos[V6_MODEL_COUNT];

const char *v6_model_name(int which)
{
    static const char *n[] = {"crop1_pupil_int8", "s2lite_int8", "c2_int8"};
    return which >= 0 && which < V6_MODEL_COUNT ? n[which] : "?";
}

static void shape4(const std::vector<int> &s, int &h, int &w, int &c)
{
    if (s.size() == 4) { h = s[1]; w = s[2]; c = s[3]; }
    else if (s.size() == 2) { h = 1; w = 1; c = s[1]; }
    else { h = 1; w = 1; c = 1; for (int v : s) c *= v; }
}

bool v6_models_init(V6ModelInfo info[V6_MODEL_COUNT])
{
    const uint8_t *bins[V6_MODEL_COUNT] = {s1_espdl, s2_espdl, c2_espdl};
    bool all = true;
    for (int i = 0; i < V6_MODEL_COUNT; i++) {
        info[i] = V6ModelInfo();
        const int64_t t0 = esp_timer_get_time();
        const size_t before = heap_caps_get_free_size(MALLOC_CAP_SPIRAM);
        /* 가중치를 PSRAM 으로 복사하면 빠름. 1·2단계는 작아서 항상 복사.
         * C2 (1.6MB) 는 복사한 뒤에도 PSRAM 이 넉넉할 때만 (사진 3장 줄 + 작업 버퍼 약 2.5MB 를 남김) */
        const bool copy = i != V6_MODEL_C2 || before > (size_t)(1700 + 400 + 3000) * 1024;
        models[i] = new dl::Model((const char *)bins[i], fbs::MODEL_LOCATION_IN_FLASH_RODATA, 0,
                                  dl::MEMORY_MANAGER_GREEDY, nullptr, copy);
        if (!models[i]) { all = false; continue; }
        dl::TensorBase *in = models[i]->get_input(), *out = models[i]->get_output();
        if (!in || !out || !in->data || !out->data || in->dtype != dl::DATA_TYPE_INT8 || out->dtype != dl::DATA_TYPE_INT8) {
            ESP_LOGE(TAG, "%s: 불러오기 실패 (메모리 부족 또는 INT8 아님). PSRAM 남음 %u, 가장 큰 덩어리 %u", v6_model_name(i),
                     (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM), (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM));
            models[i] = nullptr;      /* 반쯤 만든 객체는 지우지 않고 버림 (안전) */
            all = false;
            continue;
        }
        V6ModelInfo &m = infos[i];
        shape4(in->shape, m.in_h, m.in_w, m.in_c);
        shape4(out->shape, m.out_h, m.out_w, m.out_c);
        m.in_exp = (int)in->exponent;
        m.out_exp = (int)out->exponent;
        m.load_us = esp_timer_get_time() - t0;
        m.psram_bytes = before - heap_caps_get_free_size(MALLOC_CAP_SPIRAM);
        ESP_LOGI(TAG, "%s 입력 %dx%dx%d exp %d, 출력 %dx%dx%d exp %d, 불러오기 %lld ms, 가중치 %s, PSRAM %u KB 씀 (남음 %u KB)", v6_model_name(i),
                 m.in_h, m.in_w, m.in_c, m.in_exp, m.out_h, m.out_w, m.out_c, m.out_exp, (long long)(m.load_us / 1000), copy ? "PSRAM 복사" : "플래시에서 읽음",
                 (unsigned)(m.psram_bytes / 1024), (unsigned)(heap_caps_get_free_size(MALLOC_CAP_SPIRAM) / 1024));
        info[i] = m;
    }
    return all;
}

bool v6_model_ready(int which) { return which >= 0 && which < V6_MODEL_COUNT && models[which]; }

static int64_t run_q(int which, const float *input);

int64_t v6_model_run_mask(int which, const float *input, uint8_t *mask)
{
    const int64_t dt = run_q(which, input);
    if (dt < 0) return dt;
    const V6ModelInfo &m = infos[which];
    dl::TensorBase *out = models[which]->get_output();
    const int8_t *o = (const int8_t *)out->data;
    if (which == V6_MODEL_S2 && m.out_h * 2 == V6_S2 && m.out_w * 2 == V6_S2) {
        /* S2 Lite: 로짓 80x80 -> 160x160 이중선형 확대 뒤 > 0 (= 확률 > 0.5).
         * 가중치 (3,1)x(3,1)/16 이라 부호만 보면 되니 정수로 정확히 계산 (지수와 무관) */
        const std::vector<int> &oa = out->axis_offset;
        const int h = m.out_h, w = m.out_w, C = m.out_c, W2 = 2 * w;
        for (int Y = 0; Y < 2 * h; Y++) {
            const int i = Y >> 1, j = (Y & 1) ? (i + 1 < h ? i + 1 : i) : (i > 0 ? i - 1 : 0);
            for (int X = 0; X < W2; X++) {
                const int a = X >> 1, b = (X & 1) ? (a + 1 < w ? a + 1 : a) : (a > 0 ? a - 1 : 0);
                const int8_t *ia = o + i * oa[1], *ja = o + j * oa[1];
                for (int c = 0; c < C; c++) {
                    const int v = 9 * ia[a * oa[2] + c * oa[3]] + 3 * ia[b * oa[2] + c * oa[3]] +
                                  3 * ja[a * oa[2] + c * oa[3]] + ja[b * oa[2] + c * oa[3]];
                    mask[(c * 2 * h + Y) * W2 + X] = v > 0;
                }
            }
        }
        return dt;
    }
    /* q * 2^exp > 0.5  <=>  q > 2^(-1-exp) */
    const float thr = ldexpf(1.0f, -1 - m.out_exp);
    const std::vector<int> &oa = out->axis_offset;
    const int OH = m.out_h, OW = m.out_w, OC = m.out_c;
    for (int y = 0; y < OH; y++)
        for (int x = 0; x < OW; x++)
            for (int c = 0; c < OC; c++)
                mask[(c * OH + y) * OW + x] = (float)o[y * oa[1] + x * oa[2] + c * oa[3]] > thr;
    return dt;
}

static int64_t run_q(int which, const float *input)
{
    if (which < 0 || which >= V6_MODEL_COUNT || !models[which]) return -1;
    dl::Model *model = models[which];
    const V6ModelInfo &m = infos[which];
    dl::TensorBase *in = model->get_input();
    int8_t *q = (int8_t *)in->data;
    const float inv = ldexpf(1.0f, -m.in_exp);   /* x / 2^exp */
    const int H = m.in_h, W = m.in_w;
    const std::vector<int> &ia = in->axis_offset;
    const int sy = ia.size() == 4 ? ia[1] : W, sx = ia.size() == 4 ? ia[2] : 1;
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            long v = lrintf(input[y * W + x] * inv);
            q[y * sy + x * sx] = (int8_t)(v < -128 ? -128 : v > 127 ? 127 : v);
        }
    const int64_t t0 = esp_timer_get_time();
    model->run();
    return esp_timer_get_time() - t0;
}

int64_t v6_model_run(int which, const float *input, float *output)
{
    const int64_t dt = run_q(which, input);
    if (dt < 0) return dt;
    const V6ModelInfo &m = infos[which];
    dl::TensorBase *out = models[which]->get_output();
    const int8_t *o = (const int8_t *)out->data;
    const float sc = ldexpf(1.0f, m.out_exp);
    const int OH = m.out_h, OW = m.out_w, OC = m.out_c;
    const std::vector<int> &oa = out->axis_offset;
    if (oa.size() == 4) {
        for (int y = 0; y < OH; y++)
            for (int x = 0; x < OW; x++)
                for (int c = 0; c < OC; c++)
                    output[(c * OH + y) * OW + x] = o[y * oa[1] + x * oa[2] + c * oa[3]] * sc;
    } else {
        for (int c = 0; c < OC; c++) output[c] = o[c] * sc;
    }
    return dt;
}
