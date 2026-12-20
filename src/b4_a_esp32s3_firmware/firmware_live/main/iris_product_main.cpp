// Product device path (IRIS_SECURITY_PRODUCT). Same capture -> B4 A ->
// cancelable template flow as the hardened lab, without any lab material:
// no fixture image, no reference output, no embedded key, no measurement output.
//
// Boot order:
//   1. Verify the model weights in flash against the build-time SHA-256.
//   2. Refuse to run unless Secure Boot and Flash Encryption are both enabled.
//      The camera, radio and key partition are never touched before this.
//   3. Register the secure TLS pool (128 KiB arena in PSRAM) with mbedTLS.
//   4. Read the NVS XTS key from the encrypted nvs_keys partition, open
//      iris_secrets and load the delivery settings (device identity, receiver
//      CA, the three receiver addresses, Wi-Fi network), start the camera
//      (paused) and the radio, and join the network.
//   5. Wait for an authorized trigger, then run one request at a time: capture,
//      B4 A, cancelable template, three shares, three mutual-TLS connections.
//      All mbedTLS memory of a request lives in the pool, which is wiped and
//      read back after the last connection; an unconfirmed wipe stops the device.
// The trigger is a hook for the team (button or authenticated app request, not
// decided yet); the weak default never triggers. The share codec is the
// experimental 3-of-3 XOR split until the MPC team's codec replaces it.
//
// IRIS_V10_PRODUCT (build_hardened.sh product_virtual with IRIS_V10=1, virtual-eFuse rehearsal only):
// the request goes to the three-server MPC over V10 instead (iris_security/v10_device). The V10
// credentials (device id and version, Ed25519 seed, HD3 root, pinned server keys, URLs, TLS identity)
// are read from the same encrypted iris_secrets partition at boot; the legacy delivery settings are not
// used. Per request: capture, B4, HD3(K_dev,v) + Q10 on the device, then V10 over four mTLS connections
// whose mbedTLS memory lives in the TLS pool; the connections are closed and the pool wiped after
// every request. ACCEPT counts as success for the attempt limiter, DENY and ABORT as failures.
#include <cstdio>
#include <cstring>
#include "sdkconfig.h"
#include "esp_camera.h"
#include "esp_flash_encrypt.h"
#include "esp_log.h"
#include "esp_partition.h"
#include "esp_secure_boot.h"
#include "esp_timer.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mbedtls/sha256.h"
#include "iris_camera.h"
#include "iris_model_config.h"
#include "iris_security_esp.h"
#include "iris_tls_pool.h"
#include "fp32_model_program.h"
#ifdef IRIS_V10CAM
#include "iris_v10cam.h"
#endif
#ifdef IRIS_V10_PRODUCT
#include "esp_heap_caps.h"
#include "iris_v10.h"
#include "iris_v10_esp.h"
static_assert(IRIS_OUTPUT_DIM == IRIS_V10_DIM, "V10 needs the 128-D embedding");
#if defined(IRIS_PRODUCT_TEST_TRIGGER) && !defined(IRIS_QR_DEMO)
extern "C" int iris_product_test_ping;   // iris_product_test_trigger.cpp: 1 = ping, 2 = reverse order
#endif
#endif

#ifdef IRIS_PRODUCT_TEST_TRIGGER
#include "iris_qr_espnow.h"
#endif
esp_err_t iris_hardened_radio_start(bool *entropy_active);
camera_fb_t *iris_camera_take_fresh();
void iris_camera_park(camera_fb_t *frame);

extern const uint8_t iris_fp32_weights_start[] asm("iris_fp32_weights_start");
extern const uint8_t iris_fp32_weights_end[] asm("iris_fp32_weights_end");

#if !CONFIG_MBEDTLS_CUSTOM_MEM_ALLOC
#error "The product build keeps mbedTLS in the secure TLS pool: build it with build_hardened.sh product"
#endif

// Team hooks. Return true with the operation and the 32-byte scope of an
// authorized request; block until one arrives.
// Linking note: main is a static library, so a strong definition in another
// object of it is only linked when that object is pulled in for some other
// symbol; the weak default here would otherwise win silently. The rehearsal
// trigger (iris_product_test_trigger.cpp) therefore removes the default.
#ifndef IRIS_PRODUCT_TEST_TRIGGER
extern "C" __attribute__((weak)) bool iris_product_wait_trigger(iris_operation *, uint8_t *, uint32_t *)
{
    vTaskDelay(portMAX_DELAY);
    return false;
}
#else
extern "C" bool iris_product_wait_trigger(iris_operation *, uint8_t *, uint32_t *);
#endif

