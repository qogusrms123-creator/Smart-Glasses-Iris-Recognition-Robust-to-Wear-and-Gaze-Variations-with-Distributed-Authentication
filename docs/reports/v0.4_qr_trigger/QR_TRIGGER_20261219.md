# ESP32-CAM QR → S3 홍채 인증 → V10 MPC (2026-12-19)

목표: 안경의 ESP32-CAM이 QR을 읽으면 그 신호 하나로 S3가 홍채 인증을 시작하고, 촬영 → B4 → HD3 → V10 MPC로 ACCEPT/DENY까지 자동으로 간다. **선 없이 무선**, S3 내부 RAM과 보안을 우선한다. 시간과 메모리는 모두 보드 시리얼 로그 값이다.

결과: **CAM의 QR 신호(ESP-NOW 프레임 1개) → S3 → MPC 판정까지 자동으로 동작.** 무선 구간 16 ms, QR → 판정 약 13 s. 실제 QR 해독과 실제 눈 대신 시리얼 명령과 시험 눈을 썼다.

## 1. 처음 상태 (읽기만 해서 확인)

| 보드 | 내용 |
|---|---|
| ESP32-CAM (`/dev/cu.usbserial-120`, ESP32-D0WD-V3, 4 MB) | 팀원 Arduino 펌웨어 `OnboardQR_WiFi`(9-16 빌드, quirc로 QR 해독). QR마다 시리얼에 `QR: <내용>`을 찍고, S3의 AP `IRIS-S3-1024`에 붙어 `POST http://192.168.4.1/api/qr`. **플래시 백업 `glasses_s3/.board_backup/cam_20261219/flash.bin`** |
| S3 | 팀원 `iris_v9_camera_test`(AP + HTTP, 보드 안 코사인 비교, MPC·TLS 없음). 백업 `glasses_s3/.board_backup/20261219_171551` |

V10에서 S3는 핫스팟에 붙는 스테이션이라 AP를 열지 않는다. 그래서 팀원 방식(CAM → S3 AP로 HTTP)은 그대로는 연결되지 않는다.

## 2. 통신 방식 선정: ESP-NOW + 앱 인증

S3 요청 중 내부 RAM 최저 여유가 약 58 KB로 빠듯하고, S3는 이미 Wi-Fi 스테이션으로 켜져 있다.

| 방식 | S3 내부 RAM | 보안 | 판단 |
|---|---|---|---|
| **ESP-NOW (CCMP) + HMAC + 카운터** | **실측: 초기화 128 B, 부팅 후 여유 82.1 KB(UART 방식보다 +0.3 KB), 요청 중 최저 58.7 KB.** 이미 켜진 Wi-Fi 드라이버 재사용, 소켓·서버 없음 | 열린 포트·AP 없음. CAM MAC 고정, 무선 암호화, 위조·재전송 차단 | **채택** |
| BLE | 추정 40–70 KB (컨트롤러 + 호스트) | 페어링은 강함 | 여유를 거의 다 씀, Wi-Fi와 안테나 공유로 V10 지연 |
| S3 SoftAP + HTTP (팀원 방식) | 추정 15–25 KB | 인증 기기가 AP·HTTP 서버를 엶. AP 비밀번호가 CAM 펌웨어에 평문 | 공격 표면 최대 |
| 같은 핫스팟 + UDP/TCP | 추정 5–10 KB | S3가 포트를 엶, 별도 인증 필요 | 핫스팟이 기기끼리 통신을 막으면 불가 |

### 프레임 (`iris_security/qr_link/iris_qr_frame.h`, 44 B)

`"IQR1" | 종류(인증/등록/ping) | 예약 3 B | 카운터(u32) | QR 내용 SHA-256 앞 16 B | 태그 16 B`

