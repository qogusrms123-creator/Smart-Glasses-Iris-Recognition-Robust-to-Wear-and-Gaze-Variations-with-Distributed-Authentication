#include "fp32_engine.h"
#include <math.h>
#include <string.h>

static inline float act_apply(float x, int act)
{
    switch (act) {
    case FP32_ACT_RELU: return x > 0.f ? x : 0.f;
    case FP32_ACT_HSWISH: { float t = x * (1.f / 6.f) + .5f; t = t < 0.f ? 0.f : (t > 1.f ? 1.f : t); return x * t; }
    case FP32_ACT_HSIGMOID: { float t = x * (1.f / 6.f) + .5f; return t < 0.f ? 0.f : (t > 1.f ? 1.f : t); }
    default: return x;
    }
}

typedef struct {
    const fp32_model_t *m;
    const fp32_op_t *o;
    const float *a, *c2, *w, *b;
    float *out;
} job_t;

static inline void range(int n, int part, int parts, int *lo, int *hi)
{
    *lo = (int)((int64_t)n * part / parts);
    *hi = (int)((int64_t)n * (part + 1) / parts);
}

/* ---- first convolution: one input channel, k x k, all output channels per pixel ---- */
#define CONV1_MAX_K 5
#define CONV1_MAX_COUT 32
static void conv_single_channel(const fp32_op_t *o, const float *in, const float *w, const float *b, float *out, int part, int parts)
{
    const int k = o->k, kk = k * k, p = o->pad, ih = o->ih, iw = o->iw, oh = o->oh, ow = o->ow, cout = o->cout;
    const size_t plane = (size_t)oh * ow;
    float wl[CONV1_MAX_COUT * CONV1_MAX_K * CONV1_MAX_K], v[CONV1_MAX_K * CONV1_MAX_K];
    memcpy(wl, w, sizeof(float) * cout * kk);
    int y0, y1;
    range(oh, part, parts, &y0, &y1);
    for (int y = y0; y < y1; ++y) {
        const int iy0 = y * o->stride_h - p;
        for (int x = 0; x < ow; ++x) {
            const int ix0 = x * o->stride_w - p;
            if (iy0 >= 0 && ix0 >= 0 && iy0 + k <= ih && ix0 + k <= iw) {
                const float *src = in + (size_t)iy0 * iw + ix0;
                for (int ky = 0; ky < k; ++ky, src += iw)
                    for (int kx = 0; kx < k; ++kx) v[ky * k + kx] = src[kx];
            } else {
                for (int ky = 0; ky < k; ++ky) {
                    const int iy = iy0 + ky;
                    for (int kx = 0; kx < k; ++kx) {
                        const int ix = ix0 + kx;
                        v[ky * k + kx] = (iy < 0 || iy >= ih || ix < 0 || ix >= iw) ? 0.f : in[(size_t)iy * iw + ix];
                    }
                }
            }
            float *dst = out + (size_t)y * ow + x;
            if (k == 3) {
                const float v0 = v[0], v1 = v[1], v2 = v[2], v3 = v[3], v4 = v[4], v5 = v[5], v6 = v[6], v7 = v[7], v8 = v[8];
                for (int co = 0; co < cout; ++co) {
                    const float *wc = wl + co * 9;
                    float acc = b[co] + wc[0] * v0 + wc[1] * v1 + wc[2] * v2 + wc[3] * v3 + wc[4] * v4
                              + wc[5] * v5 + wc[6] * v6 + wc[7] * v7 + wc[8] * v8;
                    dst[co * plane] = act_apply(acc, o->act);
                }
            } else {
                for (int co = 0; co < cout; ++co) {
                    const float *wc = wl + co * kk;
                    float acc = b[co];
                    for (int i = 0; i < kk; ++i) acc += wc[i] * v[i];
                    dst[co * plane] = act_apply(acc, o->act);
                }
            }
        }
    }
}

