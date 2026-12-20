/* V3 C2 전처리: 러버시트 국소 정규화. 자동 생성: preproc.py 와 같은 계산
 * sheet: 64x512 uint8 (제자리에서 바뀜), valid: 64x512 (0 = 못 쓰는 칸)
 * 칸마다 주변 PN_KH x PN_KW (가로 원형, 세로 시트 안만) 의 쓸 수 있는 칸으로 평균 m, 표준편차 s
 *   y = clip(round(128 + 32 * (x - m) / (s + 4)), 0, 255),  못 쓰는 칸은 128
 * 메모리: 작업용 float 5 x 64 x 512 (640 KB, PSRAM 에서 malloc). 곱셈-덧셈 약 60만 번.
 */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>

#define PN_H 64
#define PN_W 512
#define PN_KH 15
#define PN_KW 31

/* 가로 원형 KW 합 -> 세로 KH 합 (시트 밖은 0) */
static void box_sum(const float *in, float *tmp, float *out)
{
    const int pw = PN_KW / 2, ph = PN_KH / 2;
    for (int y = 0; y < PN_H; y++) {
        const float *r = in + y * PN_W;
        float s = 0.f;
        for (int k = -pw; k <= pw; k++) s += r[(k + PN_W) % PN_W];
        for (int x = 0; x < PN_W; x++) {
            tmp[y * PN_W + x] = s;
            s += r[(x + pw + 1) % PN_W] - r[(x - pw + PN_W) % PN_W];
        }
    }
    for (int x = 0; x < PN_W; x++) {
        double s = 0.0;   /* 누적 오차를 줄이려고 double */
        for (int k = 0; k <= ph && k < PN_H; k++) s += tmp[k * PN_W + x];
        for (int y = 0; y < PN_H; y++) {
            out[y * PN_W + x] = (float)s;
            int add = y + ph + 1, sub = y - ph;
            if (add < PN_H) s += tmp[add * PN_W + x];
            if (sub >= 0) s -= tmp[sub * PN_W + x];
        }
    }
}

/* 반환 0 = 성공, -1 = 메모리 부족 */
int c2_local_norm(uint8_t *sheet, const uint8_t *valid)
{
    const int N = PN_H * PN_W;
    float *buf = (float *)malloc(sizeof(float) * N * 5);
    if (!buf) return -1;
    float *a = buf, *tmp = buf + N, *n = buf + 2 * N, *s1 = buf + 3 * N, *s2 = buf + 4 * N;
    for (int i = 0; i < N; i++) a[i] = valid[i] ? 1.f : 0.f;
    box_sum(a, tmp, n);
    for (int i = 0; i < N; i++) a[i] = valid[i] ? (float)sheet[i] : 0.f;
    box_sum(a, tmp, s1);
    for (int i = 0; i < N; i++) a[i] = valid[i] ? (float)sheet[i] * sheet[i] : 0.f;
    box_sum(a, tmp, s2);
    for (int i = 0; i < N; i++) {
        float y = 128.f;
        if (valid[i] && n[i] > 0.5f) {
            float m = s1[i] / n[i];
            float var = s2[i] / n[i] - m * m;
            float sd = var > 0.f ? sqrtf(var) : 0.f;
            y = 128.f + 32.f * ((float)sheet[i] - m) / (sd + 4.f);
            y = y < 0.f ? 0.f : (y > 255.f ? 255.f : y);
        }
        sheet[i] = (uint8_t)lrintf(y);
    }
    free(buf);
    return 0;
}
