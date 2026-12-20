#ifndef IRIS_SECURITY_ESP_H
#define IRIS_SECURITY_ESP_H

#include "iris_security.h"
#include "nvs_flash.h"
#include "iris_tls_pool.h"

#ifdef __cplusplus
extern "C" {
#endif

int iris_esp_hmac(const uint8_t key[IRIS_KEY_BYTES], const uint8_t *message,
                  size_t length, uint8_t digest[IRIS_KEY_BYTES]);

// Set the flag only while the IDF entropy source is active, e.g. after the
// Wi-Fi start event and until it stops. Entropy state is owned by the caller.
int iris_esp_random(void *entropy_active, uint8_t *out, size_t bytes);

typedef struct {
    nvs_handle_t handle;
    bool opened;
} iris_esp_keys;

// The provisioning layer supplies the secure NVS configuration for the
// dedicated iris_secrets partition and leaves it uninitialized. Open it once
// at startup, before other users can access it.
esp_err_t iris_esp_keys_open(iris_esp_keys *keys, nvs_sec_cfg_t *config);
void iris_esp_keys_close(iris_esp_keys *keys);
int iris_esp_key_read(void *keys, uint32_t version, uint8_t out[IRIS_KEY_BYTES]);
// Read another provisioned secret (e.g. the device TLS key) from the same
// partition. *bytes is the capacity on input and the stored length on success;
// the output is cleared on failure.
esp_err_t iris_esp_secret_read(const iris_esp_keys *keys, const char *name, void *out, size_t *bytes);
bool iris_esp_platform_protected(void);

typedef struct {
    const char *hostname;
    const char *path;
    const char *ca_pem;
    uint16_t port;            // 0 means 443
    const char *common_name;  // verified server name when it differs from hostname (e.g. an IP host)
} iris_esp_endpoint;

typedef struct {
    iris_esp_endpoint endpoint[IRIS_SHARE_COUNT];
    const char *client_cert_pem;
    const char *client_key_pem;
} iris_esp_transport;

// The verified identities (common_name, else hostname) of the three endpoints must differ.
// HTTPS POST with mutual TLS to exactly one recipient. One HTTP/TLS handle
// per call is cleaned up before the caller sends the next recipient's share.
int iris_esp_send_tls(void *transport, const iris_request *request, unsigned recipient,
                      const uint8_t share[IRIS_TEMPLATE_BYTES]);
// Same, for iris_auth_ops.send_within. The send ends 250 ms before the request's
// remaining time runs out: each network wait is capped at that point, and a timer
// shuts the connection down there, so a peer that trickles its response cannot keep
// the request past its lifetime. A trickled TLS handshake is cut when it completes.
// Returns -1 (not sent) when 250 ms or less is left.
int iris_esp_send_tls_within(void *transport, const iris_request *request, unsigned recipient,
                             const uint8_t share[IRIS_TEMPLATE_BYTES], uint64_t remaining_ms);

// Consecutive-failure state kept in iris_secrets (namespace iris_state, key
// attempts; NVS-encrypted, written clean by provision.py) so that a reboot does
// not reset the lockout. Call after iris_esp_keys_open. Load: a missing,
// unreadable or out-of-range record restores as locked. The return value is an esp_err_t for storage
// errors; *status is the iris_attempt_restore result.
esp_err_t iris_esp_attempts_load(iris_attempt_limiter *limiter, uint64_t now_ms, iris_sec_status *status);
esp_err_t iris_esp_attempts_store(const iris_attempt_limiter *limiter, uint64_t now_ms);

// Delivery settings, provisioned into iris_secrets next to the template keys.
// None of them is in the application image:
//   tls_cert, tls_key   device client identity (PEM, NUL-terminated)
//   tls_ca              CA that signs the three receivers (PEM, NUL-terminated)
//   mpc0, mpc1, mpc2    "host port [name]" of each receiver (text, NUL-terminated;
//                       see iris_parse_endpoint). The path is /share (wire v1).
enum { IRIS_ESP_PEM_CAPACITY = 1536, IRIS_ESP_ENDPOINT_TEXT = 96 };
typedef struct {
    iris_esp_transport transport;
    char *pem;   // internal RAM: certificate, key and CA, wiped by close
    char endpoint_text[IRIS_SHARE_COUNT][IRIS_ESP_ENDPOINT_TEXT];
} iris_esp_delivery;

// Read and check the settings; on failure everything read is wiped.
esp_err_t iris_esp_delivery_open(iris_esp_delivery *delivery, const iris_esp_keys *keys);
void iris_esp_delivery_close(iris_esp_delivery *delivery);

// One request whose mbedTLS memory is confined to the secure TLS pool, when the
// build has one (CONFIG_MBEDTLS_CUSTOM_MEM_ALLOC): pool session for the calling
// task, iris_authenticate, then the arena is wiped and checked after every
// connection has closed. ops->send must open its TLS connections on the calling
// task. stats receives the arena result (all zero without a pool). *pool_clean
// is false when the wipe could not be confirmed (nonzero residue or a failed
// PSRAM write-back); the caller must then stop. inspect is for lab measurement
// only (see iris_tls_pool_end_inspect) and is NULL in the product.
iris_sec_status iris_esp_authenticate_pooled(iris_request_gate *gate, const iris_request *request,
                                             const iris_auth_ops *ops, iris_auth_workspace *workspace,
                                             iris_tls_pool_stats *stats, bool *pool_clean,
                                             iris_tls_pool_inspect_fn inspect, void *inspect_context);

#ifdef __cplusplus
}
#endif
#endif