/* ---- general convolution (fallback for shapes the model does not use today) ---- */
static void conv_generic(const fp32_op_t *o, const float *in, const float *w, const float *b, float *out, int part, int parts)
{
    const int k = o->k, p = o->pad;
    int c0, c1;
    range(o->cout, part, parts, &c0, &c1);
    for (int co = c0; co < c1; ++co)
        for (int y = 0; y < o->oh; ++y)
            for (int x = 0; x < o->ow; ++x) {
                float acc = b[co];
                for (int ci = 0; ci < o->cin; ++ci) {
                    const float *wk = w + ((size_t)co * o->cin + ci) * k * k;
                    const float *plane = in + (size_t)ci * o->ih * o->iw;
                    for (int ky = 0; ky < k; ++ky) {
                        const int iy = y * o->stride_h - p + ky;
                        if (iy < 0 || iy >= o->ih) continue;
                        for (int kx = 0; kx < k; ++kx) {
                            const int ix = x * o->stride_w - p + kx;
                            if (ix < 0 || ix >= o->iw) continue;
                            acc += wk[ky * k + kx] * plane[iy * o->iw + ix];
                        }
                    }
                }
                out[((size_t)co * o->oh + y) * o->ow + x] = act_apply(acc, o->act);
            }
}

/* ---- depthwise k x k on a zero-padded copy of the channel (scratch) ---- */
static void conv_depthwise(const fp32_op_t *o, const float *in, const float *w, const float *b, float *out, float *scratch, int part, int parts)
{
    const int k = o->k, kk = k * k, sh = o->stride_h, sw = o->stride_w;
    const int p = o->pad, ih = o->ih, iw = o->iw, oh = o->oh, ow = o->ow;
    const int pw = iw + 2 * p, ph = ih + 2 * p;
    int c0, c1;
    range(o->cout, part, parts, &c0, &c1);
    if (p > 0) memset(scratch, 0, sizeof(float) * (size_t)pw * ph);     /* borders stay zero for every channel */
    float wl[49];
    for (int c = c0; c < c1; ++c) {
        const float *src = in + (size_t)c * ih * iw;
        for (int y = 0; y < ih; ++y) memcpy(scratch + (size_t)(y + p) * pw + p, src + (size_t)y * iw, sizeof(float) * iw);
        memcpy(wl, w + (size_t)c * kk, sizeof(float) * kk);
        const float bias = b[c];
        float *dst = out + (size_t)c * oh * ow;
        if (k == 3) {
            const float w0 = wl[0], w1 = wl[1], w2 = wl[2], w3 = wl[3], w4 = wl[4], w5 = wl[5], w6 = wl[6], w7 = wl[7], w8 = wl[8];
            for (int y = 0; y < oh; ++y) {
                const float *r0 = scratch + (size_t)y * sh * pw, *r1 = r0 + pw, *r2 = r1 + pw;
                for (int x = 0, xi = 0; x < ow; ++x, xi += sw) {
                    const float acc = bias + w0 * r0[xi] + w1 * r0[xi + 1] + w2 * r0[xi + 2]
                                    + w3 * r1[xi] + w4 * r1[xi + 1] + w5 * r1[xi + 2]
                                    + w6 * r2[xi] + w7 * r2[xi + 1] + w8 * r2[xi + 2];
                    dst[y * ow + x] = act_apply(acc, o->act);
                }
            }
        } else if (k == 5) {
            for (int y = 0; y < oh; ++y) {
                float *drow = dst + y * ow;
                for (int x = 0; x < ow; ++x) drow[x] = bias;
                for (int ky = 0; ky < 5; ++ky) {     /* one kernel row at a time: 5 weights stay in registers */
                    const float *r = scratch + (size_t)(y * sh + ky) * pw;
                    const float w0 = wl[ky * 5], w1 = wl[ky * 5 + 1], w2 = wl[ky * 5 + 2], w3 = wl[ky * 5 + 3], w4 = wl[ky * 5 + 4];
                    int x = 0, xi = 0;
                    for (; x + 2 <= ow; x += 2, xi += 2 * sw) {      /* two independent sums hide FPU latency */
                        const float *q = r + xi, *u = q + sw;
                        float s0 = drow[x], s1 = drow[x + 1];
                        s0 += w0 * q[0]; s1 += w0 * u[0];
                        s0 += w1 * q[1]; s1 += w1 * u[1];
                        s0 += w2 * q[2]; s1 += w2 * u[2];
                        s0 += w3 * q[3]; s1 += w3 * u[3];
                        s0 += w4 * q[4]; s1 += w4 * u[4];
                        drow[x] = s0; drow[x + 1] = s1;
                    }
                    for (; x < ow; ++x, xi += sw)
                        drow[x] += w0 * r[xi] + w1 * r[xi + 1] + w2 * r[xi + 2] + w3 * r[xi + 3] + w4 * r[xi + 4];
                }
                for (int x = 0; x < ow; ++x) drow[x] = act_apply(drow[x], o->act);
            }
        } else {
            for (int y = 0; y < oh; ++y)
                for (int x = 0; x < ow; ++x) {
                    const float *base = scratch + (size_t)y * sh * pw + x * sw;
                    float acc = bias;
                    for (int ky = 0; ky < k; ++ky)
                        for (int kx = 0; kx < k; ++kx) acc += wl[ky * k + kx] * base[ky * pw + kx];
                    dst[y * ow + x] = act_apply(acc, o->act);
                }
        }
    }
}

