#include <Arduino.h>
#include <WiFi.h>
#include <WebServer.h>
#include <string.h>
#include "esp_camera.h"
#include "img_converters.h"
#include "board_config.h"
#include "src/quirc/quirc.h"

// Allow room for quirc's Reed-Solomon and mirrored-grid work buffers.
SET_LOOP_TASK_STACK_SIZE(24 * 1024);

constexpr int frameWidth = 640;
constexpr int frameHeight = 480;
static uint8_t *rgb;
static quirc *decoder;
static quirc_code code;
static quirc_data decoded;
static uint8_t previous[QUIRC_MAX_PAYLOAD];
static int previousLength = -1;

WebServer preview(80);
static camera_fb_t *previewFrame;
static int previewCandidates, previewDecoded;
static bool previewReady;

void startPreview() {
  WiFi.mode(WIFI_AP);
  if (!WiFi.softAP("ESP32-QR", "CHANGE_ME")) return;
  preview.on("/", []() {
    if (!previewFrame) {
      preview.send(503, "text/plain", "Frame unavailable");
      return;
    }
    Serial.printf("Snapshot: candidates=%d decoded=%d\n", previewCandidates, previewDecoded);
    preview.sendHeader("Cache-Control", "no-store");
    preview.send_P(200, "image/jpeg", reinterpret_cast<const char *>(previewFrame->buf),
                   previewFrame->len);
  });
  preview.begin();
  previewReady = true;
  Serial.print("Snapshot IP: ");
  Serial.println(WiFi.softAPIP());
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
  config.frame_size = FRAMESIZE_VGA;
  config.pixel_format = PIXFORMAT_JPEG;
  config.jpeg_quality = 10;
  config.fb_count = 1;
  config.fb_location = CAMERA_FB_IN_PSRAM;
  config.grab_mode = CAMERA_GRAB_WHEN_EMPTY;

  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("Camera init failed: %s (0x%x)\n", esp_err_to_name(err), err);
    return;
  }

  sensor_t *sensor = esp_camera_sensor_get();
  if (sensor && sensor->id.PID == OV2640_PID) {
    Serial.println("Camera: OV2640");
  } else if (sensor) {
    Serial.printf("Camera PID: 0x%x (expected OV2640)\n", sensor->id.PID);
  }

  rgb = static_cast<uint8_t *>(ps_malloc(frameWidth * frameHeight * 3));
  decoder = quirc_new();
  if (!rgb || !decoder || quirc_resize(decoder, frameWidth, frameHeight) < 0) {
    if (decoder) quirc_destroy(decoder);
    free(rgb);
    decoder = nullptr;
    esp_camera_deinit();
    Serial.println("QR decoder allocation failed.");
    return;
  }
  startPreview();
}

void loop() {
  if (!decoder) {
    delay(1000);
    return;
  }

  camera_fb_t *frame = esp_camera_fb_get();
  if (!frame || frame->format != PIXFORMAT_JPEG ||
      frame->width != frameWidth || frame->height != frameHeight ||
      !fmt2rgb888(frame->buf, frame->len, frame->format, rgb)) {
    if (frame) esp_camera_fb_return(frame);
    if (previewReady) preview.handleClient();
    Serial.println("VGA capture or JPEG conversion failed.");
    delay(500);
    return;
  }

  static bool firstFrame = true;
  if (firstFrame) {
    Serial.println("QR ready");
    firstFrame = false;
  }

  uint8_t *image = quirc_begin(decoder, nullptr, nullptr);
  for (int i = 0; i < frameWidth * frameHeight; ++i) {
    const uint8_t *pixel = rgb + 3 * i;
    image[i] = (pixel[0] + 2 * pixel[1] + pixel[2]) / 4;
  }
  quirc_end(decoder);

  int candidates = quirc_count(decoder);
  int valid = 0;
  for (int i = 0; i < candidates; ++i) {
    quirc_extract(decoder, i, &code);
    if (quirc_decode(&code, &decoded) != QUIRC_SUCCESS) {
      quirc_flip(&code);
      if (quirc_decode(&code, &decoded) != QUIRC_SUCCESS) continue;
    }
    ++valid;
    if (decoded.payload_len == previousLength &&
        memcmp(previous, decoded.payload, decoded.payload_len) == 0) continue;

    Serial.print("QR: ");
    Serial.write(decoded.payload, decoded.payload_len);
    Serial.println();
    memcpy(previous, decoded.payload, decoded.payload_len);
    previousLength = decoded.payload_len;
  }
  if (previewReady) {
    previewCandidates = candidates;
    previewDecoded = valid;
    previewFrame = frame;
    preview.handleClient();
    previewFrame = nullptr;
  }
  esp_camera_fb_return(frame);
  static unsigned long lastReport;
  if (millis() - lastReport >= 3000) {
    Serial.printf("QR candidates=%d decoded=%d\n", candidates, valid);
    lastReport = millis();
  }
  delay(50);
}
