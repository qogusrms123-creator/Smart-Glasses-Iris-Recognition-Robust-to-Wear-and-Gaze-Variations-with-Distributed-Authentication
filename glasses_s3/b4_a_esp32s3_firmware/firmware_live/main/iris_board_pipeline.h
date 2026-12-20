/* Final_Crop_V2_FP32 board pipeline (same as Final_Crop_V1): JPEG -> GRAY8 (display orientation) -> iris
 * boundaries -> Rubber Sheet. Portable C with no ESP-IDF calls, so the exact
 * same sources run in the host checks (tools/board_host).
 *
 * The model input is always derived from the Rubber Sheet produced here.
 * There is no entry point that accepts caller-supplied model pixels. */
#pragma once
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

#define IRIS_SHEET_WIDTH 512            /* angular samples, clockwise from the right in display coordinates */
#define IRIS_SHEET_HEIGHT 64            /* radial samples, pupil boundary -> iris boundary */
#define IRIS_SHEET_BYTES (IRIS_SHEET_WIDTH * IRIS_SHEET_HEIGHT)
#define IRIS_MASK_BYTES (IRIS_SHEET_BYTES / 8)  /* 1 bit per sheet pixel, row-major, MSB first */
#define IRIS_CROP_REVISION "radial_refine_v2"
#define IRIS_BOARD_STAGE "board_jpeg_gray_ccw90+radial_refine_v2+rubber_sheet_512x64"
#define IRIS_JPEG_POOL_BYTES 4096       /* TJpgDec scratch; independent of the image size */
#define IRIS_MIN_SEARCH 24              /* detector minimum search width/height */

/* Boundaries in full-image (display) coordinates. Values mirror the PC
 * reference (tools/auto_iris.py): float32 detector outputs widened to double,
 * centre = detector centre + search offset. */
typedef struct {
    double cx, cy, pupil_radius, rx, ry, angle, confidence;
    int roi_x, roi_y, roi_w, roi_h;     /* ellipse extent + 12% padding, clamped to the image */
} IrisGeometry;

/* Decode a baseline JPEG of exactly sensor_width x sensor_height and store it
 * rotated 90 degrees counter-clockwise as tightly packed GRAY8:
 *   output width = sensor_height, output height = sensor_width,
 *   gray[y * sensor_height + x] = luma(sensor pixel (sensor_width - 1 - y, x)).
 * Luma uses the Pillow "L" weights on the decoder's RGB output.
 * pool: IRIS_JPEG_POOL_BYTES of 4-byte aligned scratch.
 * Returns 0, or a negative code: -1 arguments, -2 not a decodable baseline
 * JPEG, -3 size differs from the expected sensor size, -4 corrupt stream. */
int iris_jpeg_to_gray_ccw90(const uint8_t *jpeg, size_t length,
                            int sensor_width, int sensor_height,
                            uint8_t *gray, void *pool, size_t pool_bytes);

/* Run the radial_refine_v2 detector inside the search rectangle of a GRAY8
 * image (stride == width). workspace: iris_crop_workspace_bytes(), 4-byte
 * aligned. Returns 1 detected, 0 uncertain (out cleared), -1 invalid input. */
int iris_locate(const uint8_t *gray, int width, int height,
                int search_x, int search_y, int search_w, int search_h,
                void *workspace, size_t workspace_bytes, IrisGeometry *out);

/* Unwrap the iris annulus to IRIS_SHEET_WIDTH x IRIS_SHEET_HEIGHT GRAY8 with
 * bilinear sampling; same arithmetic as tools/rubber_sheet.py, in float (see the .c file).
 * mask_bits (optional, IRIS_MASK_BYTES): bit set = sample inside the image and
 * all four neighbours within (15, 245). valid_count (optional): set bits.
 * Returns 0, -1 invalid arguments, -2 pupil not inside the iris boundary,
 * -3 out of memory (needs 3 * IRIS_SHEET_WIDTH floats from malloc). */
int iris_unwrap(const uint8_t *gray, int width, int height, const IrisGeometry *geometry,
                uint8_t *sheet, uint8_t *mask_bits, int *valid_count);

/* CRC-32 (IEEE 802.3, zlib compatible) used by the boot self-test. */
uint32_t iris_crc32(const uint8_t *data, size_t length);

#ifdef __cplusplus
}
#endif
