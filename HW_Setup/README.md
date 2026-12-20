# ESP32-CAM QR 인식과 S3 촬영 요청

**최종 코드** · [OnboardQR_WiFi.ino](OnboardQR_WiFi/OnboardQR_WiFi.ino)

처음에는 카메라 영상을 PC로 보내 QR을 읽었다. 최종 버전에서는 ESP32-CAM이 직접 QR을 해석하고, 인식한 내용만 Wi-Fi로 ESP32-S3에 보낸다. PC 없이 동작하며 촬영과 인증은 S3 펌웨어가 담당한다.

## 개발 과정

| 단계 | 확인한 내용 |
| --- | --- |
| 영상 입력과 PC 인식 | [CameraWebServer](CameraWebServer/)의 MJPEG 스트림을 [Python 스캐너](QR_Scanner.py)에서 OpenCV로 열고 pyzbar로 QR을 읽었다. |
| 보드 단독 인식 | [ESP32QRCodeReader 예제](experiments/QR_Code_Scanner/)로 시리얼 출력을 확인하는 구조에서 [OnboardQR](experiments/OnboardQR/)로 옮겼다. 흑백 프레임을 내장 quirc로 처리하고 직전 QR과 비교했다. |
| 인식 조건 점검 | [ButtonQR](experiments/ButtonQR/)에서 GPIO 13 버튼과 결과 페이지를 연결했다. [Snapshot](experiments/OnboardQR-Snapshot/)으로 후보 수와 해독 수를 구분하고 [OV2640](experiments/OV2640/)에서 QVGA와 VGA 설정을 비교했다. |
| 기기 간 연동 | [PhoneStatus](experiments/OnboardQR-PhoneStatus/)에서 휴대폰 상태 페이지와 BLE 결제 요청 데모를 구성했다. 최종 버전에서는 S3의 HTTP API로 QR 원문을 전송한다. |

[ESP32-P4 카메라 실험](experiments/P4CameraTest/)은 OV5647의 MIPI-CSI 영상과 브라우저 스트리밍 FPS를 확인하기 위한 별도 작업이다. 최종 QR 인식에는 P4가 필요 없다.

## 최종 코드 실행

1. S3에서 Wi-Fi AP와 `POST /api/qr`를 제공하는 V9 펌웨어를 실행한다. 이 폴더에는 송신 측 코드만 포함되어 있다.
2. Arduino IDE에서 [OnboardQR_WiFi](OnboardQR_WiFi/) 폴더의 스케치를 연다. `S3_SSID`와 `S3_PASS`를 S3 설정에 맞춘다. 기본 요청 주소는 `http://192.168.4.1/api/qr`이다. 실제 비밀번호는 커밋하지 않는다.
3. **AI Thinker ESP32-CAM**을 선택하고 PSRAM을 활성화한 뒤 업로드한다. quirc는 `src/quirc`에 포함되어 있다.
4. 시리얼 모니터를 **115200 baud**로 열고 `QR ready`와 Wi-Fi 연결을 확인한다. 테스트 QR을 비추면 `QR: <내용>`과 S3 응답이 출력된다. **HTTP 200**은 전송 성공을 뜻하며 인증 결과는 S3에서 확인한다.

## 전송 동작 확인

- 320×240 흑백 프레임에서 QR을 찾는다. 해독에 실패하면 격자를 뒤집어 한 번 더 시도한다.
- QR 원문을 UTF-8 일반 텍스트로 보낸다. S3는 `ENROLL`로 시작하는 요청을 등록용으로 구분한다.
- 한 개의 QR을 계속 비추면 성공 후 중복 전송을 억제한다. 5초 이상 인식되지 않다가 다시 보이면 재전송한다. 직전 값과 다른 QR은 즉시 보낸다.
- 전송에 실패하면 같은 QR이 계속 인식되는 동안 직전 시도에서 1초 이상 지난 뒤 재시도한다.

## 실험 코드 참고

실험별 스케치는 각각 독립적으로 사용한다. Wi-Fi를 쓰는 예제는 실행 전에 `CHANGE_ME`를 교체한다. PhoneStatus에는 NimBLE이 필요하다.

P4는 [Waveshare 17_simple_video_server](https://github.com/waveshareteam/ESP32-P4-Platform/tree/e789f22890e3cb83f1fcc25f63c64dad3373f69c/examples/esp-idf/17_simple_video_server)를 기반으로 했다. ESP-IDF 5.5.4 터미널에서 `experiments/P4CameraTest`로 이동해 `python run_test.py COM7`을 실행한다. 실제 포트로 바꾸면 칩 리비전에 맞춰 빌드하고 보드에 기록한다. 이후 `P4-Camera-Test`에 연결해 `http://192.168.4.1/`에서 전송 FPS를 확인한다.
