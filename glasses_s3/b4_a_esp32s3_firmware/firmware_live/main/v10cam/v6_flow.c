/* V6 AI 크롭 + C2 흐름 (reference/iris_flow.py 의 C 구현). 모델 실행은 밖에서 한다.
 * OpenCV 를 쓰지 않고, 쓰던 OpenCV 함수와 같은 계산을 직접 한다:
 *   resize(INTER_AREA), warpAffine/remap(고정소수점 이중선형, 최근접), connectedComponents(8연결),
 *   findContours(EXTERNAL, NONE), contourArea, fitEllipse, getStructuringElement(ELLIPSE)+dilate,
 *   GaussianBlur, Laplacian. */
#include "esp_heap_caps.h"
#include "v6_flow.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>

#define PI_D 3.14159265358979323846

const char *v6_status_name(int s)
{
    switch (s) {
    case V6_OK: return "OK";
    case V6_NO_EYE: return "NO_EYE";
    case V6_SEG_FAIL: return "SEG_FAIL";
    case V6_IRIS_CUT: return "IRIS_CUT";
    case V6_TOO_FAR: return "TOO_FAR";
    case V6_BAD_SHAPE: return "BAD_SHAPE";
    case V6_OCCLUDED: return "OCCLUDED";
    case V6_ERR_MEMORY: return "MEM_FAIL";
    default: return "ERROR";
    }
}

static inline int round_i(double v) { return (int)lrint(v); }      /* cvRound / saturate_cast<int> */
static inline int round_f(float v) { return (int)lrintf(v); }
static inline float norm_px(uint8_t g) { return ((float)g / 255.0f - 0.5f) / 0.5f; }

/* ================================================================ resize INTER_AREA */
typedef struct { int di, si; float alpha; } area_tab_t;

static int area_tab(int ssize, int dsize, double scale, area_tab_t *tab)
{
    int k = 0;
    for (int dx = 0; dx < dsize; dx++) {
        double fsx1 = dx * scale, fsx2 = fsx1 + scale;
        double cell = scale < ssize - fsx1 ? scale : ssize - fsx1;
        int sx1 = (int)ceil(fsx1), sx2 = (int)floor(fsx2);
        if (sx2 > ssize - 1) sx2 = ssize - 1;
        if (sx1 > sx2) sx1 = sx2;
        if (sx1 - fsx1 > 1e-3) { tab[k].di = dx; tab[k].si = sx1 - 1; tab[k++].alpha = (float)((sx1 - fsx1) / cell); }
        for (int sx = sx1; sx < sx2; sx++) { tab[k].di = dx; tab[k].si = sx; tab[k++].alpha = (float)(1.0 / cell); }
        if (fsx2 - sx2 > 1e-3) {
            double a = fsx2 - sx2; if (a > 1.0) a = 1.0; if (a > cell) a = cell;
            tab[k].di = dx; tab[k].si = sx2; tab[k++].alpha = (float)(a / cell);
        }
    }
    return k;
}

static inline uint8_t sat_u8f(float v) { int r = round_f(v); return (uint8_t)(r < 0 ? 0 : r > 255 ? 255 : r); }

int v6_resize_area(const uint8_t *src, int sw, int sh, uint8_t *dst, int dw, int dh)
{
    area_tab_t *xt = (area_tab_t *)malloc(sizeof(area_tab_t) * (size_t)(sw * 2 + 2));
    area_tab_t *yt = (area_tab_t *)malloc(sizeof(area_tab_t) * (size_t)(sh * 2 + 2));
    float *buf = (float *)malloc(sizeof(float) * (size_t)dw * 2);
    if (!xt || !yt || !buf) { free(xt); free(yt); free(buf); return -1; }
    const double scale_x = 1.0 / ((double)dw / sw), scale_y = 1.0 / ((double)dh / sh);
    const int nx = area_tab(sw, dw, scale_x, xt), ny = area_tab(sh, dh, scale_y, yt);
    float *sum = buf + dw;
    for (int i = 0; i < dw; i++) sum[i] = 0.f;
    int prev_dy = yt[0].di;
    for (int j = 0; j < ny; j++) {
        const float beta = yt[j].alpha;
        const int dy = yt[j].di;
        const uint8_t *S = src + (size_t)yt[j].si * sw;
        for (int i = 0; i < dw; i++) buf[i] = 0.f;
        for (int k = 0; k < nx; k++) buf[xt[k].di] += S[xt[k].si] * xt[k].alpha;
        if (dy != prev_dy) {
            uint8_t *D = dst + (size_t)prev_dy * dw;
            for (int i = 0; i < dw; i++) D[i] = sat_u8f(sum[i]);
            for (int i = 0; i < dw; i++) sum[i] = beta * buf[i];
            prev_dy = dy;
        } else {
            for (int i = 0; i < dw; i++) sum[i] += beta * buf[i];
        }
    }
    uint8_t *D = dst + (size_t)prev_dy * dw;
    for (int i = 0; i < dw; i++) D[i] = sat_u8f(sum[i]);
    free(xt); free(yt); free(buf);
    return 0;
}

/* ================================================================ warpAffine / remap (OpenCV 고정소수점) */
enum { BORDER_CONST0 = 0, BORDER_REPL = 1 };

/* invertAffineTransform (double) */
static void invert_affine(const double M[6], double out[6])
{
    double D = M[0] * M[4] - M[1] * M[3];
    D = D != 0. ? 1. / D : 0.;
    double A11 = M[4] * D, A22 = M[0] * D, A12 = -M[1] * D, A21 = -M[3] * D;
    double b1 = -A11 * M[2] - A12 * M[5];
    double b2 = -A21 * M[2] - A22 * M[5];
    out[0] = A11; out[1] = A12; out[2] = b1; out[3] = A21; out[4] = A22; out[5] = b2;
}