- 태그 = HMAC-SHA256(링크에서 유도한 MAC 키, 프레임 앞 28 B ‖ CAM MAC ‖ S3 MAC) 앞 16 B. 상수 시간 비교.
- **QR 내용 자체는 무선으로 나가지 않는다**(해시만). S3 로그에도 내용은 남지 않는다.
- 링크 키 32 B 하나에서 ESP-NOW PMK·LMK와 HMAC 키를 따로 유도한다(SHA-256, 라벨 분리). S3는 시작 후 PMK·LMK를 메모리에서 지우고 HMAC 키만 둔다.
- 카운터는 엄격히 증가해야 한다. S3는 마지막 카운터를 암호화 NVS(`iris_secrets/iris_state/qr_ctr`)에 **저장한 뒤에** 요청을 시작한다(저장 실패 시 버림). CAM도 보내기 **전에** 카운터를 저장한다(재부팅 후 재사용 없음).
- S3 Wi-Fi 콜백은 길이·출발 MAC·도착 MAC만 보고 2칸 정적 큐에 복사한다. HMAC·카운터 검사는 트리거 루프에서 한다. 시작 후 힙 할당 없음.
- 요청 중 들어온 프레임은 버리고, QR로 시작한 요청 뒤 2 s는 무시한다.
- S3는 ESP-NOW를 듣기 위해 Wi-Fi 절전을 끈다(`WIFI_PS_NONE`). 대기 전류가 늘어난다(제품에서 다시 볼 것).
- CAM은 마지막으로 성공한 채널부터 보내고, MAC ACK가 없으면 1–13 채널을 돈다(S3는 핫스팟 채널을 따른다).

## 3. 바꾼 것

| 파일 | 내용 |
|---|---|
| `iris_security/qr_link/iris_qr_frame.c/.h` (새) | 프레임 생성·검사, 키 유도, HMAC(힙 없음). CAM과 S3가 같은 코드를 쓴다. 호스트 시험: Python `hmac` 결과와 태그 일치, 카운터·태그·MAC·종류·예약 바이트 변조 모두 거부 |
| `firmware_live/main/iris_qr_espnow.cpp/.h` (새) | S3 수신기. `qr_link`·`qr_peer`가 없는 키트면 꺼지고 USB 트리거만 남는다 |
| `firmware_live/main/iris_product_test_trigger.cpp` | UART1 수신을 빼고 ESP-NOW 프레임을 받는다. USB 명령 `qr <내용>`, `simeye on/off`, `verify/enroll/ping`은 그대로 |
| `firmware_live/main/iris_product_main.cpp` | 네트워크 설정 뒤 `iris_qr_espnow_start(&keys)`, `simeye`(시험 눈) |
| `firmware_live/main/CMakeLists.txt` | 위 파일들. 리허설 빌드에만 들어간다 |
| `firmware_live/main/iris_qr_line.c/.h` (새) | USB `qr <내용>` 흉내용 QR 줄 해석(호스트 시험 15개) |
| `iris_security/provision/qr_link_kit.py` (새) | 기존 보드 키트에 링크를 추가. 두 보드의 MAC을 읽고(esptool `read_mac`), 새 링크 키로 S3의 `iris_secrets.bin`을 다시 만들고(나머지 항목 유지, Wi-Fi 비밀번호를 다시 묻지 않음), CAM용 평문 NVS `qr_link/cam_nvs.bin`(0x9000, 24 KB)을 만든다. 이전 파일은 `<kit>/before_qr_link/` |
| `iris_security/qr_link/cam_sender/` (새, ESP-IDF, esp32) | CAM 시험용 송신기. QR 해독 대신 시리얼 `qr <내용>` / `ping`. `iqr_cam_send()`를 팀원 QR 코드에서 그대로 부르면 된다 |

제품 빌드(`IRIS_PRODUCT_TEST_TRIGGER=OFF`)에는 트리거·ESP-NOW·시험 눈이 들어가지 않는다. 빌드 점검 `TLS_HARDENING_CHECK PASS`, `SECURITY_OPTION_CHECK PASS ... test_trigger=1`.

## 4. 보드 결과 (12-19 19:29)

- S3: 실제 eFuse 공장 상태(굽기 전후), 키트 `v10-board`(v8, 핫스팟) + 링크. CAM: 팀원 펌웨어 위에 `cam_sender` + `cam_nvs.bin`.
- S3 부팅: `qr_link espnow ready=1 internal_cost=128`, `ready network=1`, 부팅 후 내부 RAM 여유 82 055 B.

**QR 신호 하나 → 판정** (`full_lab/logs/espnow_e2e_20261219_192937.txt`)

