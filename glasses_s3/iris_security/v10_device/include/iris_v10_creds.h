/* V10 device credentials from the encrypted key store (iris_secrets NVS, namespace iris_keys).
 * provision.py writes them (CONFIG "v10" section); the firmware reads them once and keeps them in RAM.
 *
 *   v10_device     text  device id [A-Za-z0-9_-]{1,48}, NUL-terminated
 *   v10_version    4 B   template version, uint32 LE, 1..2^31-1
 *   v10_root       32 B  HD3 rotation root (K_dev,v = HMAC(root, "iris-hd3|" device "|v" version))
 *   v10_seed       32 B  device Ed25519 private seed (servers hold the public key)
 *   v10_gcp_pub    32 B  pinned coordinator Ed25519 public key
 *   v10_party_pub  96 B  pinned A, B, C Ed25519 public keys
 *   v10_mpc_sha    text  pinned iris_final.mpc SHA-256, 64 lowercase hex
 *   v10_url_g/a/b/c text https base URLs of the coordinator and the three parties
 *   v10_ca         text  ingress server CA (PEM), the only trust anchor
 *   v10_cert       text  device client certificate (PEM, CN = device id)
 *   v10_key        text  device client key, P-256 (PEM)
 * Every text item is NUL-terminated and must fill its blob exactly (length = strlen + 1).
 */
#ifndef IRIS_V10_CREDS_H
#define IRIS_V10_CREDS_H
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define IRIS_V10_PEM_CAP 1536
#define IRIS_V10_KEY_PEM_CAP 512
#define IRIS_V10_URL_CAP 128

/* Read blob `name`: *bytes is the capacity on entry and the stored length on success. 0 = ok. */
typedef int (*iris_v10_blob_read_fn)(void *ctx, const char *name, void *out, size_t *bytes);

typedef struct {
    char device[49];
    int version;
    uint8_t root[32];
    uint8_t seed[32];
    uint8_t gcp_pub[32];
    uint8_t party_pub[3][32];
    char mpc_source_sha256[65];
    char url[4][IRIS_V10_URL_CAP];          /* coordinator, A, B, C */
    char server_ca[IRIS_V10_PEM_CAP];
    char client_cert[IRIS_V10_PEM_CAP];
    char client_key[IRIS_V10_KEY_PEM_CAP];
} iris_v10_creds;

/* Load and check every item. 0 = ok. On failure the struct is wiped and *which names the first
 * missing or malformed item (static string). */
int iris_v10_creds_load(iris_v10_creds *c, iris_v10_blob_read_fn read, void *ctx, const char **which);
void iris_v10_creds_wipe(iris_v10_creds *c);

#ifdef __cplusplus
}
#endif
#endif