/* 이중선형 표본: X, Y 는 1/32 화소 단위 고정소수점 */
static inline uint8_t sample_linear_fx(const uint8_t *img, int w, int h, int X, int Y, int border)
{
    const int sx = X >> 5, sy = Y >> 5, fx = X & 31, fy = Y & 31;
    const int w00 = (32 - fy) * (32 - fx) * 32, w01 = (32 - fy) * fx * 32, w10 = fy * (32 - fx) * 32, w11 = fy * fx * 32;
    int v00, v01, v10, v11;
    if ((unsigned)sx < (unsigned)(w - 1) && (unsigned)sy < (unsigned)(h - 1)) {
        const uint8_t *p = img + (size_t)sy * w + sx;
        v00 = p[0]; v01 = p[1]; v10 = p[w]; v11 = p[w + 1];
    } else if (border == BORDER_CONST0) {
        if (sx >= w || sx + 1 < 0 || sy >= h || sy + 1 < 0) return 0;
        const int x0ok = sx >= 0 && sx < w, x1ok = sx + 1 >= 0 && sx + 1 < w;
        const int y0ok = sy >= 0 && sy < h, y1ok = sy + 1 >= 0 && sy + 1 < h;
        v00 = (x0ok && y0ok) ? img[(size_t)sy * w + sx] : 0;
        v01 = (x1ok && y0ok) ? img[(size_t)sy * w + sx + 1] : 0;
        v10 = (x0ok && y1ok) ? img[(size_t)(sy + 1) * w + sx] : 0;
        v11 = (x1ok && y1ok) ? img[(size_t)(sy + 1) * w + sx + 1] : 0;
    } else {
        int x0 = sx < 0 ? 0 : sx >= w ? w - 1 : sx, x1 = sx + 1 < 0 ? 0 : sx + 1 >= w ? w - 1 : sx + 1;
        int y0 = sy < 0 ? 0 : sy >= h ? h - 1 : sy, y1 = sy + 1 < 0 ? 0 : sy + 1 >= h ? h - 1 : sy + 1;
        v00 = img[(size_t)y0 * w + x0]; v01 = img[(size_t)y0 * w + x1];
        v10 = img[(size_t)y1 * w + x0]; v11 = img[(size_t)y1 * w + x1];
    }
    int v = (v00 * w00 + v01 * w01 + v10 * w10 + v11 * w11 + (1 << 14)) >> 15;
    return (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v);
}

/* warpAffine(INTER_LINEAR): M 은 원본->결과 (float32 값), 결과 dw x dh */
static void warp_affine_linear(const uint8_t *src, int sw, int sh, const float Mf[6], uint8_t *dst, int dw, int dh, int border)
{
    double M[6], Mi[6];
    for (int i = 0; i < 6; i++) M[i] = Mf[i];
    invert_affine(M, Mi);
    for (int y = 0; y < dh; y++) {
        const int X0 = round_i((Mi[1] * y + Mi[2]) * 1024) + 16;
        const int Y0 = round_i((Mi[4] * y + Mi[5]) * 1024) + 16;
        for (int x = 0; x < dw; x++) {
            const int X = (X0 + round_i(Mi[0] * x * 1024)) >> 5;
            const int Y = (Y0 + round_i(Mi[3] * x * 1024)) >> 5;
            dst[(size_t)y * dw + x] = sample_linear_fx(src, sw, sh, X, Y, border);
        }
    }
}

/* ================================================================ 연결 요소, 윤곽선, 타원 */
/* 8연결 요소 표시. labels: w*h uint16 (0 = 배경, 1.. = 요소, 래스터 순서), stack: w*h uint16 (w*h <= 65535)
 * seeds[k] = 요소 k+1 의 첫 화소 (래스터 순서). areas, bbox 는 NULL 가능. 요소는 max_comp 개까지만 (넘는 건 무시)
 * 반환: 요소 수 */
static int label8(const uint8_t *mask, int w, int h, uint16_t *labels, uint16_t *stack, int *seeds, int *areas, int *bbox, int max_comp)
{
    int n = 0;
    memset(labels, 0, sizeof(uint16_t) * (size_t)w * h);
    for (int i = 0; i < w * h; i++) {
        if (!mask[i] || labels[i]) continue;
        if (n >= max_comp || n >= 65535) return n;
        const int lab = ++n;
        int top = 0, area = 0, x0 = w, y0 = h, x1 = -1, y1 = -1;
        stack[top++] = (uint16_t)i; labels[i] = (uint16_t)lab;
        seeds[n - 1] = i;
        while (top) {
            const int p = stack[--top];
            const int px = p % w, py = p / w;
            area++;
            x0 = px < x0 ? px : x0; x1 = px > x1 ? px : x1;
            y0 = py < y0 ? py : y0; y1 = py > y1 ? py : y1;
            for (int dy = -1; dy <= 1; dy++) {
                const int yy = py + dy;
                if (yy < 0 || yy >= h) continue;
                for (int dx = -1; dx <= 1; dx++) {
                    const int xx = px + dx;
                    if (xx < 0 || xx >= w || (!dx && !dy)) continue;
                    const int q = yy * w + xx;
                    if (mask[q] && !labels[q]) { labels[q] = (uint16_t)lab; stack[top++] = (uint16_t)q; }
                }
            }
        }
        if (areas) areas[n - 1] = area;
        if (bbox) { bbox[4 * (n - 1)] = x0; bbox[4 * (n - 1) + 1] = y0; bbox[4 * (n - 1) + 2] = x1 - x0 + 1; bbox[4 * (n - 1) + 3] = y1 - y0 + 1; }
    }
    return n;
}

#define V6_MAX_COMP 2048

/* Suzuki 바깥 경계 따라가기 (OpenCV icvFetchContour, CHAIN_APPROX_NONE). img: 0/1, 둘레 1칸 0 으로 채운 (w+2)x(h+2)
 * start: 패딩 좌표 인덱스. 점은 원래 좌표 (x, y). 반환 점 수 (-1 = 공간 부족) */
