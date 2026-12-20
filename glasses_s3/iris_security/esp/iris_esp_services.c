#include "iris_security_esp.h"
#include <inttypes.h>
#include <stdio.h>
#include "esp_flash_encrypt.h"
#include "esp_random.h"
#include "esp_secure_boot.h"
#include "mbedtls/md.h"

int iris_esp_hmac(const uint8_t key[IRIS_KEY_BYTES], const uint8_t *message,
                  size_t length, uint8_t digest[IRIS_KEY_BYTES])
{
    const mbedtls_md_info_t *sha256 = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
    return mbedtls_md_hmac(sha256, key, IRIS_KEY_BYTES, message, length, digest);
}

int iris_esp_random(void *entropy_active, uint8_t *out, size_t bytes)
{
    const bool *active = entropy_active;
    if (!active || !*active || !out) return -1;
    esp_fill_random(out, bytes);
    return 0;
}

static const char key_partition[] = "iris_secrets";

esp_err_t iris_esp_keys_open(iris_esp_keys *keys, nvs_sec_cfg_t *config)
{
    if (!keys || !config) return ESP_ERR_INVALID_ARG;
    if (keys->opened) return ESP_ERR_INVALID_STATE;
    // IDF's secure init can return OK when a partition is already initialized
    // as plaintext. Refuse an existing instance of the dedicated partition.
    nvs_stats_t stats;
    esp_err_t status = nvs_get_stats(key_partition, &stats);
    if (status != ESP_ERR_NVS_NOT_INITIALIZED) return ESP_ERR_INVALID_STATE;
    status = nvs_flash_secure_init_partition(key_partition, config);
    if (status != ESP_OK) return status;
    status = nvs_open_from_partition(key_partition, "iris_keys", NVS_READONLY, &keys->handle);
    if (status != ESP_OK) nvs_flash_deinit_partition(key_partition);
    keys->opened = status == ESP_OK;
    return status;
}

void iris_esp_keys_close(iris_esp_keys *keys)
{
    if (keys && keys->opened) {
        nvs_close(keys->handle);
        nvs_flash_deinit_partition(key_partition);
        keys->opened = false;
    }
}

int iris_esp_key_read(void *context, uint32_t version, uint8_t out[IRIS_KEY_BYTES])
{
    if (!out) return -1;
    iris_esp_keys *keys = context;
    char name[10];
    size_t bytes = IRIS_KEY_BYTES;
    if (keys && keys->opened && version != 0) {
        snprintf(name, sizeof name, "v%08" PRIx32, version);
        if (nvs_get_blob(keys->handle, name, out, &bytes) == ESP_OK &&
            bytes == IRIS_KEY_BYTES) return 0;
    }
    iris_secure_clear(out, IRIS_KEY_BYTES);
    return -1;
}

esp_err_t iris_esp_secret_read(const iris_esp_keys *keys, const char *name, void *out, size_t *bytes)
{
    if (!keys || !keys->opened || !name || !out || !bytes || !*bytes) return ESP_ERR_INVALID_ARG;
    const size_t capacity = *bytes;
    esp_err_t status = nvs_get_blob(keys->handle, name, out, bytes);
    if (status != ESP_OK) {
        iris_secure_clear(out, capacity);
        *bytes = 0;
    }
    return status;
}

bool iris_esp_platform_protected(void)
{
    return esp_secure_boot_enabled() && esp_flash_encryption_enabled();
}

// Attempt state in iris_secrets (namespace iris_state), beside the keys: NVS encryption
// protects it, and Flash Encryption protects that key. provision.py writes a clean record;
// the firmware treats a missing record as locked, so erasing it (ATTACKER_CHECK_20261203.md:
// the record used to live in the plain nvs partition) does not lift a lockout. Needs the
// partition opened first (iris_esp_keys_open). Replaying an older encrypted record is not
// detected: that would need a monotonic counter (eFuse) or the receivers' own rate limit.
static const char attempt_namespace[] = "iris_state";
static const char attempt_key[] = "attempts";

esp_err_t iris_esp_attempts_load(iris_attempt_limiter *limiter, uint64_t now_ms, iris_sec_status *status)
{
    if (!limiter || !status) return ESP_ERR_INVALID_ARG;
    *status = IRIS_SEC_ARGUMENT;
    nvs_handle_t handle;
    esp_err_t result = nvs_open_from_partition(key_partition, attempt_namespace, NVS_READONLY, &handle);
    iris_attempt_saved saved = {0};
    const iris_attempt_saved *restore = NULL;         // missing, unreadable or wrong size: locked
    if (result == ESP_ERR_NVS_NOT_FOUND) {
        result = ESP_OK;                              // namespace erased or never provisioned
    } else if (result == ESP_OK) {
        size_t bytes = sizeof saved;
        result = nvs_get_blob(handle, attempt_key, &saved, &bytes);
        nvs_close(handle);
        if (result == ESP_OK && bytes == sizeof saved) {
            restore = &saved;
        } else if (result == ESP_OK || result == ESP_ERR_NVS_NOT_FOUND || result == ESP_ERR_NVS_INVALID_LENGTH) {
            result = ESP_OK;
        }
    }
    if (result != ESP_OK) return result;
    *status = iris_attempt_restore(limiter, restore, now_ms);
    return ESP_OK;
}

esp_err_t iris_esp_attempts_store(const iris_attempt_limiter *limiter, uint64_t now_ms)
{
    if (!limiter) return ESP_ERR_INVALID_ARG;
    iris_attempt_saved saved;
    iris_attempt_save(limiter, now_ms, &saved);
    nvs_handle_t handle;
    esp_err_t result = nvs_open_from_partition(key_partition, attempt_namespace, NVS_READWRITE, &handle);
    if (result != ESP_OK) return result;
    iris_attempt_saved stored;
    size_t bytes = sizeof stored;
    // Skip the write when nothing changed, to spare flash on repeated successes.
    if (nvs_get_blob(handle, attempt_key, &stored, &bytes) == ESP_OK && bytes == sizeof stored &&
        stored.failures == saved.failures && stored.locked == saved.locked) {
        nvs_close(handle);
        return ESP_OK;
    }
    result = nvs_set_blob(handle, attempt_key, &saved, sizeof saved);
    if (result == ESP_OK) result = nvs_commit(handle);
    nvs_close(handle);
    return result;
}
