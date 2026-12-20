#ifndef IRIS_SECURITY_H
#define IRIS_SECURITY_H

#include <stdbool.h>
#include <stdint.h>
#include "fp32_to_int8.h"

#ifdef __cplusplus
extern "C" {
#endif

enum { IRIS_NONCE_BYTES = 16, IRIS_SCOPE_BYTES = 32, IRIS_SHARE_COUNT = 3 };

typedef enum {
    IRIS_SEC_OK = 0,
    IRIS_SEC_ARGUMENT,
    IRIS_SEC_RANDOM,
    IRIS_SEC_REQUEST,
    IRIS_SEC_CAPTURE,
    IRIS_SEC_POLICY,
    IRIS_SEC_INFERENCE,
    IRIS_SEC_KEY,
    IRIS_SEC_TEMPLATE,
    IRIS_SEC_TRANSPORT,
} iris_sec_status;

typedef enum { IRIS_ENROLL = 1, IRIS_VERIFY = 2 } iris_operation;

typedef struct {
    uint8_t nonce[IRIS_NONCE_BYTES];
    uint8_t scope[IRIS_SCOPE_BYTES];
    uint32_t key_version;
    iris_operation operation;
} iris_request;

typedef int (*iris_random_fn)(void *context, uint8_t *out, size_t bytes);
typedef int (*iris_key_fn)(void *context, uint32_t version, uint8_t out[IRIS_KEY_BYTES]);
typedef int (*iris_send_fn)(void *context, const iris_request *request, unsigned recipient,
                            const uint8_t share[IRIS_TEMPLATE_BYTES]);
// Same, with the time the request has left (milliseconds, > 0) so that the
// transport can keep its waits inside the request lifetime.
typedef int (*iris_send_within_fn)(void *context, const iris_request *request, unsigned recipient,
                                   const uint8_t share[IRIS_TEMPLATE_BYTES], uint64_t remaining_ms);

typedef struct {
    iris_request issued;
    uint64_t issued_at_ms;
    uint64_t lifetime_ms;
    bool pending;
} iris_request_gate;

void iris_secure_clear(void *data, size_t bytes);

// Use one gate per serialized capture pipeline. A live request cannot be
// replaced. The caller must authorize issuance and supply a monotonic clock.
iris_sec_status iris_issue(iris_request_gate *gate, iris_request *request,
                           const uint8_t scope[IRIS_SCOPE_BYTES], uint32_t version,
                           iris_operation operation, uint64_t now_ms, uint64_t lifetime_ms,
                           iris_random_fn random, void *random_context);
iris_sec_status iris_consume(iris_request_gate *gate, const iris_request *request, uint64_t now_ms);

typedef struct {
    uint8_t quantized[IRIS_INPUT_BYTES];
    uint8_t key[IRIS_KEY_BYTES];
    iris_sparse_workspace projection;
} iris_template_workspace;

// Scope is a stable identifier of the enrolled account, application and model.
// Enrollment and verification use the same scope and key version.
iris_sec_status iris_protect(const float *embedding, size_t count, const iris_request *request,
                             iris_key_fn load_key, void *key_context, iris_hmac_sha256 hmac,
                             iris_template_workspace *workspace, uint8_t out[IRIS_TEMPLATE_BYTES]);

typedef uint8_t iris_share_set[IRIS_SHARE_COUNT][IRIS_TEMPLATE_BYTES];

// Experimental 3-of-3 XOR shares for a binary template. The caller can swap in
// the actual MPC team's share codec without changing capture or projection.
iris_sec_status iris_split(const uint8_t value[IRIS_TEMPLATE_BYTES], iris_random_fn random,
                           void *random_context, iris_share_set out);
iris_sec_status iris_send_shares(const iris_request *request, const iris_share_set shares,
                                 iris_send_fn send, void *send_context);

// Consecutive-failure lockout for capture requests. State lives in RAM; keep it
// across reboots with iris_attempt_save / iris_attempt_restore (the product
// stores it in NVS, see iris_esp_attempts_load / _store).
typedef struct {
    unsigned max_failures;
    uint64_t lockout_ms;
    unsigned failures;
    uint64_t locked_until_ms;
} iris_attempt_limiter;

iris_sec_status iris_attempt_allowed(const iris_attempt_limiter *limiter, uint64_t now_ms);
void iris_attempt_record(iris_attempt_limiter *limiter, iris_sec_status result, uint64_t now_ms);

// Limiter state kept across reboots. The monotonic clock restarts at boot, so
// a lockout that was still running when saved is restarted in full on restore;
// a reboot never shortens it. A saved state that is out of range (corrupt or
// from another policy) restores as locked.
typedef struct {
    uint32_t failures;
    uint32_t locked;
} iris_attempt_saved;

void iris_attempt_save(const iris_attempt_limiter *limiter, uint64_t now_ms, iris_attempt_saved *out);
// IRIS_SEC_OK, IRIS_SEC_POLICY when the restored limiter is locked, or
// IRIS_SEC_ARGUMENT for an unset limiter.
iris_sec_status iris_attempt_restore(iris_attempt_limiter *limiter, const iris_attempt_saved *saved,
                                     uint64_t now_ms);

typedef enum { IRIS_PAD_UNAVAILABLE, IRIS_PAD_PASS, IRIS_PAD_REJECT } iris_pad_result;

typedef struct {
    uint64_t captured_at_ms;
    bool measured_quality_ok;
    iris_pad_result pad;
} iris_frame_status;

iris_sec_status iris_check_frame(const iris_frame_status *frame, uint64_t now_ms,
                                 uint64_t maximum_age_ms, bool require_pad);

typedef enum { IRIS_SEC_CAPTURED, IRIS_SEC_INFERRED, IRIS_SEC_PROTECTED, IRIS_SEC_SENT } iris_sec_phase;

typedef struct {
    void *context;
    uint64_t (*now_ms)(void *context);
    int (*capture)(void *context, iris_frame_status *frame);
    int (*infer)(void *context, const float **embedding, size_t *count);
    void (*release_sensitive)(void *context);
    void (*mark)(void *context, iris_sec_phase phase);
    iris_key_fn load_key;
    iris_hmac_sha256 hmac;
    iris_random_fn random;
    iris_send_fn send;
    uint64_t maximum_frame_age_ms;
    bool require_pad;
    // Optional. When set it is used instead of send and receives the time the
    // request has left; iris_authenticate needs send or send_within.
    iris_send_within_fn send_within;
} iris_auth_ops;

typedef struct {
    iris_template_workspace transform;
    uint8_t protected_template[IRIS_TEMPLATE_BYTES];
    iris_share_set shares;
} iris_auth_workspace;

// Device-only path: consume, capture, infer, then apply the cancelable transform.
// Random and send ops are not used. On success out holds the protected template
// and every sensitive buffer has been released; the caller owns and clears out.
iris_sec_status iris_capture_protect(iris_request_gate *gate, const iris_request *request,
                                     const iris_auth_ops *ops, iris_template_workspace *workspace,
                                     uint8_t out[IRIS_TEMPLATE_BYTES]);

// One serialized request. The caller owns the workspace and borrowed buffers.
// A partially delivered request is a failure. Receivers must commit only
// after all shares for the same request arrive, or expire the pending shares.
iris_sec_status iris_authenticate(iris_request_gate *gate, const iris_request *request,
                                  const iris_auth_ops *ops, iris_auth_workspace *workspace);

// Provisioned receiver address "host port [name]", split in place: DNS name or
// IPv4 host, TCP port 1-65535, and the certificate name to verify (the host when
// omitted). Single spaces or runs of spaces separate fields. Returns 0 or -1.
int iris_parse_endpoint(char *text, const char **host, uint16_t *port, const char **name);

#ifdef __cplusplus
}
#endif
#endif
