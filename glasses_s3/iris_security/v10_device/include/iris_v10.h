/* Glasses-side client for the V10 3-server MPC (2026-12-07).
 *
 * Portable C99: no heap, no OS calls. The caller supplies HTTP, randomness and (optionally) time.
 * Same code runs on the ESP32-S3 firmware and on the Mac host (tests against the live cluster).
 *
 *   C2 embedding (128 x float) --iris_v10_hd3_q10(K_dev,ver)--> 128 Q10 ints --iris_v10_auth()--> 3-of-3 decision
 *
 * Wire format is byte-compatible with iris-secure-v10 glass_client.py (protocol v4):
 * ticket -> 3 nonces -> one Ed25519 device signature over canonical JSON -> PREPARED receipts ->
 * RESERVED receipts -> run -> signed COMPLETE receipts from A, B and C (all verified here).
 */
#ifndef IRIS_V10_H
#define IRIS_V10_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum { IRIS_V10_DIM = 128, IRIS_V10_SCALE = 1024 };

typedef enum { IRIS_V10_GCP = 0, IRIS_V10_A = 1, IRIS_V10_B = 2, IRIS_V10_C = 3 } iris_v10_target;

/* One HTTP exchange. The library fills target..bearer and resp/resp_cap; the transport fills status/resp_len. */
typedef struct {
    iris_v10_target target;
    const char *method;        /* "POST" or "GET" */
    const char *path;          /* e.g. "/auth/prepare" */
    const char *body;          /* JSON, NULL for GET */
    size_t body_len;
    const char *bearer;        /* 64 hex chars or NULL */
    char *resp;                /* response body (not NUL-terminated by the transport) */
    size_t resp_cap;
    size_t resp_len;           /* out */
    int status;                /* out: HTTP status, 0 = transport failure */
} iris_v10_http;

/* Perform n exchanges (n = 1 or 3). May run them in parallel. Return 0 when every exchange was attempted. */
typedef int (*iris_v10_http_fn)(void *ctx, iris_v10_http *reqs, size_t n);
typedef int (*iris_v10_random_fn)(void *ctx, uint8_t *out, size_t n);       /* 0 = ok; must be a CSPRNG */
typedef void (*iris_v10_sleep_fn)(void *ctx, unsigned ms);
typedef int64_t (*iris_v10_now_fn)(void *ctx);                               /* unix seconds, 0 = unknown */
typedef uint32_t (*iris_v10_ms_fn)(void *ctx);                               /* monotonic milliseconds */

typedef struct {
    const char *device;                 /* [A-Za-z0-9_-]{1,48} */
    int version;                        /* template version the servers allow */
    uint8_t gcp_pub[32];                /* pinned Ed25519 public keys (raw 32 bytes) */
    uint8_t party_pub[3][32];           /* A, B, C */
    char mpc_source_sha256[65];         /* pinned iris_final.mpc hash (hex) */
    uint8_t device_seed[32];            /* device Ed25519 private seed (keep in encrypted NVS) */
    iris_v10_http_fn http;
    iris_v10_random_fn random;
    iris_v10_sleep_fn sleep;
    iris_v10_now_fn now;                /* may be NULL: ticket times are then left to the servers */
    iris_v10_ms_fn now_ms;              /* may be NULL: no phase timings */
    void *ctx;
    unsigned poll_ms;                   /* /status re-poll interval, e.g. 100 */
    unsigned timeout_ms;                /* whole MPC wait, e.g. 60000 */
    unsigned reserve_wait_ms;           /* how long to retry a busy reservation, e.g. 25000 */
} iris_v10_config;

typedef enum { IRIS_V10_ACCEPT = 0, IRIS_V10_DENY = 1, IRIS_V10_ABORT = 2 } iris_v10_decision;

typedef struct {
    iris_v10_decision decision;
    char session[33];
    char error[96];                     /* first failure, e.g. "A:/nonce:device_locked_retry_after_880s" */
    uint32_t ms_ticket, ms_nonce, ms_prepare, ms_reserve, ms_run, ms_result;   /* cumulative from start, needs cfg.now_ms */
    unsigned status_polls;
} iris_v10_result;

/* ---- cancelable template (device side) ---- */
/* K = HMAC-SHA256(root, "iris-hd3|" device "|v" version) */
void iris_v10_derive_key(const uint8_t root[32], const char *device, int version, uint8_t key[32]);
/* normalise -> keyed HD3 rotation (3 x sign flip + Walsh-Hadamard, then permutation) -> Q10. 0 = ok */
int iris_v10_hd3_q10(const float emb[IRIS_V10_DIM], const uint8_t key[32], int16_t q[IRIS_V10_DIM]);

/* ---- protocol ---- */
iris_v10_decision iris_v10_auth(const iris_v10_config *cfg, const int16_t q[IRIS_V10_DIM], iris_v10_result *out);
/* enroll: stage + activate on all three. ACCEPT = template active everywhere, ABORT otherwise. */
iris_v10_decision iris_v10_enroll(const iris_v10_config *cfg, const int16_t q[IRIS_V10_DIM], iris_v10_result *out);

/* ---- helpers exposed for tests ---- */
void iris_v10_sha256(const uint8_t *data, size_t len, uint8_t out[32]);
void iris_v10_hmac_sha256(const uint8_t *key, size_t key_len, const uint8_t *data, size_t len, uint8_t out[32]);
void iris_v10_public_key(const uint8_t seed[32], uint8_t pub[32]);
/* Verify {"body":{...},"sig":"..."} whose raw text is env[0..len): signature over the raw body bytes. */
int iris_v10_verify_envelope(const char *env, size_t len, const uint8_t pub[32], const char **body, size_t *body_len);
void iris_v10_secure_zero(void *p, size_t n);

#ifdef __cplusplus
}
#endif
#endif
