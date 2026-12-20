/* 부팅 자체 점검용 합성 영상 (사람 눈 사진이 아님). PC 와 보드가 같은 정수 계산으로 똑같이 만든다.
 * PC 에서 FP32 ONNX 로 돌린 출력이 v6_selftest_expected.h 에 들어 있고, 보드 INT8 출력과 비교한다. */
#include "v6_selftest.h"

static uint32_t hsh(uint32_t x, uint32_t y)
{
    uint32_t h = (x * 73856093u) ^ (y * 19349663u) ^ 0x9e3779b9u;
    h ^= h >> 13; h *= 1274126177u; h ^= h >> 16;
    return h;
}

static uint8_t eye_px(int x, int y, int cx, int cy, int rp, int ri)
{
    const int dx = x - cx, dy = y - cy, r2 = dx * dx + dy * dy;
    const uint32_t h = hsh((uint32_t)x, (uint32_t)y);
    if (r2 < rp * rp) return (uint8_t)(18 + (h & 7));
    if (r2 < ri * ri) {
        /* 홍채: 방사 줄무늬 + 점무늬 */
        int stripe = ((dx * 7 + dy * 11) / 3) & 15;
        return (uint8_t)(60 + stripe * 2 + (h & 31));
    }
    if (dy < -(ri * 9) / 10 + (dx * dx) / (4 * ri)) return (uint8_t)(115 + (h & 15));   /* 윗눈꺼풀 */
    return (uint8_t)(175 + (h & 15) - (r2 / (ri * ri * 2) > 20 ? 20 : r2 / (ri * ri * 2)));
}

void v6_st_s1_image(uint8_t *img)
{
    /* 1단계 입력 모양 (160x128, 가운데 90x120 만 사진, 나머지 0) */
    for (int y = 0; y < 128; y++)
        for (int x = 0; x < 160; x++) {
            const int in = x >= 35 && x < 125 && y >= 4 && y < 124;
            img[y * 160 + x] = in ? eye_px(x, y, 82, 66, 12, 30) : 0;
        }
}

void v6_st_s2_image(uint8_t *img)
{
    for (int y = 0; y < 160; y++)
        for (int x = 0; x < 160; x++) {
            uint8_t v = eye_px(x, y, 80, 80, 22, 56);
            const int gx = x - 95, gy = y - 68;
            if (gx * gx + gy * gy < 16) v = 250;         /* 반사광 */
            img[y * 160 + x] = v;
        }
}

void v6_st_sheet(uint8_t *sheet, uint8_t *valid)
{
    for (int y = 0; y < 64; y++)
        for (int x = 0; x < 512; x++) {
            const uint32_t h = hsh((uint32_t)x + 1000u, (uint32_t)y);
            const int band = ((x / 6) + (y / 9)) & 7;
            sheet[y * 512 + x] = (uint8_t)(70 + band * 6 + (h & 31) + y / 2);
            valid[y * 512 + x] = !(y < 10 && x > 300 && x < 420);    /* 눈꺼풀처럼 일부 가림 */
        }
}
