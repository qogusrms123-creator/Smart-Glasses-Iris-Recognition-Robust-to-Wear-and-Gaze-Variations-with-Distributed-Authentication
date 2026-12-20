/* JPEG -> 흑백, 반시계 90도 회전 (센서 1024x768 -> 화면 768x1024), 1/1 또는 1/2 크기.
 * B4 펌웨어의 iris_jpeg_gray.c 와 같은 방식 (TJpgDec R0.03 을 고정 설정으로 따로 컴파일, RGB888 출력 후 휘도),
 * 다른 점: 1/2 축소 풀기 (JD_USE_SCALE). */
#if defined(__has_include)
#if __has_include("sdkconfig.h")
#include "sdkconfig.h"
#endif
#endif
#undef CONFIG_JD_USE_ROM
#undef CONFIG_JD_SZBUF
#undef CONFIG_JD_FORMAT
#undef CONFIG_JD_USE_SCALE
#undef CONFIG_JD_TBLCLIP
#undef CONFIG_JD_FASTDECODE
#undef CONFIG_JD_DEFAULT_HUFFMAN
#define CONFIG_JD_SZBUF 512
#define CONFIG_JD_FORMAT 0              /* RGB888 */
#define CONFIG_JD_USE_SCALE 1
#define CONFIG_JD_TBLCLIP 1
#define CONFIG_JD_FASTDECODE 1
#define jd_prepare v6_jd_prepare
#define jd_decomp v6_jd_decomp
#include "tjpgd.c"

#include "v6_jpeg.h"
#include <string.h>

typedef struct {
    const uint8_t *data;
    size_t length, offset;
    uint8_t *gray;
    int dec_w, dec_h;       /* 풀린 센서 방향 크기 */
} v6_src_t;

static size_t v6_in(JDEC *d, uint8_t *buf, size_t n)
{
    v6_src_t *s = (v6_src_t *)d->device;
    const size_t left = s->length - s->offset;
    if (n > left) n = left;
    if (buf) memcpy(buf, s->data + s->offset, n);
    s->offset += n;
    return n;
}

static int v6_out(JDEC *d, void *bitmap, JRECT *r)
{
    v6_src_t *s = (v6_src_t *)d->device;
    const uint8_t *rgb = (const uint8_t *)bitmap;
    const size_t out_w = (size_t)s->dec_h;
    for (unsigned y = r->top; y <= r->bottom; ++y)
        for (unsigned x = r->left; x <= r->right; ++x) {
            const uint32_t luma = rgb[0] * 19595u + rgb[1] * 38470u + rgb[2] * 7471u + 0x8000u;
            if ((int)x < s->dec_w && (int)y < s->dec_h)
                s->gray[(size_t)(s->dec_w - 1 - (int)x) * out_w + y] = (uint8_t)(luma >> 16);
            rgb += 3;
        }
    return 1;
}

int v6_jpeg_gray_ccw(const uint8_t *jpeg, size_t length, int half, uint8_t *gray, size_t gray_cap,
                     int *out_w, int *out_h, void *pool, size_t pool_bytes)
{
    JDEC dec;
    v6_src_t src;
    if (!jpeg || !gray || !pool || pool_bytes < V6_JPEG_POOL_BYTES || length < 4 || ((uintptr_t)pool & 3u)) return -1;
    src.data = jpeg; src.length = length; src.offset = 0; src.gray = gray;
    if (jd_prepare(&dec, v6_in, pool, pool_bytes, &src) != JDR_OK) return -2;
    const int sh = half ? 1 : 0;
    src.dec_w = dec.width >> sh;
    src.dec_h = dec.height >> sh;
    if ((size_t)src.dec_w * src.dec_h > gray_cap) return -3;
    if (jd_decomp(&dec, v6_out, (uint8_t)sh) != JDR_OK) return -4;
    *out_w = src.dec_h;     /* 화면 방향: 가로 = 센서 세로 */
    *out_h = src.dec_w;
    return 0;
}
