/* Cancelable template on the device: keyed HD3 rotation + Q10 (spec: tests/hd3_spec.py).
 *
 * Bit-exact with the Python reference: IEEE double, sequential sums, no FMA contraction
 * (build with -ffp-contract=off; the pragma covers clang), rint() in round-to-nearest-even.
 */
#include "iris_v10_internal.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#ifdef __clang__
#pragma STDC FP_CONTRACT OFF
#endif

#define N IRIS_V10_DIM

void iris_v10_derive_key(const uint8_t root[32], const char *device, int version, uint8_t key[32])
{
    char label[96];
    int n = snprintf(label, sizeof label, "iris-hd3|%s|v%d", device, version);
    if (n < 0 || (size_t)n >= sizeof label) n = 0;
    iris_v10_hmac_sha256(root, 32, (const uint8_t *)label, (size_t)n, key);
}

/* block ctr of the keyed stream: HMAC(K, label "|" ctr_be32) */
static void stream_block(const uint8_t key[32], const char *label, uint32_t ctr, uint8_t out[32])
{
    uint8_t msg[48];
    size_t l = strlen(label);
    memcpy(msg, label, l);
    msg[l] = '|';
    msg[l + 1] = (uint8_t)(ctr >> 24); msg[l + 2] = (uint8_t)(ctr >> 16);
    msg[l + 3] = (uint8_t)(ctr >> 8);  msg[l + 4] = (uint8_t)ctr;
    iris_v10_hmac_sha256(key, 32, msg, l + 5, out);
}

static void fwht(double *x)
{
    for (int h = 1; h < N; h <<= 1)
        for (int i = 0; i < N; i += h << 1)
            for (int j = i; j < i + h; ++j) {
                double a = x[j], b = x[j + h];
                x[j] = a + b;
                x[j + h] = a - b;
            }
}

int iris_v10_hd3_q10(const float emb[N], const uint8_t key[32], int16_t q[N])
{
    double x[N], y[N];
    uint8_t blk[32];
    uint8_t perm[N];
    double ss = 0.0;
    int rc = -1;

    for (int i = 0; i < N; ++i) {
        double v = (double)emb[i];
        if (!isfinite(v)) goto out;
        double sq = v * v;
        ss = ss + sq;
    }
    if (!(ss > 0.0)) goto out;
    double norm = sqrt(ss);
    for (int i = 0; i < N; ++i) x[i] = (double)emb[i] / norm;

    for (int r = 1; r <= 3; ++r) {
        char label[24];
        snprintf(label, sizeof label, "iris-hd3|sign|%d", r);
        stream_block(key, label, 0, blk);
        for (int i = 0; i < N; ++i)
            if ((blk[i >> 3] >> (i & 7)) & 1) x[i] = -x[i];
        fwht(x);
    }
    const double scale = 1.0 / (128.0 * sqrt(128.0));
    for (int i = 0; i < N; ++i) x[i] = x[i] * scale;

    /* Fisher-Yates, i = 127..1, u32 big-endian from "iris-hd3|perm", rejection sampling */
    for (int i = 0; i < N; ++i) perm[i] = (uint8_t)i;
    uint32_t ctr = 0;
    int used = 8;
    for (int i = N - 1; i >= 1; --i) {
        uint32_t bound = (uint32_t)i + 1, u;
        uint64_t limit = 0x100000000ull - (0x100000000ull % bound);
        do {
            if (used == 8) { stream_block(key, "iris-hd3|perm", ctr++, blk); used = 0; }
            u = (uint32_t)blk[4 * used] << 24 | (uint32_t)blk[4 * used + 1] << 16 |
                (uint32_t)blk[4 * used + 2] << 8 | blk[4 * used + 3];
            ++used;
        } while ((uint64_t)u >= limit);
        uint32_t j = u % bound;
        uint8_t t = perm[i]; perm[i] = perm[j]; perm[j] = t;
    }
    for (int k = 0; k < N; ++k) y[k] = x[perm[k]];

    for (int k = 0; k < N; ++k) {
        double v = rint(y[k] * (double)IRIS_V10_SCALE);
        if (v > (double)IRIS_V10_SCALE) v = (double)IRIS_V10_SCALE;
        if (v < -(double)IRIS_V10_SCALE) v = -(double)IRIS_V10_SCALE;
        q[k] = (int16_t)v;
    }
    rc = 0;
out:
    iris_v10_secure_zero(x, sizeof x); iris_v10_secure_zero(y, sizeof y);
    iris_v10_secure_zero(blk, sizeof blk); iris_v10_secure_zero(perm, sizeof perm);
    return rc;
}
