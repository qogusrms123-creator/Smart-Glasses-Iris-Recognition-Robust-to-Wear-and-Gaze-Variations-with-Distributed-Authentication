#include <Arduino.h>
#include <WiFi.h>
#include <WebServer.h>
#include "result_page.h"
#include <string.h>
#include "esp_camera.h"
#include "board_config.h"
#include "src/quirc/quirc.h"

// Allow room for quirc's Reed-Solomon and mirrored-grid work buffers.
SET_LOOP_TASK_STACK_SIZE(24 * 1024);

constexpr int frameWidth = 320;
constexpr int frameHeight = 240;
static quirc *decoder;
static quirc_code code;
static quirc_data decoded;
constexpr int buttonPin = 13;
WebServer server(80);
bool scanning, discardFrame;
int idleLevel, rawLevel, stableLevel;
unsigned long changedAt, startedAt;
String display = "버튼을 눌러 주세요.";

void startWifi() {
  WiFi.mode(WIFI_AP);
  if (!WiFi.softAP("ESP32-QR", "CHANGE_ME")) {
    Serial.println("Wi-Fi start failed");
    return;
  }
  Serial.println(WiFi.softAPIP());
  server.on("/", []() {
    server.send(200, "text/html; charset=utf-8", resultPage);
  });
  server.on("/result", []() {
    server.send(200, "text/plain; charset=utf-8", display);
  });
  server.begin();
}

void setup() {
  Serial.begin(115200);
  pinMode(buttonPin, INPUT_PULLUP);
  delay(100);
  idleLevel = rawLevel = stableLevel = digitalRead(buttonPin);
  startWifi();
  if (!psramFound()) {
    display = "PSRAM 초기화 실패";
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
    display = "카메라 초기화 실패";
    Serial.printf("Camera init failed (0x%x)\n", err);
    return;
  }

  decoder = quirc_new();
  if (!decoder || quirc_resize(decoder, frameWidth, frameHeight) < 0) {
    if (decoder) quirc_destroy(decoder);
    decoder = nullptr;
    esp_camera_deinit();
    display = "QR 메모리 부족";
    Serial.println("QR decoder allocation failed.");
    return;
  }
  Serial.println("QR ready");
}

void loop() {
  server.handleClient();
  delay(2);
  if (!decoder) return;

  int level = digitalRead(buttonPin);
  unsigned long now = millis();
  if (level != rawLevel) {
    rawLevel = level;
    changedAt = now;
  }
  if (stableLevel != rawLevel && now - changedAt >= 30) {
    stableLevel = rawLevel;
    if (stableLevel != idleLevel && !scanning) {
      scanning = discardFrame = true;
      startedAt = now;
      display = "인식 중";
      Serial.println("Scanning");
    }
  }
  if (!scanning) return;
  if (now - startedAt >= 5000) {
    scanning = false;
    display = "시간 초과. 버튼을 눌러 다시 시도하세요.";
    Serial.println("Scan timed out");
    return;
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

  if (discardFrame) {
    esp_camera_fb_return(frame);
    discardFrame = false;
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
    display = "인식 완료\n";
    display.concat(reinterpret_cast<const char *>(decoded.payload), decoded.payload_len);
    scanning = false;
    Serial.print("QR: ");
    Serial.write(decoded.payload, decoded.payload_len);
    Serial.println();
    break;
  }
}
