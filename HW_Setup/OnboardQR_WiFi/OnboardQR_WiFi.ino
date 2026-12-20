// OnboardQR + 와이파이: QR 을 읽으면 ESP32-S3 (V9 펌웨어) 에 촬영 요청을 보냄.
// 원본 OnboardQR 과 같은 QR 읽기 (quirc, QVGA 흑백). 달라진 점:
//   1) S3 의 와이파이 AP (IRIS-S3-1024) 에 붙음
//   2) 새 QR 을 읽으면 POST http://192.168.4.1/api/qr (본문 = QR 내용) -> S3 가 인증 (ENROLL 로 시작하면 등록) 시작
//   3) 같은 QR 이라도 5초 동안 안 보이다가 다시 보이면 다시 보냄 (원본은 다른 QR 을 보기 전까지 다시 안 보냄)
// 시리얼에는 원본처럼 "QR: <내용>" 줄과 S3 응답을 찍음.
#include <Arduino.h>
#include <string.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include "esp_camera.h"
#include "board_config.h"
#include "src/quirc/quirc.h"

// ---- S3 와이파이 (S3 펌웨어 wifi_config.h 와 같아야 함) ----
static const char *S3_SSID = "IRIS-S3-1024";
static const char *S3_PASS = "CHANGE_ME";
static const char *S3_QR_URL = "http://192.168.4.1/api/qr";
constexpr uint32_t QR_REPEAT_MS = 5000;   // 같은 QR 을 다시 보내려면 이만큼 안 보여야 함
constexpr uint32_t QR_RETRY_MS = 1000;    // 보내기 실패하면 이 간격으로 다시 시도

// Allow room for quirc's Reed-Solomon and mirrored-grid work buffers.
SET_LOOP_TASK_STACK_SIZE(24 * 1024);

constexpr int frameWidth = 320;
constexpr int frameHeight = 240;
static quirc *decoder;
static quirc_code code;
static quirc_data decoded;
static uint8_t previous[QUIRC_MAX_PAYLOAD];
static int previousLength = -1;
static uint32_t lastSeenMs = 0, lastTryMs = 0;
static bool lastSentOk = false;
static wl_status_t lastWifi = WL_IDLE_STATUS;

static bool sendQr(const uint8_t *payload, int len) {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("S3 <- QR: 와이파이 연결 안 됨, 못 보냄");
    return false;
  }
  HTTPClient http;
  http.setConnectTimeout(2000);
  http.setTimeout(3000);
  if (!http.begin(S3_QR_URL)) {
    Serial.println("S3 <- QR: 주소 열기 실패");
    return false;
  }
  http.addHeader("Content-Type", "text/plain; charset=utf-8");
  const int status = http.POST((uint8_t *)payload, len);
  const String body = status > 0 ? http.getString() : String(http.errorToString(status));
  http.end();
  Serial.printf("S3 <- QR: HTTP %d %s\n", status, body.c_str());
  return status == 200;
}

void setup() {
  Serial.begin(115200);
  if (!psramFound()) {
    Serial.println("PSRAM unavailable. Check board selection and PSRAM setting.");
    return;
  }

  camera_config_t config = {};
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = Y2_GPIO_NUM;
  config.pin_d1 = Y3_GPIO_NUM;
  config.pin_d2 = Y4_GPIO_NUM;
  config.pin_d3 = Y5_GPIO_NUM;
  config.pin_d4 = Y6_GPIO_NUM;
  config.pin_d5 = Y7_GPIO_NUM;
  config.pin_d6 = Y8_GPIO_NUM;
  config.pin_d7 = Y9_GPIO_NUM;
  config.pin_xclk = XCLK_GPIO_NUM;
  config.pin_pclk = PCLK_GPIO_NUM;
  config.pin_vsync = VSYNC_GPIO_NUM;
  config.pin_href = HREF_GPIO_NUM;
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn = PWDN_GPIO_NUM;
  config.pin_reset = RESET_GPIO_NUM;
  config.xclk_freq_hz = 20000000;
  config.frame_size = FRAMESIZE_QVGA;
  config.pixel_format = PIXFORMAT_GRAYSCALE;
  config.fb_count = 1;
  config.fb_location = CAMERA_FB_IN_PSRAM;
  config.grab_mode = CAMERA_GRAB_WHEN_EMPTY;

  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("Camera init failed (0x%x)\n", err);
    return;
  }

  decoder = quirc_new();
  if (!decoder || quirc_resize(decoder, frameWidth, frameHeight) < 0) {
    if (decoder) quirc_destroy(decoder);
    decoder = nullptr;
    esp_camera_deinit();
    Serial.println("QR decoder allocation failed.");
    return;
  }

  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);
  WiFi.begin(S3_SSID, S3_PASS);
  Serial.printf("WiFi: %s 에 연결 중...\n", S3_SSID);
  Serial.println("QR ready");
}

void loop() {
  if (!decoder) {
    delay(1000);
    return;
  }

  const wl_status_t w = WiFi.status();
  if (w != lastWifi) {
    lastWifi = w;
    if (w == WL_CONNECTED) Serial.printf("WiFi: 연결됨 (%s)\n", WiFi.localIP().toString().c_str());
    else Serial.printf("WiFi: 끊김 (상태 %d), 다시 연결 시도\n", (int)w);
  }

  camera_fb_t *frame = esp_camera_fb_get();
  if (!frame || frame->format != PIXFORMAT_GRAYSCALE ||
      frame->width != frameWidth || frame->height != frameHeight ||
      frame->len != frameWidth * frameHeight) {
    if (frame) esp_camera_fb_return(frame);
    Serial.println("Failed to capture a QVGA grayscale frame.");
    delay(500);
    return;
  }

  uint8_t *image = quirc_begin(decoder, nullptr, nullptr);
  memcpy(image, frame->buf, frame->len);
  esp_camera_fb_return(frame);
  quirc_end(decoder);

  for (int i = 0; i < quirc_count(decoder); ++i) {
    quirc_extract(decoder, i, &code);
    if (quirc_decode(&code, &decoded) != QUIRC_SUCCESS) {
      quirc_flip(&code);
      if (quirc_decode(&code, &decoded) != QUIRC_SUCCESS) continue;
    }
    const uint32_t now = millis();
    const bool same = decoded.payload_len == previousLength &&
                      memcmp(previous, decoded.payload, decoded.payload_len) == 0;
    if (same) {
      const bool goneLongEnough = now - lastSeenMs >= QR_REPEAT_MS;
      lastSeenMs = now;
      const bool retry = !lastSentOk && now - lastTryMs >= QR_RETRY_MS;
      if (!goneLongEnough && !retry) continue;   // 계속 보이는 같은 QR: 다시 안 보냄
    } else {
      memcpy(previous, decoded.payload, decoded.payload_len);
      previousLength = decoded.payload_len;
      lastSeenMs = now;
    }

    Serial.print("QR: ");
    Serial.write(decoded.payload, decoded.payload_len);
    Serial.println();
    lastTryMs = now;
    lastSentOk = sendQr(decoded.payload, decoded.payload_len);
  }
  delay(50);
}
