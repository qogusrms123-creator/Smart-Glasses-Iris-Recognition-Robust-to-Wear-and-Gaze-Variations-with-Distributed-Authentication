# 안경 상태 기록 (2026-12-20 14:41 기준, 박민우)

> **이 문서는 14:41 기록입니다. 제출 기준 최종 상태(22:45, 엄격 모드)는 [FINAL_STATE_20261220.md](FINAL_STATE_20261220.md)를 보세요.** 그 뒤로 템플릿은 v10으로 다시 등록했고, CAM은 QR 스캐너(`cam_scanner`)로 바뀌었습니다.

이 문서만 보면 안경 보드(ESP32-S3)와 QR 카메라(ESP32-CAM), 서버가 지금 어떤 상태인지 알 수 있게 정리했습니다. 보드에 올라간 이미지 파일 자체는 안경 `glasses_s3/glasses_now_20261220/`, CAM `glasses_s3/glasses_now_20261219/cam/`에 있습니다(해시 `SHA256SUMS.txt`). 전체 요약은 [README.md](../../README.md), 보안 평가는 `glasses_s3/iris_security/full_lab/SECURITY_REVIEW_20261219.md`.

> **2026-12-20 모델 교체.** 안경 보드는 팀 V10 카메라 파이프라인(S1 동공 크롭 + S2 Lite 분할 + C2 INT8, 3장 평균, ESP-DL)을 넣은 QR 시연 이미지로 바뀌었고, 이 문서는 그 기준입니다. 바뀐 내용·보드 수치는 `glasses_s3/iris_security/full_lab/V10CAM_MODEL_20261220.md`. **서버 템플릿 v8은 옛 C2 FP32 모델로 등록한 것이라 실제 눈 인증 전에 재등록(v9)과 기준값 결정이 필요합니다**(그 문서 4절). 12-19 C2 이미지는 `glasses_s3/glasses_now_20261219/s3/`에 남아 있습니다.

> **eFuse는 하나도 굽지 않았습니다.** 두 보드 모두 실제 eFuse는 공장 상태입니다(굽기 전후로 확인). 안경 보드는 **가상 eFuse**로 Secure Boot·Flash Encryption을 흉내 내는 리허설 상태입니다. `product_secure` 이미지는 첫 부팅 때 eFuse를 실제로 구우니 **절대 굽지 마세요.**

## 1. 한눈에

| 항목 | 지금 상태 |
|---|---|
| 안경 보드 이미지 | **QR 시연 이미지**: 팀 **V10 카메라 파이프라인**(ESP-DL INT8 모델 3개, 3장 평균) + V10 MPC 클라이언트 + ESP-NOW QR 수신, 가상 eFuse |
| 실제 눈 인증 | **재등록 전에는 하지 않기.** 서버 템플릿 v8은 옛 모델 기준이라 DENY가 나오고 연속 DENY가 쌓임 |
| 요청 시작 | **짝지은 CAM이 보낸 `verify` 신호로만.** USB 명령 없음, 등록(enroll) 신호는 버림, 분당 6번까지 |
| 카메라 보드 | 시험용 QR 송신기(`cam_sender`): 콘솔 명령 `qr <내용>` → 인증 신호. **실제 QR 해독은 아직 없음** |
| 서버 | A(GCP)·B(AWS)·C(Azure) V10 동작 중. 이 기기 템플릿 **v8** 등록. 공개 입구는 각 서버 `:443`만 |
| 마지막 결과 | 본인 눈, QR 신호 → **DENY**, 11.9 s (12-19 21:1x). 본인 ACCEPT는 12-08에 1번 |
| 서버 잠금 | 이 기기 연속 DENY **6번**(5번에서 15분 잠금, 지금은 풀림). **연속 10번이면 서버에서 관리자 해제 필요.** 다음 DENY 한 번마다 다시 15분 잠금. ACCEPT 한 번이면 0 |
| 코드 | 브랜치 `minwoo`, 커밋 `cd632ff`(보강) + `162d88f`(README) 이후 |

## 2. 안경 보드 (ESP32-S3)

### 2.1 올라간 이미지

| 영역 | 주소 | 파일 (`glasses_s3/glasses_now_20261220/s3/`) | SHA-256 앞 16자 |
|---|---|---|---|
| 부트로더 | `0x0` | `bootloader.bin` (Secure Boot V2, **시험 서명 키**) | `74a8b8fbbf5f3773` |
| 파티션 표 | `0xc000` | `partition-table.bin` | `8ca3b307167192a6` |
| 앱 | `0x20000` | `iris_s3_b4_a_product.bin` (3.9 MB, INT8 모델 3개 포함) | `c2956a1f5ed522f9` |
| 가상 eFuse | `0x7d0000` (8 KB) | 굽기 전에 지우고 첫 부팅이 채움 | - |
| `nvs_keys` | `0x7e0000` | **키트(저장소에 없음)** | - |
| `iris_secrets` | `0x7f0000` (64 KB, 암호화 NVS) | **키트(저장소에 없음)** | - |