static int trace_outer(const uint8_t *img, int W2, int start, int *xy, int max_points)
{
    static const int cdx[8] = {1, 1, 0, -1, -1, -1, 0, 1};
    static const int cdy[8] = {0, -1, -1, -1, 0, 1, 1, 1};
    int deltas[16];
    for (int k = 0; k < 8; k++) deltas[k] = deltas[k + 8] = cdx[k] + cdy[k] * W2;
    int n = 0;
    const int i0 = start;
    int s = 4, s_end = 4, i1 = i0;
    do { s = (s - 1) & 7; i1 = i0 + deltas[s]; } while (img[i1] == 0 && s != s_end);
    int px = i0 % W2 - 1, py = i0 / W2 - 1;
    if (s == s_end) {
        if (max_points < 1) return -1;
        xy[0] = px; xy[1] = py;
        return 1;
    }
    int i3 = i0, i4;
    for (;;) {
        s_end = s;
        for (;;) { i4 = i3 + deltas[++s]; if (img[i4] != 0) break; }
        s &= 7;
        if (n >= max_points) return -1;
        xy[2 * n] = px; xy[2 * n + 1] = py; n++;
        px += cdx[s]; py += cdy[s];
        if (i4 == i0 && i3 == i1) break;
        i3 = i4;
        s = (s + 4) & 7;
    }
    return n;
}

static double contour_area_i(const int *xy, int n)
{
    if (n < 3) return 0.;
    double a = 0.;
    float prevx = (float)xy[2 * (n - 1)], prevy = (float)xy[2 * (n - 1) + 1];
    for (int i = 0; i < n; i++) {
        float x = (float)xy[2 * i], y = (float)xy[2 * i + 1];
        a += (double)prevx * y - (double)prevy * x;
        prevx = x; prevy = y;
    }
    return fabs(a * 0.5);
}

/* 가장 큰 바깥 윤곽선 (넓이 >= 30, 점 >= 5 일 때만). 반환 1 = 있음, 0 = 없음, -1 = 메모리 */
int v6_largest_contour(const uint8_t *mask, int w, int h, int *xy, int max_points, int *count, double *area)
{
    const int W2 = w + 2, H2 = h + 2;
    uint8_t *pad = (uint8_t *)calloc((size_t)W2 * H2, 1);
    uint16_t *labels = (uint16_t *)malloc(sizeof(uint16_t) * (size_t)w * h);
    uint16_t *stack = (uint16_t *)malloc(sizeof(uint16_t) * (size_t)w * h);
    int *seeds = (int *)malloc(sizeof(int) * V6_MAX_COMP);
    int *tmp = (int *)malloc(sizeof(int) * 2 * (size_t)max_points);
    if (!pad || !labels || !stack || !seeds || !tmp) { free(pad); free(labels); free(stack); free(seeds); free(tmp); return -1; }
    for (int y = 0; y < h; y++)
        for (int x = 0; x < w; x++) pad[(y + 1) * W2 + x + 1] = mask[y * w + x] ? 1 : 0;
    const int ncomp = label8(mask, w, h, labels, stack, seeds, NULL, NULL, V6_MAX_COMP);
    double best = -1.;
    int best_n = 0, found = 0;
    for (int c = 0; c < ncomp; c++) {
        const int sx = seeds[c] % w, sy = seeds[c] / w;
        const int n = trace_outer(pad, W2, (sy + 1) * W2 + sx + 1, tmp, max_points);
        if (n < 0) continue;
        const double a = contour_area_i(tmp, n);
        if (a > best) { best = a; best_n = n; memcpy(xy, tmp, sizeof(int) * 2 * (size_t)n); found = 1; }
    }
    free(pad); free(labels); free(stack); free(seeds); free(tmp);
    if (!found || best < 30. || best_n < 5) return 0;
    *count = best_n;
    if (area) *area = best;
    return 1;
}

/* 작은 선형 최소제곱 (정규방정식 + 부분 피벗 가우스 소거). A: n x m 행 우선, m <= 5 */
static int lstsq(const double *A, const double *b, int n, int m, double *x)
{
    double N[5][6];
    for (int i = 0; i < m; i++) for (int j = 0; j <= m; j++) N[i][j] = 0.;
    for (int r = 0; r < n; r++) {
        const double *a = A + (size_t)r * m;
        for (int i = 0; i < m; i++) {
            for (int j = i; j < m; j++) N[i][j] += a[i] * a[j];
            N[i][m] += a[i] * b[r];
        }
    }
    for (int i = 0; i < m; i++) for (int j = 0; j < i; j++) N[i][j] = N[j][i];
    for (int c = 0; c < m; c++) {
        int piv = c;
        for (int r = c + 1; r < m; r++) if (fabs(N[r][c]) > fabs(N[piv][c])) piv = r;
        if (fabs(N[piv][c]) < 1e-300) return -1;
        if (piv != c) for (int j = 0; j <= m; j++) { double t = N[c][j]; N[c][j] = N[piv][j]; N[piv][j] = t; }
        for (int r = c + 1; r < m; r++) {
            const double f = N[r][c] / N[c][c];
            for (int j = c; j <= m; j++) N[r][j] -= f * N[c][j];
        }
    }
    for (int i = m - 1; i >= 0; i--) {
        double s = N[i][m];
        for (int j = i + 1; j < m; j++) s -= N[i][j] * x[j];
        x[i] = s / N[i][i];
    }
    return 0;
}

