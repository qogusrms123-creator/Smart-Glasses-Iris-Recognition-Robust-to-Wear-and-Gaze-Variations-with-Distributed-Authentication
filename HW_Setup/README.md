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

## Version timeline

Version names follow the project folders or entry files. Dates refer to the entry file in each row. V9 identifies the separate S3 firmware.

| Date | Version | Entry file |
| --- | --- | --- |
| 2026-10-12 | QR_Code_Scanner | [QR_Code_Scanner.ino](experiments/QR_Code_Scanner/QR_Code_Scanner.ino) |
| 2026-10-13 | CameraWebServer | [CameraWebServer.ino](CameraWebServer/CameraWebServer.ino) |
| 2026-10-13 | QR_Scanner | [QR_Scanner.py](QR_Scanner.py) |
| 2026-12-03 | OnboardQR | [OnboardQR.ino](experiments/OnboardQR/OnboardQR.ino) |
| 2026-12-03 | ButtonQR | [ButtonQR.ino](experiments/ButtonQR/ButtonQR.ino) |
| 2026-12-04 | OnboardQR-OV2640 | [OnboardQR/OnboardQR.ino](experiments/OV2640/OnboardQR-OV2640/OnboardQR/OnboardQR.ino) |
| 2026-12-04 | OnboardQR-OV2640-VGA | [OnboardQR/OnboardQR.ino](experiments/OV2640/OnboardQR-OV2640-VGA/OnboardQR/OnboardQR.ino) |
| 2026-12-04 | OnboardQR-Snapshot | [OnboardQR/OnboardQR.ino](experiments/OnboardQR-Snapshot/OnboardQR/OnboardQR.ino) |
| 2026-12-04 | PhoneStatus / IrisReceiver | [IrisReceiver.ino](experiments/OnboardQR-PhoneStatus/IrisReceiver/IrisReceiver.ino) |
| 2026-12-04 | PhoneStatus / OnboardQR | [OnboardQR.ino](experiments/OnboardQR-PhoneStatus/OnboardQR/OnboardQR.ino) |
| 2026-12-04 | P4CameraTest | [main/simple_video_server_example.c](experiments/P4CameraTest/main/simple_video_server_example.c) |
| 2026-12-11 | **OnboardQR_WiFi (final)** | [OnboardQR_WiFi.ino](OnboardQR_WiFi/OnboardQR_WiFi.ino) |

