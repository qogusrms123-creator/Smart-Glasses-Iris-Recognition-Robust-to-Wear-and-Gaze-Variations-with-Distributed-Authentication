#pragma once
#include <Arduino.h>
#include <NimBLEDevice.h>

// Demo QR format: PAY:<order>, where order is 1..8 ASCII letters or digits.
constexpr char serviceId[] = "5de117c0-92ca-48e4-9cd2-ece629493a9a";
constexpr char requestId[] = "5de117c1-92ca-48e4-9cd2-ece629493a9a";
constexpr char receiptId[] = "5de117c2-92ca-48e4-9cd2-ece629493a9a";
static NimBLECharacteristic *requestValue, *receiptValue;
static char pending[21];
static bool paymentLatched;
static String paymentStatus = "요청 없음";
static unsigned long queuedAt;

static bool paymentQR(const uint8_t *bytes, size_t n) {
  if (n < 5 || n > 12 || memcmp(bytes, "PAY:", 4)) return false;
  for (size_t i = 4; i < n; ++i) {
    uint8_t c = bytes[i];
    if (!(c >= '0' && c <= '9') && !(c >= 'A' && c <= 'Z') &&
        !(c >= 'a' && c <= 'z')) return false;
  }
  return true;
}

static bool startPaymentLink() {
  if (!NimBLEDevice::init("QR-CAM")) return false;
  auto *server = NimBLEDevice::createServer();
  server->advertiseOnDisconnect(true);
  auto *service = server->createService(serviceId);
  requestValue = service->createCharacteristic(requestId, NIMBLE_PROPERTY::READ, 20);
  receiptValue = service->createCharacteristic(receiptId, NIMBLE_PROPERTY::WRITE, 20);
  service->start();
  auto *advertising = NimBLEDevice::getAdvertising();
  advertising->addServiceUUID(serviceId);
  return advertising->start();
}

static void offerPayment(const uint8_t *bytes, size_t n) {
  if (paymentLatched || !paymentQR(bytes, n)) return;
  if (!requestValue || pending[0]) {
    Serial.println("BLE unavailable or busy. Scan this order again later.");
    return;
  }
  snprintf(pending, sizeof(pending), "I1:%08lx:%.*s", (unsigned long)esp_random(),
           (int)n - 4, reinterpret_cast<const char *>(bytes + 4));
  paymentLatched = true;
  queuedAt = millis();
  requestValue->setValue(pending);
  paymentStatus = String(pending + 12) + " · 수신 확인 대기 중";
  Serial.printf("IRIS request queued: %s\n", pending + 12);
}

static void pollReceipt() {
  if (!pending[0]) return;
  auto ack = receiptValue->getValue();
  bool received = ack.size() == strlen(pending) && !memcmp(ack.data(), pending, ack.size());
  if (!received && millis() - queuedAt < 30000) return;
  Serial.println(received ? "IRIS request received by peer" : "IRIS request expired");
  paymentStatus = String(pending + 12) + (received ? " · 홍채 보드 수신 확인" : " · 수신 확인 시간 초과");
  requestValue->setValue("");
  pending[0] = 0;
}
