#include <Arduino.h>
#include <WiFi.h>
#include "payment_link.h"
#include "status_page.h"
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
static int lastReadLength;
static unsigned long readCount;

void startPreview() {
  WiFi.mode(WIFI_AP);
  if (!WiFi.softAP("ESP32-QR", "CHANGE_ME")) return;
  preview.on("/", []() {
    preview.sendHeader("Cache-Control", "no-store");
    preview.send_P(200, "text/html; charset=utf-8", statusPage);
  });
  preview.on("/status", []() {
    String report;
    if (readCount) {
      report = "QR 인식 성공 · ";
      report += readCount;
      report += "번째\n마지막 QR: ";
      report.concat(reinterpret_cast<const char *>(previous), lastReadLength);
    } else {
      report = "QR 인식 대기 중";
    }
    report += "\n\n홍채 인증 요청: ";
    report += paymentStatus;
    preview.sendHeader("Cache-Control", "no-store");
    preview.send(200, "text/plain; charset=utf-8", report);
  });
  preview.on("/snapshot.jpg", []() {
    if (!previewFrame) {
      preview.send(503, "text/plain", "Frame unavailable");
      return;
    }
    const int w = frameWidth / 2, h = frameHeight / 2;
    uint8_t *thumbnail = rgb + frameWidth * frameHeight;
    for (int y = 0; y < h; ++y) {
      for (int x = 0; x < w; ++x) {
        thumbnail[y * w + x] = rgb[(2 * y) * frameWidth + 2 * x];
      }
    }
    uint8_t *jpeg = nullptr;
    size_t length = 0;
    if (!fmt2jpg(thumbnail, w * h, w, h, PIXFORMAT_GRAYSCALE, 65, &jpeg, &length)) {
      preview.send(503, "text/plain", "Preview encoding failed");
      return;
    }
    preview.sendHeader("Cache-Control", "no-store");
    preview.setContentLength(length);
    preview.send(200, "image/jpeg", "");
    WiFiClient client = preview.client();
    size_t sent = 0;
    unsigned long started = millis();
    while (sent < length && client.connected() && millis() - started < 5000) {
      size_t n = client.write(jpeg + sent, min(size_t(1460), length - sent));
      sent += n;
      if (!n) delay(1);
    }
    free(jpeg);
    if (sent != length) client.stop();
    Serial.printf("Snapshot bytes=%u/%u candidates=%d decoded=%d\n",
                  unsigned(sent), unsigned(length), previewCandidates, previewDecoded);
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
  } else if (sensor && sensor->id.PID == OV3660_PID) {
    Serial.println("Camera: OV3660");
  } else if (sensor) {
    Serial.printf("Camera PID: 0x%x\n", sensor->id.PID);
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
  if (!startPaymentLink()) {
    paymentStatus = "블루투스 시작 실패";
    Serial.println("BLE start failed");
  } else {
    Serial.println("BLE ready");
  }
}

static const char *lastError = "none";

// Rolling sums for a 41 x 41 neighborhood. The window shrinks at the edges.
void localThreshold(const uint8_t *gray, uint8_t *out) {
  constexpr int r = 20;
  static int columns[frameWidth];
  memset(columns, 0, sizeof(columns));
  for (int y = 0; y < r; ++y)
    for (int x = 0; x < frameWidth; ++x) columns[x] += gray[y * frameWidth + x];
  for (int y = 0; y < frameHeight; ++y) {
    for (int x = 0; x < frameWidth; ++x) {
      if (y + r < frameHeight) columns[x] += gray[(y + r) * frameWidth + x];
      if (y > r) columns[x] -= gray[(y - r - 1) * frameWidth + x];
    }
    int sum = 0;
    for (int x = 0; x < r; ++x) sum += columns[x];
    int rows = min(frameHeight - 1, y + r) - max(0, y - r) + 1;
    for (int x = 0; x < frameWidth; ++x) {
      if (x + r < frameWidth) sum += columns[x + r];
      if (x > r) sum -= columns[x - r - 1];
      int count = rows * (min(frameWidth - 1, x + r) - max(0, x - r) + 1);
      int i = y * frameWidth + x;
      out[i] = (gray[i] + 6) * count < sum ? 0 : 255;
    }
  }
}

int decodeFrame() {
  quirc_end(decoder);
  int candidates = quirc_count(decoder);
  int valid = 0;
  for (int i = 0; i < candidates; ++i) {
    quirc_extract(decoder, i, &code);
    quirc_decode_error_t error = quirc_decode(&code, &decoded);
    if (error != QUIRC_SUCCESS) {
      quirc_flip(&code);
      if (quirc_decode(&code, &decoded) != QUIRC_SUCCESS) {
        lastError = quirc_strerror(error);
        continue;
      }
    }
    ++valid;
    if (decoded.payload_len == previousLength &&
        memcmp(previous, decoded.payload, decoded.payload_len) == 0) continue;

    Serial.print("QR: ");
    Serial.write(decoded.payload, decoded.payload_len);
    Serial.println();
    offerPayment(decoded.payload, decoded.payload_len);
    memcpy(previous, decoded.payload, decoded.payload_len);
    previousLength = decoded.payload_len;
    lastReadLength = decoded.payload_len;
    ++readCount;
  }
  return valid;
}

void loop() {
  pollReceipt();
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

  const int pixels = frameWidth * frameHeight;
  for (int i = 0; i < pixels; ++i) {
    const uint8_t *pixel = rgb + 3 * i;
    rgb[i] = (pixel[0] + 2 * pixel[1] + pixel[2]) / 4;
  }
  uint8_t *image = quirc_begin(decoder, nullptr, nullptr);
  memcpy(image, rgb, pixels);
  lastError = "none";
  int valid = decodeFrame();
  int candidates = quirc_count(decoder);
  if (candidates && !valid) {
    image = quirc_begin(decoder, nullptr, nullptr);
    localThreshold(rgb, image);
    valid = decodeFrame();
    candidates = max(candidates, quirc_count(decoder));
  }
  // Removing the QR from view re-arms the same order for an intentional retry.
  static unsigned long lastSeen;
  if (candidates) lastSeen = millis();
  else if (!candidates && millis() - lastSeen >= 2000) {
    previousLength = -1;
    paymentLatched = false;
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
    Serial.printf("QR candidates=%d decoded=%d error=%s\n", candidates, valid, valid ? "none" : lastError);
    lastReport = millis();
  }
  delay(50);
}
