#include <Arduino.h>
#include <NimBLEDevice.h>

constexpr char serviceId[] = "5de117c0-92ca-48e4-9cd2-ece629493a9a";
constexpr char requestId[] = "5de117c1-92ca-48e4-9cd2-ece629493a9a";
constexpr char receiptId[] = "5de117c2-92ca-48e4-9cd2-ece629493a9a";

NimBLEClient *client;
NimBLERemoteCharacteristic *requestValue, *receiptValue;
static std::string lastStarted;

void startIrisAuthentication(const char *order) {
  Serial.printf("IRIS_START order=%s\n", order);
  Serial.println("홍채 인증을 시작하세요.");
  // Call your iris sensor's start routine here.
}

bool connectCamera() {
  auto *scan = NimBLEDevice::getScan();
  auto devices = scan->getResults(1500);
  bool connected = false;
  for (int i = 0; i < devices.getCount(); ++i) {
    auto *device = devices.getDevice(i);
    if (device->isAdvertisingService(NimBLEUUID(serviceId))) {
      connected = client->connect(device);
      if (connected) break;
    }
  }
  scan->clearResults();
  if (!connected) return false;
  auto *service = client->getService(serviceId);
  requestValue = service ? service->getCharacteristic(requestId) : nullptr;
  receiptValue = service ? service->getCharacteristic(receiptId) : nullptr;
  if (!requestValue || !receiptValue) {
    client->disconnect();
    return false;
  }
  Serial.println("BLE connected to QR camera");
  return true;
}

void setup() {
  Serial.begin(115200);
  if (NimBLEDevice::init("Iris-Receiver")) client = NimBLEDevice::createClient();
  if (!client) Serial.println("BLE initialization failed");
}

void loop() {
  delay(250);
  if (!client || (!client->isConnected() && !connectCamera())) return;
  if (!requestValue || !receiptValue) return;
  auto value = requestValue->readValue();
  if (value.size() < 13 || value.size() > 20) return;
  std::string command(reinterpret_cast<const char *>(value.data()), value.size());
  if (command.compare(0, 3, "I1:") || command[11] != ':' ||
      command.find_first_not_of("0123456789abcdef", 3) != 11 ||
      command.find_first_not_of("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ", 12)
        != std::string::npos) return;
  if (command != lastStarted) {
    lastStarted = command;
    startIrisAuthentication(command.c_str() + 12);
  }
  receiptValue->writeValue(value.data(), value.size(), true);
}