namespace {
const char *TAG = "IRIS_PRODUCT";
// 15 s since 2026-12-02: B4 C takes 9.5-9.8 s per request on the board, and a stalled
// receiver (capped by send_within) took 12.0 s, past the old 12 s by the teardown time.
constexpr uint64_t REQUEST_LIFETIME_MS = 15000;
constexpr uint64_t FRAME_MAX_AGE_MS = 2000;
constexpr int NETWORK_WAIT_S = 10;
// Search area in display coordinates: the whole 768x1024 view. Worn on 2026-12-02 the
// iris filled the view (center 369,365, radii 336x301): the old {24, 224, 720, 576}
// cut off its top and found nothing, while every area that includes the top found it.
constexpr int SEARCH[4] = {0, 0, IRIS_VIEW_WIDTH, IRIS_VIEW_HEIGHT};

iris_esp_keys keys{};
#ifndef IRIS_V10_PRODUCT
iris_esp_delivery delivery{};
#endif
bool entropy_active = false;
iris_attempt_limiter limiter{3, 30000, 0, 0};

struct Device {
    IrisModel &model;
    const IrisBuffers &buffers;
    camera_fb_t *frame = nullptr;
};

uint64_t now_ms(void *) { return static_cast<uint64_t>(esp_timer_get_time()) / 1000; }
int key_read(void *, uint32_t version, uint8_t *out) { return iris_esp_key_read(&keys, version, out); }
int hw_random(void *, uint8_t *out, size_t bytes) { return iris_esp_random(&entropy_active, out, bytes); }
// Network waits are capped at the time the request has left (at most 5 s each).
#ifndef IRIS_V10_PRODUCT
int send_share(void *, const iris_request *request, unsigned recipient, const uint8_t *share, uint64_t remaining_ms)
{
    return iris_esp_send_tls_within(&delivery.transport, request, recipient, share, remaining_ms);
}
#endif

#ifdef IRIS_V10CAM
// V10 camera pipeline: capture() takes up to three frames and runs the whole extraction (each frame is
// wiped and the camera paused right after decoding); infer() hands over the averaged vector.
bool v10cam_enroll = false;
float v10cam_vector[IRIS_V10CAM_DIM];

int capture(void *context, iris_frame_status *frame)
{
    IrisV10camStats st{};
    const int rc = iris_v10cam_extract(v10cam_enroll, v10cam_vector, &st);
    ESP_LOGW(TAG, "IRIS_PRODUCT v10cam extract op=%s ok=%d/%d status=%d,%d,%d decode_ms=%lld s1_ms=%lld s2_ms=%lld c2_ms=%lld "
             "total_ms=%lld", v10cam_enroll ? "enroll" : "verify", st.ok, st.frames, st.status[0], st.status[1], st.status[2],
             st.decode_ms, st.s1_ms, st.s2_ms, st.c2_ms, st.total_ms);
    if (rc != 0) {
        iris_v10cam_wipe();
        iris_secure_clear(v10cam_vector, sizeof v10cam_vector);
    }
    *frame = {now_ms(context), rc == 0, IRIS_PAD_UNAVAILABLE};
    return 0;
}

int infer(void *, const float **embedding, size_t *count)
{
    *embedding = v10cam_vector;
    *count = IRIS_V10CAM_DIM;
    return 0;
}

void release(void *)
{
    iris_v10cam_wipe();
    iris_secure_clear(v10cam_vector, sizeof v10cam_vector);
}
#else
int capture(void *context, iris_frame_status *frame)
{
    auto &d = *static_cast<Device *>(context);
    d.frame = iris_camera_take_fresh();
    if (!d.frame) return -1;
    const bool ok = d.frame->format == PIXFORMAT_JPEG && d.frame->width == IRIS_SENSOR_WIDTH &&
                    d.frame->height == IRIS_SENSOR_HEIGHT && d.frame->len > 0;
    *frame = {now_ms(context), ok, IRIS_PAD_UNAVAILABLE};
    return 0;
}

#if defined(IRIS_PRODUCT_TEST_TRIGGER) && !defined(IRIS_QR_DEMO)
// Rehearsal only ("simeye on", iris_product_test_trigger.cpp): the embedded test eye replaces the frame.
extern "C" int iris_product_test_simeye;
extern const uint8_t simeye_jpeg[] asm("_binary_eye_sensor_1024x768_jpg_start");
extern const uint8_t simeye_jpeg_end[] asm("_binary_eye_sensor_1024x768_jpg_end");
#endif

int infer(void *context, const float **embedding, size_t *count)
{
    auto &d = *static_cast<Device *>(context);
    IrisGeometry geometry{};
    IrisStageTimes times{};
    int valid = 0;
    const uint8_t *jpeg = d.frame->buf;
    size_t jpeg_bytes = d.frame->len;
#if defined(IRIS_PRODUCT_TEST_TRIGGER) && !defined(IRIS_QR_DEMO)
    if (iris_product_test_simeye) {
        jpeg = simeye_jpeg;
        jpeg_bytes = static_cast<size_t>(simeye_jpeg_end - simeye_jpeg);
        ESP_LOGW(TAG, "IRIS_PRODUCT rehearsal simeye: test eye replaces the camera frame");
    }
#endif
    const int code = iris_extract(d.model, d.buffers, jpeg, jpeg_bytes, SEARCH, geometry, valid, times);
    iris_secure_clear(&geometry, sizeof geometry);
#ifdef IRIS_PRODUCT_TEST_TRIGGER
    // Rehearsal builds only: why a capture produced no vector (no image data, no geometry).
    ESP_LOGW(TAG, "IRIS_PRODUCT rehearsal extract code=%d jpeg_bytes=%u valid=%d decode_us=%lld detect_us=%lld", code,
             static_cast<unsigned>(jpeg_bytes), valid, static_cast<long long>(times.decode_us),
             static_cast<long long>(times.detect_us));
#endif
    if (code != 1) return -1;
    *embedding = d.model.output();
    *count = IRIS_OUTPUT_DIM;
    return 0;
}

void release(void *context)
{
    auto &d = *static_cast<Device *>(context);
    iris_camera_park(d.frame);
    d.frame = nullptr;
    const IrisBuffers &b = d.buffers;
    iris_secure_clear(b.gray, IRIS_VIEW_WIDTH * IRIS_VIEW_HEIGHT);
    iris_secure_clear(b.sheet, IRIS_SHEET_BYTES);
    iris_secure_clear(b.mask, IRIS_MASK_BYTES);
    iris_secure_clear(b.workspace, b.workspace_bytes);
    iris_secure_clear(b.jpeg_pool, IRIS_JPEG_POOL_BYTES);
    iris_secure_clear(d.model.engine.arena, FP32_MODEL_ARENA_FLOATS * sizeof(float));
    for (float *scratch : d.model.engine.scratch) {
        iris_secure_clear(scratch, FP32_MODEL_SCRATCH_FLOATS * sizeof(float));
    }
}
#endif  // IRIS_V10CAM

__attribute__((noinline)) void scrub_stack()
{
    auto *start = pxTaskGetStackStart(nullptr);
    auto *frame = static_cast<uint8_t *>(__builtin_frame_address(0));
    if (!start || frame <= start + 1024) return;
    const size_t bytes = static_cast<size_t>(frame - start) - 768;
    auto *area = static_cast<volatile uint8_t *>(__builtin_alloca(bytes));
    for (size_t i = 0; i < bytes; ++i) area[i] = 0xa5;
}

bool weights_intact()
{
#ifdef IRIS_V10CAM
    return iris_v10cam_models_intact();     // the three INT8 model files against build-time SHA-256
#endif
    uint8_t digest[32];
    if (mbedtls_sha256(iris_fp32_weights_start, iris_fp32_weights_end - iris_fp32_weights_start, digest, 0) != 0) {
        return false;
    }
    char hex[65];
    for (int i = 0; i < 32; ++i) snprintf(hex + 2 * i, 3, "%02x", digest[i]);
    return std::strcmp(hex, FP32_MODEL_SHA256) == 0;
}

[[noreturn]] void halt(const char *reason)
{
    ESP_LOGE(TAG, "IRIS_PRODUCT refused reason=%s secure_boot=%d flash_encryption=%d", reason,
             esp_secure_boot_enabled(), esp_flash_encryption_enabled());
    while (true) vTaskDelay(portMAX_DELAY);
}

bool open_keys()
{
    const esp_partition_t *partition = esp_partition_find_first(
        ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_NVS_KEYS, "nvs_keys");
    nvs_sec_cfg_t cfg{};
    bool ok = partition && nvs_flash_read_security_cfg(partition, &cfg) == ESP_OK &&
              iris_esp_keys_open(&keys, &cfg) == ESP_OK;
    iris_secure_clear(&cfg, sizeof cfg);
    return ok;
}

// Station settings from iris_secrets: wifi_ssid (1-32 characters) and wifi_pass
// (8-63 characters), text, NUL-terminated.
bool configure_network()
{
    wifi_config_t config{};
    char ssid[sizeof config.sta.ssid + 1], pass[sizeof config.sta.password + 1];
    size_t ssid_bytes = sizeof ssid, pass_bytes = sizeof pass;
    bool ok = iris_esp_secret_read(&keys, "wifi_ssid", ssid, &ssid_bytes) == ESP_OK &&
              iris_esp_secret_read(&keys, "wifi_pass", pass, &pass_bytes) == ESP_OK;
    const size_t ssid_len = ok ? strnlen(ssid, ssid_bytes) : 0, pass_len = ok ? strnlen(pass, pass_bytes) : 0;
    ok = ok && ssid_len >= 1 && ssid_len + 1 == ssid_bytes && pass_len >= 8 && pass_len + 1 == pass_bytes;
    if (ok) {
        std::memcpy(config.sta.ssid, ssid, ssid_len);
        std::memcpy(config.sta.password, pass, pass_len);
        config.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;
        ok = esp_wifi_set_config(WIFI_IF_STA, &config) == ESP_OK;
    }
    iris_secure_clear(ssid, sizeof ssid);
    iris_secure_clear(pass, sizeof pass);
    iris_secure_clear(&config, sizeof config);
    return ok;
}

#ifdef IRIS_V10_PRODUCT
// V10 credentials: internal RAM for the whole run (the transport keeps pointers into them).
iris_v10_creds v10_creds;
iris_v10_esp_tls v10_tls;
TaskHandle_t v10_tasks[4];
size_t v10_task_count;                      // 3 when the coordinator shares party A's connection

// Internal-RAM probe. heap_caps_get_minimum_free_size() alone is the minimum since boot, so a request also
// reports the minimum inside each of its phases (local monitor) and the allocations that failed since boot.
constexpr uint32_t RAM_CAPS = MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT;
volatile unsigned alloc_failures;
volatile unsigned alloc_failed_size;
volatile uint32_t alloc_failed_caps;

void alloc_failed(size_t size, uint32_t caps, const char *)
{
    alloc_failures = alloc_failures + 1;
    alloc_failed_size = static_cast<unsigned>(size);
    alloc_failed_caps = caps;
}

// Per-heap minimums restart here; heap_caps_get_minimum_free_size() then covers only the time since.
// (It sums each internal region's own minimum, so over a long window it can be far below any real moment.)
void ram_monitor_restart()
{
    heap_caps_monitor_local_minimum_free_size_stop();
    heap_caps_monitor_local_minimum_free_size_start();
}

unsigned ram_free() { return static_cast<unsigned>(heap_caps_get_free_size(RAM_CAPS)); }
unsigned ram_min() { return static_cast<unsigned>(heap_caps_get_minimum_free_size(RAM_CAPS)); }

// Smallest free stack (bytes) each V10 I/O task and the calling task ever had.
void ram_stacks(unsigned io[4], unsigned *self)
{
    for (int i = 0; i < 4; ++i) io[i] = v10_tasks[i] ? static_cast<unsigned>(uxTaskGetStackHighWaterMark(v10_tasks[i])) : 0;
    *self = static_cast<unsigned>(uxTaskGetStackHighWaterMark(nullptr));
}

int v10_secret(void *context, const char *name, void *out, size_t *bytes)
{
    return iris_esp_secret_read(static_cast<const iris_esp_keys *>(context), name, out, bytes) == ESP_OK ? 0 : -1;
}

bool v10_open()
{
    const int64_t start = esp_timer_get_time();
    const char *which = nullptr;
    if (iris_v10_creds_load(&v10_creds, v10_secret, &keys, &which) != 0) {
        ESP_LOGE(TAG, "IRIS_PRODUCT v10 credentials item=%s", which ? which : "?");
        return false;
    }
    iris_v10_config unused{};
    iris_v10_esp_use_creds(&v10_creds, &v10_tls, &unused);
    iris_secure_clear(&unused, sizeof unused);
    if (iris_v10_esp_init(&v10_tls) != ESP_OK || (v10_task_count = iris_v10_esp_tasks(v10_tasks)) < 3) return false;
    ESP_LOGW(TAG, "IRIS_PRODUCT v10 credentials device=%s version=%d load_us=%lld", v10_creds.device,
             v10_creds.version, static_cast<long long>(esp_timer_get_time() - start));
    return true;
}

long long ms_since(int64_t start_us) { return static_cast<long long>((esp_timer_get_time() - start_us) / 1000); }

#if defined(IRIS_PRODUCT_TEST_TRIGGER) && !defined(IRIS_QR_DEMO)
// Rehearsal network check (no camera, no biometric, not an attempt): GET /health on each target twice,
// the first on a new mTLS connection, the second on the kept-alive one; all TLS memory in the pool.
void v10_ping(bool reverse, iris_tls_pool_stats *pool, bool *pool_clean)
{
    static iris_v10_config cfg;
    std::memset(&cfg, 0, sizeof cfg);
    iris_v10_esp_bind(&cfg);
    char body[96];
    long long first[4] = {-1, -1, -1, -1}, again[4] = {-1, -1, -1, -1};
    int status[4] = {0, 0, 0, 0};
    const long long uptime = static_cast<long long>(esp_timer_get_time() / 1000);
    const unsigned free_before = heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    const unsigned block_before = heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (iris_tls_pool_begin(v10_tasks, v10_task_count) != ESP_OK) return;
    const unsigned min_idle = ram_min();     // local monitor: since "ready" or the previous request
    const bool local = true;
    unsigned min_after[4] = {0, 0, 0, 0};
    for (int i = 0; i < 4; ++i) {
        const int t = reverse ? 3 - i : i;
        for (int round = 0; round < 2; ++round) {
            iris_v10_http r{};
            r.target = static_cast<iris_v10_target>(t);
            r.method = "GET";
            r.path = "/health";
            r.resp = body;
            r.resp_cap = sizeof body;
            const int64_t start = esp_timer_get_time();
            cfg.http(cfg.ctx, &r, 1);
            (round ? again : first)[t] = ms_since(start);
            if (!round) status[t] = r.status;
        }
        min_after[i] = ram_min();
    }
    const unsigned free_open = ram_free();
    iris_v10_esp_close();
    *pool_clean = iris_tls_pool_end(pool) == ESP_OK && pool->leaked == 0 && pool->residue == 0;
    unsigned io[4], self;
    ram_stacks(io, &self);
    ESP_LOGW(TAG, "IRIS_PRODUCT ram ping local=%d min_idle=%u min_after_conn1=%u conn2=%u conn3=%u conn4=%u free_all_open=%u "
             "free_closed=%u stack_free_io=%u/%u/%u/%u main=%u alloc_failures=%u last=%u/0x%x", local, min_idle, min_after[0],
             min_after[1], min_after[2], min_after[3], free_open, ram_free(), io[0], io[1], io[2], io[3], self,
             alloc_failures, alloc_failed_size, static_cast<unsigned>(alloc_failed_caps));
    ram_monitor_restart();
    ESP_LOGW(TAG, "IRIS_PRODUCT v10 ping order=%s uptime_ms=%lld new_ms G=%lld A=%lld B=%lld C=%lld keepalive_ms G=%lld "
             "A=%lld B=%lld C=%lld status G=%d A=%d B=%d C=%d rssi=%d internal_free_before=%u largest_before=%u "
             "internal_min_free=%u", reverse ? "CBAG" : "GABC", uptime, first[0],
             first[1], first[2], first[3], again[0], again[1], again[2], again[3], status[0], status[1], status[2],
             status[3], [] { wifi_ap_record_t ap{}; return esp_wifi_sta_get_ap_info(&ap) == ESP_OK ? ap.rssi : 0; }(),
             free_before, block_before,
             static_cast<unsigned>(heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT)));
}
#endif