[View dates for all files](#file-history)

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

## File history

Expand a version to see each file and its date. **Desktop** is the source file’s last modification date in Korea Standard Time. **Git** is the commit date for files inherited from the repository or written here. These dates describe edits, not release dates. Files with the same name in different folders are listed separately.

<details>
<summary><strong>QR_Code_Scanner</strong> · 1 file</summary>

| File | Date | Source |
| --- | --- | --- |
| [QR_Code_Scanner.ino](experiments/QR_Code_Scanner/QR_Code_Scanner.ino) | 2026-10-12 | Desktop |

</details>

<details>
<summary><strong>CameraWebServer</strong> · 6 files</summary>

| File | Date | Source |
| --- | --- | --- |
| [CameraWebServer.ino](CameraWebServer/CameraWebServer.ino) | 2026-10-13 | Git `25efe01` · Desktop copy 2026-12-03 |
| [README.md](CameraWebServer/README.md) | 2026-10-13 | Git `fd6112e` |
| [app_httpd.cpp](CameraWebServer/app_httpd.cpp) | 2026-10-13 | Git `d66d6e4` · Desktop copy 2026-10-16 |
| [board_config.h](CameraWebServer/board_config.h) | 2026-10-13 | Git `eb88431` · Desktop copy 2026-10-08 |
| [camera_index.h](CameraWebServer/camera_index.h) | 2026-10-13 | Git `425ec92` · Desktop copy 2026-10-08 |
| [camera_pins.h](CameraWebServer/camera_pins.h) | 2026-10-13 | Git `ade4c14` · Desktop copy 2026-10-08 |

</details>

<details>
<summary><strong>QR_Scanner</strong> · 1 file</summary>

| File | Date | Source |
| --- | --- | --- |
| [QR_Scanner.py](QR_Scanner.py) | 2026-10-13 | Git `36d1936` · Desktop scan_qr.py 2026-10-16 |

</details>

<details>
<summary><strong>OnboardQR</strong> · 10 files</summary>

| File | Date | Source |
| --- | --- | --- |
| [OnboardQR.ino](experiments/OnboardQR/OnboardQR.ino) | 2026-12-03 | Desktop |
| [board_config.h](experiments/OnboardQR/board_config.h) | 2026-12-03 | Desktop |
| [camera_pins.h](experiments/OnboardQR/camera_pins.h) | 2026-12-03 | Desktop |
| [src/quirc/LICENSE](experiments/OnboardQR/src/quirc/LICENSE) | 2026-12-03 | Desktop |
| [src/quirc/decode.c](experiments/OnboardQR/src/quirc/decode.c) | 2026-12-03 | Desktop |
| [src/quirc/identify.c](experiments/OnboardQR/src/quirc/identify.c) | 2026-12-03 | Desktop |
| [src/quirc/quirc.c](experiments/OnboardQR/src/quirc/quirc.c) | 2026-12-03 | Desktop |
| [src/quirc/quirc.h](experiments/OnboardQR/src/quirc/quirc.h) | 2026-12-03 | Desktop |
| [src/quirc/quirc_internal.h](experiments/OnboardQR/src/quirc/quirc_internal.h) | 2026-12-03 | Desktop |
| [src/quirc/version_db.c](experiments/OnboardQR/src/quirc/version_db.c) | 2026-12-03 | Desktop |

</details>

<details>
<summary><strong>ButtonQR</strong> · 11 files</summary>

| File | Date | Source |
| --- | --- | --- |
| [ButtonQR.ino](experiments/ButtonQR/ButtonQR.ino) | 2026-12-03 | Desktop |
| [board_config.h](experiments/ButtonQR/board_config.h) | 2026-12-03 | Desktop |
| [camera_pins.h](experiments/ButtonQR/camera_pins.h) | 2026-12-03 | Desktop |
| [result_page.h](experiments/ButtonQR/result_page.h) | 2026-12-03 | Desktop |
| [src/quirc/LICENSE](experiments/ButtonQR/src/quirc/LICENSE) | 2026-12-03 | Desktop |
| [src/quirc/decode.c](experiments/ButtonQR/src/quirc/decode.c) | 2026-12-03 | Desktop |
| [src/quirc/identify.c](experiments/ButtonQR/src/quirc/identify.c) | 2026-12-03 | Desktop |
| [src/quirc/quirc.c](experiments/ButtonQR/src/quirc/quirc.c) | 2026-12-03 | Desktop |
| [src/quirc/quirc.h](experiments/ButtonQR/src/quirc/quirc.h) | 2026-12-03 | Desktop |
| [src/quirc/quirc_internal.h](experiments/ButtonQR/src/quirc/quirc_internal.h) | 2026-12-03 | Desktop |
| [src/quirc/version_db.c](experiments/ButtonQR/src/quirc/version_db.c) | 2026-12-03 | Desktop |

</details>

<details>
<summary><strong>OnboardQR-OV2640</strong> · 10 files</summary>

| File | Date | Source |
| --- | --- | --- |
| [OnboardQR/OnboardQR.ino](experiments/OV2640/OnboardQR-OV2640/OnboardQR/OnboardQR.ino) | 2026-12-04 | Desktop |
| [OnboardQR/board_config.h](experiments/OV2640/OnboardQR-OV2640/OnboardQR/board_config.h) | 2026-12-03 | Desktop |
| [OnboardQR/camera_pins.h](experiments/OV2640/OnboardQR-OV2640/OnboardQR/camera_pins.h) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/LICENSE](experiments/OV2640/OnboardQR-OV2640/OnboardQR/src/quirc/LICENSE) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/decode.c](experiments/OV2640/OnboardQR-OV2640/OnboardQR/src/quirc/decode.c) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/identify.c](experiments/OV2640/OnboardQR-OV2640/OnboardQR/src/quirc/identify.c) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/quirc.c](experiments/OV2640/OnboardQR-OV2640/OnboardQR/src/quirc/quirc.c) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/quirc.h](experiments/OV2640/OnboardQR-OV2640/OnboardQR/src/quirc/quirc.h) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/quirc_internal.h](experiments/OV2640/OnboardQR-OV2640/OnboardQR/src/quirc/quirc_internal.h) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/version_db.c](experiments/OV2640/OnboardQR-OV2640/OnboardQR/src/quirc/version_db.c) | 2026-12-03 | Desktop |

</details>

<details>
<summary><strong>OnboardQR-OV2640-VGA</strong> · 10 files</summary>

