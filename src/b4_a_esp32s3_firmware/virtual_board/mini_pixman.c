/* Minimal pixman for the headless Espressif QEMU on this Mac (no arm64 Homebrew).
 * Implements only the 15 functions qemu-system-xtensa imports. The emulated
 * display is never shown (-nographic), so drawing is simple and only exact for
 * same-format copies; image bookkeeping (size, stride, data, refcount) is exact.
 * Build: clang -O2 -dynamiclib -install_name /opt/homebrew/opt/pixman/lib/libpixman-1.0.dylib \
 *        -compatibility_version 1.0.0 -o lib-arm64/libpixman-1.0.dylib mini_pixman.c
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef int pixman_bool_t;
typedef uint32_t pixman_format_code_t;
typedef struct { uint16_t red, green, blue, alpha; } pixman_color_t;
typedef struct { int16_t x, y; uint16_t width, height; } pixman_rectangle16_t;
typedef struct pixman_image pixman_image_t;
typedef void (*pixman_image_destroy_func_t)(pixman_image_t *image, void *data);

struct pixman_image {
    int refcount;
    pixman_format_code_t format;
    int width, height, stride;          /* stride in bytes */
    uint32_t *bits;
    int own_bits;
    int solid;
    uint32_t solid_argb;
    pixman_image_destroy_func_t destroy;
    void *destroy_data;
};

static int format_bpp(pixman_format_code_t f)
{
    return (int)(((f >> 24) & 0xff) << ((f >> 22) & 3));
}

pixman_bool_t pixman_format_supported_source(pixman_format_code_t format) { (void)format; return 1; }

pixman_image_t *pixman_image_create_bits(pixman_format_code_t format, int width, int height,
                                         uint32_t *bits, int rowstride_bytes)
{
    pixman_image_t *img = calloc(1, sizeof *img);
    if (!img) return NULL;
    int bpp = format_bpp(format);
    if (bpp <= 0) bpp = 32;
    img->refcount = 1; img->format = format; img->width = width; img->height = height;
    if (!bits) {
        rowstride_bytes = ((width * bpp + 0x1f) >> 5) * 4;
        size_t size = (size_t)rowstride_bytes * (height > 0 ? height : 1);
        bits = calloc(1, size ? size : 4);
        if (!bits) { free(img); return NULL; }
        img->own_bits = 1;
    }
    img->bits = bits; img->stride = rowstride_bytes;
    return img;
}

static uint32_t color_argb(const pixman_color_t *c)
{
    return ((uint32_t)(c->alpha >> 8) << 24) | ((uint32_t)(c->red >> 8) << 16) |
           ((uint32_t)(c->green >> 8) << 8) | (uint32_t)(c->blue >> 8);
}

pixman_image_t *pixman_image_create_solid_fill(const pixman_color_t *color)
{
    pixman_image_t *img = calloc(1, sizeof *img);
    if (!img) return NULL;
    img->refcount = 1; img->solid = 1; img->solid_argb = color ? color_argb(color) : 0;
    return img;
}

pixman_image_t *pixman_image_ref(pixman_image_t *img) { if (img) img->refcount++; return img; }

pixman_bool_t pixman_image_unref(pixman_image_t *img)
{
    if (!img || --img->refcount > 0) return 0;
    if (img->destroy) img->destroy(img, img->destroy_data);
    if (img->own_bits) free(img->bits);
    free(img);
    return 1;
}

void pixman_image_set_destroy_function(pixman_image_t *img, pixman_image_destroy_func_t f, void *data)
{
    if (img) { img->destroy = f; img->destroy_data = data; }
}

uint32_t *pixman_image_get_data(pixman_image_t *img) { return img ? img->bits : NULL; }
int pixman_image_get_width(pixman_image_t *img) { return img ? img->width : 0; }
int pixman_image_get_height(pixman_image_t *img) { return img ? img->height : 0; }
int pixman_image_get_stride(pixman_image_t *img) { return img ? img->stride : 0; }
pixman_format_code_t pixman_image_get_format(pixman_image_t *img) { return img ? img->format : 0; }

