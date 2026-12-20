// ESP-NOW receiver for the ESP32-CAM QR trigger, VIRTUAL-eFUSE REHEARSAL ONLY (QR_TRIGGER_20261219.md).
// The Wi-Fi task only copies a frame from the pinned camera MAC into a 2-slot static queue; the HMAC and
// the counter are checked in the trigger loop. No heap after start, no socket, no server, nothing sent.
#include "sdkconfig.h"
#if !defined(CONFIG_EFUSE_VIRTUAL) || !defined(CONFIG_EFUSE_VIRTUAL_KEEP_IN_FLASH)
#error "iris_qr_espnow.cpp is for the virtual-eFuse rehearsal build only"
#endif
#include "iris_qr_espnow.h"

#include <cstring>
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_now.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "nvs.h"

namespace {
const char *TAG = "IRIS_PRODUCT";
const char PARTITION[] = "iris_secrets";
const char STATE_NS[] = "iris_state";
const char COUNTER_KEY[] = "qr_ctr";

struct Rx {
    iqr_frame_t frame;
};
StaticQueue_t queue_state;
uint8_t queue_storage[2 * sizeof(Rx)];
QueueHandle_t queue;

iqr_keys_t link_keys;
uint8_t cam_mac[6], own_mac[6];
uint32_t last_counter;
bool ready;
unsigned drop_size, drop_src, drop_busy;   // log counters only (benign race)

void on_recv(const esp_now_recv_info_t *info, const uint8_t *data, int len)
{
    // Wi-Fi task: cheap checks and a copy only.
    if (!info || !data || len != static_cast<int>(sizeof(iqr_frame_t))) { ++drop_size; return; }
    if (std::memcmp(info->src_addr, cam_mac, 6) != 0 || !info->des_addr || std::memcmp(info->des_addr, own_mac, 6) != 0) {
        ++drop_src;
        return;
    }
    Rx rx;
    std::memcpy(&rx.frame, data, sizeof rx.frame);
    if (xQueueSend(queue, &rx, 0) != pdTRUE) ++drop_busy;
}

esp_err_t load_counter(uint32_t *value)
{
    nvs_handle_t h;
    esp_err_t rc = nvs_open_from_partition(PARTITION, STATE_NS, NVS_READONLY, &h);
    if (rc == ESP_ERR_NVS_NOT_FOUND) { *value = 0; return ESP_OK; }
    if (rc != ESP_OK) return rc;
    size_t n = sizeof *value;
    rc = nvs_get_blob(h, COUNTER_KEY, value, &n);
    nvs_close(h);
    if (rc == ESP_ERR_NVS_NOT_FOUND) { *value = 0; return ESP_OK; }
    return rc == ESP_OK && n == sizeof *value ? ESP_OK : ESP_FAIL;
}

esp_err_t store_counter(uint32_t value)
{
    nvs_handle_t h;
    esp_err_t rc = nvs_open_from_partition(PARTITION, STATE_NS, NVS_READWRITE, &h);
    if (rc != ESP_OK) return rc;
    rc = nvs_set_blob(h, COUNTER_KEY, &value, sizeof value);
    if (rc == ESP_OK) rc = nvs_commit(h);
    nvs_close(h);
    return rc;
}

const char *kind_name(uint8_t k) { return k == IQR_VERIFY ? "verify" : k == IQR_ENROLL ? "enroll" : "ping"; }
}  // namespace