| File | Date | Source |
| --- | --- | --- |
| [OnboardQR/OnboardQR.ino](experiments/OV2640/OnboardQR-OV2640-VGA/OnboardQR/OnboardQR.ino) | 2026-12-04 | Desktop |
| [OnboardQR/board_config.h](experiments/OV2640/OnboardQR-OV2640-VGA/OnboardQR/board_config.h) | 2026-12-03 | Desktop |
| [OnboardQR/camera_pins.h](experiments/OV2640/OnboardQR-OV2640-VGA/OnboardQR/camera_pins.h) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/LICENSE](experiments/OV2640/OnboardQR-OV2640-VGA/OnboardQR/src/quirc/LICENSE) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/decode.c](experiments/OV2640/OnboardQR-OV2640-VGA/OnboardQR/src/quirc/decode.c) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/identify.c](experiments/OV2640/OnboardQR-OV2640-VGA/OnboardQR/src/quirc/identify.c) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/quirc.c](experiments/OV2640/OnboardQR-OV2640-VGA/OnboardQR/src/quirc/quirc.c) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/quirc.h](experiments/OV2640/OnboardQR-OV2640-VGA/OnboardQR/src/quirc/quirc.h) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/quirc_internal.h](experiments/OV2640/OnboardQR-OV2640-VGA/OnboardQR/src/quirc/quirc_internal.h) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/version_db.c](experiments/OV2640/OnboardQR-OV2640-VGA/OnboardQR/src/quirc/version_db.c) | 2026-12-03 | Desktop |

</details>

<details>
<summary><strong>OnboardQR-Snapshot</strong> · 10 files</summary>

| File | Date | Source |
| --- | --- | --- |
| [OnboardQR/OnboardQR.ino](experiments/OnboardQR-Snapshot/OnboardQR/OnboardQR.ino) | 2026-12-04 | Desktop |
| [OnboardQR/board_config.h](experiments/OnboardQR-Snapshot/OnboardQR/board_config.h) | 2026-12-03 | Desktop |
| [OnboardQR/camera_pins.h](experiments/OnboardQR-Snapshot/OnboardQR/camera_pins.h) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/LICENSE](experiments/OnboardQR-Snapshot/OnboardQR/src/quirc/LICENSE) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/decode.c](experiments/OnboardQR-Snapshot/OnboardQR/src/quirc/decode.c) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/identify.c](experiments/OnboardQR-Snapshot/OnboardQR/src/quirc/identify.c) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/quirc.c](experiments/OnboardQR-Snapshot/OnboardQR/src/quirc/quirc.c) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/quirc.h](experiments/OnboardQR-Snapshot/OnboardQR/src/quirc/quirc.h) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/quirc_internal.h](experiments/OnboardQR-Snapshot/OnboardQR/src/quirc/quirc_internal.h) | 2026-12-03 | Desktop |
| [OnboardQR/src/quirc/version_db.c](experiments/OnboardQR-Snapshot/OnboardQR/src/quirc/version_db.c) | 2026-12-03 | Desktop |

</details>

<details>
<summary><strong>PhoneStatus / IrisReceiver</strong> · 1 file</summary>

| File | Date | Source |
| --- | --- | --- |
| [IrisReceiver.ino](experiments/OnboardQR-PhoneStatus/IrisReceiver/IrisReceiver.ino) | 2026-12-04 | Desktop |

</details>

<details>
<summary><strong>PhoneStatus / OnboardQR</strong> · 12 files</summary>

| File | Date | Source |
| --- | --- | --- |
| [OnboardQR.ino](experiments/OnboardQR-PhoneStatus/OnboardQR/OnboardQR.ino) | 2026-12-04 | Desktop |
| [board_config.h](experiments/OnboardQR-PhoneStatus/OnboardQR/board_config.h) | 2026-12-03 | Desktop |
| [camera_pins.h](experiments/OnboardQR-PhoneStatus/OnboardQR/camera_pins.h) | 2026-12-03 | Desktop |
| [payment_link.h](experiments/OnboardQR-PhoneStatus/OnboardQR/payment_link.h) | 2026-12-04 | Desktop |
| [src/quirc/LICENSE](experiments/OnboardQR-PhoneStatus/OnboardQR/src/quirc/LICENSE) | 2026-12-03 | Desktop |
| [src/quirc/decode.c](experiments/OnboardQR-PhoneStatus/OnboardQR/src/quirc/decode.c) | 2026-12-03 | Desktop |
| [src/quirc/identify.c](experiments/OnboardQR-PhoneStatus/OnboardQR/src/quirc/identify.c) | 2026-12-03 | Desktop |
| [src/quirc/quirc.c](experiments/OnboardQR-PhoneStatus/OnboardQR/src/quirc/quirc.c) | 2026-12-03 | Desktop |
| [src/quirc/quirc.h](experiments/OnboardQR-PhoneStatus/OnboardQR/src/quirc/quirc.h) | 2026-12-03 | Desktop |
| [src/quirc/quirc_internal.h](experiments/OnboardQR-PhoneStatus/OnboardQR/src/quirc/quirc_internal.h) | 2026-12-03 | Desktop |
| [src/quirc/version_db.c](experiments/OnboardQR-PhoneStatus/OnboardQR/src/quirc/version_db.c) | 2026-12-03 | Desktop |
| [status_page.h](experiments/OnboardQR-PhoneStatus/OnboardQR/status_page.h) | 2026-12-04 | Desktop |

