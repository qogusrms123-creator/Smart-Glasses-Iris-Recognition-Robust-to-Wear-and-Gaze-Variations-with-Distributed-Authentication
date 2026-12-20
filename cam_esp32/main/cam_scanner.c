// ESP32-CAM QR scanner for the payment demo (pay_demo/README.md).
//
// IQS_WIRELESS_DEMO (default 0 = strict): the two wireless conveniences below, "auto" mode and the hotspot
// view, exist only in a build made with IQS_WIRELESS_DEMO=1 in the environment (CMakeLists.txt). The strict
// build sends to the glasses only after the USB host armed it, never joins a hotspot, never opens a
// socket, and refuses "auto 1" and "wifi_set". Hotspot settings left in NVS are ignored.
//
// Camera (OV2640, grayscale) -> quirc -> one line per detection on USB serial, plus a small JPEG
// preview of what the camera sees, so the demo page can show the live view next to the QR code.
// When the page arms it ("arm 1"), the next decoded QR code is sent ONCE to the glasses' ESP32-S3
// as an authenticated ESP-NOW frame (same link, frame and counter rules as ../cam_sender), then
// the scanner disarms itself. Unarmed, nothing leaves the board over the air.
// Wireless (battery, no USB host): "auto" mode, on at boot. Only a payment QR "IRISPAY-" + 8 chars
// triggers, each token at most once (last 16 remembered), never an enrollment, with the same 15 s
// cooldown. The USB bridge turns it off ("auto 0", repeated every 3 s) and arms per order instead;
// 10 s without any line from the host (USB unplugged, battery kept it running) switches back to
// auto, disarmed, preview off. The live preview is off at boot (saves power on battery).
// Hotspot view (optional, "wifi_set" over USB from cam_wifi.py): the CAM also joins the phone
// hotspot the glasses use, so the Mac on the same hotspot can see the camera without USB:
//   - every 2 s a UDP broadcast to port 45454: "IRISCAM1 <ip> <uptime_ms> <hmac>",
//   - GET /snap?n=<nonce>&m=<hmac> returns the latest preview JPEG (X-Det / X-Stat headers).
// hmac = first 16 bytes of HMAC-SHA256(view key, message), hex; for /snap the message is
// "snap <nonce>" and the nonce must grow (no replay). The 16-byte view key is made on the board
// and handed to the Mac once over USB. ESP-NOW then sends on the hotspot's channel only.
//
// UART0: boot log at 115200, then the app switches to 921600.
//   out, text:   "IQS {json}\n"   hello / stat / det / send / cfg / err
//   out, binary: A5 5A 'I' 'V' | u32 len | u16 w | u16 h | u32 frame | u32 crc32(jpeg) | jpeg[len]
//   in, lines:   arm 0|1 | auto 0|1 | res qvga|hvga|vga|svga|xga | set <name> <int> | preview <ms> <quality> (ms 0 = off)
//                status | qr <content> | ping | ctr_min <n> (counter only moves forward)
//                wifi_set <ssid>TAB<password> | wifi_clear   (from cam_wifi.py only; the board restarts)
// Keys: NVS namespace iris_qr (link 32 B, peer = S3 MAC) from provision/qr_link_kit.py. Without them
// the scanner still runs (scan only, "link":0) and refuses "arm".
#include <stddef.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#include "driver/uart.h"
#include "esp_http_server.h"
#include "esp_random.h"
#include "esp_system.h"
#include "lwip/sockets.h"
#include "mbedtls/md.h"
#include "esp_camera.h"
#include "esp_event.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_now.h"
#include "esp_psram.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "img_converters.h"
#include "iris_qr_frame.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "quirc.h"

#ifndef IQS_WIRELESS_DEMO
#define IQS_WIRELESS_DEMO 0
#endif

#define LINK_BAUD 921600
#define CMD_BYTES 120
#define SEND_COOLDOWN_US (15 * 1000 * 1000)   // one iris request takes ~13 s; never queue a second one
#define QR_TO_IRIS_DELAY_MS 1000              // after a QR read, wait 1 s so the wearer can look ahead before capture

// ---------- serial output ----------
static SemaphoreHandle_t out_mu;

static void emit(const char *fmt, ...)
{
    static char line[1536];
    xSemaphoreTake(out_mu, portMAX_DELAY);
    memcpy(line, "IQS ", 4);
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(line + 4, sizeof line - 6, fmt, ap);
    va_end(ap);
    if (n < 0) n = 0;
    if (n > (int)sizeof line - 6) n = sizeof line - 6;
    line[4 + n] = '\n';
    uart_write_bytes(UART_NUM_0, line, 5 + n);
    xSemaphoreGive(out_mu);
}

// JSON string (quoted). Bytes outside printable ASCII become \u00XX.
static int json_str(char *o, size_t cap, const uint8_t *s, size_t n)
{
    size_t k = 0;
    if (cap < 3) return 0;
    o[k++] = '"';
    for (size_t i = 0; i < n && k + 8 < cap; ++i) {
        const uint8_t c = s[i];
        if (c == '"' || c == '\\') { o[k++] = '\\'; o[k++] = (char)c; }
        else if (c < 0x20 || c >= 0x7f) k += snprintf(o + k, cap - k, "\\u%04x", c);
        else o[k++] = (char)c;
    }
    o[k++] = '"';
    o[k] = 0;
    return (int)k;
}

