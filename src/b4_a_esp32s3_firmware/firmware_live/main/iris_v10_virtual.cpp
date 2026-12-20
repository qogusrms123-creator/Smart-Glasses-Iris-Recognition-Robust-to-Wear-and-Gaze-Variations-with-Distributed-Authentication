// QEMU V10 image (build_hardened.sh virtual with IRIS_V10=1). Never for the real board.
// POST /v10/auth or /v10/enroll (empty body) runs the device side of V10 on the embedding of the last
// successful /infer: HD3(K_dev,v) + Q10, replicated shares, Ed25519 request, three signed receipts,
// over keep-alive mTLS to the public Funnel ingress. The embedding is used once and wiped.
// Credentials (device id and version, Ed25519 seed, HD3 root, pins, URLs, TLS identity) come from the
// encrypted iris_secrets NVS partition written by iris_security/provision/v10_kit.py, read once into
// internal RAM. Nothing secret is compiled into this image.
#include "iris_v10_virtual.h"

#include <cstring>

#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "iris_model_config.h"
#include "iris_v10.h"
#include "iris_v10_esp.h"

static const char *TAG = "iris_v10_vboard";
static float last_embedding[IRIS_V10_DIM];
static bool have_embedding = false;
static SemaphoreHandle_t lock = nullptr;

static_assert(IRIS_OUTPUT_DIM == IRIS_V10_DIM, "C2 embedding must be 128-D");

void iris_v10_virtual_note_embedding(const float *embedding)
{
    if (!lock) lock = xSemaphoreCreateMutex();
    if (!lock || xSemaphoreTake(lock, pdMS_TO_TICKS(1000)) != pdTRUE) return;
    memcpy(last_embedding, embedding, sizeof last_embedding);
    have_embedding = true;
    xSemaphoreGive(lock);
}

// Loaded on the first /v10 call; internal RAM (never PSRAM), kept for the keep-alive connections.
static iris_v10_creds creds;
static bool creds_loaded = false;
static iris_v10_esp_tls tls;

static const char *load_creds()
{
    if (creds_loaded) return nullptr;
    const char *which = nullptr;
    const int64_t t = esp_timer_get_time();
    esp_err_t err = iris_v10_esp_creds_from_nvs(&creds, "iris_secrets", &which);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "V10 credentials: %s (%s)", which ? which : "?", esp_err_to_name(err));
        return which ? which : "unknown";
    }
    static iris_v10_config unused;
    iris_v10_esp_use_creds(&creds, &tls, &unused);   // fills tls; cfg is set per call below
    iris_v10_secure_zero(&unused, sizeof unused);
    iris_v10_esp_init(&tls);
    creds_loaded = true;
    ESP_LOGW(TAG, "V10 credentials loaded from encrypted NVS: device %s v%d us=%lld", creds.device, creds.version,
             (long long)(esp_timer_get_time() - t));
    return nullptr;
}

esp_err_t iris_v10_virtual_http(httpd_req_t *req)
{
    const bool enroll = strcmp(req->uri, "/v10/enroll") == 0;
    static char json[512];
    if (!lock) lock = xSemaphoreCreateMutex();
    if (!lock || xSemaphoreTake(lock, pdMS_TO_TICKS(1000)) != pdTRUE) return httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "busy");
    if (!have_embedding) {
        xSemaphoreGive(lock);
        httpd_resp_set_type(req, "application/json");
        return httpd_resp_sendstr(req, "{\"decision\":\"ABORT\",\"error\":\"dev:no_embedding:run_infer_first\"}");
    }
    if (const char *bad = load_creds()) {
        iris_v10_secure_zero(last_embedding, sizeof last_embedding);
        have_embedding = false;
        xSemaphoreGive(lock);
        snprintf(json, sizeof json, "{\"decision\":\"ABORT\",\"error\":\"dev:credentials:%s\"}", bad);
        httpd_resp_set_type(req, "application/json");
        return httpd_resp_sendstr(req, json);
    }
    static iris_v10_config cfg;
    memset(&cfg, 0, sizeof cfg);
    iris_v10_esp_use_creds(&creds, &tls, &cfg);
    iris_v10_esp_bind(&cfg);
    cfg.poll_ms = 250;
    cfg.timeout_ms = 60000;
    cfg.reserve_wait_ms = 25000;

    const int64_t t0 = esp_timer_get_time();
    uint8_t key[32];
    int16_t q[IRIS_V10_DIM];
    iris_v10_derive_key(creds.root, cfg.device, cfg.version, key);
    const int hr = iris_v10_hd3_q10(last_embedding, key, q);
    iris_v10_secure_zero(key, sizeof key);
    iris_v10_secure_zero(last_embedding, sizeof last_embedding);
    have_embedding = false;
    const int64_t t_dev = esp_timer_get_time() - t0;
    const size_t internal_before = heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    static iris_v10_result r;
    iris_v10_decision d = IRIS_V10_ABORT;
    if (hr == 0) d = enroll ? iris_v10_enroll(&cfg, q, &r) : iris_v10_auth(&cfg, q, &r);
    else snprintf(r.error, sizeof r.error, "dev:hd3:invalid_embedding");
    iris_v10_secure_zero(q, sizeof q);
    iris_v10_secure_zero(cfg.device_seed, sizeof cfg.device_seed);
    xSemaphoreGive(lock);
    const char *name = d == IRIS_V10_ACCEPT ? "ACCEPT" : d == IRIS_V10_DENY ? "DENY" : "ABORT";
    snprintf(json, sizeof json,
             "{\"op\":\"%s\",\"decision\":\"%s\",\"session\":\"%s\",\"error\":\"%s\",\"device_us\":%lld,"
             "\"ms\":{\"ticket\":%u,\"nonce\":%u,\"prepare\":%u,\"reserve\":%u,\"run\":%u,\"result\":%u},\"status_polls\":%u,"
             "\"requests\":%u,\"internal_free_before\":%u,\"internal_min_free\":%u,\"psram_free\":%u}",
             enroll ? "enroll" : "auth", name, r.session, r.error, (long long)t_dev, (unsigned)r.ms_ticket, (unsigned)r.ms_nonce,
             (unsigned)r.ms_prepare, (unsigned)r.ms_reserve, (unsigned)r.ms_run, (unsigned)r.ms_result, r.status_polls,
             iris_v10_esp_requests(), (unsigned)internal_before,
             (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
    ESP_LOGW(TAG, "V10 %s %s %s total_ms=%u", enroll ? "enroll" : "auth", name, r.error, (unsigned)r.ms_result);
    httpd_resp_set_type(req, "application/json");
    return httpd_resp_sendstr(req, json);
}