| 단계 | 값 |
|---|---|
| CAM ping | `sent kind=ping counter=3 channel=1 ok=1 ms=15` → S3 `frame kind=ping` |
| CAM QR 신호 | `sent kind=verify counter=4 ok=1 ms=16` |
| S3 트리거 | `frame kind=verify counter=4` → `trigger operation=verify source=qr_espnow` (같은 순간) |
| 추출 + B4 | `extract code=1`, 디코드 561 ms, 추론 전체 8 368 ms (시험 눈) |
| HD3 | 158 ms |
| V10 | 4 182 ms (ticket 367, nonce 713, prepare 1 182, reserve 1 601, run 1 947, result 4 182), 미리 연결 3/3 |
| **판정** | **DENY** (시험 눈 ≠ 등록된 본인 v8 눈, 예상대로) |
| QR 신호 → 판정 | 13.0 s (`total_ms=13039`) |
| 메모리 | 내부 RAM 요청 중 최저 58 719 B, 끝 80 231 B, TLS 풀 최대 90 684 B, 남은 할당 0, 할당 실패 0 |

**보안 시험** (`ping` 프레임만 사용 → 서버에 아무것도 가지 않음, `full_lab/logs/espnow_neg_20261219_193039.txt`)

| 시험 | 결과 |
|---|---|
| 다른 링크 키를 넣은 CAM | CAM은 MAC ACK를 받지만 S3는 아무것도 하지 않음(암호화 단계에서 버려져 콜백까지 오지 않음) |
| 카운터를 0으로 되돌린 CAM(재전송과 같음) | 카운터 1–4 모두 `dropped reason=replay ... last=4`, 5부터 받아들임 |
| 위조 태그·MAC 바꿔치기·종류/예약 변조 | 호스트 시험에서 모두 거부(같은 코드가 보드에서 돈다) |

**본인 눈 시험** (20:4x–21:0x, `full_lab/logs/espnow_eye_*.txt`): CAM 신호 → S3 촬영까지는 매번 정상(무선 13–16 ms, 촬영 276–286 ms)이었지만, 두 번 모두 **홍채 추출 실패**(`extract code=0`, 사진 41.5 KB / 34.5 KB)로 MPC 요청이 나가지 않았다(`decision=NONE`, 서버 DENY 수 변화 없음). 기기 실패 3번 → 30초 잠금(자동 해제). 12-08에도 ACCEPT 전에 `code=0`이 여러 번 나왔다(34–35 KB 사진). 연결·보안이 아니라 촬영 위치·노출·검출 쪽(인식 담당) 문제다. 중간에 S3가 USB 응답을 멈춰 케이블을 다시 꽂았다(그 뒤 정상).

**본인 눈 3번째(21:1x): QR 신호 하나로 처음부터 서버 판정까지 완주.** 신호 14 ms → 촬영 318 ms → `extract code=1`(유효 비트 32 703) → 추론 8 197 ms → HD3 154 ms → V10 3 142 ms → **DENY** (QR 신호 → 판정 11.9 s). 내부 RAM 최저 58 439 B, TLS 풀 최대 87 132 B, 남은 할당 0. 본인 눈인데 DENY라서 v8 등록 템플릿과 오늘 촬영의 거리가 임계값을 넘은 것이다(인식 품질, 인식 담당 쪽). 이 DENY로 서버 연속 DENY 6 → 다시 15분 잠금(자동 해제, 10이면 수동 해제).

**서버 연속 DENY가 5가 되어 15분 잠금이 걸렸다**(19:29, 자동으로 풀림). 12-08 20:09 ACCEPT 뒤로 DENY 5번(12-08 3번, 12-19 2번). 본인 눈으로 ACCEPT하면 0이 된다. 10번이면 서버에서 `unlock-device`가 필요하다.

## 5. 한계와 다음