static uint32_t crc_table[256];
static void crc_init(void)
{
    for (uint32_t i = 0; i < 256; ++i) {
        uint32_t c = i;
        for (int k = 0; k < 8; ++k) c = (c & 1) ? 0xEDB88320u ^ (c >> 1) : c >> 1;
        crc_table[i] = c;
    }
}
static uint32_t crc32_buf(const uint8_t *p, size_t n)
{
    uint32_t c = 0xFFFFFFFFu;
    while (n--) c = crc_table[(c ^ *p++) & 0xFF] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

// ---------- hotspot view state ----------
#define BEACON_PORT 45454
static uint8_t vkey[16];
static char wssid[33], wpass[64];
static bool view_cfg;                        // hotspot credentials and view key present in NVS
static volatile bool sta_up;
static char sta_ip[16];
static esp_timer_handle_t reconnect_timer;
static httpd_handle_t httpd;
static SemaphoreHandle_t snap_mu;
static uint8_t *snap_jpg;                    // PSRAM copy of the latest preview
static size_t snap_len;
static int snap_w, snap_h;
static uint32_t snap_frame;
static char snap_det[1440], snap_stat[320];
static int64_t snap_det_us;
static volatile int64_t view_until_us;      // a viewer asked recently: keep making snapshots
static uint64_t last_nonce;

static void hmac16(const void *msg, size_t n, uint8_t out[16])
{
    uint8_t full[32];
    mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), vkey, sizeof vkey, msg, n, full);
    memcpy(out, full, 16);
}

static void to_hex(const uint8_t *b, size_t n, char *o)
{
    static const char d[] = "0123456789abcdef";
    for (size_t i = 0; i < n; ++i) { o[2 * i] = d[b[i] >> 4]; o[2 * i + 1] = d[b[i] & 15]; }
    o[2 * n] = 0;
}

// ---------- ESP-NOW link (as cam_sender.c) ----------
static iqr_keys_t keys;
static uint8_t s3_mac[6], own_mac[6];
static uint32_t counter;
static uint8_t channel = 1;
static nvs_handle_t store;
static SemaphoreHandle_t sent;
static volatile bool sent_ok;
static bool link_ok;

static void on_sent(const esp_now_send_info_t *info, esp_now_send_status_t status)
{
    (void)info;
    sent_ok = status == ESP_NOW_SEND_SUCCESS;
    xSemaphoreGive(sent);
}

static bool send_on(uint8_t ch, const iqr_frame_t *frame)
{
    // On the hotspot the radio stays on the AP's channel (the glasses' too); no channel change.
    if (!sta_up && esp_wifi_set_channel(ch, WIFI_SECOND_CHAN_NONE) != ESP_OK) return false;
    xSemaphoreTake(sent, 0);
    for (int attempt = 0; attempt < 3; ++attempt) {
        if (esp_now_send(s3_mac, (const uint8_t *)frame, sizeof *frame) != ESP_OK) return false;
        if (xSemaphoreTake(sent, pdMS_TO_TICKS(100)) == pdTRUE && sent_ok) return true;
    }
    return false;
}

static bool iqr_cam_send(enum iqr_kind kind, const void *qr, size_t qr_bytes)
{
    const int64_t t0 = esp_timer_get_time();
    const uint32_t next = counter + 1;
    if (nvs_set_blob(store, "ctr", &next, sizeof next) != ESP_OK || nvs_commit(store) != ESP_OK) {
        emit("{\"t\":\"send\",\"ok\":0,\"err\":\"counter_store\"}");
        return false;
    }
    counter = next;
    iqr_frame_t frame;
    iqr_build(&keys, kind, counter, qr, qr_bytes, own_mac, s3_mac, &frame);
    int tries = 1;
    if (sta_up) {
        uint8_t pri;
        wifi_second_chan_t sec;
        if (esp_wifi_get_channel(&pri, &sec) == ESP_OK) channel = pri;
    }
    bool ok = send_on(channel, &frame);
    for (uint8_t ch = 1; !ok && !sta_up && ch <= 13; ++ch) {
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
    emit("{\"t\":\"send\",\"ok\":%d,\"kind\":\"%s\",\"counter\":%u,\"channel\":%u,\"tries\":%d,\"ms\":%d}", ok,
         kind == IQR_VERIFY ? "verify" : kind == IQR_ENROLL ? "enroll" : "ping", (unsigned)counter, channel, tries,
         (int)((esp_timer_get_time() - t0) / 1000));
    return ok;
}

static bool load_keys(void)
{
    esp_err_t rc = nvs_flash_init();
    if (rc != ESP_OK) return false;                 // never erase: that would lose the link key
    if (nvs_open("iris_qr", NVS_READWRITE, &store) != ESP_OK) return false;
    uint8_t link[IQR_LINK_BYTES];
    size_t n = sizeof link, m = sizeof s3_mac, c = sizeof counter, h = 1;
    bool ok = nvs_get_blob(store, "link", link, &n) == ESP_OK && n == sizeof link &&
              nvs_get_blob(store, "peer", s3_mac, &m) == ESP_OK && m == sizeof s3_mac;
    if (ok) iqr_derive(link, &keys);
    iqr_wipe(link, sizeof link);
    if (nvs_get_blob(store, "ctr", &counter, &c) != ESP_OK || c != sizeof counter) counter = 0;
    if (nvs_get_blob(store, "ch", &channel, &h) != ESP_OK || channel < 1 || channel > 13) channel = 1;
    size_t ls = sizeof wssid, lp = sizeof wpass, lk = sizeof vkey;
    view_cfg = IQS_WIRELESS_DEMO && nvs_get_str(store, "wssid", wssid, &ls) == ESP_OK &&
               nvs_get_str(store, "wpass", wpass, &lp) == ESP_OK && nvs_get_blob(store, "vkey", vkey, &lk) == ESP_OK &&
               lk == sizeof vkey;
    if (!view_cfg) iqr_wipe(wpass, sizeof wpass);
    return ok;
}

static void wifi_evt(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        sta_up = false;
        esp_timer_start_once(reconnect_timer, 10 * 1000 * 1000);   // not at once: a scan hops channels
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        const ip_event_got_ip_t *e = data;
        esp_ip4addr_ntoa(&e->ip_info.ip, sta_ip, sizeof sta_ip);
        uint8_t pri;
        wifi_second_chan_t sec;
        if (esp_wifi_get_channel(&pri, &sec) == ESP_OK) channel = pri;
        sta_up = true;
        emit("{\"t\":\"wifi\",\"up\":1,\"ip\":\"%s\",\"ch\":%u}", sta_ip, channel);
    }
}