// One V10 request on a fresh frame. The TLS pool session opens first and the four mTLS connections are
// warmed up (GET /health, nothing about the user) while the camera and B4 run, so the handshakes cost no
// time; a stalled handshake is given up after WARM_TIMEOUT_MS and retried once, inside the inference time.
// The frame, image buffers and model arena are wiped as soon as the protected template exists; the caller
// releases them on the early-failure paths. Every path closes the connections and wipes the pool.
constexpr unsigned WARM_TIMEOUT_MS = 4000;

iris_sec_status v10_request(Device &device, iris_operation operation, iris_tls_pool_stats *pool, bool *pool_clean)
{
    static iris_v10_config cfg;
    static iris_v10_result result;
    std::memset(&result, 0, sizeof result);
    const bool enroll = operation == IRIS_ENROLL;
#ifdef IRIS_V10CAM
    v10cam_enroll = enroll;
#endif
    const int64_t t0 = esp_timer_get_time();
    if (iris_tls_pool_begin(v10_tasks, v10_task_count) != ESP_OK) {
        ESP_LOGE(TAG, "IRIS_PRODUCT v10 tls_pool_begin failed");
        return IRIS_SEC_TRANSPORT;
    }
    const unsigned ram_start = ram_free();
    const unsigned ram_idle = ram_min();     // local monitor: since "ready" or the previous request
    const bool local = true;
    unsigned ram_capture = 0, ram_infer = 0, ram_warm = 0, ram_v10 = 0;
    const bool warming = iris_v10_esp_warm_start(WARM_TIMEOUT_MS) == ESP_OK;
    iris_sec_status status = IRIS_SEC_OK;
    long long capture_ms = -1, infer_ms = -1, hd3_us = -1, v10_ms = -1;
    int16_t q[IRIS_V10_DIM];
    bool have_q = false;
    iris_frame_status frame{};
    if (capture(&device, &frame) != 0 || !frame.measured_quality_ok) {
        status = IRIS_SEC_CAPTURE;
    } else {
        capture_ms = ms_since(t0);
        ram_capture = ram_min();
        const int64_t t1 = esp_timer_get_time();
        const float *embedding = nullptr;
        size_t count = 0;
        if (infer(&device, &embedding, &count) != 0 || count != IRIS_V10_DIM) {
            status = IRIS_SEC_INFERENCE;
        } else {
            infer_ms = ms_since(t1);
            const int64_t t2 = esp_timer_get_time();
            uint8_t key[32];
            iris_v10_derive_key(v10_creds.root, v10_creds.device, v10_creds.version, key);
            const int hd3 = iris_v10_hd3_q10(embedding, key, q);
            iris_secure_clear(key, sizeof key);
            release(&device);               // image, sheet, mask and model arena (embedding) wiped here
            hd3_us = static_cast<long long>(esp_timer_get_time() - t2);
            if (hd3 == 0) have_q = true;
            else status = IRIS_SEC_TEMPLATE;
        }
    }
    ram_infer = ram_min();
    const int64_t tw = esp_timer_get_time();
    const int warm_ok = warming ? iris_v10_esp_warm_wait() : 0;   // every I/O task idle again
    const long long warm_wait_ms = ms_since(tw);
    ram_warm = ram_min();
    iris_v10_decision decision = IRIS_V10_ABORT;
    if (have_q) {
        std::memset(&cfg, 0, sizeof cfg);
        iris_v10_esp_use_creds(&v10_creds, &v10_tls, &cfg);
        iris_v10_esp_bind(&cfg);
        cfg.poll_ms = 100;
        cfg.timeout_ms = 30000;
        cfg.reserve_wait_ms = 15000;
        const int64_t t3 = esp_timer_get_time();
        decision = enroll ? iris_v10_enroll(&cfg, q, &result) : iris_v10_auth(&cfg, q, &result);
        v10_ms = ms_since(t3);
        ram_v10 = ram_min();
        status = decision == IRIS_V10_ACCEPT ? IRIS_SEC_OK : decision == IRIS_V10_DENY ? IRIS_SEC_TEMPLATE
                                                                                         : IRIS_SEC_TRANSPORT;
    }
    iris_v10_esp_close();                   // every TLS context freed before the pool is wiped
    *pool_clean = iris_tls_pool_end(pool) == ESP_OK && pool->leaked == 0 && pool->residue == 0;
    iris_secure_clear(q, sizeof q);
    iris_secure_clear(&cfg, sizeof cfg);
    {
        unsigned io[4], self;
        ram_stacks(io, &self);
        ESP_LOGW(TAG, "IRIS_PRODUCT ram request local=%d free_start=%u min_idle=%u min_capture=%u min_infer=%u min_warm=%u "
                 "min_v10=%u min_request=%u free_end=%u stack_free_io=%u/%u/%u/%u main=%u alloc_failures=%u last=%u/0x%x",
                 local, ram_start, ram_idle, ram_capture, ram_infer, ram_warm, ram_v10, ram_min(), ram_free(), io[0], io[1], io[2],
                 io[3], self, alloc_failures, alloc_failed_size, static_cast<unsigned>(alloc_failed_caps));
#ifdef IRIS_PRODUCT_TEST_TRIGGER
        heap_caps_print_heap_info(RAM_CAPS);
#endif
        ram_monitor_restart();
    }
    const char *name = !have_q ? "NONE" : decision == IRIS_V10_ACCEPT ? "ACCEPT" : decision == IRIS_V10_DENY ? "DENY" : "ABORT";
    ESP_LOGW(TAG, "IRIS_PRODUCT v10 op=%s decision=%s error=%s capture_ms=%lld infer_ms=%lld hd3_us=%lld warm_ok=%d "
             "warm_wait_ms=%lld v10_ms=%lld ticket=%u nonce=%u prepare=%u reserve=%u run=%u result=%u polls=%u "
             "total_ms=%lld pool_failures=%u internal_min_free=%u", enroll ? "enroll" : "auth", name,
             result.error[0] ? result.error : "-", capture_ms, infer_ms, hd3_us, warm_ok, warm_wait_ms, v10_ms,
             static_cast<unsigned>(result.ms_ticket), static_cast<unsigned>(result.ms_nonce),
             static_cast<unsigned>(result.ms_prepare), static_cast<unsigned>(result.ms_reserve),
             static_cast<unsigned>(result.ms_run), static_cast<unsigned>(result.ms_result), result.status_polls,
             ms_since(t0), static_cast<unsigned>(pool->failures),
             static_cast<unsigned>(heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT)));
    return status;
}
#endif

