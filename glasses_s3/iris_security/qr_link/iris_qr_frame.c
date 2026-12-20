#include "iris_qr_frame.h"

#include <string.h>

#include "mbedtls/sha256.h"

void iqr_wipe(void *p, size_t n)
{
    volatile uint8_t *b = (volatile uint8_t *)p;
    while (n--) *b++ = 0;
}

static void sha256_parts(const void *a, size_t an, const void *b, size_t bn, const void *c, size_t cn, uint8_t out[32])
{
    mbedtls_sha256_context ctx;
    mbedtls_sha256_init(&ctx);
    mbedtls_sha256_starts(&ctx, 0);
    if (an) mbedtls_sha256_update(&ctx, a, an);
    if (bn) mbedtls_sha256_update(&ctx, b, bn);
    if (cn) mbedtls_sha256_update(&ctx, c, cn);
    mbedtls_sha256_finish(&ctx, out);
    mbedtls_sha256_free(&ctx);
}

// HMAC-SHA256 with a 32-byte key (RFC 2104), message given in three parts.
static void hmac_sha256(const uint8_t key[32], const void *a, size_t an, const void *b, size_t bn, const void *c, size_t cn,
                        uint8_t out[32])
{
    uint8_t pad[64], inner[32];
    memset(pad, 0x36, sizeof pad);
    for (int i = 0; i < 32; ++i) pad[i] ^= key[i];
    mbedtls_sha256_context ctx;
    mbedtls_sha256_init(&ctx);
    mbedtls_sha256_starts(&ctx, 0);
    mbedtls_sha256_update(&ctx, pad, sizeof pad);
    if (an) mbedtls_sha256_update(&ctx, a, an);
    if (bn) mbedtls_sha256_update(&ctx, b, bn);
    if (cn) mbedtls_sha256_update(&ctx, c, cn);
    mbedtls_sha256_finish(&ctx, inner);
    memset(pad, 0x5c, sizeof pad);
    for (int i = 0; i < 32; ++i) pad[i] ^= key[i];
    mbedtls_sha256_starts(&ctx, 0);
    mbedtls_sha256_update(&ctx, pad, sizeof pad);
    mbedtls_sha256_update(&ctx, inner, sizeof inner);
    mbedtls_sha256_finish(&ctx, out);
    mbedtls_sha256_free(&ctx);
    iqr_wipe(pad, sizeof pad);
    iqr_wipe(inner, sizeof inner);
}

void iqr_derive(const uint8_t link[IQR_LINK_BYTES], iqr_keys_t *keys)
{
    uint8_t h[32];
    sha256_parts("IQR1-pmk", 8, link, IQR_LINK_BYTES, NULL, 0, h);
    memcpy(keys->pmk, h, 16);
    sha256_parts("IQR1-lmk", 8, link, IQR_LINK_BYTES, NULL, 0, h);
    memcpy(keys->lmk, h, 16);
    sha256_parts("IQR1-mac", 8, link, IQR_LINK_BYTES, NULL, 0, keys->mac_key);
    iqr_wipe(h, sizeof h);
}

static void tag_of(const iqr_keys_t *keys, const iqr_frame_t *f, const uint8_t cam_mac[6], const uint8_t s3_mac[6],
                   uint8_t tag[IQR_TAG_BYTES])
{
    uint8_t full[32];
    hmac_sha256(keys->mac_key, f, offsetof(iqr_frame_t, tag), cam_mac, 6, s3_mac, 6, full);
    memcpy(tag, full, IQR_TAG_BYTES);
    iqr_wipe(full, sizeof full);
}

void iqr_build(const iqr_keys_t *keys, enum iqr_kind kind, uint32_t counter, const void *qr, size_t qr_bytes,
               const uint8_t cam_mac[6], const uint8_t s3_mac[6], iqr_frame_t *out)
{
    uint8_t digest[32];
    memset(out, 0, sizeof *out);
    memcpy(out->magic, "IQR1", 4);
    out->kind = (uint8_t)kind;
    out->counter = counter;               // both chips are little endian
    sha256_parts("IQR1-qr", 7, qr, qr_bytes, NULL, 0, digest);
    memcpy(out->qr_digest, digest, IQR_DIGEST_BYTES);
    iqr_wipe(digest, sizeof digest);
    tag_of(keys, out, cam_mac, s3_mac, out->tag);
}

int iqr_check(const iqr_keys_t *keys, const iqr_frame_t *frame, const uint8_t cam_mac[6], const uint8_t s3_mac[6])
{
    if (memcmp(frame->magic, "IQR1", 4) != 0) return -1;
    if (frame->kind < IQR_VERIFY || frame->kind > IQR_PING) return -1;
    if (frame->reserved[0] | frame->reserved[1] | frame->reserved[2]) return -1;
    uint8_t expect[IQR_TAG_BYTES];
    tag_of(keys, frame, cam_mac, s3_mac, expect);
    uint8_t diff = 0;                      // constant time
    for (int i = 0; i < IQR_TAG_BYTES; ++i) diff |= (uint8_t)(expect[i] ^ frame->tag[i]);
    iqr_wipe(expect, sizeof expect);
    return diff == 0 ? 0 : -1;
}