/* cv::fitEllipse (fitEllipseNoDirect) 와 같은 계산. 결과: 중심, 반지름(a=폭/2, b=높이/2), 각도(라디안) */
int v6_fit_ellipse_points(const float *xy, int n, v6_ellipse_t *e)
{
    if (n < 5) return -1;
    double *A = (double *)malloc(sizeof(double) * (size_t)n * 5);
    double *b = (double *)malloc(sizeof(double) * (size_t)n);
    if (!A || !b) { free(A); free(b); return -1; }
    float cx = 0.f, cy = 0.f;
    for (int i = 0; i < n; i++) { cx += xy[2 * i]; cy += xy[2 * i + 1]; }
    cx /= n; cy /= n;
    double s = 0.;
    for (int i = 0; i < n; i++) { float px = xy[2 * i] - cx, py = xy[2 * i + 1] - cy; s += fabs(px) + fabs(py); }
    const double scale = 100. / (s > 1.1920929e-07 ? s : 1.1920929e-07);
    for (int i = 0; i < n; i++) {
        const float fx = xy[2 * i] - cx, fy = xy[2 * i + 1] - cy;
        const double px = fx * scale, py = fy * scale;
        b[i] = 10000.0;
        A[i * 5] = -px * px; A[i * 5 + 1] = -py * py; A[i * 5 + 2] = -px * py; A[i * 5 + 3] = px; A[i * 5 + 4] = py;
    }
    double gfp[5] = {0}, rp[5] = {0};
    if (lstsq(A, b, n, 5, gfp)) { free(A); free(b); return -1; }
    {
        double A2[4] = {2 * gfp[0], gfp[2], gfp[2], 2 * gfp[1]}, b2[2] = {gfp[3], gfp[4]};
        const double det = A2[0] * A2[3] - A2[1] * A2[2];
        if (fabs(det) < 1e-300) { free(A); free(b); return -1; }
        rp[0] = (b2[0] * A2[3] - A2[1] * b2[1]) / det;
        rp[1] = (A2[0] * b2[1] - b2[0] * A2[2]) / det;
    }
    for (int i = 0; i < n; i++) {
        const float fx = xy[2 * i] - cx, fy = xy[2 * i + 1] - cy;
        const double px = fx * scale, py = fy * scale;
        b[i] = 1.0;
        A[i * 3] = (px - rp[0]) * (px - rp[0]);
        A[i * 3 + 1] = (py - rp[1]) * (py - rp[1]);
        A[i * 3 + 2] = (px - rp[0]) * (py - rp[1]);
    }
    if (lstsq(A, b, n, 3, gfp)) { free(A); free(b); return -1; }
    free(A); free(b);
    const double min_eps = 1e-8;
    double t;
    rp[4] = -0.5 * atan2(gfp[2], gfp[1] - gfp[0]);
    if (fabs(gfp[2]) > min_eps) t = gfp[2] / sin(-2.0 * rp[4]);
    else t = gfp[1] - gfp[0];
    rp[2] = fabs(gfp[0] + gfp[1] - t);
    if (rp[2] > min_eps) rp[2] = sqrt(2.0 / rp[2]);
    rp[3] = fabs(gfp[0] + gfp[1] + t);
    if (rp[3] > min_eps) rp[3] = sqrt(2.0 / rp[3]);
    float bx = (float)(rp[0] / scale) + cx, by = (float)(rp[1] / scale) + cy;
    float bw = (float)(rp[2] * 2 / scale), bh = (float)(rp[3] * 2 / scale);
    float ang = (float)(rp[4] * 180 / PI_D);
    if (bw > bh) { float tmp = bw; bw = bh; bh = tmp; ang = (float)(90 + rp[4] * 180 / PI_D); }
    if (ang < -180) ang += 360;
    if (ang > 360) ang -= 360;
    e->cx = bx; e->cy = by; e->a = (double)bw / 2; e->b = (double)bh / 2; e->phi = (double)ang * PI_D / 180.0;
    return 0;
}

static int fit_ellipse_int(const int *xy, int n, v6_ellipse_t *e)
{
    float *f = (float *)malloc(sizeof(float) * 2 * (size_t)n);
    if (!f) return -1;
    for (int i = 0; i < 2 * n; i++) f[i] = (float)xy[i];
    int r = v6_fit_ellipse_points(f, n, e);
    free(f);
    return r;
}

/* ================================================================ 1단계 */
int v6_s1_input(const uint8_t *gray, int w, int h, float *input, v6_letterbox_t *lb)
{
    const int inner_h = V6_S1_H - 2 * V6_S1_PAD;
    double sc = (double)V6_S1_W / w;
    if ((double)inner_h / h < sc) sc = (double)inner_h / h;
    int nw = (int)nearbyint(w * sc), nh = (int)nearbyint(h * sc);
    if (nw < 1) nw = 1;
    if (nh < 1) nh = 1;
    uint8_t *small = (uint8_t *)malloc((size_t)nw * nh);
    if (!small) return -1;
    if (v6_resize_area(gray, w, h, small, nw, nh)) { free(small); return -1; }
    const int ox = (V6_S1_W - nw) / 2, oy = V6_S1_PAD + (inner_h - nh) / 2;
    const float zero = norm_px(0);
    for (int i = 0; i < V6_S1_W * V6_S1_H; i++) input[i] = zero;
    for (int y = 0; y < nh; y++)
        for (int x = 0; x < nw; x++) input[(oy + y) * V6_S1_W + ox + x] = norm_px(small[y * nw + x]);
    free(small);
    lb->sx = (double)nw / w; lb->sy = (double)nh / h; lb->ox = ox; lb->oy = oy; lb->w = w; lb->h = h;
    return 0;
}

