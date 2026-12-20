/* ESP-IDF transport for iris_v10: one keep-alive mTLS esp_http_client per target, one worker task each,
 * so the three party requests of a phase run in parallel. */
#pragma once
#include "esp_err.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "iris_v10.h"
#include "iris_v10_creds.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    const char *base_url[4];      /* GCP, A, B, C, e.g. "https://mpc-server-a.tailb79647.ts.net:8443" */
    const char *server_ca_pem;    /* the ingress server CA (pinned; no public CA bundle) */
    const char *client_cert_pem;  /* this glasses' device certificate (CN = device id) */
    const char *client_key_pem;
} iris_v10_esp_tls;

esp_err_t iris_v10_esp_init(const iris_v10_esp_tls *tls);   /* strings must stay valid while in use */
void iris_v10_esp_bind(iris_v10_config *cfg);               /* http, random, sleep, now_ms (now = NULL) */
void iris_v10_esp_close(void);                              /* drop the keep-alive connections */
unsigned iris_v10_esp_requests(void);
/* The four I/O tasks (GCP, A, B, C) that run every TLS operation, for the product's TLS pool owner list.
 * Returns 4, or 0 before iris_v10_esp_init. */
/* The I/O tasks that exist (3 when the coordinator shares party A's connection, else 4); the rest of out[] is NULL. */
size_t iris_v10_esp_tasks(TaskHandle_t out[4]);
/* Start opening all four mTLS connections (GET /health, kept alive) without waiting; timeout_ms bounds each
 * socket wait of this warm-up (one retry on a fresh connection). Call warm_wait before the protocol runs;
 * it returns how many targets answered 200. Nothing about the user is sent. */
esp_err_t iris_v10_esp_warm_start(unsigned timeout_ms);
int iris_v10_esp_warm_wait(void);

/* Read the credentials from the encrypted NVS partition `secrets_label` (namespace iris_keys, written by
 * provision.py) with the XTS key in the nvs_keys partition; the partition is closed again afterwards.
 * On failure *which names the first missing or malformed item. */
esp_err_t iris_v10_esp_creds_from_nvs(iris_v10_creds *c, const char *secrets_label, const char **which);
/* Point the transport and the protocol config at loaded credentials (tls keeps pointers into c). */
void iris_v10_esp_use_creds(const iris_v10_creds *c, iris_v10_esp_tls *tls, iris_v10_config *cfg);

#ifdef __cplusplus
}
#endif
