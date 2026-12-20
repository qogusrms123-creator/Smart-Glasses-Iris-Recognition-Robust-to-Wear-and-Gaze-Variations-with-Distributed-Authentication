/* JPEG -> GRAY8, rotated 90 degrees counter-clockwise, without an RGB frame
 * buffer. This file compiles the vendored TJpgDec R0.03 source
 * (managed_components/esp_jpeg/tjpgd/tjpgd.c, unmodified) as a private copy
 * with fixed options, so the decoder is the same integer code on the board
 * and in the host checks and does not depend on the ROM decoder or on the
 * project's JD_* Kconfig choices.
 *
 * RGB888 output is used on purpose: with JD_FASTDECODE >= 1 TJpgDec's own
 * grayscale output stores unclipped IDCT values, which wraps on overshoot
 * next to specular highlights. The RGB path clips, then luma is computed
 * with the Pillow "L" weights. */
#include "sdkconfig.h"
#undef CONFIG_JD_USE_ROM
#undef CONFIG_JD_SZBUF
#undef CONFIG_JD_FORMAT
#undef CONFIG_JD_USE_SCALE
#undef CONFIG_JD_TBLCLIP
#undef CONFIG_JD_FASTDECODE
#undef CONFIG_JD_DEFAULT_HUFFMAN
#define CONFIG_JD_SZBUF 512
#define CONFIG_JD_FORMAT 0              /* RGB888 */
#define CONFIG_JD_TBLCLIP 1
#define CONFIG_JD_FASTDECODE 1
#define jd_prepare iris_jd_prepare
#define jd_decomp iris_jd_decomp
#ifdef _WIN32
/* Windows host checks only (never the board): for old compilers TJpgDec's header
 * typedefs the <stdint.h> names itself, which clashes with the real header.
 * Give its private typedefs other names; the underlying types are identical. */
#include <stdint.h>
#define uint8_t iris_tj_u8
#define uint16_t iris_tj_u16
#define int16_t iris_tj_i16
#define uint32_t iris_tj_u32
#define int32_t iris_tj_i32
#endif
#include "tjpgd.c"
#ifdef _WIN32
#undef uint8_t
#undef uint16_t
#undef int16_t
#undef uint32_t
#undef int32_t
#endif

#include "iris_board_pipeline.h"

typedef struct {
    const uint8_t *data;
    size_t length, offset;
    uint8_t *gray;
    int sensor_width, sensor_height;
} IrisJpegSource;

static size_t iris_jpeg_input(JDEC *decoder, uint8_t *buffer, size_t count)
{
    IrisJpegSource *source = (IrisJpegSource *)decoder->device;
    const size_t available = source->length - source->offset;
    if (count > available) count = available;
    if (buffer) memcpy(buffer, source->data + source->offset, count);
    source->offset += count;
    return count;
}

static int iris_jpeg_output(JDEC *decoder, void *bitmap, JRECT *rect)
{
    IrisJpegSource *source = (IrisJpegSource *)decoder->device;
    const uint8_t *rgb = (const uint8_t *)bitmap;
    const size_t out_width = (size_t)source->sensor_height;
    for (unsigned y = rect->top; y <= rect->bottom; ++y) {
        for (unsigned x = rect->left; x <= rect->right; ++x) {
            const uint32_t luma = rgb[0] * 19595u + rgb[1] * 38470u + rgb[2] * 7471u + 0x8000u;
            source->gray[(size_t)(source->sensor_width - 1 - (int)x) * out_width + y] = (uint8_t)(luma >> 16);
            rgb += 3;
        }
    }
    return 1;
}

int iris_jpeg_to_gray_ccw90(const uint8_t *jpeg, size_t length,
                            int sensor_width, int sensor_height,
                            uint8_t *gray, void *pool, size_t pool_bytes)
{
    JDEC decoder;
    IrisJpegSource source;
    if (!jpeg || !gray || !pool || pool_bytes < IRIS_JPEG_POOL_BYTES || length < 4 ||
        sensor_width <= 0 || sensor_height <= 0 || sensor_width > 8192 || sensor_height > 8192 ||
        ((uintptr_t)pool & 3u))
        return -1;
    source.data = jpeg; source.length = length; source.offset = 0;
    source.gray = gray; source.sensor_width = sensor_width; source.sensor_height = sensor_height;
    if (jd_prepare(&decoder, iris_jpeg_input, pool, pool_bytes, &source) != JDR_OK) return -2;
    if (decoder.width != sensor_width || decoder.height != sensor_height) return -3;
    if (jd_decomp(&decoder, iris_jpeg_output, 0) != JDR_OK) return -4;
    return 0;
}
