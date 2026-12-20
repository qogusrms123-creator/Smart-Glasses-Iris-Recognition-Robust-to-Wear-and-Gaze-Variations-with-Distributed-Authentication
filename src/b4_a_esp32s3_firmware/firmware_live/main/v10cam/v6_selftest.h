#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
void v6_st_s1_image(uint8_t *img);              /* 160 x 128 */
void v6_st_s2_image(uint8_t *img);              /* 160 x 160 */
void v6_st_sheet(uint8_t *sheet, uint8_t *valid); /* 512 x 64 */
#ifdef __cplusplus
}
#endif