int v6_s1_decode(const float *prob, const v6_letterbox_t *lb, v6_det_t *det)
{
    const int W = V6_S1_OW, H = V6_S1_OH, N = W * H;
    memset(det, 0, sizeof(*det));
    uint8_t *pupil = (uint8_t *)malloc(N), *disk = (uint8_t *)malloc(N);
    uint16_t *labels = (uint16_t *)malloc(sizeof(uint16_t) * N), *stack = (uint16_t *)malloc(sizeof(uint16_t) * N);
    int *seeds = (int *)malloc(sizeof(int) * V6_MAX_COMP), *areas = (int *)malloc(sizeof(int) * V6_MAX_COMP), *bbox = (int *)malloc(sizeof(int) * 4 * V6_MAX_COMP);
    const int maxp = 16 * (W + H);
    int *xy = (int *)malloc(sizeof(int) * 2 * maxp);
    int rc = -1;
    if (!pupil || !disk || !labels || !stack || !seeds || !areas || !bbox || !xy) goto done;
    int disk_sum = 0;
    for (int i = 0; i < N; i++) {
        pupil[i] = prob[i] > 0.5f;
        disk[i] = (prob[N + i] > 0.5f) || pupil[i];
        disk_sum += disk[i];
    }
    const int n = label8(pupil, W, H, labels, stack, seeds, areas, bbox, V6_MAX_COMP);
    rc = 0;
    if (n < 1) goto done;
    int k = 0;
    for (int c = 1; c < n; c++) if (areas[c] > areas[k]) k = c;
    const int area = areas[k];
    if (area < 6) goto done;
    double sw = 0., swx = 0., swy = 0.;
    for (int i = 0; i < N; i++) {
        if (labels[i] != k + 1) continue;
        const double v = prob[i];
        sw += v; swx += v * (i % W); swy += v * (i / W);
    }
    const double cxo = swx / sw, cyo = swy / sw;
    const double ix = (cxo + 0.5) * V6_S1_OUT_SCALE - 0.5, iy = (cyo + 0.5) * V6_S1_OUT_SCALE - 0.5;
    const double cx = (ix - lb->ox + 0.5) / lb->sx - 0.5, cy = (iy - lb->oy + 0.5) / lb->sy - 0.5;
    const double r_pupil = sqrt(area / PI_D) * V6_S1_OUT_SCALE / lb->sx;
    double r_iris = r_pupil * 2.5;
    int cnt = 0;
    if (v6_largest_contour(disk, W, H, xy, maxp, &cnt, NULL) == 1) {
        v6_ellipse_t e;
        if (fit_ellipse_int(xy, cnt, &e) == 0) {
            const double ew = 2 * e.a, eh = 2 * e.b;
            r_iris = (ew > eh ? ew : eh) / 2 * V6_S1_OUT_SCALE / lb->sx;
        }
    }
    if (r_iris < r_pupil * 1.3) r_iris = r_pupil * 1.3;
    if (r_iris > r_pupil * 6) r_iris = r_pupil * 6;
    const double r_out = r_iris * lb->sx / V6_S1_OUT_SCALE;
    double area_disk = PI_D * r_out * r_out;
    if (area_disk < 1.0) area_disk = 1.0;
    double openness = disk_sum / area_disk;
    if (openness > 1.0) openness = 1.0;
    const int bx = bbox[4 * k], by = bbox[4 * k + 1], bw = bbox[4 * k + 2], bh = bbox[4 * k + 3];
    const double img_x0 = (double)lb->ox / V6_S1_OUT_SCALE, img_y0 = (double)lb->oy / V6_S1_OUT_SCALE;
    const double img_x1 = (lb->ox + lb->w * lb->sx) / V6_S1_OUT_SCALE, img_y1 = (lb->oy + lb->h * lb->sy) / V6_S1_OUT_SCALE;
    const int touching = bx <= img_x0 + 0.5 || by <= img_y0 + 0.5 || bx + bw >= img_x1 - 0.5 || by + bh >= img_y1 - 0.5;
    det->present = !touching; det->has_center = 1;
    det->cx = cx; det->cy = cy; det->r_iris = r_iris; det->r_pupil = r_pupil; det->openness = openness;
done:
    free(pupil); free(disk); free(labels); free(stack); free(seeds); free(areas); free(bbox); free(xy);
    return rc;
}

/* ================================================================ 선명도 */
static void gauss_kernel7(float *k)
{
    double c[7], sum = 0.;
    const double scale2X = -0.5 / (0.8 * 0.8);
    for (int i = 0; i < 7; i++) { double x = i - 3.0; c[i] = exp(scale2X * x * x); sum += c[i]; }
    sum = 1. / sum;
    for (int i = 0; i < 7; i++) k[i] = (float)(c[i] * sum);
}

static inline int reflect101(int p, int n) { if (n == 1) return 0; while (p < 0 || p >= n) { if (p < 0) p = -p; else p = 2 * n - 2 - p; } return p; }

double v6_sharpness(const uint8_t *gray, int w, int h, const v6_det_t *d)
{
    enum { P = 80 };
    double ri = d->r_iris > 1.0 ? d->r_iris : 1.0;
    const double k = 32.0 / ri;
    const float M[6] = {(float)k, 0.f, (float)(40 - k * d->cx), 0.f, (float)k, (float)(40 - k * d->cy)};
    static uint8_t patch[P * P];
    static float a[P * P], b[P * P];
    warp_affine_linear(gray, w, h, M, patch, P, P, BORDER_REPL);
    float g[7];
    gauss_kernel7(g);
    for (int y = 0; y < P; y++)
        for (int x = 0; x < P; x++) {
            float s = 0.f;
            for (int t = 0; t < 7; t++) s += g[t] * patch[y * P + reflect101(x + t - 3, P)];
            a[y * P + x] = s;
        }
    for (int y = 0; y < P; y++)
        for (int x = 0; x < P; x++) {
            float s = 0.f;
            for (int t = 0; t < 7; t++) s += g[t] * a[reflect101(y + t - 3, P) * P + x];
            b[y * P + x] = s;
        }
    const double rin = 32 * d->r_pupil / ri + 2;
    double s1 = 0., s2 = 0.;
    int n = 0;
    for (int y = 0; y < P; y++)
        for (int x = 0; x < P; x++) {
            const double rr = hypot(x - 40.0, y - 40.0);
            if (!(rr > rin && rr < 30)) continue;
            const float lap = b[reflect101(y - 1, P) * P + x] + b[reflect101(y + 1, P) * P + x] +
                              b[y * P + reflect101(x - 1, P)] + b[y * P + reflect101(x + 1, P)] - 4.f * b[y * P + x];
            s1 += lap; s2 += (double)lap * lap; n++;
        }
    if (!n) return 0.0;
    const double m = s1 / n;
    return s2 / n - m * m;
}

