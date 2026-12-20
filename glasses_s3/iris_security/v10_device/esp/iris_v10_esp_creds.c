/* V10 credentials from the encrypted key store (iris_secrets, namespace iris_keys), as provision.py writes it.
 * The NVS XTS key comes from the nvs_keys partition; on a product image Flash Encryption protects that
 * partition (iris_security/provision/provision.py). The QEMU board has no flash encryption, so there the
 * same code path runs with a plaintext nvs_keys partition (lab only). */
#include <string.h>

#include "esp_partition.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "iris_v10_esp.h"

static int nvs_read(void *ctx, const char *name, void *out, size_t *bytes)
{
    return nvs_get_blob(*(nvs_handle_t *)ctx, name, out, bytes) == ESP_OK ? 0 : -1;
}

esp_err_t iris_v10_esp_creds_from_nvs(iris_v10_creds *c, const char *secrets_label, const char **which)
{
    if (which) *which = "nvs_keys";
    if (!c || !secrets_label) return ESP_ERR_INVALID_ARG;
    iris_v10_creds_wipe(c);
    const esp_partition_t *keys = esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_NVS_KEYS, NULL);
    if (!keys) return ESP_ERR_NOT_FOUND;
    /* refuse a partition that something already opened (possibly as plaintext NVS) */
    nvs_stats_t stats;
    if (nvs_get_stats(secrets_label, &stats) != ESP_ERR_NVS_NOT_INITIALIZED) {
        if (which) *which = "secrets_already_open";
        return ESP_ERR_INVALID_STATE;
    }
    nvs_sec_cfg_t cfg;
    memset(&cfg, 0, sizeof cfg);
    esp_err_t err = nvs_flash_read_security_cfg(keys, &cfg);
    if (err == ESP_OK) {
        if (which) *which = "iris_secrets";
        err = nvs_flash_secure_init_partition(secrets_label, &cfg);
    }
    iris_v10_secure_zero(&cfg, sizeof cfg);
    if (err != ESP_OK) return err;
    nvs_handle_t h;
    err = nvs_open_from_partition(secrets_label, "iris_keys", NVS_READONLY, &h);
    if (err == ESP_OK) {
        err = iris_v10_creds_load(c, nvs_read, &h, which) == 0 ? ESP_OK : ESP_ERR_INVALID_RESPONSE;
        nvs_close(h);
    }
    nvs_flash_deinit_partition(secrets_label);
    return err;
}

void iris_v10_esp_use_creds(const iris_v10_creds *c, iris_v10_esp_tls *tls, iris_v10_config *cfg)
{
    for (int i = 0; i < 4; ++i) tls->base_url[i] = c->url[i];
    tls->server_ca_pem = c->server_ca;
    tls->client_cert_pem = c->client_cert;
    tls->client_key_pem = c->client_key;
    cfg->device = c->device;
    cfg->version = c->version;
    memcpy(cfg->gcp_pub, c->gcp_pub, sizeof cfg->gcp_pub);
    memcpy(cfg->party_pub, c->party_pub, sizeof cfg->party_pub);
    memcpy(cfg->mpc_source_sha256, c->mpc_source_sha256, sizeof cfg->mpc_source_sha256);
    memcpy(cfg->device_seed, c->seed, sizeof cfg->device_seed);
}
