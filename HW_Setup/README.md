# QR recognition on ESP32-CAM

**Final sketch** · [OnboardQR_WiFi.ino](OnboardQR_WiFi/OnboardQR_WiFi.ino)

The first prototype streamed camera frames to a PC for QR decoding. The final version decodes QR codes directly on an AI Thinker ESP32-CAM and sends only the decoded payload over Wi-Fi. The ESP32-S3 handles image capture, enrollment and authentication. No PC is needed during operation.

## Development history

| Stage | What changed |
| --- | --- |
| Camera streaming | [CameraWebServer](CameraWebServer/) provided an MJPEG stream. The [Python scanner](QR_Scanner.py) opened it with OpenCV and decoded QR codes with pyzbar. |
| Onboard decoding | The [ESP32QRCodeReader prototype](experiments/QR_Code_Scanner/) printed results over serial. [OnboardQR](experiments/OnboardQR/) used the bundled quirc decoder on grayscale frames and suppressed consecutive duplicate readings. |
| Capture and diagnostics | [ButtonQR](experiments/ButtonQR/) added a GPIO 13 trigger and a results page. [Snapshot](experiments/OnboardQR-Snapshot/) reported candidate and decoded counts. The [OV2640 sketches](experiments/OV2640/) explored QVGA and VGA capture. |
| Device integration | [PhoneStatus](experiments/OnboardQR-PhoneStatus/) combined a mobile status page with a BLE payment demo. The final sketch sends QR payloads to the S3 over HTTP. |

A separate [ESP32-P4 camera test](experiments/P4CameraTest/) measured JPEG streaming FPS with an OV5647 MIPI-CSI camera. The final QR scanner runs independently of the P4.

## Run the final sketch

1. Start the ESP32-S3 with V9 firmware providing a Wi-Fi access point and a `POST /api/qr` endpoint. The S3 firmware is a separate dependency.
2. Open [OnboardQR_WiFi](OnboardQR_WiFi/) in the Arduino IDE. Match `S3_SSID` and `S3_PASS` to the S3 access point. Replace `CHANGE_ME` locally and keep credentials out of Git. The default endpoint is `http://192.168.4.1/api/qr`.
3. Select **AI Thinker ESP32-CAM**, enable PSRAM and upload the sketch. The project includes quirc under `src/quirc`.
4. Open the serial monitor at **115200 baud**. Wait for `QR ready` and the Wi-Fi connection message. Scan a test QR code and check for `QR: <payload>` followed by the S3 response. **HTTP 200** confirms delivery. Check the S3 for the authentication result.

## Expected behavior

- The camera captures 320 × 240 grayscale frames. If decoding fails, the scanner flips the detected QR grid and tries again.
- The scanner posts the raw payload as UTF-8 plain text. The S3 treats payloads starting with `ENROLL` as enrollment requests.
- After successful delivery, a single QR code held in view triggers only one request. Remove it for at least five seconds and show it again to resend. A different payload triggers an immediate request.
- If delivery fails and the same code remains readable, the scanner retries at least one second after the previous attempt.

## Earlier experiments

Run each sketch independently. Replace any `CHANGE_ME` Wi-Fi password before use. PhoneStatus also requires NimBLE.

The P4 test builds on Waveshare’s [17_simple_video_server](https://github.com/waveshareteam/ESP32-P4-Platform/tree/e789f22890e3cb83f1fcc25f63c64dad3373f69c/examples/esp-idf/17_simple_video_server). In an ESP-IDF 5.5.4 terminal, open `experiments/P4CameraTest` and run `python run_test.py COM7` with the actual serial port. The script detects the chip revision, builds the firmware and flashes the board. Connect to `P4-Camera-Test` and open `http://192.168.4.1/` to view the stream and transmission FPS.