</details>

<details>
<summary><strong>P4CameraTest</strong> · 26 files</summary>

| File | Date | Source |
| --- | --- | --- |
| [main/simple_video_server_example.c](experiments/P4CameraTest/main/simple_video_server_example.c) | 2026-12-04 | Desktop |
| [CMakeLists.txt](experiments/P4CameraTest/CMakeLists.txt) | 2026-12-04 | Desktop |
| [LICENSE](experiments/P4CameraTest/LICENSE) | 2026-12-04 | Desktop |
| [components/example_video_common/CMakeLists.txt](experiments/P4CameraTest/components/example_video_common/CMakeLists.txt) | 2026-12-04 | Desktop |
| [components/example_video_common/Kconfig.projbuild](experiments/P4CameraTest/components/example_video_common/Kconfig.projbuild) | 2026-12-04 | Desktop |
| [components/example_video_common/README.md](experiments/P4CameraTest/components/example_video_common/README.md) | 2026-12-04 | Desktop |
| [components/example_video_common/README_ZH.md](experiments/P4CameraTest/components/example_video_common/README_ZH.md) | 2026-12-04 | Desktop |
| [components/example_video_common/example_encoder.c](experiments/P4CameraTest/components/example_video_common/example_encoder.c) | 2026-12-04 | Desktop |
| [components/example_video_common/example_init_video.c](experiments/P4CameraTest/components/example_video_common/example_init_video.c) | 2026-12-04 | Desktop |
| [components/example_video_common/idf_component.yml](experiments/P4CameraTest/components/example_video_common/idf_component.yml) | 2026-12-04 | Desktop |
| [components/example_video_common/include/boards/customized/example_video_common_board.h](experiments/P4CameraTest/components/example_video_common/include/boards/customized/example_video_common_board.h) | 2026-12-04 | Desktop |
| [components/example_video_common/include/boards/esp32-p4-eye/example_video_common_board.h](experiments/P4CameraTest/components/example_video_common/include/boards/esp32-p4-eye/example_video_common_board.h) | 2026-12-04 | Desktop |
| [components/example_video_common/include/boards/esp32-p4-function-ev-board-v1.4/example_video_common_board.h](experiments/P4CameraTest/components/example_video_common/include/boards/esp32-p4-function-ev-board-v1.4/example_video_common_board.h) | 2026-12-04 | Desktop |
| [components/example_video_common/include/boards/esp32-p4-function-ev-board-v1.5/example_video_common_board.h](experiments/P4CameraTest/components/example_video_common/include/boards/esp32-p4-function-ev-board-v1.5/example_video_common_board.h) | 2026-12-04 | Desktop |
| [components/example_video_common/include/boards/esp32-s3-eye/example_video_common_board.h](experiments/P4CameraTest/components/example_video_common/include/boards/esp32-s3-eye/example_video_common_board.h) | 2026-12-04 | Desktop |
| [components/example_video_common/include/example_video_common.h](experiments/P4CameraTest/components/example_video_common/include/example_video_common.h) | 2026-12-04 | Desktop |
| [esp32p4_rev1_3.defaults](experiments/P4CameraTest/esp32p4_rev1_3.defaults) | 2026-12-04 | Desktop |
| [esp32p4_rev3_x.defaults](experiments/P4CameraTest/esp32p4_rev3_x.defaults) | 2026-12-04 | Desktop |
| [main/CMakeLists.txt](experiments/P4CameraTest/main/CMakeLists.txt) | 2026-12-04 | Desktop |
| [main/Kconfig.projbuild](experiments/P4CameraTest/main/Kconfig.projbuild) | 2026-12-04 | Desktop |
| [main/idf_component.yml](experiments/P4CameraTest/main/idf_component.yml) | 2026-12-04 | Desktop |
| [main/monitor.html](experiments/P4CameraTest/main/monitor.html) | 2026-12-04 | Desktop |
| [partitions.csv](experiments/P4CameraTest/partitions.csv) | 2026-12-04 | Desktop |
| [run_test.py](experiments/P4CameraTest/run_test.py) | 2026-12-04 | Desktop |
| [sdkconfig.defaults](experiments/P4CameraTest/sdkconfig.defaults) | 2026-12-04 | Desktop |
| [sdkconfig.defaults.esp32p4](experiments/P4CameraTest/sdkconfig.defaults.esp32p4) | 2026-12-04 | Desktop |

