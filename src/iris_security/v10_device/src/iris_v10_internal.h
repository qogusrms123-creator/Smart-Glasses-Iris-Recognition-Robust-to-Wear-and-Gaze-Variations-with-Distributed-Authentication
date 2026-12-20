#ifndef IRIS_V10_INTERNAL_H
#define IRIS_V10_INTERNAL_H

#include "iris_v10.h"

typedef struct {
    uint32_t h[8];
    uint64_t len;
    uint8_t buf[64];
    size_t fill;
} iris_v10_sha256_ctx;

typedef struct {
    const char *p;
    size_t n;
} iris_v10_span;

void iris_v10_sha256_init(iris_v10_sha256_ctx *c);
void iris_v10_sha256_update(iris_v10_sha256_ctx *c, const uint8_t *p, size_t n);
void iris_v10_sha256_final(iris_v10_sha256_ctx *c, uint8_t out[32]);
void iris_v10_hex(const uint8_t *in, size_t n, char *out);

size_t iris_v10_b64_encode(const uint8_t *in, size_t n, char *out);
long iris_v10_b64_decode(const char *in, size_t n, uint8_t *out, size_t cap);

/* top-level key of a JSON object; out = raw value text (strings keep their quotes) */
int iris_v10_json_get(const char *s, size_t n, const char *key, iris_v10_span *out);
int iris_v10_json_str(const char *s, size_t n, const char *key, char *out, size_t cap);
int iris_v10_json_int(const char *s, size_t n, const char *key, int64_t *out);
/* number of top-level keys, -1 if not a well-formed object */
int iris_v10_json_count(const char *s, size_t n);

#endif