extern "C" esp_err_t iris_qr_espnow_start(const iris_esp_keys *keys)
{
    const size_t free_before = heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    uint8_t link[IQR_LINK_BYTES];
    size_t link_bytes = sizeof link, peer_bytes = sizeof cam_mac;
    if (iris_esp_secret_read(keys, "qr_link", link, &link_bytes) != ESP_OK || link_bytes != sizeof link ||
        iris_esp_secret_read(keys, "qr_peer", cam_mac, &peer_bytes) != ESP_OK || peer_bytes != sizeof cam_mac) {
        iqr_wipe(link, sizeof link);
        ESP_LOGW(TAG, "IRIS_PRODUCT qr_link absent (kit without qr_link): ESP-NOW trigger off");
        return ESP_ERR_NOT_FOUND;
    }
    esp_err_t rc = load_counter(&last_counter);
    if (rc == ESP_OK) rc = esp_read_mac(own_mac, ESP_MAC_WIFI_STA);
    iqr_derive(link, &link_keys);
    iqr_wipe(link, sizeof link);
    if (rc == ESP_OK) {
        queue = xQueueCreateStatic(2, sizeof(Rx), queue_storage, &queue_state);
        rc = queue ? ESP_OK : ESP_FAIL;
    }
    if (rc == ESP_OK) rc = esp_now_init();
    if (rc == ESP_OK) rc = esp_now_set_pmk(link_keys.pmk);
    if (rc == ESP_OK) rc = esp_now_register_recv_cb(on_recv);
    if (rc == ESP_OK) {
        esp_now_peer_info_t peer{};
        std::memcpy(peer.peer_addr, cam_mac, 6);
        std::memcpy(peer.lmk, link_keys.lmk, sizeof peer.lmk);
        peer.channel = 0;                    // follow the station's (hotspot's) channel
        peer.ifidx = WIFI_IF_STA;
        peer.encrypt = true;
        rc = esp_now_add_peer(&peer);
        iqr_wipe(&peer, sizeof peer);
    }
    // Modem sleep would miss frames between beacons; the trigger must hear the camera at any time.
    if (rc == ESP_OK) rc = esp_wifi_set_ps(WIFI_PS_NONE);
    iqr_wipe(link_keys.pmk, sizeof link_keys.pmk);   // copied into the Wi-Fi driver; only the HMAC key stays here
    iqr_wipe(link_keys.lmk, sizeof link_keys.lmk);
    ready = rc == ESP_OK;
    if (!ready) iqr_wipe(&link_keys, sizeof link_keys);
    ESP_LOGW(TAG, "IRIS_PRODUCT qr_link espnow ready=%d rc=0x%x counter=%u internal_cost=%d", ready,
             static_cast<unsigned>(rc), static_cast<unsigned>(last_counter),
             static_cast<int>(free_before) - static_cast<int>(heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT)));
    return rc;
}

extern "C" void iris_qr_espnow_flush(void)
{
    if (ready) xQueueReset(queue);
}

extern "C" int iris_qr_espnow_poll(enum iqr_kind *kind)
{
    if (!ready) return 0;
    if (drop_size || drop_src || drop_busy) {
        ESP_LOGW(TAG, "IRIS_PRODUCT qr_link dropped size=%u source=%u busy=%u", drop_size, drop_src, drop_busy);
        drop_size = drop_src = drop_busy = 0;
    }
    Rx rx;
    while (xQueueReceive(queue, &rx, 0) == pdTRUE) {
        if (iqr_check(&link_keys, &rx.frame, cam_mac, own_mac) != 0) {
            ESP_LOGW(TAG, "IRIS_PRODUCT qr_link dropped reason=tag");
            continue;
        }
        if (rx.frame.counter <= last_counter) {
            ESP_LOGW(TAG, "IRIS_PRODUCT qr_link dropped reason=replay counter=%u last=%u",
                     static_cast<unsigned>(rx.frame.counter), static_cast<unsigned>(last_counter));
            continue;
        }
        if (store_counter(rx.frame.counter) != ESP_OK) {
            ESP_LOGE(TAG, "IRIS_PRODUCT qr_link dropped reason=counter_store");
            continue;
        }
        last_counter = rx.frame.counter;
        wifi_ap_record_t ap;
        const int channel = esp_wifi_sta_get_ap_info(&ap) == ESP_OK ? ap.primary : -1;
        ESP_LOGW(TAG, "IRIS_PRODUCT qr_link frame kind=%s counter=%u channel=%d", kind_name(rx.frame.kind),
                 static_cast<unsigned>(rx.frame.counter), channel);
        if (rx.frame.kind == IQR_PING) continue;
        *kind = static_cast<enum iqr_kind>(rx.frame.kind);
        std::memset(&rx, 0, sizeof rx);
        return 1;
    }
    return 0;
}