</details>

<details>
<summary><strong>OnboardQR_WiFi</strong> · 10 files</summary>

| File | Date | Source |
| --- | --- | --- |
| [OnboardQR_WiFi.ino](OnboardQR_WiFi/OnboardQR_WiFi.ino) | 2026-12-11 | Desktop |
| [board_config.h](OnboardQR_WiFi/board_config.h) | 2026-12-11 | Desktop |
| [camera_pins.h](OnboardQR_WiFi/camera_pins.h) | 2026-12-11 | Desktop |
| [src/quirc/LICENSE](OnboardQR_WiFi/src/quirc/LICENSE) | 2026-12-11 | Desktop |
| [src/quirc/decode.c](OnboardQR_WiFi/src/quirc/decode.c) | 2026-12-11 | Desktop |
| [src/quirc/identify.c](OnboardQR_WiFi/src/quirc/identify.c) | 2026-12-11 | Desktop |
| [src/quirc/quirc.c](OnboardQR_WiFi/src/quirc/quirc.c) | 2026-12-11 | Desktop |
| [src/quirc/quirc.h](OnboardQR_WiFi/src/quirc/quirc.h) | 2026-12-11 | Desktop |
| [src/quirc/quirc_internal.h](OnboardQR_WiFi/src/quirc/quirc_internal.h) | 2026-12-11 | Desktop |
| [src/quirc/version_db.c](OnboardQR_WiFi/src/quirc/version_db.c) | 2026-12-11 | Desktop |

</details>

<details>
<summary><strong>HW_Setup documentation</strong> · 1 file</summary>

| File | Date | Source |
| --- | --- | --- |
| [README.md](README.md) | 2026-12-20 | Git `6394865` (English edition) |

</details>

<details>
<summary>Desktop-only files · 15 files</summary>

The usage instructions are listed under an English translation of the original filename. These archives, build artifacts and supporting files are listed for reference. Their contents are excluded from the branch.

| Project | Local file | Desktop date |
| --- | --- | --- |
| CameraWebServer | `Arduino/CameraWebServer/ci.yml` | 2026-10-08 |
| CameraWebServer | `Arduino/CameraWebServer/partitions.csv` | 2026-10-08 |
| OnboardQR | `Arduino/OnboardQR/OnboardQR.zip` | 2026-12-11 |
| OnboardQR_WiFi | `Arduino/OnboardQR_WiFi.zip` | 2026-12-11 |
| QR test image | `Arduino/QR test image.png` | 2026-12-04 |
| P4CameraTest | `P4CameraTest/P4CameraTest/firmware/rev1_3/bootloader/bootloader.bin` | 2026-12-04 |
| P4CameraTest | `P4CameraTest/P4CameraTest/firmware/rev1_3/flasher_args.json` | 2026-12-04 |
| P4CameraTest | `P4CameraTest/P4CameraTest/firmware/rev1_3/P4CameraTest.bin` | 2026-12-04 |
| P4CameraTest | `P4CameraTest/P4CameraTest/firmware/rev1_3/partition_table/partition-table.bin` | 2026-12-04 |
| P4CameraTest | `P4CameraTest/P4CameraTest/firmware/rev3_x/bootloader/bootloader.bin` | 2026-12-04 |
| P4CameraTest | `P4CameraTest/P4CameraTest/firmware/rev3_x/flasher_args.json` | 2026-12-04 |
| P4CameraTest | `P4CameraTest/P4CameraTest/firmware/rev3_x/P4CameraTest.bin` | 2026-12-04 |
| P4CameraTest | `P4CameraTest/P4CameraTest/firmware/rev3_x/partition_table/partition-table.bin` | 2026-12-04 |
| P4CameraTest | `P4CameraTest/P4CameraTest/Usage instructions.txt` | 2026-12-04 |
| P4CameraTest | `P4CameraTest/P4CameraTest.zip` | 2026-12-04 |

</details>