static void reconnect_cb(void *arg)
{
    (void)arg;
    esp_wifi_connect();
}

static esp_err_t snap_get(httpd_req_t *req)
{
    char q[100], n[24], m[40], msg[40], mine[33];
    uint8_t mac[16];
    bool ok = httpd_req_get_url_query_str(req, q, sizeof q) == ESP_OK &&
              httpd_query_key_value(q, "n", n, sizeof n) == ESP_OK && httpd_query_key_value(q, "m", m, sizeof m) == ESP_OK &&
              strlen(m) == 32;
    uint64_t nonce = 0;
    if (ok) {
        nonce = strtoull(n, NULL, 10);
        hmac16(msg, (size_t)snprintf(msg, sizeof msg, "snap %s", n), mac);
        to_hex(mac, sizeof mac, mine);
        unsigned char diff = 0;
        for (int i = 0; i < 32; ++i) diff |= (unsigned char)(mine[i] ^ m[i]);
        ok = diff == 0 && nonce > last_nonce;
    }
    if (!ok) {
        httpd_resp_set_status(req, "403 Forbidden");
        return httpd_resp_send(req, NULL, 0);
    }
    last_nonce = nonce;
    view_until_us = esp_timer_get_time() + 3 * 1000 * 1000;
    char det[1440], stat[320], size[48];
    uint8_t *jpg = NULL;
    size_t len = 0;
    xSemaphoreTake(snap_mu, portMAX_DELAY);
    if (snap_jpg && (jpg = heap_caps_malloc(snap_len, MALLOC_CAP_SPIRAM)) != NULL) {
        memcpy(jpg, snap_jpg, snap_len);
        len = snap_len;
    }
    snprintf(size, sizeof size, "%d %d %u", snap_w, snap_h, (unsigned)snap_frame);
    snprintf(det, sizeof det, "%s", esp_timer_get_time() - snap_det_us < 400 * 1000 ? snap_det : "");
    snprintf(stat, sizeof stat, "%s", snap_stat);
    xSemaphoreGive(snap_mu);
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    httpd_resp_set_hdr(req, "X-Size", size);
    if (det[0]) httpd_resp_set_hdr(req, "X-Det", det);
    if (stat[0]) httpd_resp_set_hdr(req, "X-Stat", stat);
    if (!jpg) {
        httpd_resp_set_status(req, "204 No Content");
        return httpd_resp_send(req, NULL, 0);
    }
    httpd_resp_set_type(req, "image/jpeg");
    const esp_err_t rc = httpd_resp_send(req, (const char *)jpg, len);
    free(jpg);
    return rc;
}

static void beacon_task(void *arg)
{
    (void)arg;
    const int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    const int yes = 1;
    setsockopt(sock, SOL_SOCKET, SO_BROADCAST, &yes, sizeof yes);
    struct sockaddr_in to = {.sin_family = AF_INET, .sin_port = htons(BEACON_PORT), .sin_addr.s_addr = htonl(INADDR_BROADCAST)};
    char msg[96], hex[33];
    uint8_t mac[16];
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(2000));
        if (!sta_up || sock < 0) continue;
        int n = snprintf(msg, sizeof msg, "IRISCAM1 %s %llu", sta_ip, (unsigned long long)(esp_timer_get_time() / 1000));
        hmac16(msg, (size_t)n, mac);
        to_hex(mac, sizeof mac, hex);
        n += snprintf(msg + n, sizeof msg - n, " %s", hex);
        sendto(sock, msg, (size_t)n, 0, (struct sockaddr *)&to, sizeof to);
    }
}

// Signed event to the Mac over the hotspot, so the pay page can follow the CAM without USB:
// "IRISEVT1 <boot> <seq> <payload> <hmac16>". boot is random per power-up and seq grows, so the bridge
// drops replays; the HMAC is under the view key, so nobody else on the hotspot can fake a QR read.
// Sent twice (UDP broadcast can drop one); the bridge ignores the duplicate seq.
static uint32_t evt_boot, evt_seq;
static int evt_sock = -1;
static void net_event(const char *fmt, ...)
{
    if (!sta_up) return;
    if (evt_sock < 0) {
        evt_sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
        if (evt_sock < 0) return;
        const int yes = 1;
        setsockopt(evt_sock, SOL_SOCKET, SO_BROADCAST, &yes, sizeof yes);
        evt_boot = esp_random();
    }
    char msg[200], hex[33];
    uint8_t mac[16];
    int n = snprintf(msg, sizeof msg, "IRISEVT1 %08lx %lu ", (unsigned long)evt_boot, (unsigned long)++evt_seq);
    va_list ap;
    va_start(ap, fmt);
    n += vsnprintf(msg + n, sizeof msg - n - 40, fmt, ap);
    va_end(ap);
    if (n <= 0 || n >= (int)sizeof msg - 40) return;
    hmac16(msg, (size_t)n, mac);
    to_hex(mac, sizeof mac, hex);
    n += snprintf(msg + n, sizeof msg - n, " %s", hex);
    struct sockaddr_in to = {.sin_family = AF_INET, .sin_port = htons(BEACON_PORT), .sin_addr.s_addr = htonl(INADDR_BROADCAST)};
    for (int i = 0; i < 2; ++i) sendto(evt_sock, msg, (size_t)n, 0, (struct sockaddr *)&to, sizeof to);
}

