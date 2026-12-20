#pragma once
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
#define V6_JPEG_POOL_BYTES 4096
/* half: 1 = 1/2 크기로 풀기. 결과 gray 는 화면 방향 (out_w x out_h). 반환 0 = 성공 */
int v6_jpeg_gray_ccw(const uint8_t *jpeg, size_t length, int half, uint8_t *gray, size_t gray_cap,
                     int *out_w, int *out_h, void *pool, size_t pool_bytes);
#ifdef __cplusplus
}
#endif
