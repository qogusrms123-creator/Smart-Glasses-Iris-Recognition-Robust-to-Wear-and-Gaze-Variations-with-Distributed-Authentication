/* SHA-256, HMAC-SHA256, base64 and a strict JSON scanner for iris_v10 (no heap). */
#include "iris_v10_internal.h"

#include <string.h>

void iris_v10_secure_zero(void *p, size_t n)
{
    volatile uint8_t *v = (volatile uint8_t *)p;
    while (n--) *v++ = 0;
}

/* ---------------- SHA-256 (FIPS 180-4) ---------------- */
static const uint32_t K256[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};

#define ROR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))

static void sha256_block(uint32_t h[8], const uint8_t b[64])
{
    uint32_t w[64];
    for (int i = 0; i < 16; ++i)
        w[i] = (uint32_t)b[4 * i] << 24 | (uint32_t)b[4 * i + 1] << 16 | (uint32_t)b[4 * i + 2] << 8 | b[4 * i + 3];
    for (int i = 16; i < 64; ++i) {
        uint32_t s0 = ROR(w[i - 15], 7) ^ ROR(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = ROR(w[i - 2], 17) ^ ROR(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = h[0], bb = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], hh = h[7];
    for (int i = 0; i < 64; ++i) {
        uint32_t t1 = hh + (ROR(e, 6) ^ ROR(e, 11) ^ ROR(e, 25)) + ((e & f) ^ (~e & g)) + K256[i] + w[i];
        uint32_t t2 = (ROR(a, 2) ^ ROR(a, 13) ^ ROR(a, 22)) + ((a & bb) ^ (a & c) ^ (bb & c));
        hh = g; g = f; f = e; e = d + t1; d = c; c = bb; bb = a; a = t1 + t2;
    }
    h[0] += a; h[1] += bb; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
    iris_v10_secure_zero(w, sizeof w);
}

void iris_v10_sha256_init(iris_v10_sha256_ctx *c)
{
    static const uint32_t iv[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                                   0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    memcpy(c->h, iv, sizeof iv);
    c->len = 0;
    c->fill = 0;
}

void iris_v10_sha256_update(iris_v10_sha256_ctx *c, const uint8_t *p, size_t n)
{
    c->len += n;
    while (n) {
        size_t take = 64 - c->fill;
        if (take > n) take = n;
        memcpy(c->buf + c->fill, p, take);
        c->fill += take; p += take; n -= take;
        if (c->fill == 64) { sha256_block(c->h, c->buf); c->fill = 0; }
    }
}

void iris_v10_sha256_final(iris_v10_sha256_ctx *c, uint8_t out[32])
{
    uint64_t bits = c->len * 8;
    uint8_t pad = 0x80, zero = 0, lenb[8];
    iris_v10_sha256_update(c, &pad, 1);
    while (c->fill != 56) iris_v10_sha256_update(c, &zero, 1);
    for (int i = 0; i < 8; ++i) lenb[i] = (uint8_t)(bits >> (56 - 8 * i));
    iris_v10_sha256_update(c, lenb, 8);
    for (int i = 0; i < 8; ++i) {
        out[4 * i] = (uint8_t)(c->h[i] >> 24); out[4 * i + 1] = (uint8_t)(c->h[i] >> 16);
        out[4 * i + 2] = (uint8_t)(c->h[i] >> 8); out[4 * i + 3] = (uint8_t)c->h[i];
    }
    iris_v10_secure_zero(c, sizeof *c);
}

void iris_v10_sha256(const uint8_t *data, size_t len, uint8_t out[32])
{
    iris_v10_sha256_ctx c;
    iris_v10_sha256_init(&c);
    iris_v10_sha256_update(&c, data, len);
    iris_v10_sha256_final(&c, out);
}

void iris_v10_hmac_sha256(const uint8_t *key, size_t key_len, const uint8_t *data, size_t len, uint8_t out[32])
{
    uint8_t k[64] = {0}, pad[64], inner[32];
    if (key_len > 64) iris_v10_sha256(key, key_len, k);
    else memcpy(k, key, key_len);
    iris_v10_sha256_ctx c;
    for (int i = 0; i < 64; ++i) pad[i] = k[i] ^ 0x36;
    iris_v10_sha256_init(&c); iris_v10_sha256_update(&c, pad, 64); iris_v10_sha256_update(&c, data, len);
    iris_v10_sha256_final(&c, inner);
    for (int i = 0; i < 64; ++i) pad[i] = k[i] ^ 0x5c;
    iris_v10_sha256_init(&c); iris_v10_sha256_update(&c, pad, 64); iris_v10_sha256_update(&c, inner, 32);
    iris_v10_sha256_final(&c, out);
    iris_v10_secure_zero(k, sizeof k); iris_v10_secure_zero(pad, sizeof pad); iris_v10_secure_zero(inner, sizeof inner);
}

void iris_v10_hex(const uint8_t *in, size_t n, char *out)
{
    static const char d[] = "0123456789abcdef";
    for (size_t i = 0; i < n; ++i) { out[2 * i] = d[in[i] >> 4]; out[2 * i + 1] = d[in[i] & 15]; }
    out[2 * n] = 0;
}

/* ---------------- base64 (RFC 4648, padded) ---------------- */
static const char B64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

size_t iris_v10_b64_encode(const uint8_t *in, size_t n, char *out)
{
    size_t o = 0;
    for (size_t i = 0; i < n; i += 3) {
        uint32_t v = (uint32_t)in[i] << 16 | (i + 1 < n ? (uint32_t)in[i + 1] << 8 : 0) | (i + 2 < n ? in[i + 2] : 0);
        out[o++] = B64[v >> 18 & 63];
        out[o++] = B64[v >> 12 & 63];
        out[o++] = i + 1 < n ? B64[v >> 6 & 63] : '=';
        out[o++] = i + 2 < n ? B64[v & 63] : '=';
    }
    out[o] = 0;
    return o;
}

static int b64v(char c)
{
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+') return 62;
    if (c == '/') return 63;
    return -1;
}

/* strict: length multiple of 4, padding only at the end. returns bytes or -1 */
long iris_v10_b64_decode(const char *in, size_t n, uint8_t *out, size_t cap)
{
    if (n % 4) return -1;
    size_t o = 0;
    for (size_t i = 0; i < n; i += 4) {
        int v[4], pad = 0;
        for (int k = 0; k < 4; ++k) {
            if (in[i + k] == '=' && i + 4 == n && k >= 2) { v[k] = 0; ++pad; continue; }
            if (pad) return -1;
            if ((v[k] = b64v(in[i + k])) < 0) return -1;
        }
        uint32_t w = (uint32_t)v[0] << 18 | (uint32_t)v[1] << 12 | (uint32_t)v[2] << 6 | (uint32_t)v[3];
        uint8_t b[3] = {(uint8_t)(w >> 16), (uint8_t)(w >> 8), (uint8_t)w};
        for (int k = 0; k < 3 - pad; ++k) {
            if (o >= cap) return -1;
            out[o++] = b[k];
        }
    }
    return (long)o;
}

/* ---------------- strict JSON scanner (spans into the original text) ---------------- */
static size_t ws(const char *s, size_t i, size_t n)
{
    while (i < n && (s[i] == ' ' || s[i] == '\n' || s[i] == '\r' || s[i] == '\t')) ++i;
    return i;
}

static long skip_string(const char *s, size_t i, size_t n)   /* s[i]=='"' -> index after closing quote */
{
    for (++i; i < n; ++i) {
        unsigned char c = (unsigned char)s[i];
        if (c == '"') return (long)i + 1;
        if (c < 0x20) return -1;
        if (c == '\\') {
            if (++i >= n) return -1;
            if (s[i] == 'u') { if (i + 4 >= n) return -1; i += 4; }
        }
    }
    return -1;
}

static long skip_value(const char *s, size_t i, size_t n, int depth)
{
    if (depth > 16) return -1;
    i = ws(s, i, n);
    if (i >= n) return -1;
    char c = s[i];
    if (c == '"') return skip_string(s, i, n);
    if (c == '{' || c == '[') {
        char close = c == '{' ? '}' : ']';
        i = ws(s, i + 1, n);
        if (i < n && s[i] == close) return (long)i + 1;
        for (;;) {
            if (c == '{') {
                if (i >= n || s[i] != '"') return -1;
                long k = skip_string(s, i, n);
                if (k < 0) return -1;
                i = ws(s, (size_t)k, n);
                if (i >= n || s[i] != ':') return -1;
                ++i;
            }
            long v = skip_value(s, i, n, depth + 1);
            if (v < 0) return -1;
            i = ws(s, (size_t)v, n);
            if (i >= n) return -1;
            if (s[i] == close) return (long)i + 1;
            if (s[i] != ',') return -1;
            i = ws(s, i + 1, n);
        }
    }
    size_t j = i;
    while (j < n && s[j] != ',' && s[j] != '}' && s[j] != ']' && s[j] != ' ' && s[j] != '\n' && s[j] != '\r' && s[j] != '\t') ++j;
    return j > i ? (long)j : -1;
}

int iris_v10_json_get(const char *s, size_t n, const char *key, iris_v10_span *out)
{
    size_t klen = strlen(key);
    size_t i = ws(s, 0, n);
    if (i >= n || s[i] != '{') return -1;
    i = ws(s, i + 1, n);
    if (i < n && s[i] == '}') return -1;
    for (;;) {
        if (i >= n || s[i] != '"') return -1;
        long ke = skip_string(s, i, n);
        if (ke < 0) return -1;
        int match = (size_t)ke - i - 2 == klen && memcmp(s + i + 1, key, klen) == 0;
        i = ws(s, (size_t)ke, n);
        if (i >= n || s[i] != ':') return -1;
        size_t vs = ws(s, i + 1, n);
        long ve = skip_value(s, vs, n, 0);
        if (ve < 0) return -1;
        if (match) { out->p = s + vs; out->n = (size_t)ve - vs; return 0; }
        i = ws(s, (size_t)ve, n);
        if (i >= n) return -1;
        if (s[i] == '}') return -1;
        if (s[i] != ',') return -1;
        i = ws(s, i + 1, n);
    }
}

/* plain ASCII string value without escapes (all V10 identifiers are hex / [A-Za-z0-9_-]) */
int iris_v10_json_str(const char *s, size_t n, const char *key, char *out, size_t cap)
{
    iris_v10_span v;
    if (iris_v10_json_get(s, n, key, &v) || v.n < 2 || v.p[0] != '"') return -1;
    size_t len = v.n - 2;
    if (len + 1 > cap) return -1;
    for (size_t i = 0; i < len; ++i) {
        char c = v.p[1 + i];
        if (c == '\\' || (unsigned char)c < 0x20 || (unsigned char)c > 0x7e) return -1;
        out[i] = c;
    }
    out[len] = 0;
    return 0;
}

int iris_v10_json_int(const char *s, size_t n, const char *key, int64_t *out)
{
    iris_v10_span v;
    if (iris_v10_json_get(s, n, key, &v) || v.n == 0 || v.n > 19) return -1;
    int64_t x = 0;
    size_t i = 0;
    int neg = 0;
    if (v.p[0] == '-') { neg = 1; i = 1; }
    if (i >= v.n) return -1;
    for (; i < v.n; ++i) {
        if (v.p[i] < '0' || v.p[i] > '9') return -1;
        x = x * 10 + (v.p[i] - '0');
    }
    *out = neg ? -x : x;
    return 0;
}

int iris_v10_json_count(const char *s, size_t n)
{
    size_t i = ws(s, 0, n);
    int count = 0;
    if (i >= n || s[i] != '{') return -1;
    i = ws(s, i + 1, n);
    if (i < n && s[i] == '}') return ws(s, i + 1, n) == n ? 0 : -1;
    for (;;) {
        if (i >= n || s[i] != '"') return -1;
        long ke = skip_string(s, i, n);
        if (ke < 0) return -1;
        i = ws(s, (size_t)ke, n);
        if (i >= n || s[i] != ':') return -1;
        long ve = skip_value(s, i + 1, n, 0);
        if (ve < 0) return -1;
        ++count;
        i = ws(s, (size_t)ve, n);
        if (i >= n) return -1;
        if (s[i] == '}') return ws(s, i + 1, n) == n ? count : -1;
        if (s[i] != ',') return -1;
        i = ws(s, i + 1, n);
    }
}