static void view_start(void)
{
    snap_mu = xSemaphoreCreateMutex();
    const esp_timer_create_args_t ta = {.callback = reconnect_cb, .name = "wifi_retry"};
    esp_timer_create(&ta, &reconnect_timer);
    esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED, wifi_evt, NULL);
    esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_evt, NULL);
    wifi_config_t wc = {0};
    memcpy(wc.sta.ssid, wssid, strlen(wssid));
    memcpy(wc.sta.password, wpass, strlen(wpass));
    wc.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;
    esp_wifi_set_config(WIFI_IF_STA, &wc);
    memset(&wc, 0, sizeof wc);
    memset(wpass, 0, sizeof wpass);
    httpd_config_t hc = HTTPD_DEFAULT_CONFIG();
    hc.stack_size = 8192;
    hc.max_open_sockets = 3;
    hc.lru_purge_enable = true;
    hc.core_id = 0;
    if (httpd_start(&httpd, &hc) == ESP_OK) {
        const httpd_uri_t u = {.uri = "/snap", .method = HTTP_GET, .handler = snap_get};
        httpd_register_uri_handler(httpd, &u);
    }
    xTaskCreatePinnedToCore(beacon_task, "iqs_beacon", 3072, NULL, 3, NULL, 0);
}

static void link_start(void)
{
    sent = xSemaphoreCreateBinary();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    if (view_cfg) esp_netif_create_default_wifi_sta();
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));     // on the hotspot only with view_cfg
    if (view_cfg) view_start();
    ESP_ERROR_CHECK(esp_wifi_start());
    if (view_cfg) esp_wifi_connect();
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
}

// ---------- camera ----------
static const struct { const char *name; framesize_t fs; int w, h; } RES[] = {
    {"qvga", FRAMESIZE_QVGA, 320, 240}, {"hvga", FRAMESIZE_HVGA, 480, 320}, {"vga", FRAMESIZE_VGA, 640, 480},
    {"svga", FRAMESIZE_SVGA, 800, 600}, {"xga", FRAMESIZE_XGA, 1024, 768},
};
#define RES_COUNT (sizeof RES / sizeof RES[0])

typedef int (*setter_t)(sensor_t *, int);
static const struct { const char *name; size_t off; int lo, hi; } SETS[] = {
    {"contrast", offsetof(sensor_t, set_contrast), -2, 2},
    {"brightness", offsetof(sensor_t, set_brightness), -2, 2},
    {"ae_level", offsetof(sensor_t, set_ae_level), -2, 2},
    {"aec", offsetof(sensor_t, set_exposure_ctrl), 0, 1},
    {"aec2", offsetof(sensor_t, set_aec2), 0, 1},
    {"aec_value", offsetof(sensor_t, set_aec_value), 0, 1200},
    {"agc", offsetof(sensor_t, set_gain_ctrl), 0, 1},
    {"agc_gain", offsetof(sensor_t, set_agc_gain), 0, 30},
    {"gainceiling", offsetof(sensor_t, set_gainceiling), 0, 6},
    {"hmirror", offsetof(sensor_t, set_hmirror), 0, 1},
    {"vflip", offsetof(sensor_t, set_vflip), 0, 1},
    {"sharpness", offsetof(sensor_t, set_sharpness), -2, 2},
    {"denoise", offsetof(sensor_t, set_denoise), 0, 8},
    {"lenc", offsetof(sensor_t, set_lenc), 0, 1},
    {"raw_gma", offsetof(sensor_t, set_raw_gma), 0, 1},
    {"bpc", offsetof(sensor_t, set_bpc), 0, 1},
    {"wpc", offsetof(sensor_t, set_wpc), 0, 1},
    {"dcw", offsetof(sensor_t, set_dcw), 0, 1},
};
#define SET_COUNT (sizeof SETS / sizeof SETS[0])
#define UNSET (-1000)
static int set_val[SET_COUNT];

static int cur_res = -1;
static struct quirc *qr;
static uint8_t *prev_buf;                    // downscaled preview (PSRAM)
static int preview_ms = 0, preview_q = 30;  // 0 = no preview until the bridge asks for one
static bool armed;
static bool auto_mode = IQS_WIRELESS_DEMO;   // demo: wireless default (the bridge sends "auto 0"); strict: never
static int64_t last_host_us;                 // last command line from the USB host
#define HOST_GONE_US (10 * 1000 * 1000)
#define PAY_PREFIX "IRISPAY-"
#define PAY_LEN 16
static char paid[16][PAY_LEN + 1];           // tokens already sent in auto mode
static int paid_next;

static bool pay_token(const uint8_t *t, int n)
{
    if (n != PAY_LEN || memcmp(t, PAY_PREFIX, 8)) return false;
    for (int i = 8; i < n; ++i)
        if (!((t[i] >= 'A' && t[i] <= 'Z') || (t[i] >= '0' && t[i] <= '9'))) return false;
    return true;
}

static bool token_used(const uint8_t *t)
{
    for (int i = 0; i < 16; ++i)
        if (!memcmp(paid[i], t, PAY_LEN)) return true;
    return false;
}
static int64_t last_send_us = -SEND_COOLDOWN_US;