/* ---- 1x1 convolution / fully connected ----
 * Weights are blocked by the exporter: [ceil(cout/4)][cin][4] (zero-padded), so the
 * four weights for one input channel are adjacent. Each step keeps 4 x 2 accumulators,
 * 4 weights and the 2 input pixels in FPU registers (14 of 16).
 * Memory: pixels are processed in tiles whose input (cin x tile floats) stays in the
 * data cache while every output block reads it. When a layer's weights are large and
 * read once per tile, each part first copies its own weight blocks from flash into the
 * PSRAM weight cache, so flash is read once per layer. */
#define PW_TILE_BYTES 24576
#define PW_CACHED_WEIGHT_BYTES 16384
static int pw_tile(int cin, int hw)
{
    int t = (PW_TILE_BYTES / (cin * 4)) & ~1;
    if (t < 2) t = 2;
    return t > hw ? hw : t;
}

static void conv_pointwise(const fp32_op_t *o, const float *in, const float *w, const float *b, float *out, float *wcache, int part, int parts)
{
    const int cin = o->cin, cout = o->cout, hw = o->oh * o->ow, blocks = (cout + 3) / 4;
    const int tile = pw_tile(cin, hw), tiles = (hw + tile - 1) / tile;
    int b0, b1;
    range(blocks, part, parts, &b0, &b1);
    if (wcache && tiles > 1 && (size_t)blocks * cin * 16 > PW_CACHED_WEIGHT_BYTES && b1 > b0) {
        memcpy(wcache + (size_t)b0 * cin * 4, w + (size_t)b0 * cin * 4, sizeof(float) * (size_t)(b1 - b0) * cin * 4);
        w = wcache;
    }
    for (int p0 = 0; p0 < hw; p0 += tile) {
        const int p1 = p0 + tile < hw ? p0 + tile : hw;
        for (int blk = b0; blk < b1; ++blk) {
            const int co = blk * 4, valid = cout - co < 4 ? cout - co : 4;
            const float *wb = w + (size_t)blk * cin * 4;
            float bias[4] = {0.f, 0.f, 0.f, 0.f};
            for (int j = 0; j < valid; ++j) bias[j] = b[co + j];
            float *o0 = out + (size_t)co * hw, *o1 = o0 + hw, *o2 = o1 + hw, *o3 = o2 + hw;
            int px = p0;
            for (; px + 2 <= p1; px += 2) {
                float a00 = bias[0], a01 = bias[0], a10 = bias[1], a11 = bias[1];
                float a20 = bias[2], a21 = bias[2], a30 = bias[3], a31 = bias[3];
                const float *x = in + px, *wp = wb;
                for (int ci = 0; ci < cin; ++ci, x += hw, wp += 4) {
                    const float x0 = x[0], x1 = x[1];
                    const float w0 = wp[0], w1 = wp[1], w2 = wp[2], w3 = wp[3];
                    a00 += w0 * x0; a01 += w0 * x1;
                    a10 += w1 * x0; a11 += w1 * x1;
                    a20 += w2 * x0; a21 += w2 * x1;
                    a30 += w3 * x0; a31 += w3 * x1;
                }
                o0[px] = act_apply(a00, o->act); o0[px + 1] = act_apply(a01, o->act);
                if (valid > 1) { o1[px] = act_apply(a10, o->act); o1[px + 1] = act_apply(a11, o->act); }
                if (valid > 2) { o2[px] = act_apply(a20, o->act); o2[px + 1] = act_apply(a21, o->act); }
                if (valid > 3) { o3[px] = act_apply(a30, o->act); o3[px + 1] = act_apply(a31, o->act); }
            }
            if (px < p1) {
                float a0 = bias[0], a1 = bias[1], a2 = bias[2], a3 = bias[3];
                const float *x = in + px, *wp = wb;
                for (int ci = 0; ci < cin; ++ci, x += hw, wp += 4) {
                    const float x0 = x[0];
                    a0 += wp[0] * x0; a1 += wp[1] * x0; a2 += wp[2] * x0; a3 += wp[3] * x0;
                }
                o0[px] = act_apply(a0, o->act);
                if (valid > 1) o1[px] = act_apply(a1, o->act);
                if (valid > 2) o2[px] = act_apply(a2, o->act);
                if (valid > 3) o3[px] = act_apply(a3, o->act);
            }
        }
    }
}