// True once the station has an address; (re)connects and waits up to NETWORK_WAIT_S.
bool network_ready()
{
    esp_netif_t *netif = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    for (int second = 0; netif && second <= NETWORK_WAIT_S; ++second) {
        esp_netif_ip_info_t ip{};
        if (esp_netif_get_ip_info(netif, &ip) == ESP_OK && ip.ip.addr != 0) return true;
        if (second % 5 == 0) esp_wifi_connect();
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
    return false;
}
}

void iris_product_run(IrisModel &model, const IrisBuffers &buffers)
{
#ifdef IRIS_V10_PRODUCT
    heap_caps_register_failed_alloc_callback(alloc_failed);
#endif
    if (!weights_intact()) halt("model_weights");
    if (!iris_esp_platform_protected()) halt("platform_unprotected");
#if CONFIG_SECURE_FLASH_ENCRYPTION_MODE_RELEASE
    // An image built for release mode does not run on a chip left in development mode,
    // where the ROM still encrypts and writes whatever is sent over USB.
    if (esp_get_flash_encryption_mode() != ESP_FLASH_ENC_MODE_RELEASE) halt("flash_encryption_mode");
#endif
    if (iris_tls_pool_install() != ESP_OK || !iris_tls_pool_in_psram()) halt("tls_pool");
    if (!open_keys()) halt("keys");
#ifdef IRIS_V10_PRODUCT
    if (!v10_open()) halt("v10_credentials");
#else
    if (iris_esp_delivery_open(&delivery, &keys) != ESP_OK) halt("delivery_settings");
#endif
    if (iris_hardened_radio_start(&entropy_active) != ESP_OK || !entropy_active) halt("radio");
    if (!configure_network()) halt("network_settings");
#ifdef IRIS_PRODUCT_TEST_TRIGGER
    iris_qr_espnow_start(&keys);           // optional: a kit without qr_link keeps the USB trigger only
#endif
    // The lockout survives reboots: a lockout that was running restarts in full.
    iris_sec_status restored = IRIS_SEC_ARGUMENT;
    if (iris_esp_attempts_load(&limiter, now_ms(nullptr), &restored) != ESP_OK ||
        (restored != IRIS_SEC_OK && restored != IRIS_SEC_POLICY)) halt("attempt_state");
    ESP_LOGW(TAG, "IRIS_PRODUCT attempts failures=%u locked=%d", limiter.failures, restored == IRIS_SEC_POLICY);
    ESP_LOGW(TAG, "IRIS_PRODUCT ready network=%d", network_ready());
#ifdef IRIS_V10_PRODUCT
    ESP_LOGW(TAG, "IRIS_PRODUCT ram boot free=%u largest=%u min_since_boot=%u alloc_failures=%u last=%u/0x%x",
             ram_free(), static_cast<unsigned>(heap_caps_get_largest_free_block(RAM_CAPS)), ram_min(), alloc_failures,
             alloc_failed_size, static_cast<unsigned>(alloc_failed_caps));
#ifdef IRIS_PRODUCT_TEST_TRIGGER
    heap_caps_print_heap_info(RAM_CAPS);   // per-region free / minimum since boot
#endif
    heap_caps_monitor_local_minimum_free_size_start();
#endif

    static iris_auth_workspace workspace;
    uint8_t scope[IRIS_SCOPE_BYTES];
    uint32_t key_version = 0;
    iris_operation operation = IRIS_VERIFY;
    while (iris_product_wait_trigger(&operation, scope, &key_version)) {
        Device device{model, buffers};
        iris_request_gate gate{};
        iris_request request{};
#ifndef IRIS_V10_PRODUCT
        const iris_auth_ops ops = {
            &device, now_ms, capture, infer, release, nullptr,
            key_read, iris_esp_hmac, hw_random, nullptr, FRAME_MAX_AGE_MS, false, send_share,
        };
#endif
        iris_tls_pool_stats pool{};
        bool pool_clean = true;
        iris_sec_status status = iris_attempt_allowed(&limiter, now_ms(&device));
        // No capture without a network: the eye is never imaged for a request that cannot be sent.
        const bool network = status == IRIS_SEC_OK && network_ready();
        if (status == IRIS_SEC_OK && !network) status = IRIS_SEC_TRANSPORT;
#ifdef IRIS_V10_PRODUCT
#if defined(IRIS_PRODUCT_TEST_TRIGGER) && !defined(IRIS_QR_DEMO)
        if (iris_product_test_ping) {
            const bool reverse = iris_product_test_ping == 2;
            if (iris_product_test_ping == 3) {          // camera frame, wiped at once, nothing inferred or sent
                iris_frame_status frame{};
                const int64_t t = esp_timer_get_time();
#ifdef IRIS_V10CAM
                (void)frame;
                iris_camera_park(iris_camera_take_fresh());
#else
                capture(&device, &frame);
                if (device.frame) release(&device);
#endif
                ESP_LOGW(TAG, "IRIS_PRODUCT cping frame taken and wiped in %lld ms", ms_since(t));
            }
            iris_product_test_ping = 0;
            if (network_ready()) v10_ping(reverse, &pool, &pool_clean);
            if (!pool_clean) halt("tls_pool_residue");
            continue;
        }
#endif
        if (network) {
            status = v10_request(device, operation, &pool, &pool_clean);
            if (device.frame) release(&device);    // capture or inference failed before the template
            iris_attempt_record(&limiter, status, now_ms(&device));
            if (iris_esp_attempts_store(&limiter, now_ms(&device)) != ESP_OK) halt("attempt_state");
        }
#else
        if (network) {
            status = iris_issue(&gate, &request, scope, key_version, operation, now_ms(&device),
                                REQUEST_LIFETIME_MS, hw_random, &device);
            if (status == IRIS_SEC_OK) {
                status = iris_esp_authenticate_pooled(&gate, &request, &ops, &workspace, &pool, &pool_clean,
                                                      nullptr, nullptr);
            }
            iris_attempt_record(&limiter, status, now_ms(&device));
            if (iris_esp_attempts_store(&limiter, now_ms(&device)) != ESP_OK) halt("attempt_state");
        }
        if (status != IRIS_SEC_OK) release(&device);
#endif
        iris_secure_clear(&workspace, sizeof workspace);
        iris_secure_clear(&request, sizeof request);
        iris_secure_clear(&gate, sizeof gate);
        iris_secure_clear(scope, sizeof scope);
        scrub_stack();
        if (!pool_clean) halt("tls_pool_residue");
        ESP_LOGW(TAG, "IRIS_PRODUCT request status=%d network=%d pool_peak=%u pool_leaked=%u", static_cast<int>(status),
                 network, static_cast<unsigned>(pool.peak), static_cast<unsigned>(pool.leaked));
    }
}