- **CAM에는 Secure Boot·Flash Encryption이 없다.** CAM을 덤프하면 링크 키가 나와 유효한 프레임을 만들 수 있다. 그래도 할 수 있는 것은 인증 시작(시도 소모 → 기기·서버 잠금)까지이고, 본인 확인은 홍채 + MPC다. 제품에서는 CAM에도 보호를 켜고, 링크 키는 기기마다 따로 만든다(`qr_link_kit.py`).
- ~~S3 키트를 다시 구우면 S3 카운터가 0으로 돌아간다~~ → **고침(12-19 저녁, 7절):** `flash_virtual`이 보드의 카운터를 읽어 이어 쓴다. 키트를 새로 만들면 새 링크 키가 생기므로 `qr_link_kit.py`를 다시 돌리고 두 보드를 함께 굽는다.
- **팀원 CAM 펌웨어에 넣을 것:** quirc로 QR을 찾으면 `iqr_cam_send(종류, 내용, 길이)` 한 번. `iris_qr_frame.c/.h`를 그대로 쓰고, 키는 NVS `iris_qr`(`link`, `peer`, `ctr`, `ch`)에서 읽는다(`cam_sender/main/cam_sender.c` 참고). Wi-Fi AP 접속과 `/api/qr` HTTP, 펌웨어 속 AP 비밀번호는 빼야 한다. 같은 QR이 계속 보일 때는 한 번만 보내도록(코드가 바뀌거나 사라졌다 다시 보일 때만).
- 제품 트리거(`IRIS_PRODUCT_TEST_TRIGGER=OFF`)에는 아직 ESP-NOW가 없다. 그 전까지 남에게 건네는 안경은 **시연 이미지**(`IRIS_QR_DEMO=1`, 7절)로 굽는다: CAM 인증 신호만, USB 명령 없음, `enroll` 거부.
- 결과(ACCEPT/DENY)를 CAM이나 안경 표시로 돌려보내는 길은 아직 없다(S3는 아무것도 보내지 않는다). 필요하면 같은 링크로 S3 → CAM 응답 프레임을 추가한다.
- 본인 눈으로 QR → ACCEPT 확인(잠금이 풀린 뒤).

## 7. 보안 보강 (12-19 21:00–21:25, `SECURITY_REVIEW_20261219.md`의 #4·#7·#10·#11)

| # | 바꾼 것 | 확인 |
|---|---|---|
| 7 | 서버 A의 Funnel `:8443`(코디네이터 따로 입구)을 닫고 ingress의 `18444` 리스너를 뺐다. 12-08부터 기기는 `/session/start`를 A의 `:443` 연결로 보내 쓰지 않던 입구다. 백업: A `~/tailscale_serve_backup_20261219.json`, `/etc/iris-ingress/ingress.json.bak_20261219`. 새 키트의 코디네이터 URL도 포트 없이(`v10_kit.py`) | Funnel은 `:443`만. 보드 ping: G·A·B·C 모두 200(G는 A 연결로) |
| 4 | **시연 이미지** `IRIS_QR_DEMO=1 build_hardened.sh product_virtual` → `.build-product-virtual-c2-v10-qrdemo`: 짝지은 CAM의 `verify` 프레임만 요청을 시작한다. USB 줄은 읽지 않고(`verify`·`enroll`·`qr`·`simeye`·`ping` 없음), 시험 눈 사진을 넣지 않으며, `enroll` 프레임은 버린다. `build_hardened.sh`가 이미지에 그 명령 문자열이 남아 있으면 거부한다(`QR_DEMO_CHECK`) | 아래 보드 시험 |
| 10 | QR로 시작하는 요청을 **분당 6번**까지(모든 리허설 이미지). 링크 키를 가진 사람이 촬영을 끝없이 시작하지 못하게 | 아래 보드 시험 |
| 11 | `phase2_board.py flash_virtual`이 굽기 전에 보드의 `iris_secrets`를 읽어 키트 키로 풀고, 링크 키가 같으면 그 QR 카운터를 새 이미지에 넣는다(키트 파일은 그대로, 임시 파일은 0600 임시 폴더에서 지움). 다른 키이거나 빈 보드면 0부터 | 굽기 로그 `qr counter: carried 9 from the board`, 부팅 `qr_link espnow ready=1 counter=9` |

**보드 시험** (시연 이미지, 안경을 아무도 쓰지 않음, `logs/qrdemo_board_20261219_211920.txt`)