static void run_part(void *ctx, int part, int parts)
{
    const job_t *j = (const job_t *)ctx;
    const fp32_op_t *o = j->o;
    switch (o->type) {
    case FP32_OP_CONV:
        if (o->cin == 1 && o->k <= CONV1_MAX_K && o->cout <= CONV1_MAX_COUT) conv_single_channel(o, j->a, j->w, j->b, j->out, part, parts);
        else conv_generic(o, j->a, j->w, j->b, j->out, part, parts);
        break;
    case FP32_OP_DWCONV: conv_depthwise(o, j->a, j->w, j->b, j->out, j->m->scratch[part], part, parts); break;
    case FP32_OP_PWCONV: conv_pointwise(o, j->a, j->w, j->b, j->out, j->m->wcache, part, parts); break;
    case FP32_OP_GAP: {
        const int hw = o->ih * o->iw;
        int c0, c1;
        range(o->cin, part, parts, &c0, &c1);
        for (int c = c0; c < c1; ++c) {
            const float *x = j->a + (size_t)c * hw; float s = 0.f;
            for (int i = 0; i < hw; ++i) s += x[i];
            j->out[c] = s / hw;
        }
        break;
    }
    case FP32_OP_MULCH: {
        const int hw = o->ih * o->iw;
        int c0, c1;
        range(o->cin, part, parts, &c0, &c1);
        for (int c = c0; c < c1; ++c) {
            const float s = j->c2[c]; const float *x = j->a + (size_t)c * hw; float *d = j->out + (size_t)c * hw;
            for (int t = 0; t < hw; ++t) d[t] = x[t] * s;
        }
        break;
    }
    case FP32_OP_ADD: {
        int t0, t1;
        range(j->m->tensor_size[o->out], part, parts, &t0, &t1);
        for (int t = t0; t < t1; ++t) j->out[t] = j->a[t] + j->c2[t];
        break;
    }
    case FP32_OP_MEAN_HEIGHT: {
        int c0, c1;
        range(o->cin, part, parts, &c0, &c1);
        for (int c = c0; c < c1; ++c) {
            const float *plane = j->a + (size_t)c * o->ih * o->iw;
            float *dst = j->out + (size_t)c * o->iw;
            for (int x = 0; x < o->iw; ++x) {
                float sum = 0.f;
                for (int y = 0; y < o->ih; ++y) sum += plane[y * o->iw + x];
                dst[x] = sum / o->ih;
            }
        }
        break;
    }
    }
}

int fp32_run(fp32_model_t *m)
{
    memset(m->op_us, 0, sizeof(m->op_us));
    memset(m->op_count, 0, sizeof(m->op_count));
    for (int i = 0; i < m->n_ops; ++i) {
        const fp32_op_t *o = &m->ops[i];
        if (o->type < 0 || o->type >= FP32_OP_COUNT || o->in0 < 0 || o->in0 >= m->n_tensors || o->out < 0 || o->out >= m->n_tensors) return -1;
        const int64_t t0 = m->clock_us ? m->clock_us() : 0;
        job_t j = {m, o, m->arena + m->tensor_offset[o->in0], o->in1 >= 0 ? m->arena + m->tensor_offset[o->in1] : 0,
                   m->weights + o->w, m->weights + o->b, m->arena + m->tensor_offset[o->out]};
        if (o->type == FP32_OP_L2NORM) {
            const int n = m->tensor_size[o->in0]; float s = 0.f;
            for (int t = 0; t < n; ++t) s += j.a[t] * j.a[t];
            float norm = sqrtf(s); if (norm < 1e-12f) norm = 1e-12f;
            for (int t = 0; t < n; ++t) j.out[t] = j.a[t] / norm;
        } else if (m->parallel) {
            m->parallel(m->parallel_user, run_part, &j);
        } else {
            for (int part = 0; part < FP32_PARTS; ++part) run_part(&j, part, FP32_PARTS);
        }
        if (m->clock_us) m->op_us[o->type] += m->clock_us() - t0;
        m->op_count[o->type]++;
    }
    return 0;
}