/* ================================================================ 2단계 */
static uint8_t *crop_buf;
uint8_t *v6_flow_crop(void)
{
    if (!crop_buf) crop_buf = (uint8_t *)heap_caps_calloc(1, V6_S2 * V6_S2, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    return crop_buf;
}
void v6_flow_wipe_scratch(void)
{
    if (crop_buf) { volatile uint8_t *p = crop_buf; for (int i = 0; i < V6_S2 * V6_S2; i++) p[i] = 0; }
}

void v6_s2_input(const uint8_t *gray, int w, int h, const v6_det_t *d, float *input, float M[6], double *kout)
{
    const double k = V6_S2_R / d->r_iris;
    M[0] = (float)k; M[1] = 0.f; M[2] = (float)(V6_S2 / 2 - k * d->cx);
    M[3] = 0.f; M[4] = (float)k; M[5] = (float)(V6_S2 / 2 - k * d->cy);
    *kout = k;
    /* Product image (2026-12-20): the eye crop lives in PSRAM, not in internal .bss (25.6 KB the radio needs),
     * and is wiped after each request by v6_flow_wipe_scratch(). */
    uint8_t *crop = v6_flow_crop();
    if (!crop) { memset(input, 0, sizeof(float) * V6_S2 * V6_S2); return; }
    warp_affine_linear(gray, w, h, M, crop, V6_S2, V6_S2, BORDER_CONST0);
    for (int i = 0; i < V6_S2 * V6_S2; i++) input[i] = norm_px(crop[i]);
}

enum { EYEBALL = 0, IRIS = 1, PUPIL = 2, LASH = 3 };

/* 2단계 분할 -> 동공 타원, 홍채 바깥 타원 (자른 좌표). 반환 0 = 둘 다, 1 = 실패 */
static int fit_boundaries(const uint8_t *seg, v6_ellipse_t *pe, v6_ellipse_t *ie)
{
    const int S = V6_S2, N = S * S;
    const uint8_t *eyeball = seg, *lash = seg + 3 * N, *pupil = seg + 2 * N;
    uint8_t *disk = (uint8_t *)malloc(N);
    const int maxp = 16 * (S + S);
    int *cp = (int *)malloc(sizeof(int) * 2 * maxp), *cd = (int *)malloc(sizeof(int) * 2 * maxp);
    float *pts = (float *)malloc(sizeof(float) * 2 * maxp), *use = (float *)malloc(sizeof(float) * 2 * maxp);
    int rc = 1, np = 0, nd = 0, r;
    if (!disk || !cp || !cd || !pts || !use) { rc = -1; goto done; }
    for (int i = 0; i < N; i++) disk[i] = seg[N + i] || pupil[i];
    r = v6_largest_contour(pupil, S, S, cp, maxp, &np, NULL);
    if (r != 1) { rc = r < 0 ? -1 : 1; goto done; }
    r = v6_largest_contour(disk, S, S, cd, maxp, &nd, NULL);
    if (r != 1) { rc = r < 0 ? -1 : 1; goto done; }
    if (fit_ellipse_int(cp, np, pe)) goto done;
    float mx = 0.f, my = 0.f;
    for (int i = 0; i < nd; i++) { pts[2 * i] = (float)cd[2 * i]; pts[2 * i + 1] = (float)cd[2 * i + 1]; }
    {
        /* numpy float32 mean (쌍 합산과 거의 같음: double 로 더해 float 로) */
        double sx = 0., sy = 0.;
        for (int i = 0; i < nd; i++) { sx += pts[2 * i]; sy += pts[2 * i + 1]; }
        mx = (float)(sx / nd); my = (float)(sy / nd);
    }
    int nk = 0;
    for (int i = 0; i < nd; i++) {
        float dx = pts[2 * i] - mx, dy = pts[2 * i + 1] - my;
        float nr = sqrtf(dx * dx + dy * dy);
        if (nr < 1e-6f) nr = 1e-6f;
        dx /= nr; dy /= nr;
        const int px = (int)nearbyintf(pts[2 * i] + 4 * dx), py = (int)nearbyintf(pts[2 * i + 1] + 4 * dy);
        if (px < 0 || px >= S || py < 0 || py >= S) continue;
        const int q = py * S + px;
        if (eyeball[q] && !disk[q] && !lash[q]) { use[2 * nk] = pts[2 * i]; use[2 * nk + 1] = pts[2 * i + 1]; nk++; }
    }
    if (nk >= 20) { if (v6_fit_ellipse_points(use, nk, ie)) goto done; }
    else { if (v6_fit_ellipse_points(pts, nd, ie)) goto done; }
    const double pmax = pe->a > pe->b ? pe->a : pe->b;
    if (ie->a <= pe->a * 1.1 || ie->b <= pmax) goto done;
    rc = 0;
done:
    free(disk); free(cp); free(cd); free(pts); free(use);
    return rc;
}

static double radial(const v6_ellipse_t *e, double th)
{
    const double t = th - e->phi, bc = e->b * cos(t), as = e->a * sin(t);
    return e->a * e->b / sqrt(bc * bc + as * as);
}

/* getStructuringElement(MORPH_ELLIPSE, (2m+1, 2m+1)) 의 줄마다 [j1, j2) */
static void ellipse_se(int m, int *j1, int *j2)
{
    const int size = 2 * m + 1, r = size / 2, c = size / 2;
    const double inv_r2 = r ? 1. / ((double)r * r) : 0;
    for (int i = 0; i < size; i++) {
        const int dy = i - r;
        j1[i] = 0; j2[i] = 0;
        if (abs(dy) <= r) {
            const int dx = round_i(c * sqrt((r * r - dy * dy) * inv_r2));
            j1[i] = c - dx > 0 ? c - dx : 0;
            j2[i] = c + dx + 1 < size ? c + dx + 1 : size;
        }
    }
}

int v6_s2_finish(const uint8_t *gray, int w, int h, int scale, const float *prob, const float Mf[6], double k,
                 v6_ellipse_t *pupil, v6_ellipse_t *iris, uint8_t *sheet, uint8_t *valid, v6_quality_t *q)
{
    const int N = V6_S2 * V6_S2;
    uint8_t *seg = (uint8_t *)malloc(4 * (size_t)N);
    if (!seg) return V6_ERR_MEMORY;
    for (int i = 0; i < 4 * N; i++) seg[i] = prob[i] > 0.5f;
    const int r = v6_s2_finish_seg(gray, w, h, scale, seg, Mf, k, pupil, iris, sheet, valid, q);
    free(seg);
    return r;
}

int v6_s2_finish_seg(const uint8_t *gray, int w, int h, int scale, const uint8_t *seg, const float Mf[6], double k,
                     v6_ellipse_t *pupil, v6_ellipse_t *iris, uint8_t *sheet, uint8_t *valid, v6_quality_t *q)
{
    const int S = V6_S2, N = S * S;
    memset(q, 0, sizeof(*q));
    v6_ellipse_t pe, ie;
    const int fb = fit_boundaries(seg, &pe, &ie);
    if (fb < 0) return V6_ERR_MEMORY;
    if (fb) return V6_SEG_FAIL;
    /* to_full: (cx - M[0,2]) / k ... (M 은 float32 값, k 는 double) */
    pe.cx = (pe.cx - Mf[2]) / k; pe.cy = (pe.cy - Mf[5]) / k; pe.a /= k; pe.b /= k;
    ie.cx = (ie.cx - Mf[2]) / k; ie.cy = (ie.cy - Mf[5]) / k; ie.a /= k; ie.b /= k;
    *pupil = pe; *iris = ie;
    /* seg_full = warpAffine(seg, invertAffineTransform(M) (float32), 최근접): 결과 (x,y) -> seg[round(M (x,y))] */
    double Md[6], Minv[6], Mw[6];
    for (int i = 0; i < 6; i++) Md[i] = Mf[i];
    invert_affine(Md, Minv);
    for (int i = 0; i < 6; i++) Minv[i] = (float)Minv[i];
    invert_affine(Minv, Mw);
    /* 반사광 */
    int margin = (int)nearbyint((double)V6_GLARE_MARGIN_PX / scale);
    if (margin < 1) margin = 1;
    int j1[64], j2[64];
    if (margin > 31) margin = 31;
    ellipse_se(margin, j1, j2);
    int nvalid = 0;
    for (int i = 0; i < V6_SHEET_W; i++) {
        const double th = 2 * PI_D * i / V6_SHEET_W;
        const double rp = radial(&pe, th), ri = radial(&ie, th);
        const double p0 = pe.cx + rp * cos(th), p1 = pe.cy + rp * sin(th);
        const double q0 = ie.cx + ri * cos(th), q1 = ie.cy + ri * sin(th);
        for (int j = 0; j < V6_SHEET_H; j++) {
            const double t = (j + 0.5) / V6_SHEET_H;
            const float mx = (float)(p0 + t * (q0 - p0)), my = (float)(p1 + t * (q1 - p1));
            const int X = round_f(mx * 32.f), Y = round_f(my * 32.f);
            const uint8_t v = sample_linear_fx(gray, w, h, X, Y, BORDER_CONST0);
            const int idx = j * V6_SHEET_W + i;
            sheet[idx] = v;
            int ok = mx >= 0.f && mx <= (float)(w - 1) && my >= 0.f && my <= (float)(h - 1) && v < 240 && v > 8;
            if (ok) {
                const int xi = round_f(mx), yi = round_f(my);
                int lab[4] = {0, 0, 0, 0};
                if (xi >= 0 && xi < w && yi >= 0 && yi < h) {
                    const int sx = (round_i((Mw[1] * yi + Mw[2]) * 1024) + 512 + round_i(Mw[0] * xi * 1024)) >> 10;
                    const int sy = (round_i((Mw[4] * yi + Mw[5]) * 1024) + 512 + round_i(Mw[3] * xi * 1024)) >> 10;
                    if (sx >= 0 && sx < S && sy >= 0 && sy < S)
                        for (int c = 0; c < 4; c++) lab[c] = seg[c * N + sy * S + sx];
                }
                ok = (lab[IRIS] || lab[PUPIL]) && !lab[PUPIL] && !lab[LASH];
                if (ok && xi >= 0 && xi < w && yi >= 0 && yi < h) {
                    int gl = 0;
                    for (int r = 0; r < 2 * margin + 1 && !gl; r++) {
                        const int yy = yi + r - margin;
                        if (yy < 0 || yy >= h) continue;
                        const uint8_t *row = gray + (size_t)yy * w;
                        for (int c = j1[r]; c < j2[r]; c++) {
                            const int xx = xi + c - margin;
                            if (xx >= 0 && xx < w && row[xx] >= V6_GLARE_LEVEL) { gl = 1; break; }
                        }
                    }
                    if (gl) ok = 0;
                }
            }
            valid[idx] = (uint8_t)ok;
            nvalid += ok;
        }
    }
    /* 품질 검사 */
    const double r_iris = (ie.a + ie.b) / 2;
    q->r_iris_px = r_iris;
    q->pupil_ratio = ((pe.a + pe.b) / 2) / r_iris;
    q->center_offset = hypot(pe.cx - ie.cx, pe.cy - ie.cy) / r_iris;
    q->iris_roundness = (ie.a < ie.b ? ie.a : ie.b) / (ie.a > ie.b ? ie.a : ie.b);
    q->valid_fraction = (double)nvalid / V6_SHEET_N;
    const double ex = ie.a > ie.b ? ie.a : ie.b;
    if (ie.cx - ex < 0 || ie.cy - ex < -V6_IRIS_CUT_VERT * ex || ie.cx + ex > w - 1 || ie.cy + ex > h - 1 + V6_IRIS_CUT_VERT * ex) return V6_IRIS_CUT;
    if (r_iris < V6_MIN_IRIS_RADIUS_PX) return V6_TOO_FAR;
    if (!(q->pupil_ratio >= V6_PUPIL_RATIO_MIN && q->pupil_ratio <= V6_PUPIL_RATIO_MAX) ||
        q->center_offset > V6_MAX_CENTER_OFFSET || q->iris_roundness < V6_MIN_IRIS_ROUNDNESS) return V6_BAD_SHAPE;
    if (q->valid_fraction < V6_MIN_VALID_FRACTION) return V6_OCCLUDED;
    return V6_OK;
}


/* ================================================================ 국소 정규화 (메모리 적게: 정수 합, 슬라이딩 창)
 * iris_flow.local_norm / c2_preproc.c 와 같은 계산. 합은 정수라 정확하고, 작업 메모리는 약 6KB. out 은 sheet 와 달라야 함 */
int v6_local_norm(const uint8_t *sheet, const uint8_t *valid, uint8_t *out)
{
    enum { H = V6_SHEET_H, W = V6_SHEET_W, KH = 15, KW = 31 };
    const int ph = KH / 2, pw = KW / 2;
    uint32_t *cn = (uint32_t *)calloc(3 * W, sizeof(uint32_t));
    if (!cn) return -1;
    uint32_t *c1 = cn + W, *c2 = cn + 2 * W;
    /* 첫 창: 줄 0..ph */
    for (int y = 0; y <= ph && y < H; y++)
        for (int x = 0; x < W; x++) if (valid[y * W + x]) { const uint32_t v = sheet[y * W + x]; cn[x]++; c1[x] += v; c2[x] += v * v; }
    for (int y = 0; y < H; y++) {
        if (y > 0) {
            const int add = y + ph, sub = y - ph - 1;
            if (add < H) for (int x = 0; x < W; x++) if (valid[add * W + x]) { const uint32_t v = sheet[add * W + x]; cn[x]++; c1[x] += v; c2[x] += v * v; }
            if (sub >= 0) for (int x = 0; x < W; x++) if (valid[sub * W + x]) { const uint32_t v = sheet[sub * W + x]; cn[x]--; c1[x] -= v; c2[x] -= v * v; }
        }
        uint32_t n = 0, s1 = 0; uint64_t s2 = 0;
        for (int k = -pw; k <= pw; k++) { const int x = (k + W) % W; n += cn[x]; s1 += c1[x]; s2 += c2[x]; }
        for (int x = 0; x < W; x++) {
            const int i = y * W + x;
            double yv = 128.0;
            if (valid[i] && n > 0) {
                const double m = (double)s1 / n;
                double var = (double)s2 / n - m * m;
                const double sd = var > 0 ? sqrt(var) : 0.0;
                yv = 128.0 + 32.0 * ((double)sheet[i] - m) / (sd + 4.0);
            }
            long r = lrint(yv);
            out[i] = (uint8_t)(r < 0 ? 0 : r > 255 ? 255 : r);
            const int xa = (x + pw + 1) % W, xs = (x - pw + W) % W;
            n += cn[xa] - cn[xs]; s1 += c1[xa] - c1[xs]; s2 += (uint64_t)c2[xa] - c2[xs];
        }
    }
    free(cn);
    return 0;
}

/* ================================================================ C2 */
int v6_c2_input(const uint8_t *sheet, const uint8_t *valid, float *input, uint8_t *ln_out)
{
    uint8_t *tmp = ln_out ? ln_out : (uint8_t *)malloc(V6_SHEET_N);
    if (!tmp) return -1;
    if (v6_local_norm(sheet, valid, tmp)) { if (!ln_out) free(tmp); return -1; }
    for (int i = 0; i < V6_SHEET_N; i++) input[i] = norm_px(tmp[i]);
    if (!ln_out) free(tmp);
    return 0;
}

void v6_l2_normalize(float *v, int n)
{
    double s = 0.;
    for (int i = 0; i < n; i++) s += (double)v[i] * v[i];
    double nr = sqrt(s);
    if (nr < 1e-12) nr = 1e-12;
    for (int i = 0; i < n; i++) v[i] = (float)(v[i] / nr);
}

/* ---------------------------------------------------------------- S2 Lite 출력 2배 확대
 * 반 화소 중심: 출력 y 는 원본 (y+0.5)/2-0.5. 짝수 y=2i -> 0.75*[i] + 0.25*[i-1], 홀수 y=2i+1 -> 0.75*[i] + 0.25*[i+1] (끝은 붙임) */
void v6_upsample2x_linear(const float *in, int C, int h, int w, float *out)
{
    const int H = 2 * h, W = 2 * w;
    for (int c = 0; c < C; c++) {
        const float *p = in + (size_t)c * h * w;
        float *o = out + (size_t)c * H * W;
        for (int Y = 0; Y < H; Y++) {
            const int i = Y >> 1, j = (Y & 1) ? (i + 1 < h ? i + 1 : i) : (i > 0 ? i - 1 : 0);
            for (int X = 0; X < W; X++) {
                const int a = X >> 1, b = (X & 1) ? (a + 1 < w ? a + 1 : a) : (a > 0 ? a - 1 : 0);
                const float r0 = 0.75f * p[i * w + a] + 0.25f * p[i * w + b];
                const float r1 = 0.75f * p[j * w + a] + 0.25f * p[j * w + b];
                o[Y * W + X] = 0.75f * r0 + 0.25f * r1;
            }
        }
    }
}
