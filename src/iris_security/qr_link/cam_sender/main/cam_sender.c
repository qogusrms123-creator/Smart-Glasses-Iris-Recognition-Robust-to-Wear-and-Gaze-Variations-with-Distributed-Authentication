// ESP32-CAM side of the ESP-NOW QR trigger, REHEARSAL (QR_TRIGGER_20261219.md, iris_qr_frame.h).
// One authenticated frame per decoded QR code to the glasses' ESP32-S3. In this rehearsal app the QR
// decoder is replaced by the serial console (UART0, 115200):
//   "qr <content>"   a decoded QR code: "enroll" enrolls, anything else verifies (only a hash is sent)
//   "ping"           link check (the S3 logs it, starts nothing)
// The camera firmware can call iqr_cam_send() the same way after its QR decoder found a code.
// Keys: NVS namespace iris_qr (link 32 B, peer = S3 MAC), written by provision/qr_link_kit.py (cam_nvs.bin).
// The counter is stored before each frame is sent, so a reboot never reuses one.
// The S3 follows its hotspot's channel: the last good channel is tried first, then 1..13.
#include <stdio.h>
#include <string.h>

#include "driver/uart.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_now.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "iris_qr_frame.h"
#include "nvs.h"
#include "nvs_flash.h"

static const char *TAG = "IQR_CAM";
static iqr_keys_t keys;
static uint8_t s3_mac[6], own_mac[6];
static uint32_t counter;
static uint8_t channel = 1;
static nvs_handle_t store;
static SemaphoreHandle_t sent;
static volatile bool sent_ok;

static void on_sent(const esp_now_send_info_t *info, esp_now_send_status_t status)
{
    (void)info;
    sent_ok = status == ESP_NOW_SEND_SUCCESS;
    xSemaphoreGive(sent);
}

static bool send_on(uint8_t ch, const iqr_frame_t *frame)
{
    if (esp_wifi_set_channel(ch, WIFI_SECOND_CHAN_NONE) != ESP_OK) return false;
    xSemaphoreTake(sent, 0);
    for (int attempt = 0; attempt < 3; ++attempt) {          // MAC-level ACK = the S3 heard it
        if (esp_now_send(s3_mac, (const uint8_t *)frame, sizeof *frame) != ESP_OK) return false;
        if (xSemaphoreTake(sent, pdMS_TO_TICKS(100)) == pdTRUE && sent_ok) return true;
    }
    return false;
}

// Returns true when the S3 acknowledged the frame. The S3 itself decides whether it is authentic and fresh.
bool iqr_cam_send(enum iqr_kind kind, const void *qr, size_t qr_bytes)
{
    const int64_t t0 = esp_timer_get_time();
    const uint32_t next = counter + 1;
    if (nvs_set_blob(store, "ctr", &next, sizeof next) != ESP_OK || nvs_commit(store) != ESP_OK) {
        ESP_LOGE(TAG, "IQR_CAM counter store failed: not sent");
        return false;
    }
    counter = next;
    iqr_frame_t frame;
    iqr_build(&keys, kind, counter, qr, qr_bytes, own_mac, s3_mac, &frame);
    int tries = 1;
    bool ok = send_on(channel, &frame);
    for (uint8_t ch = 1; !ok && ch <= 13; ++ch) {
        if (ch == channel) continue;
        ++tries;
        if (send_on(ch, &frame)) {
            ok = true;
            channel = ch;
            nvs_set_blob(store, "ch", &channel, 1);
            nvs_commit(store);
        }
    }
    iqr_wipe(&frame, sizeof frame);
    ESP_LOGW(TAG, "IQR_CAM sent kind=%s counter=%u channel=%u ok=%d channels_tried=%d ms=%d",
             kind == IQR_VERIFY ? "verify" : kind == IQR_ENROLL ? "enroll" : "ping", (unsigned)counter, channel, ok, tries,
             (int)((esp_timer_get_time() - t0) / 1000));
    return ok;
}

static bool load_keys(void)
{
    esp_err_t rc = nvs_flash_init();
    if (rc != ESP_OK) {                     // never erase: that would lose the link key
        ESP_LOGE(TAG, "IQR_CAM nvs init failed 0x%x (flash cam_nvs.bin from qr_link_kit.py)", rc);
        return false;
    }
    if (nvs_open("iris_qr", NVS_READWRITE, &store) != ESP_OK) return false;
    uint8_t link[IQR_LINK_BYTES];
    size_t n = sizeof link, m = sizeof s3_mac, c = sizeof counter, h = 1;
    bool ok = nvs_get_blob(store, "link", link, &n) == ESP_OK && n == sizeof link &&
              nvs_get_blob(store, "peer", s3_mac, &m) == ESP_OK && m == sizeof s3_mac;
    if (ok) iqr_derive(link, &keys);
    iqr_wipe(link, sizeof link);
    if (nvs_get_blob(store, "ctr", &counter, &c) != ESP_OK || c != sizeof counter) counter = 0;
    if (nvs_get_blob(store, "ch", &channel, &h) != ESP_OK || channel < 1 || channel > 13) channel = 1;
    return ok;
}

void app_main(void)
{
    if (!load_keys()) {
        ESP_LOGE(TAG, "IQR_CAM no link key in NVS iris_qr: halted");
        return;
    }
    sent = xSemaphoreCreateBinary();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));     // not connected to any network
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_read_mac(own_mac, ESP_MAC_WIFI_STA));
    ESP_ERROR_CHECK(esp_now_init());
    ESP_ERROR_CHECK(esp_now_register_send_cb(on_sent));
    ESP_ERROR_CHECK(esp_now_set_pmk(keys.pmk));
    esp_now_peer_info_t peer = {0};
    memcpy(peer.peer_addr, s3_mac, 6);
    memcpy(peer.lmk, keys.lmk, sizeof peer.lmk);
    peer.channel = 0;
    peer.ifidx = WIFI_IF_STA;
    peer.encrypt = true;
    ESP_ERROR_CHECK(esp_now_add_peer(&peer));
    iqr_wipe(&peer, sizeof peer);
    iqr_wipe(keys.pmk, sizeof keys.pmk);
    iqr_wipe(keys.lmk, sizeof keys.lmk);

    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, 256, 0, 0, NULL, 0));
    ESP_LOGW(TAG, "IQR_CAM ready channel=%u counter=%u (send: qr <content> | ping)", channel, (unsigned)counter);
    char line[112];
    size_t len = 0;
    bool overflow = false;
    for (;;) {
        char ch;
        if (uart_read_bytes(UART_NUM_0, &ch, 1, portMAX_DELAY) != 1 || ch == '\r') continue;
        if (ch != '\n') {
            if (len < sizeof line - 1) line[len++] = ch;
            else overflow = true;
            continue;
        }
        line[len] = '\0';
        if (!overflow && !strcmp(line, "ping")) {
            iqr_cam_send(IQR_PING, "ping", 4);
        } else if (!overflow && len > 3 && !strncmp(line, "qr ", 3)) {
            const char *qr = line + 3;
            const bool enroll = strcasecmp(qr, "enroll") == 0;
            iqr_cam_send(enroll ? IQR_ENROLL : IQR_VERIFY, qr, len - 3);
        }
        memset(line, 0, sizeof line);
        len = 0;
        overflow = false;
    }
}