/* stride in uint32_t units, as in pixman */
pixman_bool_t pixman_fill(uint32_t *bits, int stride, int bpp, int x, int y, int width, int height, uint32_t filler)
{
    if (!bits || width <= 0 || height <= 0) return 1;
    uint8_t *base = (uint8_t *)bits;
    int bytes = bpp / 8;
    if (bytes <= 0) return 0;
    for (int r = 0; r < height; ++r) {
        uint8_t *row = base + (size_t)(y + r) * stride * 4 + (size_t)x * bytes;
        for (int c = 0; c < width; ++c) memcpy(row + (size_t)c * bytes, &filler, (size_t)bytes);
    }
    return 1;
}

pixman_bool_t pixman_blt(uint32_t *src_bits, uint32_t *dst_bits, int src_stride, int dst_stride,
                         int src_bpp, int dst_bpp, int src_x, int src_y, int dest_x, int dest_y,
                         int width, int height)
{
    if (src_bpp != dst_bpp || src_bpp % 8 || width <= 0 || height <= 0) return 0;
    int bytes = src_bpp / 8;
    size_t len = (size_t)width * bytes;
    int step = (src_bits == dst_bits && dest_y > src_y) ? -1 : 1;
    for (int i = 0; i < height; ++i) {
        int r = step > 0 ? i : height - 1 - i;
        uint8_t *s = (uint8_t *)src_bits + (size_t)(src_y + r) * src_stride * 4 + (size_t)src_x * bytes;
        uint8_t *d = (uint8_t *)dst_bits + (size_t)(dest_y + r) * dst_stride * 4 + (size_t)dest_x * bytes;
        memmove(d, s, len);
    }
    return 1;
}

static int clip(const pixman_image_t *img, int *x, int *y, int *w, int *h)
{
    if (*x < 0) { *w += *x; *x = 0; }
    if (*y < 0) { *h += *y; *y = 0; }
    if (*x + *w > img->width) *w = img->width - *x;
    if (*y + *h > img->height) *h = img->height - *y;
    return *w > 0 && *h > 0;
}

void pixman_image_composite(int op, pixman_image_t *src, pixman_image_t *mask, pixman_image_t *dest,
                            int16_t src_x, int16_t src_y, int16_t mask_x, int16_t mask_y,
                            int16_t dest_x, int16_t dest_y, uint16_t width, uint16_t height)
{
    (void)op; (void)mask; (void)mask_x; (void)mask_y;
    if (!src || !dest || !dest->bits) return;
    int bpp = format_bpp(dest->format);
    int dx = dest_x, dy = dest_y, w = width, h = height;
    if (!clip(dest, &dx, &dy, &w, &h)) return;
    if (src->solid) {
        if (bpp == 32) pixman_fill(dest->bits, dest->stride / 4, 32, dx, dy, w, h, src->solid_argb);
        return;
    }
    if (!src->bits || format_bpp(src->format) != bpp || bpp % 8) return;   /* format conversion not needed headless */
    int sx = src_x + (dx - dest_x), sy = src_y + (dy - dest_y);
    if (sx < 0 || sy < 0 || sx + w > src->width || sy + h > src->height) return;
    for (int r = 0; r < h; ++r)
        memmove((uint8_t *)dest->bits + (size_t)(dy + r) * dest->stride + (size_t)dx * (bpp / 8),
                (uint8_t *)src->bits + (size_t)(sy + r) * src->stride + (size_t)sx * (bpp / 8), (size_t)w * (bpp / 8));
}

pixman_bool_t pixman_image_fill_rectangles(int op, pixman_image_t *dest, const pixman_color_t *color,
                                           int n_rects, const pixman_rectangle16_t *rects)
{
    (void)op;
    if (!dest || !dest->bits || !color) return 1;
    int bpp = format_bpp(dest->format);
    if (bpp != 32) return 1;
    uint32_t argb = color_argb(color);
    for (int i = 0; i < n_rects; ++i) {
        int x = rects[i].x, y = rects[i].y, w = rects[i].width, h = rects[i].height;
        if (clip(dest, &x, &y, &w, &h)) pixman_fill(dest->bits, dest->stride / 4, 32, x, y, w, h, argb);
    }
    return 1;
}
