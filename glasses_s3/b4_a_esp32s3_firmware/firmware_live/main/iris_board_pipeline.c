#include "iris_board_pipeline.h"
#include "iris_crop.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>

#define IRIS_PI 3.141592653589793

/* Mirrors tools/auto_iris.py: the detector reads the search rectangle in
 * place (stride = full width); results are shifted back to full coordinates
 * and the presentation box is padded against the full frame. */
int iris_locate(const uint8_t *gray, int width, int height,
                int search_x, int search_y, int search_w, int search_h,
                void *workspace, size_t workspace_bytes, IrisGeometry *out)
{
    IrisCrop crop;
    if (!out) return -1;
    memset(out, 0, sizeof(*out));
    if (!gray || !workspace || width <= 0 || height <= 0 ||
        search_w < IRIS_MIN_SEARCH || search_h < IRIS_MIN_SEARCH ||
        search_x < 0 || search_y < 0 ||
        search_x > width - search_w || search_y > height - search_h)
        return -1;
    const int code = iris_crop_detect(gray + (size_t)search_y * width + search_x,
                                      search_w, search_h, width,
                                      workspace, workspace_bytes, &crop);
    if (code != 1) return code;
    const double cx = (double)crop.cx + search_x, cy = (double)crop.cy + search_y;
    const double rx = crop.rx, ry = crop.ry;
    const double ca = cos((double)crop.angle), sa = sin((double)crop.angle);
    const double ex = hypot(rx * ca, ry * sa), ey = hypot(rx * sa, ry * ca);
    const double pad = .12 * (rx > ry ? rx : ry);
    double left = floor(cx - ex - pad), top = floor(cy - ey - pad);
    double right = ceil(cx + ex + pad) + 1, bottom = ceil(cy + ey + pad) + 1;
    if (left < 0) left = 0;
    if (top < 0) top = 0;
    if (right > width) right = width;
    if (bottom > height) bottom = height;
    out->cx = cx; out->cy = cy;
    out->pupil_radius = crop.pupil_radius;
    out->rx = rx; out->ry = ry;
    out->angle = crop.angle;
    out->confidence = crop.confidence;
    out->roi_x = (int)left; out->roi_y = (int)top;
    out->roi_w = (int)(right - left); out->roi_h = (int)(bottom - top);
    return 1;
}

/* Same operation order as tools/rubber_sheet.py, in single precision: the ESP32-S3
 * FPU does float in hardware and double in software. Against the double reference
 * (NumPy float64) sample positions differ by well under 0.01 pixel, so a few sheet
 * pixels can round to the neighbouring grey level; see reports/float_port_checks.json. */
int iris_unwrap(const uint8_t *gray, int width, int height, const IrisGeometry *g,
                uint8_t *sheet, uint8_t *mask_bits, int *valid_count)
{
    if (valid_count) *valid_count = 0;
    if (!gray || !g || !sheet || width < 2 || height < 2) return -1;
    if ((g->rx < g->ry ? g->rx : g->ry) <= g->pupil_radius) return -2;
    float *table = (float *)malloc(3 * IRIS_SHEET_WIDTH * sizeof(float));
    if (!table) return -3;
    float *cosine = table, *sine = table + IRIS_SHEET_WIDTH, *span = table + 2 * IRIS_SHEET_WIDTH;
    const float cx = (float)g->cx, cy = (float)g->cy, pupil = (float)g->pupil_radius;
    const float rx = (float)g->rx, ry = (float)g->ry, angle = (float)g->angle;
    const float pi = 3.14159265f;
    for (int i = 0; i < IRIS_SHEET_WIDTH; ++i) {
        const float theta = (i + .5f) * 2 * pi / IRIS_SHEET_WIDTH;
        const float a = theta - angle;
        const float u = cosf(a) / rx, v = sinf(a) / ry;
        const float outer = 1 / sqrtf(u * u + v * v);
        cosine[i] = cosf(theta);
        sine[i] = sinf(theta);
        span[i] = outer - pupil;
    }
    if (mask_bits) memset(mask_bits, 0, IRIS_MASK_BYTES);
    const float max_x = width - 1.001f, max_y = height - 1.001f;
    int count = 0;
    for (int j = 0; j < IRIS_SHEET_HEIGHT; ++j) {
        const float radial = (j + .5f) / IRIS_SHEET_HEIGHT;
        for (int i = 0; i < IRIS_SHEET_WIDTH; ++i) {
            const float radius = pupil + radial * span[i];
            float x = cx + radius * cosine[i];
            float y = cy + radius * sine[i];
            int valid = x >= 0 && y >= 0 && x < width - 1 && y < height - 1;
            if (x < 0) x = 0;
            if (x > max_x) x = max_x;
            if (y < 0) y = 0;
            if (y > max_y) y = max_y;
            const int ix = (int)x, iy = (int)y;
            const float fx = x - ix, fy = y - iy;
            const uint8_t *p = gray + (size_t)iy * width + ix;
            const int g00 = p[0], g01 = p[1], g10 = p[width], g11 = p[width + 1];
            const float value = g00 * (1 - fx) * (1 - fy) + g01 * fx * (1 - fy)
                              + g10 * (1 - fx) * fy + g11 * fx * fy;
            sheet[j * IRIS_SHEET_WIDTH + i] = (uint8_t)rintf(value);
            valid = valid && g00 > 15 && g00 < 245 && g01 > 15 && g01 < 245
                          && g10 > 15 && g10 < 245 && g11 > 15 && g11 < 245;
            if (valid) {
                const int index = j * IRIS_SHEET_WIDTH + i;
                if (mask_bits) mask_bits[index >> 3] |= (uint8_t)(0x80 >> (index & 7));
                ++count;
            }
        }
    }
    /* The table holds radii derived from this eye's geometry: clear it before release. */
    for (volatile float *t = table; t < table + 3 * IRIS_SHEET_WIDTH; ++t) *t = 0;
    free(table);
    if (valid_count) *valid_count = count;
    return 0;
}

uint32_t iris_crc32(const uint8_t *data, size_t length)
{
    uint32_t crc = 0xffffffffu;
    for (size_t i = 0; i < length; ++i) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ (0xedb88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}