static void apply_sets(void)
{
    sensor_t *s = esp_camera_sensor_get();
    if (!s) return;
    for (size_t i = 0; i < SET_COUNT; ++i) {
        if (set_val[i] == UNSET) continue;
        setter_t f = *(setter_t *)((char *)s + SETS[i].off);
        if (f) f(s, set_val[i]);
    }
}

static bool cam_start(int idx)
{
    if (cur_res >= 0) esp_camera_deinit();
    cur_res = -1;
    camera_config_t c = {
        .pin_pwdn = 32, .pin_reset = -1, .pin_xclk = 0, .pin_sccb_sda = 26, .pin_sccb_scl = 27,
        .pin_d7 = 35, .pin_d6 = 34, .pin_d5 = 39, .pin_d4 = 36, .pin_d3 = 21, .pin_d2 = 19, .pin_d1 = 18, .pin_d0 = 5,
        .pin_vsync = 25, .pin_href = 23, .pin_pclk = 22,
        .xclk_freq_hz = 20000000, .ledc_timer = LEDC_TIMER_0, .ledc_channel = LEDC_CHANNEL_0,
        .pixel_format = PIXFORMAT_GRAYSCALE, .frame_size = RES[idx].fs, .jpeg_quality = 12,
        .fb_count = 2, .fb_location = CAMERA_FB_IN_PSRAM, .grab_mode = CAMERA_GRAB_LATEST,
    };
    esp_err_t e = esp_camera_init(&c);
    if (e != ESP_OK) {
        emit("{\"t\":\"err\",\"what\":\"camera_init\",\"res\":\"%s\",\"code\":%d}", RES[idx].name, e);
        return false;
    }
    if (quirc_resize(qr, RES[idx].w, RES[idx].h) < 0) {
        emit("{\"t\":\"err\",\"what\":\"quirc_resize\",\"res\":\"%s\"}", RES[idx].name);
        esp_camera_deinit();
        return false;
    }
    cur_res = idx;
    apply_sets();
    return true;
}

static void emit_cfg(void)
{
    char sets[512];
    int k = 0;
    for (size_t i = 0; i < SET_COUNT && k < (int)sizeof sets - 40; ++i)
        if (set_val[i] != UNSET) k += snprintf(sets + k, sizeof sets - k, "%s\"%s\":%d", k ? "," : "", SETS[i].name, set_val[i]);
    sets[k] = 0;
    emit("{\"t\":\"cfg\",\"res\":\"%s\",\"w\":%d,\"h\":%d,\"armed\":%d,\"auto\":%d,\"link\":%d,\"counter\":%u,"
         "\"preview_ms\":%d,\"preview_q\":%d,\"set\":{%s}}",
         cur_res >= 0 ? RES[cur_res].name : "none", cur_res >= 0 ? RES[cur_res].w : 0, cur_res >= 0 ? RES[cur_res].h : 0,
         armed, auto_mode && link_ok, link_ok, (unsigned)counter, preview_ms, preview_q, sets);
}

// ---------- commands ----------
static QueueHandle_t cmdq;

static void reader_task(void *arg)
{
    (void)arg;
    char line[CMD_BYTES];
    size_t len = 0;
    bool overflow = false;
    for (;;) {
        uint8_t ch;
        if (uart_read_bytes(UART_NUM_0, &ch, 1, portMAX_DELAY) != 1 || ch == '\r') continue;
        if (ch != '\n') {
            if (len < sizeof line - 1) line[len++] = (char)ch;
            else overflow = true;
            continue;
        }
        line[len] = 0;
        if (!overflow && len) xQueueSend(cmdq, line, 0);
        memset(line, 0, sizeof line);
        len = 0;
        overflow = false;
    }
}

