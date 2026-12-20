// Request trigger for the product image, VIRTUAL-eFUSE REHEARSAL ONLY
// (build_hardened.sh product_virtual sets IRIS_PRODUCT_TEST_TRIGGER=ON).
// The real product leaves iris_product_wait_trigger to the glasses' UI. This stand-in takes requests from
//   the USB serial line (PC):
//     "verify" / "enroll"   one request with the fixed rehearsal scope, key version 1
//     "ping" / "pingr" / "cping"   (V10) network check without an eye, see below
//     "qr <content>"        simulate a decoded QR code (iris_qr_line.h): "enroll" enrolls, any other verifies
//     "simeye on" / "simeye off"   (rehearsal) infer the embedded test eye instead of the camera frame
//   the ESP32-CAM over ESP-NOW (iris_qr_espnow.h): one authenticated frame per decoded QR code, no wire.
// Any other line is ignored. QR frames that arrive while a request runs are dropped, and for 2 s after a
// QR-started request (the camera may send the same code again while it stays in view). At most
// QR_RATE_MAX QR-started requests per QR_RATE_WINDOW: a stolen camera link key can start captures, so it
// may not start them without limit.
// IRIS_QR_DEMO (build_hardened.sh IRIS_QR_DEMO=1): the demo image for handing the glasses to others. Only
// verify frames from the paired camera start a request; the USB line is not read (no verify/enroll/qr/
// simeye/ping commands) and enroll frames are dropped.
// It refuses to build without virtual eFuses.
#include "sdkconfig.h"
#if !defined(CONFIG_EFUSE_VIRTUAL) || !defined(CONFIG_EFUSE_VIRTUAL_KEEP_IN_FLASH)
#error "iris_product_test_trigger.cpp is for the virtual-eFuse rehearsal build only"
#endif
#include <cstring>
#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "iris_qr_espnow.h"
#include "iris_qr_line.h"
#include "iris_security.h"

namespace {
const char *TAG = "IRIS_PRODUCT";
const uint8_t REHEARSAL_SCOPE[IRIS_SCOPE_BYTES] = {'i', 'r', 'i', 's', '/', 'v', 'i', 'r', 't', 'u', 'a', 'l'};
constexpr int64_t QR_HOLDOFF_US = 2000 * 1000;
constexpr int QR_RATE_MAX = 6;
constexpr int64_t QR_RATE_WINDOW_US = 60LL * 1000 * 1000;
constexpr TickType_t POLL = pdMS_TO_TICKS(20);

// One line source: bytes up to '\n' (a '\r' is dropped); an overlong line is discarded whole.
struct LineReader {
    char line[4 + IRIS_QR_CONTENT_MAX + 4];
    size_t length = 0;
    bool overflow = false;
    // Feeds one byte; returns true with line/length set when a complete, not overlong line ended.
    bool feed(char c)
    {
        if (c == '\r') return false;
        if (c != '\n') {
            if (length < sizeof line - 1) line[length++] = c;
            else overflow = true;
            return false;
        }
        const bool ok = !overflow && length > 0;
        line[length] = '\0';
        if (!ok) clear();
        return ok;
    }
    void clear()
    {
        std::memset(line, 0, sizeof line);
        length = 0;
        overflow = false;
    }
};

bool installed = false;
bool last_was_qr = false;
int64_t qr_started[QR_RATE_MAX];   // start times of the last QR_RATE_MAX QR-started requests (ring)
int qr_next = 0;
int qr_count = 0;
unsigned qr_rate_drops = 0;
#ifndef IRIS_QR_DEMO
LineReader usb;
#endif

// Rate cap: true if another QR-started request fits in the window (and records it).
bool qr_rate_ok()
{
    const int64_t now = esp_timer_get_time();
    if (qr_count == QR_RATE_MAX && now - qr_started[qr_next] < QR_RATE_WINDOW_US) {
        ESP_LOGW(TAG, "IRIS_PRODUCT qr_link dropped reason=rate max=%d per_s=%lld drops=%u", QR_RATE_MAX,
                 static_cast<long long>(QR_RATE_WINDOW_US / 1000000), ++qr_rate_drops);
        return false;
    }
    qr_started[qr_next] = now;
    qr_next = (qr_next + 1) % QR_RATE_MAX;
    if (qr_count < QR_RATE_MAX) ++qr_count;
    return true;
}

bool install()
{
    usb_serial_jtag_driver_config_t config = USB_SERIAL_JTAG_DRIVER_CONFIG_DEFAULT();
    if (usb_serial_jtag_driver_install(&config) != ESP_OK) return false;
    usb_serial_jtag_vfs_use_driver();
    return true;
}

bool accept_qr(enum iris_qr_kind kind, const char *source, size_t content_bytes, iris_operation *operation)
{
    if (kind == IRIS_QR_IGNORE) return false;
#ifdef IRIS_QR_DEMO
    if (kind == IRIS_QR_ENROLL) {
        ESP_LOGW(TAG, "IRIS_PRODUCT qr_link dropped reason=enroll_not_allowed source=qr_%s", source);
        return false;
    }
#endif
    if (!qr_rate_ok()) return false;
    *operation = kind == IRIS_QR_ENROLL ? IRIS_ENROLL : IRIS_VERIFY;
    last_was_qr = true;
    // The content is not logged: only where it came from, its length and the operation.
    ESP_LOGW(TAG, "IRIS_PRODUCT trigger operation=%s source=qr_%s qr_bytes=%u", kind == IRIS_QR_ENROLL ? "enroll" : "verify",
             source, static_cast<unsigned>(content_bytes));
    return true;
}
}  // namespace