빌드 명령(같은 이미지가 나옴):

```bash
IRIS_MODEL=V10CAM IRIS_V10=1 IRIS_QR_DEMO=1 bash glasses_s3/iris_security/full_lab/build_hardened.sh product_virtual
```
→ `glasses_s3/.build-product-virtual-v10cam-v10-qrdemo/`. 빌드 검사 `TLS_HARDENING_CHECK`, `QR_DEMO_CHECK`, `SECURITY_OPTION_CHECK` 모두 PASS. 모델은 `b4_a_esp32s3_firmware/firmware_live/main/v10cam/models/`(팀원 zip 그대로, SHA-256 앞 16자: `crop1_pupil_int8` `90d31aa135eb7028`, `s2lite_int8` `8ca0256002ce8096`, `c2_int8` `98ed5253363f31cf`), ESP-DL 3.3.9는 `firmware_live/components_v10cam/`. 옛 C2 이미지는 `IRIS_MODEL=C2`로 같은 명령.

### 2.2 키트 `v10-board` (박민우 Mac에만 있음, 저장소·압축에 넣지 않음)

| 항목 | 값 |
|---|---|
| 기기 ID | `mac-lab-20261207-0001`, 템플릿 버전 **v8** |
| 들어 있는 것 | 기기 Ed25519 키, HD3 루트(템플릿 회전 키), ingress 기기 인증서·키(399일 남음), 서버 CA, 서버 공개키 3개, MPC 회로 해시, 서버 URL 4개, **Wi-Fi: 박민우 휴대폰 핫스팟**, QR 링크 키(32 B) + 짝 CAM MAC |
| 상태값 | 시도 실패 횟수, QR 카운터(지금 **18**) |
| 보관 | `glasses_s3/.provision/v10-board/`(권한 700). 12-11 인계 zip에는 이 기기 묶음이 들어갔음 → 교체 예정(보안 평가 #3) |

**핫스팟 비밀번호를 바꾸면 보드는 Wi-Fi에 못 붙습니다.** 자기 Wi-Fi로 쓰려면 키트를 다시 만들어 굽습니다(`HANDOVER_20261211.md` 3절 + 아래 5절). 비밀번호는 본인이 직접 터미널에 입력합니다.

### 2.3 부팅하면

1. 모델 3개 해시 확인 → 모델 읽기(PSRAM) → 합성 영상 자체 점검 `IRIS_V10CAM selftest PASS s1 cos=0.9989 ... c2 cos=0.9180`(0.90 미만이면 멈춤)
2. Secure Boot·Flash Encryption(가상) 확인, PSRAM 보안 풀 설치 → 하나라도 실패하면 멈춤
3. 암호화 NVS에서 자격 증명을 읽고 Wi-Fi 연결
4. ESP-NOW 시작: `IRIS_PRODUCT qr_link espnow ready=1 ... counter=18 internal_cost=128`
5. `IRIS_PRODUCT ready network=1` → 서버 3곳과 코디네이터에 미리 TLS 연결
6. `IRIS_PRODUCT trigger_wait (demo: a QR frame from the paired camera only)` → 대기 (내부 RAM 여유 약 87 KB)

### 2.4 요청 하나

CAM 신호 → `trigger operation=verify source=qr_espnow` → 사진 3장(장마다 풀자마자 프레임 지움) → S1 → S2 Lite → 러버시트 → C2 INT8 → 통과한 장의 평균(모델 1회: S1 0.11 s, S2 0.40 s, C2 1.28 s; 실제 눈 요청 시간은 아직 안 잼) → HD3 회전·Q10·조각·서명 → V10 MPC(3.1–4.2 s) → 서명 3개 검증 → `v10 op=auth decision=ACCEPT|DENY ...` 한 줄.

| 결과 줄 | 뜻 |
|---|---|
| `v10cam extract op=verify ok=0/3 status=...` 후 `decision=NONE` | 3장 모두 통과 못 함(상태 코드: 0 통과, 1 눈 없음, 2 분할 실패, 3 잘림, 4 멀다, 5 모양, 6 가림, 7 사진·메모리 오류). 서버로 안 감. 기기 실패 1번 |
| `request status=5 network=0` | 기기 잠금(실패 3번 → 30 s, 재부팅해도 다시 시작) |
| `qr_link dropped reason=rate` | 1분에 6번 넘음 |
| `qr_link dropped reason=tag` / `replay` | 다른 키 / 이미 받은 카운터 |
| `qr_link dropped reason=enroll_not_allowed` | 등록 신호(시연 이미지는 인증만) |
| `decision=DENY` / `ACCEPT` | 세 서버가 같은 판정에 서명함 |

### 2.5 포트

- 안경 S3: `/dev/cu.usbmodem1101` (USB-JTAG). **DTR·RTS를 내린 채로 열 것.** 기본값으로 열면 리셋 상태로 묶입니다. 포트를 열면 보드가 재시작합니다.
- 카메라: `/dev/cu.usbserial-120` (115200).

## 3. 카메라 보드 (ESP32-CAM, ESP32-D0WD-V3)

| 영역 | 주소 | 파일 (`glasses_s3/glasses_now_20261219/cam/`) | SHA-256 앞 16자 |
|---|---|---|---|
| 부트로더 | `0x1000` | `bootloader.bin` | `3c36f2e5462c1f7f` |
| 파티션 표 | `0x8000` | `partition-table.bin` | `7f00b6c042a89b15` |
| 앱 | `0x10000` | `iris_qr_cam_sender.bin` | `888fd4a81d3d390b` |
| NVS | `0x9000` (24 KB, 평문) | 키트의 `qr_link/cam_nvs.bin`(링크 키 + 안경 MAC). 카운터·채널도 여기 저장 | - |

- 소스 `glasses_s3/iris_security/qr_link/cam_sender/`, 빌드 `glasses_s3/.build-qr-cam-sender`.
- 콘솔 명령: `qr <내용>`(인증 신호, 내용이 `enroll`이면 등록 신호), `ping`(연결만 확인). 결과 줄 `IQR_CAM sent kind=... counter=... channel=... ok=1 ...`.
- 안경이 핫스팟 채널을 따라가므로 CAM은 마지막으로 성공한 채널부터 1–13번을 돌며 보냅니다.
- **팀원 원래 펌웨어**(`OnboardQR_WiFi`, quirc QR 해독 + Wi-Fi AP로 HTTP 전송)는 박민우 Mac 백업 `glasses_s3/.board_backup/cam_20261219/flash.bin`에 있습니다(4 MB 전체). 되돌리려면 그 파일을 `0x0`에 굽습니다. 그 펌웨어는 안경이 AP를 열지 않아서 지금 안경과는 통신하지 못합니다.
- **실제 QR 스캔으로 바꾸는 법:** 팀원 펌웨어에서 QR을 찾았을 때 `iqr_cam_send(IQR_VERIFY, 내용, 길이)`를 한 번 부르고, Wi-Fi AP 접속·HTTP 전송·AP 비밀번호를 뺍니다. 프레임 코드 `glasses_s3/iris_security/qr_link/iris_qr_frame.c/.h`를 그대로 쓰고, 키는 NVS `iris_qr`(`link`, `peer`, `ctr`, `ch`)에서 읽습니다(`cam_sender.c` 참고). 같은 QR이 계속 보이면 한 번만 보내도록 합니다.

## 4. 서버 (12-19 21시 확인)

| 항목 | 상태 |
|---|---|
| 서비스 | A: party A + 코디네이터 + ingress, B·C: party + ingress. 모두 active |
| 공개 입구 | Tailscale Funnel `mpc-server-{a,b,c}.<tailnet>.ts.net:443` → 서버 안 mTLS ingress. **A의 `:8443`은 12-19에 닫음**(코디네이터는 A `:443`에서 `/session/start`로 라우팅) |
| 격리 | ingress는 전용 계정 + `ProtectSystem=strict`, party는 관리자 계정 + `ProtectSystem=strict`, ufw 기본 거부 |
| 남은 약점 | 공인 SSH 22(키 전용), 관리자 sudo 비밀번호 없음, Tailnet ACL 미확인 → `SECURITY_REVIEW_20261219.md` #5·#6·#8 |
| 이 기기 | v8 하나만 등록, 연속 DENY 6(위 1절) |

## 5. 자주 할 일 (저장소 루트에서, ESP-IDF Python)

```bash
# 보드 백업 (쓰기 전에 항상)
python glasses_s3/iris_security/full_lab/board.py /dev/cu.usbmodem1101 backup
```
```bash
# 시연 이미지 다시 굽기 (QR 카운터는 보드에서 읽어 이어 씀)
IRIS_MODEL=V10CAM IRIS_V10=1 IRIS_QR_DEMO=1 IRIS_APPROVED_VIRTUAL_RUN=1 python glasses_s3/iris_security/full_lab/phase2_board.py /dev/cu.usbmodem1101 flash_virtual glasses_s3/.provision/v10-board
```
```bash
IRIS_MODEL=V10CAM IRIS_V10=1 IRIS_QR_DEMO=1 python glasses_s3/iris_security/full_lab/phase2_board.py /dev/cu.usbmodem1101 run_virtual
```
- **USB 명령(`verify`·`enroll`·`ping`·`simeye`)이 필요하면** `IRIS_QR_DEMO=1`을 빼고 같은 세 명령으로 리허설 이미지(`.build-product-virtual-v10cam-v10`)를 굽습니다. 재등록(`enroll`)은 이 이미지로 합니다. 콘솔: `full_lab/v10_console.py`.
- **Wi-Fi를 바꾸려면** `v10_kit.py`로 키트를 다시 만든 뒤 `provision/qr_link_kit.py --s3-port ... --cam-port ...`로 QR 링크를 새로 짝짓고, 안경(위 명령)과 CAM(`cam_nvs.bin`을 `0x9000`)을 함께 굽습니다.
- **12-19 C2 시연 이미지로 되돌리기:** 위 명령에서 `IRIS_MODEL=C2`. 12-20 굽기 전 백업은 `glasses_s3/.board_backup/20261220_142752`.
- **팀원 v9 원래 이미지로 되돌리기:** 백업 `glasses_s3/.board_backup/20261219_171551`(박민우 Mac)을 `board.py PORT restore`로.

## 6. 한 일 (12-19, 12-20)

| 시각 | 일 | 문서 |
|---|---|---|
| 17–18시 | 안경에 있던 팀원 v9 이미지와 차이 확인, 백업 | `SESSION`용 메모(로컬) |
| 18–19시 | UART QR 트리거 → 선 없는 방식으로 변경 결정. 무선 4방식 비교 → **ESP-NOW + HMAC + 카운터** 선택 | `QR_TRIGGER_20261219.md` 2절 |
| 19시 | ESP-NOW 구현(안경 수신, CAM 송신기, 키트 도구), 보드 시험: 시험 눈 DENY 13.0 s, 다른 키·재전송 차단 | 같은 문서 3·4절 |
| 20–21시 | 본인 눈 시험 3번: 추출 실패 2번, 1번 끝까지 DENY 11.9 s | 같은 문서 4절 |
| 21시 | 처음부터 끝까지 보안 평가(14개 위험) | `SECURITY_REVIEW_20261219.md` |
| 21시 | 보강 4개 적용: A `:8443` 닫기, 시연 이미지, QR 분당 6번, 굽기 때 카운터 이어 쓰기. 보드 시험 전부 PASS | `QR_TRIGGER_20261219.md` 7절 |
| 12-20 14시 | 팀 V10 카메라 파이프라인(INT8)으로 모델 교체. 내부 RAM 문제 2개(눈 크롭 `.bss`, ESP-DL 조각화) 고치고 READY | `V10CAM_MODEL_20261220.md` |

커밋: `a5666e8`(ESP-NOW QR 트리거), `cd632ff`(보안 보강), `162d88f`(README), `3f70cf1`(이 문서), `29c432b`(모델 교체).

## 7. 저장소에 없는 것 (일부러 뺌)

| 무엇 | 왜 | 어디 |
|---|---|---|
| 키트(`.provision`), 실험 비밀(`.full_lab_secrets`), CA 개인키(`~/IrisMPCLab`) | 기기 키·Wi-Fi 비밀번호·인증서 개인키 | 박민우 Mac |
| 보드 백업(`.board_backup`) | 플래시 전체 = 키와 Wi-Fi 비밀번호 포함 | 박민우 Mac |
| 전체 시리얼 로그(`.efuse`) | 기기 MAC 포함. 저장소에는 MAC을 가린 로그만(`full_lab/logs/`) | 박민우 Mac |
| 눈 사진(`reports/shots`, `exposure_tests`), 학습 데이터 | 생체 정보 | 박민우 Mac / 담당 팀원 |
| 빌드 폴더(`.build-*`, 약 8 GB) | 다시 만들 수 있음. 지금 보드에 올라간 것만 `glasses_now_20261220/`(안경), `glasses_now_20261219/cam/`(CAM)에 | - |
| 모델 학습 결과 | 팀원 저장소의 모델을 그대로 씀 | 담당 팀원 |