static void run_command(char *line)
{
    last_host_us = esp_timer_get_time();
    if (!strncmp(line, "arm ", 4)) {
        const bool want = atoi(line + 4) != 0;
        if (want && !link_ok) emit("{\"t\":\"err\",\"what\":\"arm\",\"why\":\"no_link_key\"}");
        else armed = want;
        emit_cfg();
    } else if (!strncmp(line, "wifi_set ", 9) && !IQS_WIRELESS_DEMO) {
        emit("{\"t\":\"wifi\",\"ok\":0,\"why\":\"strict build: no hotspot\"}");
    } else if (!strncmp(line, "wifi_set ", 9)) {
        char *ssid = line + 9, *tab = strchr(ssid, '\t');
        const size_t ls = tab ? (size_t)(tab - ssid) : 0, lp = tab ? strlen(tab + 1) : 0;
        if (!tab || ls < 1 || ls > 32 || lp < 8 || lp > 63 || !link_ok) {
            emit("{\"t\":\"wifi\",\"set\":0,\"why\":\"%s\"}", !link_ok ? "no_link" : "format");
        } else {
            *tab = 0;
            uint8_t k[16];
            size_t lk = sizeof k;
            if (nvs_get_blob(store, "vkey", k, &lk) != ESP_OK || lk != sizeof k) esp_fill_random(k, sizeof k);
            esp_err_t e = nvs_set_str(store, "wssid", ssid);
            const char *step = "wssid";
            if (e == ESP_OK) { step = "wpass"; e = nvs_set_str(store, "wpass", tab + 1); }
            if (e == ESP_OK) { step = "vkey"; e = nvs_set_blob(store, "vkey", k, sizeof k); }
            if (e == ESP_OK) { step = "commit"; e = nvs_commit(store); }
            const bool ok = e == ESP_OK;
            char kh[33];
            to_hex(k, sizeof k, kh);
            memset(k, 0, sizeof k);
            if (ok) emit("{\"t\":\"wifi\",\"set\":1,\"vkey\":\"%s\"}", kh);
            else emit("{\"t\":\"wifi\",\"set\":0,\"why\":\"%s 0x%x\"}", step, (unsigned)e);
            memset(kh, 0, sizeof kh);
            memset(line, 0, CMD_BYTES);
            if (ok) { vTaskDelay(pdMS_TO_TICKS(300)); esp_restart(); }
        }
        memset(line, 0, CMD_BYTES);
    } else if (!strcmp(line, "wifi_clear")) {
        nvs_erase_key(store, "wssid");
        nvs_erase_key(store, "wpass");
        nvs_erase_key(store, "vkey");
        nvs_commit(store);
        emit("{\"t\":\"wifi\",\"cleared\":1}");
        vTaskDelay(pdMS_TO_TICKS(300));
        esp_restart();
    } else if (!strncmp(line, "auto ", 5)) {
        if (!IQS_WIRELESS_DEMO && atoi(line + 5) != 0) emit("{\"t\":\"err\",\"what\":\"auto\",\"why\":\"strict build\"}");
        else auto_mode = atoi(line + 5) != 0;
        emit_cfg();
    } else if (!strncmp(line, "res ", 4)) {
        for (size_t i = 0; i < RES_COUNT; ++i) {
            if (strcmp(line + 4, RES[i].name)) continue;
            const int old = cur_res;
            if (!cam_start((int)i) && old >= 0) cam_start(old);
        }
        emit_cfg();
    } else if (!strncmp(line, "set ", 4)) {
        char name[24];
        int v;
        if (sscanf(line + 4, "%23s %d", name, &v) == 2) {
            for (size_t i = 0; i < SET_COUNT; ++i) {
                if (strcmp(name, SETS[i].name)) continue;
                if (v < SETS[i].lo) v = SETS[i].lo;
                if (v > SETS[i].hi) v = SETS[i].hi;
                set_val[i] = v;
                apply_sets();
            }
        }
        emit_cfg();
    } else if (!strncmp(line, "preview ", 8)) {
        int ms, q;
        if (sscanf(line + 8, "%d %d", &ms, &q) == 2) {
            preview_ms = ms <= 0 ? 0 : ms < 40 ? 40 : ms > 5000 ? 5000 : ms;
            preview_q = q < 5 ? 5 : q > 80 ? 80 : q;
        }
        emit_cfg();
    } else if (!strncmp(line, "ctr_min ", 8)) {
        // Lets the camera catch up with the glasses' last counter (e.g. after re-flashing cam_nvs.bin).
        // Forward only, so it can never make an old frame valid again.
        const unsigned long want = strtoul(line + 8, NULL, 10);
        if (link_ok && want > counter && want < 0xFFFFFFF0ul) {
            const uint32_t v = (uint32_t)want;
            if (nvs_set_blob(store, "ctr", &v, sizeof v) == ESP_OK && nvs_commit(store) == ESP_OK) counter = v;
        }
        emit_cfg();
    } else if (!strcmp(line, "status")) {
        emit_cfg();
    } else if (!strcmp(line, "ping")) {
        if (link_ok) iqr_cam_send(IQR_PING, "ping", 4);
        else emit("{\"t\":\"err\",\"what\":\"ping\",\"why\":\"no_link_key\"}");
    } else if (!strncmp(line, "qr ", 3) && line[3]) {
        if (!link_ok) emit("{\"t\":\"err\",\"what\":\"qr\",\"why\":\"no_link_key\"}");
        else {
            const char *q = line + 3;
            iqr_cam_send(strcasecmp(q, "enroll") == 0 ? IQR_ENROLL : IQR_VERIFY, q, strlen(q));
            last_send_us = esp_timer_get_time();
        }
    }
}

// ---------- preview ----------
static void send_preview(const uint8_t *src, int w, int h, uint32_t frame_no, bool to_uart, bool to_view)
{
    const int f = (w + 399) / 400;               // keep the preview at most ~400 px wide
    const int pw = w / f, ph = h / f;
    for (int y = 0; y < ph; ++y) {
        uint8_t *o = prev_buf + y * pw;
        for (int x = 0; x < pw; ++x) {
            int sum = 0;
            for (int dy = 0; dy < f; ++dy) {
                const uint8_t *p = src + (y * f + dy) * w + x * f;
                for (int dx = 0; dx < f; ++dx) sum += p[dx];
            }
            o[x] = (uint8_t)(sum / (f * f));
        }
    }
    uint8_t *jpg = NULL;
    size_t jlen = 0;
    if (!fmt2jpg(prev_buf, (size_t)pw * ph, pw, ph, PIXFORMAT_GRAYSCALE, preview_q, &jpg, &jlen) || !jpg) return;
    if (to_view) {                               // keep a PSRAM copy for /snap (internal RAM is short)
        uint8_t *copy = heap_caps_malloc(jlen, MALLOC_CAP_SPIRAM);
        if (copy) {
            memcpy(copy, jpg, jlen);
            xSemaphoreTake(snap_mu, portMAX_DELAY);
            free(snap_jpg);
            snap_jpg = copy;
            snap_len = jlen;
            snap_w = pw;
            snap_h = ph;
            snap_frame = frame_no;
            xSemaphoreGive(snap_mu);
        }
    }
    size_t room = 0;
    if (to_uart) uart_get_tx_buffer_free_size(UART_NUM_0, &room);
    if (to_uart && room >= jlen + 20) {          // drop the preview rather than stall the scanner
        uint8_t *pkt = heap_caps_malloc(jlen + 20, MALLOC_CAP_SPIRAM);
        if (pkt) {
            const uint32_t crc = crc32_buf(jpg, jlen), len = (uint32_t)jlen;
            const uint16_t w16 = (uint16_t)pw, h16 = (uint16_t)ph;
            pkt[0] = 0xA5; pkt[1] = 0x5A; pkt[2] = 'I'; pkt[3] = 'V';
            memcpy(pkt + 4, &len, 4);
            memcpy(pkt + 8, &w16, 2);
            memcpy(pkt + 10, &h16, 2);
            memcpy(pkt + 12, &frame_no, 4);
            memcpy(pkt + 16, &crc, 4);
            memcpy(pkt + 20, jpg, jlen);
            xSemaphoreTake(out_mu, portMAX_DELAY);
            uart_write_bytes(UART_NUM_0, pkt, jlen + 20);
            xSemaphoreGive(out_mu);
            free(pkt);
        }
    }
    free(jpg);
}