#ifndef IRIS_QR_DEMO
#ifdef IRIS_V10_PRODUCT
extern "C" int iris_product_test_ping = 0;     // read and cleared by iris_product_main.cpp
#endif
extern "C" int iris_product_test_simeye = 0;   // read by iris_product_main.cpp (infer)
#endif

extern "C" bool iris_product_wait_trigger(iris_operation *operation, uint8_t *scope, uint32_t *key_version)
{
    if (!installed) {
        if (!install()) return false;
        installed = true;
    }
    // QR frames sent while the previous request ran are stale: drop them.
    iris_qr_espnow_flush();
    const int64_t qr_from = esp_timer_get_time() + (last_was_qr ? QR_HOLDOFF_US : 0);
    last_was_qr = false;
#ifdef IRIS_QR_DEMO
    ESP_LOGW(TAG, "IRIS_PRODUCT trigger_wait (demo: a QR frame from the paired camera only)");
#else
    ESP_LOGW(TAG, "IRIS_PRODUCT trigger_wait (rehearsal: verify, enroll, qr <content>, or a QR frame from the camera)");
#endif
    for (;;) {
        // ESP32-CAM over ESP-NOW (authenticated, fresh frames only; no content is carried).
        enum iqr_kind frame_kind;
        if (iris_qr_espnow_poll(&frame_kind) && esp_timer_get_time() >= qr_from &&
            accept_qr(frame_kind == IQR_ENROLL ? IRIS_QR_ENROLL : IRIS_QR_VERIFY, "espnow", 0, operation)) {
            memcpy(scope, REHEARSAL_SCOPE, IRIS_SCOPE_BYTES);
            *key_version = 1;
            return true;
        }
#ifdef IRIS_QR_DEMO
        vTaskDelay(POLL);                              // demo: the USB line carries the log only
        continue;
#else
        // PC on the USB serial line.
        char c;
        if (usb_serial_jtag_read_bytes(&c, 1, POLL) != 1 || !usb.feed(c)) continue;
        const char *line = usb.line;
        const bool verify = !strcmp(line, "verify");
        const bool enroll = !strcmp(line, "enroll");
        if (!strcmp(line, "simeye on") || !strcmp(line, "simeye off")) {
            iris_product_test_simeye = line[8] == 'n';
            ESP_LOGW(TAG, "IRIS_PRODUCT simeye=%d (rehearsal: infer the embedded test eye instead of the frame)",
                     iris_product_test_simeye);
            usb.clear();
            continue;
        }
        if (!strncmp(line, "qr ", 3)) {                // simulated ESP32-CAM line
            char simulated[sizeof usb.line + 4];
            const size_t n = static_cast<size_t>(snprintf(simulated, sizeof simulated, "QR: %s", line + 3));
            const enum iris_qr_kind kind = iris_qr_parse(simulated, n < sizeof simulated ? n : sizeof simulated - 1);
            const size_t bytes = usb.length - 3;
            std::memset(simulated, 0, sizeof simulated);
            usb.clear();
            if (accept_qr(kind, "usb_sim", bytes, operation)) {
                memcpy(scope, REHEARSAL_SCOPE, IRIS_SCOPE_BYTES);
                *key_version = 1;
                return true;
            }
            continue;
        }
#ifdef IRIS_V10_PRODUCT
        // Network check without an eye: "ping" (coordinator, A, B, C) or "pingr" (C, B, A, coordinator).
        // "cping": take one camera frame, wipe it at once (never inferred or sent), then ping.
        const int ping = !strcmp(line, "ping") ? 1 : !strcmp(line, "pingr") ? 2 : !strcmp(line, "cping") ? 3 : 0;
        if (ping) {
            usb.clear();
            iris_product_test_ping = ping;
            *operation = IRIS_VERIFY;
            ESP_LOGW(TAG, "IRIS_PRODUCT trigger operation=%s", ping == 1 ? "ping" : ping == 2 ? "pingr" : "cping");
            return true;
        }
#endif
        usb.clear();
        if (!verify && !enroll) continue;
        *operation = verify ? IRIS_VERIFY : IRIS_ENROLL;
        memcpy(scope, REHEARSAL_SCOPE, IRIS_SCOPE_BYTES);
        *key_version = 1;
        ESP_LOGW(TAG, "IRIS_PRODUCT trigger operation=%s source=usb", verify ? "verify" : "enroll");
        return true;
#endif
    }
}