| 시험 | 결과 |
|---|---|
| A. USB로 `verify`·`enroll`·`simeye on`·`ping`·`qr hello` | 아무것도 시작하지 않음 **PASS** |
| B. CAM `ping` 프레임 | 받기만 하고 시작하지 않음 **PASS** |
| C. CAM `enroll` 프레임 | `dropped reason=enroll_not_allowed` **PASS** |
| D. CAM `verify` 프레임 7번을 28 s 안에 | 1–6번 시작(1–3번 눈 없음 `extract code=0`, 4–6번 기기 잠금 `status=5`로 촬영 안 함), **7번 `dropped reason=rate`** **PASS** |
| 서버 | 요청 0(추출 실패와 기기 잠금은 서버로 가지 않음). 내부 RAM 대기 여유 82.3 KB, TLS 풀 남은 할당 0 |

**지금 안경 보드:** 시연 이미지(가상 eFuse, eFuse 공장 상태 확인). USB 명령이 필요하면 `IRIS_QR_DEMO` 없이 빌드한 리허설 이미지를 같은 방법으로 굽는다(카운터는 이어진다). 굽기 전 백업: `.board_backup/20261219_211049`(리허설 이미지 + 카운터 9).

## 6. 다시 하는 법

```bash
# 빌드 (S3 / CAM)
IRIS_MODEL=C2 IRIS_V10=1 bash glasses_s3/iris_security/full_lab/build_hardened.sh product_virtual
# CAM: IDF 환경에서  idf.py -B glasses_s3/.build-qr-cam-sender -DSDKCONFIG=src/.build-qr-cam-sender/sdkconfig build  (cam_sender 폴더, set-target esp32)
# 링크 키 (두 보드 연결, 키트 v10-board에 추가)
python glasses_s3/iris_security/provision/qr_link_kit.py --s3-port /dev/cu.usbmodem1101 --cam-port /dev/cu.usbserial-120
# S3 굽기 (가상 eFuse)
IRIS_MODEL=C2 IRIS_V10=1 python glasses_s3/iris_security/full_lab/phase2_board.py /dev/cu.usbmodem1101 check_virtual glasses_s3/.provision/v10-board
IRIS_MODEL=C2 IRIS_V10=1 IRIS_APPROVED_VIRTUAL_RUN=1 python glasses_s3/iris_security/full_lab/phase2_board.py /dev/cu.usbmodem1101 flash_virtual glasses_s3/.provision/v10-board
IRIS_MODEL=C2 IRIS_V10=1 python glasses_s3/iris_security/full_lab/phase2_board.py /dev/cu.usbmodem1101 run_virtual
# CAM 굽기
python -m esptool --chip esp32 --port /dev/cu.usbserial-120 -b 460800 write_flash 0x1000 glasses_s3/.build-qr-cam-sender/bootloader/bootloader.bin 0x8000 glasses_s3/.build-qr-cam-sender/partition_table/partition-table.bin 0x9000 glasses_s3/.provision/v10-board/qr_link/cam_nvs.bin 0x10000 glasses_s3/.build-qr-cam-sender/iris_qr_cam_sender.bin
```

- S3 포트를 열 때는 DTR·RTS를 내린 채로 연다(기본값으로 열면 S3가 리셋 상태로 묶인다). CAM 콘솔(115200)에 `ping` 또는 `qr <내용>`을 보내면 된다.
- 팀원 CAM 펌웨어로 되돌리기: `python -m esptool --chip esp32 --port /dev/cu.usbserial-120 write_flash 0 glasses_s3/.board_backup/cam_20261219/flash.bin`.

시연 이미지:

```bash
IRIS_MODEL=C2 IRIS_V10=1 IRIS_QR_DEMO=1 bash glasses_s3/iris_security/full_lab/build_hardened.sh product_virtual
IRIS_MODEL=C2 IRIS_V10=1 IRIS_QR_DEMO=1 IRIS_APPROVED_VIRTUAL_RUN=1 python glasses_s3/iris_security/full_lab/phase2_board.py PORT flash_virtual glasses_s3/.provision/v10-board
IRIS_MODEL=C2 IRIS_V10=1 IRIS_QR_DEMO=1 python glasses_s3/iris_security/full_lab/phase2_board.py PORT run_virtual
```