// ---------- scan loop ----------
static void scan_task(void *arg)
{
    (void)arg;
    static struct quirc_code code;
    static struct quirc_data data;
    static uint8_t last_text[QUIRC_MAX_PAYLOAD > 256 ? 256 : QUIRC_MAX_PAYLOAD];
    static char det[1400];
    int last_len = -1;
    int64_t last_seen_us = 0, last_prev_us = 0, last_view_us = 0, win_us = esp_timer_get_time();
    uint32_t frame_no = 0, win_frames = 0, win_ok = 0, win_grids = 0;
    int64_t win_cap = 0, win_dec = 0;
    char cmd[CMD_BYTES];

    for (;;) {
        while (xQueueReceive(cmdq, cmd, 0) == pdTRUE) run_command(cmd);
        if (cur_res < 0) { vTaskDelay(pdMS_TO_TICKS(500)); continue; }
        if (IQS_WIRELESS_DEMO && !auto_mode && esp_timer_get_time() - last_host_us > HOST_GONE_US) {
            auto_mode = true;                  // host gone: back to wireless behaviour
            armed = false;
            preview_ms = 0;
            emit_cfg();
        }

        const int64_t t0 = esp_timer_get_time();
        camera_fb_t *fb = esp_camera_fb_get();
        const int64_t t1 = esp_timer_get_time();
        const int w = RES[cur_res].w, h = RES[cur_res].h;
        if (!fb || fb->format != PIXFORMAT_GRAYSCALE || fb->width != w || fb->height != h || fb->len != (size_t)(w * h)) {
            if (fb) esp_camera_fb_return(fb);
            emit("{\"t\":\"err\",\"what\":\"frame\"}");
            vTaskDelay(pdMS_TO_TICKS(200));
            continue;
        }
        ++frame_no;
        uint8_t *img = quirc_begin(qr, NULL, NULL);
        memcpy(img, fb->buf, fb->len);
        const bool want_prev = preview_ms > 0 && t1 - last_prev_us >= (int64_t)preview_ms * 1000;
        const bool want_view = sta_up && t1 < view_until_us && t1 - last_view_us >= 140 * 1000;
        if (want_prev || want_view) send_preview(fb->buf, w, h, frame_no, want_prev, want_view);
        if (want_prev) last_prev_us = t1;
        if (want_view) last_view_us = t1;
        esp_camera_fb_return(fb);

        const int64_t t2 = esp_timer_get_time();
        quirc_end(qr);
        const int n = quirc_count(qr);
        int k = snprintf(det, sizeof det, "{\"t\":\"det\",\"frame\":%u,\"w\":%d,\"h\":%d,\"n\":%d,\"codes\":[", (unsigned)frame_no, w, h, n);
        const uint8_t *sent_text = NULL;
        int sent_len = 0, ok_count = 0;
        for (int i = 0; i < n && k < (int)sizeof det - 200; ++i) {
            quirc_extract(qr, i, &code);
            quirc_decode_error_t err = quirc_decode(&code, &data);
            if (err != QUIRC_SUCCESS) {
                quirc_flip(&code);
                const quirc_decode_error_t err2 = quirc_decode(&code, &data);
                if (err2 == QUIRC_SUCCESS) err = err2;
            }
            k += snprintf(det + k, sizeof det - k, "%s{\"ok\":%d,\"c\":[%d,%d,%d,%d,%d,%d,%d,%d]", i ? "," : "", err == QUIRC_SUCCESS,
                          code.corners[0].x, code.corners[0].y, code.corners[1].x, code.corners[1].y, code.corners[2].x,
                          code.corners[2].y, code.corners[3].x, code.corners[3].y);
            if (err == QUIRC_SUCCESS) {
                ++ok_count;
                k += snprintf(det + k, sizeof det - k, ",\"ver\":%d,\"ecc\":%d,\"text\":", data.version, data.ecc_level);
                k += json_str(det + k, sizeof det - k - 4, data.payload, data.payload_len > 200 ? 200 : data.payload_len);
                if (!sent_text) { sent_text = data.payload; sent_len = data.payload_len; }
            } else {
                k += snprintf(det + k, sizeof det - k, ",\"err\":\"%s\"", quirc_strerror(err));
            }
            k += snprintf(det + k, sizeof det - k, "}");
        }
        const int64_t t3 = esp_timer_get_time();
        if (n > 0) emit("%s],\"dec_ms\":%d}", det, (int)((t3 - t2) / 1000));
        if (n > 0 && sta_up && t3 < view_until_us) {
            xSemaphoreTake(snap_mu, portMAX_DELAY);
            snprintf(snap_det, sizeof snap_det, "%s],\"dec_ms\":%d}", det, (int)((t3 - t2) / 1000));
            snap_det_us = t3;
            xSemaphoreGive(snap_mu);
        }

        // Arm is one-shot: the first decoded code after "arm 1" goes to the glasses, then disarm.
        if (sent_text && sent_len > 0 && sent_len <= (int)sizeof last_text) {
            const bool same = sent_len == last_len && !memcmp(last_text, sent_text, sent_len);
            const bool fresh = !same || t3 - last_seen_us >= 5 * 1000 * 1000;
            last_seen_us = t3;
            if (!same) { memcpy(last_text, sent_text, sent_len); last_len = sent_len; }
            if (armed && fresh && t3 - last_send_us >= SEND_COOLDOWN_US) {
                armed = false;
                const bool enroll = sent_len == 6 && !strncasecmp((const char *)sent_text, "enroll", 6);
                if (pay_token(sent_text, sent_len)) net_event("qr %.*s", PAY_LEN, (const char *)sent_text);
                vTaskDelay(pdMS_TO_TICKS(QR_TO_IRIS_DELAY_MS));
                const int64_t ts = esp_timer_get_time();
                const bool sok = iqr_cam_send(enroll ? IQR_ENROLL : IQR_VERIFY, sent_text, sent_len);
                net_event("send %d %lu %u %d", sok, (unsigned long)counter, channel, (int)((esp_timer_get_time() - ts) / 1000));
                last_send_us = esp_timer_get_time();
                emit_cfg();
            } else if (auto_mode && link_ok && !armed && pay_token(sent_text, sent_len) && !token_used(sent_text) &&
                       t3 - last_send_us >= SEND_COOLDOWN_US) {
                memcpy(paid[paid_next], sent_text, PAY_LEN);
                paid_next = (paid_next + 1) % 16;
                net_event("qr %.*s", PAY_LEN, (const char *)sent_text);
                vTaskDelay(pdMS_TO_TICKS(QR_TO_IRIS_DELAY_MS));
                const int64_t ts = esp_timer_get_time();
                const bool sok = iqr_cam_send(IQR_VERIFY, sent_text, sent_len);
                net_event("send %d %lu %u %d", sok, (unsigned long)counter, channel, (int)((esp_timer_get_time() - ts) / 1000));
                last_send_us = esp_timer_get_time();
            }
        }

        ++win_frames;
        win_ok += ok_count;
        win_grids += n;
        win_cap += t1 - t0;
        win_dec += t3 - t2;
        if (t3 - win_us >= 1000000) {
            const int64_t span = t3 - win_us;
            emit("{\"t\":\"stat\",\"fps\":%.1f,\"cap_ms\":%d,\"dec_ms\":%d,\"grids\":%u,\"decoded\":%u,\"res\":\"%s\",\"armed\":%d,"
                 "\"heap_int\":%u,\"heap_ps\":%u}",
                 win_frames * 1e6 / span, (int)(win_cap / win_frames / 1000), (int)(win_dec / win_frames / 1000), (unsigned)win_grids,
                 (unsigned)win_ok, RES[cur_res].name, armed, (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
                 (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
            if (sta_up) {
                xSemaphoreTake(snap_mu, portMAX_DELAY);
                snprintf(snap_stat, sizeof snap_stat,
                         "{\"t\":\"stat\",\"fps\":%.1f,\"dec_ms\":%d,\"grids\":%u,\"decoded\":%u,\"res\":\"%s\",\"auto\":%d,"
                         "\"counter\":%u,\"ch\":%u,\"heap_int\":%u}",
                         win_frames * 1e6 / span, (int)(win_dec / win_frames / 1000), (unsigned)win_grids, (unsigned)win_ok,
                         RES[cur_res].name, auto_mode, (unsigned)counter, channel,
                         (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
                xSemaphoreGive(snap_mu);
            }
            win_us = t3;
            win_frames = win_ok = win_grids = 0;
            win_cap = win_dec = 0;
        }
    }
}

void app_main(void)
{
    for (size_t i = 0; i < SET_COUNT; ++i) set_val[i] = UNSET;
    crc_init();
    out_mu = xSemaphoreCreateMutex();
    cmdq = xQueueCreate(8, CMD_BYTES);
    printf("IQS_BOOT cam_scanner: switching UART0 to %d baud\n", LINK_BAUD);
    fflush(stdout);
    vTaskDelay(pdMS_TO_TICKS(50));
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, 1024, 48 * 1024, 0, NULL, 0));
    uart_set_baudrate(UART_NUM_0, LINK_BAUD);

    if (!esp_psram_is_initialized()) {
        for (;;) { emit("{\"t\":\"err\",\"what\":\"psram\"}"); vTaskDelay(pdMS_TO_TICKS(2000)); }
    }
    link_ok = load_keys();
    if (link_ok) link_start();

    qr = quirc_new();
    prev_buf = heap_caps_malloc(400 * 400, MALLOC_CAP_SPIRAM);
    if (!qr || !prev_buf || !cam_start(0)) {      // QVGA by default: read best in the 12-20 screen test
        for (;;) { emit("{\"t\":\"err\",\"what\":\"init\"}"); vTaskDelay(pdMS_TO_TICKS(2000)); }
    }
    emit("{\"t\":\"hello\",\"fw\":\"cam_scanner 1\",\"link\":%d,\"counter\":%u}", link_ok, (unsigned)counter);
    emit_cfg();
    xTaskCreatePinnedToCore(reader_task, "iqs_rx", 3072, NULL, 5, NULL, 0);
    xTaskCreatePinnedToCore(scan_task, "iqs_scan", 40 * 1024, NULL, 4, NULL, 1);
}
