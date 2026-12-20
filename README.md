# Iris Pay Glasses: 보안·연결

> 스마트글래스 홍채 인증 결제 시스템의 **보안과 연결** 부분
> 캡스톤 설계 14조 · 박민우 · v1.0 (2026-12-20, 최종 제출)

## 목차

1. [개요](#1-개요)
2. [주요 기능](#2-주요-기능)
3. [시스템 구조](#3-시스템-구조)
4. [보안 설계](#4-보안-설계)
5. [결과](#5-결과)
6. [기술 스택](#6-기술-스택)
7. [디렉터리 구조](#7-디렉터리-구조)
8. [빌드, 굽기, 실행](#8-빌드-굽기-실행)
9. [문서](#9-문서)
10. [한계와 향후 과제](#10-한계와-향후-과제)
11. [팀과 역할](#11-팀과-역할)
12. [라이선스와 외부 코드](#12-라이선스와-외부-코드)

## 1. 개요

스마트글래스(ESP32-S3)로 찍은 홍채로 본인을 확인해 결제를 승인하는 시스템입니다. 홍채 정보는 생체 정보라서 유출되면 바꿀 수 없습니다. 그래서 이 프로젝트는 **홍채 정보가 기기 밖 어디에서도 평문으로 드러나지 않는 것**을 목표로 했습니다.

- 안경은 홍채 임베딩을 기기별 키로 변환(cancelable)한 뒤 **조각 3개로 나눠** 서로 다른 클라우드의 서버 3곳에 보냅니다.
- 서버들은 조각만 가지고 MPC(다자간 보안 계산)로 유사도를 비교합니다. 어느 서버도 원래 값을 알 수 없습니다.
- 결제 단말의 QR을 안경의 카메라 모듈(ESP32-CAM)이 읽으면 인증이 시작되고, 세 서버가 서명한 판정이 모두 승인일 때만 결제가 통과합니다.

이 저장소는 그중 제가 맡은 장치 보안, 통신 보안, 서버 연결, 결제 시연을 담고 있습니다.

## 2. 주요 기능

| 기능 | 설명 |
|---|---|
| 장치 보안 | Secure Boot V2, Flash Encryption 설계와 리허설, 암호화 NVS에 기기 키 보관, 모델 무결성 확인, 시도 제한 |
| 메모리 보안 | TLS 메모리를 PSRAM 보안 풀에서만 쓰고 사용 뒤 지웠는지 확인 (잔여 0) |
| Cancelable 템플릿 | 기기별 키로 임베딩 회전(HD3) → 양자화(Q10). 키를 바꾸면 옛 템플릿을 폐기할 수 있음 |
| 안경 ↔ 서버 연결 | 비밀 분산 조각 생성, 기기 Ed25519 서명, mTLS, 서버 공개키와 MPC 회로 해시 고정, 3-of-3 판정 검증 |
| QR 무선 트리거 | ESP32-CAM이 QR 해독 → ESP-NOW + HMAC + 증가 카운터로 안경에 인증 요청 |
| 서버 하드닝 | 기기별 연속 실패 잠금, systemd 격리, 방화벽, 입구(ingress) 인증서 확인 |
| 결제 시연 | 상점 화면·관리자 화면, MPC 유사도 표시, USB 없이 무선 동작 |

## 3. 시스템 구조

```
 ┌───────────────┐  1회용 결제 QR
 │  상점 화면     │ ─────────────────┐
 └───────────────┘                  ▼
                          ┌───────────────────┐
                          │ ESP32-CAM          │  QR 해독 (quirc)
                          └─────────┬─────────┘
                ESP-NOW: 암호화 + HMAC-SHA256 + 증가 카운터
                                    ▼
 ┌──────────────────────────────────────────────────────────┐
 │ 스마트글래스 ESP32-S3                                       │
 │  촬영 3장 → 동공 크롭 → 홍채 분할 → INT8 임베딩 (팀 모델)     │
 │  → cancelable 변환 (기기별 키) → 비밀 분산 조각 3개 + 서명     │
 └───────────────┬──────────────────────────────────────────┘
                 │ Wi-Fi + mTLS (서버마다 인증서 확인)
     ┌───────────┼───────────┐
     ▼           ▼           ▼
 ┌────────┐ ┌────────┐ ┌────────┐
 │ A: GCP │ │ B: AWS │ │C: Azure│   MPC로 조각끼리 유사도 비교
 └────┬───┘ └────┬───┘ └────┬───┘   (평문 임베딩은 어디에도 없음)
      └──────────┼──────────┘
                 ▼
     세 서버가 각자 서명한 판정 → 안경이 서명 3개를 확인, 모두 승인일 때만 통과
```

## 4. 보안 설계

| 구간 | 위협 | 대응 | 근거 |
|---|---|---|---|
| CAM → 안경 | 신호 위조, 재전송, 임의 QR | ESP-NOW 암호화, 고정 MAC, HMAC-SHA256, 암호화 NVS에 저장한 증가 카운터, 분당 6회 제한, 결제 토큰 형식만 허용 | `QR_TRIGGER_20261219.md` |
| 안경 내부 | 펌웨어 변조, 플래시 덤프, 메모리 잔여 | Secure Boot V2, Flash Encryption, 암호화 NVS, 모델 해시 확인, PSRAM 보안 풀 | `PRODUCT_TLS_20261201.md`, `RESIDUE_RESULT_20261201.md`, `ATTACKER_CHECK_20261203.md` |
| 템플릿 | 템플릿 유출, 기기 간 연결 | 기기별 키로 변환한 cancelable 템플릿 | `MPC_EVAL_20261207.md` |
| 안경 → 서버 | 도청, 중간자, 가짜 서버 | mTLS(ECDHE-ECDSA), 서버 CA·공개키·회로 해시 고정, nonce, 기기 서명 | `GLASSES_V10_PATH_20261208.md` |
| 서버 | 서버 1곳 장악, 무차별 시도 | 조각 3개 분산, 3-of-3 서명 판정, 기기별 잠금, systemd 격리, 방화벽 | `MPC_SECURITY_PLAN_20261207.md` |

무선 트리거 방식은 ESP-NOW, BLE, SoftAP, UDP를 RAM 사용량과 공격면으로 비교해 골랐습니다. ESP-NOW는 RAM 128 B로 가장 가볍고, 열린 포트가 없습니다. 전체 위험 평가는 `SECURITY_REVIEW_20261219.md`에 있습니다.

## 5. 결과

모든 수치는 실제 보드 시리얼 로그나 실서버(GCP, AWS, Azure) 시험에서 나왔습니다.

| 항목 | 결과 |
|---|---|
| MPC 판정 = 평문 계산 | 135/135 일치 |
| Cancelable 정확도 | EER 1.97–1.98% (변환 전 1.98%, 손실 없음) |
| 키를 바꾼 뒤 옛 템플릿으로 인증 | 3/3 거부 |
| 블랙박스 공격 15종 (서명 위조, 재전송, 조각 바꿔치기, 범위 밖 값, 만료 티켓 등) | 15/15 차단 |
| 서버 응답 위조 4종, 입구 음성 시험 6종 | 전부 차단 |
| ESP-NOW 공격 (다른 키, 재전송, 등록 신호, 분당 7번째) | 전부 버림 |
| TLS 메모리 | 보안 풀 잔여 0, 할당 실패 0, 요청 중 내부 RAM 최저 약 58 KB |
| 전체 흐름 (USB 없이) | QR 인식 → 1.0초 뒤 안경 수신 → 약 14.5초 뒤 서버 세션 → 2초 뒤 판정 |
| 유사도와 판정 | 시연 4건 모두 기준(코사인 0.686) 비교 결과와 MPC 판정 일치 |

## 6. 기술 스택

| 영역 | 사용 기술 |
|---|---|
| 보드 | ESP32-S3 (안경, OV5640), ESP32 AI-Thinker CAM |
| 펌웨어 | C/C++, ESP-IDF 5.5, mbedTLS, ESP-DL (INT8 추론), ESP-NOW, quirc |
| 암호 | Ed25519 (Monocypher), ECDHE-ECDSA TLS, HMAC-SHA256, AES-XTS NVS 암호화 |
| 서버 | MP-SPDZ (복제 비밀 분산), Python, systemd, ufw, Tailscale |
| 도구 | Python 3.12 (빌드·굽기·평가 스크립트), QEMU (가상 보드) |

## 7. 디렉터리 구조

장치별로 나눴습니다. `glasses_s3/`는 안경(ESP32-S3), `cam_esp32/`는 QR 카메라(ESP32-CAM)로, 각각 따로 빌드됩니다. 두 보드가 공유하는 무선 프레임 코드(`iris_qr_frame.c`)는 양쪽에 같은 파일로 들어 있습니다.

```
.
├── README.md
├── glasses_s3/                   ★ 안경 (ESP32-S3)
│   ├── prebuilt/                 2026-12-20 이미지: rehearsal(USB 등록 가능), qrdemo(QR 시연판)
│   ├── b4_a_esp32s3_firmware/    펌웨어 (ESP-IDF 프로젝트: firmware_live/)
│   ├── iris_security/            보안 코드
│   │   ├── core/ esp/ include/   보안 라이브러리 (템플릿, 요청, 조각, TLS 풀)
│   │   ├── tests/                PC 단위 시험
│   │   ├── v10_device/           MPC 클라이언트, 서버 입구(server/iris_ingress.py)
│   │   ├── qr_link/              ESP-NOW 인증 프레임
│   │   ├── provision/            기기 비밀 → 암호화 NVS 키트
│   │   ├── mpc_eval/             실서버 평가 스크립트, 결과, 서버 패치(diff)
│   │   └── full_lab/             빌드·굽기 스크립트, 보드 시험 도구
│   ├── cancelable_fp32_bridge/   초기 실험: FP32 → INT8 + cancelable
│   ├── cancelable_pipeline_profile/  초기 실험: 파이프라인 RAM 측정
│   └── sparse_projection_c/      초기 실험: 희소 랜덤 투영
├── cam_esp32/                    ★ QR 카메라 (ESP32-CAM, 독립 ESP-IDF 프로젝트)
│   ├── prebuilt/                 2026-12-20 이미지
│   ├── main/                     QR 해독, ESP-NOW 전송 (main/qr_link/ = 공유 프레임 코드)
│   └── components/               quirc, esp32-camera, esp_jpeg
├── pay_demo/                     결제 시연 (PC 브리지, 상점·관리자 화면)
└── docs/
    ├── TIMELINE.md               작업 경과 (v0.1 ~ v1.0)
    ├── reports/                  단계별 보고서 (v0.1 ~ v1.0, model_support)
    └── evidence/board_logs/      실제 보드 시리얼 로그 (필터 거침)
```

가장 먼저 볼 코드:

| 파일 | 내용 |
|---|---|
| `glasses_s3/b4_a_esp32s3_firmware/firmware_live/main/iris_product_main.cpp` | 안경 제품 흐름 (부팅 검사 → 촬영 → 추론 → 변환 → 서버 요청) |
| `glasses_s3/iris_security/v10_device/esp/iris_v10_esp.c` | 조각 생성, 서명, mTLS 요청, 판정 검증 |
| `glasses_s3/iris_security/esp/iris_tls_pool.c` | PSRAM 보안 풀 |
| `glasses_s3/iris_security/qr_link/iris_qr_frame.c` | ESP-NOW 인증 프레임 (HMAC, 카운터), CAM과 공유 |
| `glasses_s3/b4_a_esp32s3_firmware/firmware_live/main/iris_qr_espnow.cpp` | 안경 쪽 QR 신호 수신 |
| `cam_esp32/main/cam_scanner.c` | CAM QR 해독과 전송 |

## 8. 빌드, 굽기, 실행

**필요한 것:** ESP-IDF 5.5, Python 3.12 (`pyserial`), ESP32-S3 안경 보드, ESP32-CAM. 명령은 저장소 최상위에서 실행합니다.

### 8.1 이미 빌드된 이미지로 지금 상태 복제

```bash
# 안경: 키트와 함께 굽기 (굽기 전 보드 전체를 백업하고, 실제 eFuse를 굽는 이미지는 거부)
IRIS_MODEL=V10CAM IRIS_V10=1 python glasses_s3/iris_security/full_lab/phase2_board.py <안경 포트> flash_virtual <키트 폴더>

# CAM
cd cam_esp32/prebuilt && python -m esptool --chip esp32 -p <CAM 포트> -b 460800 write_flash "@flash_args"
```

- `glasses_s3/prebuilt/qrdemo`는 QR로만 인증을 시작하는 시연판입니다.
- `glasses_s3/prebuilt/rehearsal`은 USB로 등록과 인증 시험을 할 수 있는 리허설판입니다.

### 8.2 소스에서 빌드

```bash
bash glasses_s3/iris_security/tests/run.sh                                                    # 보안 라이브러리 시험 (PC)
IRIS_MODEL=V10CAM IRIS_V10=1 bash glasses_s3/iris_security/full_lab/build_hardened.sh product_virtual                  # 안경 rehearsal
IRIS_MODEL=V10CAM IRIS_V10=1 IRIS_QR_DEMO=1 bash glasses_s3/iris_security/full_lab/build_hardened.sh product_virtual   # 안경 qrdemo
idf.py -C cam_esp32 -B build-cam -DIDF_TARGET=esp32 build                                     # CAM (엄격 빌드)
```

CAM은 기본이 엄격 빌드입니다. USB 호스트가 무장시킬 때만 전송하고, Wi-Fi와 소켓을 쓰지 않습니다. 자동 전송과 핫스팟 영상이 있는 시연용 무선 빌드가 필요하면 환경 변수 `IQS_WIRELESS_DEMO=1`을 주고 빌드합니다.

### 8.3 결제 시연

```bash
python pay_demo/bridge.py --cam <CAM 포트> --s3 <안경 포트> --mpc-ssh <서버 A 계정@주소>
# http://127.0.0.1:8090 (상점), http://127.0.0.1:8090/admin (관리자)
```

흐름은 다음과 같습니다.
1. 상점 화면에서 결제하기를 누르면 QR이 나옵니다.
2. CAM이 QR을 인식하고, 1초 뒤 안경이 홍채를 촬영합니다.
3. MPC 서버 3곳이 판정합니다.
4. 화면에 결제 완료 또는 실패 사유가 나옵니다.

### 8.4 기기 키트 (저장소에 없음)

기기 키, 인증서, Wi-Fi 비밀번호, CAM↔안경 HMAC 키는 펌웨어가 아니라 암호화 NVS 키트에 들어 있습니다. 보안상 이 저장소에는 넣지 않았습니다. 키트 없이 구우면 부팅은 되지만 자기 검사에서 멈추고, 인증은 하지 않습니다. 키트 만드는 방법은 `glasses_s3/iris_security/provision/README.md`에 있습니다.

> ⚠️ `product_secure` 이미지는 첫 부팅 때 실제 eFuse를 굽고, 되돌릴 수 없습니다. 모든 시험은 가상 eFuse(`product_virtual`)로 했습니다.

## 9. 문서

| 문서 | 내용 |
|---|---|
| [docs/TIMELINE.md](docs/TIMELINE.md) | 단계별 경과와 보고서 목록 |
| [MPC_EVAL_20261207.md](docs/reports/v0.3_mpc_link/MPC_EVAL_20261207.md) | 정확도, 공격, 시간, 서버 하드닝 평가 |
| [GLASSES_V10_PATH_20261208.md](docs/reports/v0.3_mpc_link/GLASSES_V10_PATH_20261208.md) | 안경 → 서버 경로 구현과 실측 |
| [QR_TRIGGER_20261219.md](docs/reports/v0.4_qr_trigger/QR_TRIGGER_20261219.md) | 무선 방식 비교와 QR 트리거 |
| [SECURITY_REVIEW_20261219.md](docs/reports/v0.4_qr_trigger/SECURITY_REVIEW_20261219.md) | 처음부터 끝까지 위험 평가 |
| [PAY_DEMO_20261220.md](docs/reports/v1.0_final/PAY_DEMO_20261220.md) | 결제 시연 구성과 결과, 시연 뒤 엄격 모드 복구 |
| [FINAL_STATE_20261220.md](docs/handover/FINAL_STATE_20261220.md) | **제출 기준 최종 상태** (보드·서버·보안 설정) |

## 10. 한계와 향후 과제

- **실제 eFuse는 굽지 않았습니다.** 모든 보드 시험은 가상 eFuse 리허설이라, 플래시를 덤프하면 시험용 비밀이 보입니다. 이 문제는 실제 eFuse를 구워야 해결됩니다.
- **인식 품질:** 연결·보안 경로는 끝까지 정상 동작하지만, 본인 눈이 거부되는 경우가 있습니다. 촬영 정렬과 모델의 문제입니다.
- **시연용 임시 설정은 모두 되돌렸습니다(2026-12-20 22:45).** 서버 연속 실패 잠금 복구, MPC 점수 기록 제거(로그에 남은 점수 줄도 삭제), 안경의 회로 해시 원복, CAM 엄격 빌드. 자세한 내용은 [FINAL_STATE_20261220.md](docs/handover/FINAL_STATE_20261220.md).
- **전원:** 배터리로 무선 운용을 시도했지만, 가진 배터리의 전압이 보드 입력 조건(ESP32-CAM 5 V 핀, 500 mA 이상)과 맞지 않아 보드가 안정적으로 켜지지 않았습니다. 최종 시연은 USB 전원(유선)으로 했고, 보드 사이 통신은 처음부터 무선(ESP-NOW)입니다.
- **향후 과제:** 생체 위조 방지(PAD), 판정을 결제 거래와 묶기, 기기 키 교체 절차, 서버 접근 권한 정리, 네트워크 ACL.

## 11. 팀과 역할

| 이름 | 담당 |
|---|---|
| **박민우** | 보안·연결: 장치 보안, cancelable 템플릿, 안경↔서버 mTLS 연결, QR 무선 트리거, 서버 하드닝, 보안 평가, 결제 시연 |
| 배현근 | 백엔드, MPC 서버 (V10, MP-SPDZ) |
| 김지원 | AI 모델 (동공 크롭, 분할, 임베딩), 전처리, 인식 평가 |
| 이재근 | 스마트글래스 하드웨어, 카메라, 보드, QR |

모델과 MPC 서버 본체는 팀원 작업입니다. 제가 서버에 적용한 변경은 `glasses_s3/iris_security/mpc_eval/server_patches_*`에 diff와 스크립트로 남겼습니다.

## 12. 라이선스와 외부 코드

`glasses_s3/` 안에 원래 라이선스 그대로 포함한 외부 코드가 있습니다: ESP-DL, esp32-camera, esp_jpeg, esp_new_jpeg (Espressif), quirc (Daniel Beer, ISC), Monocypher (CC0/BSD).

저장소에 넣지 않은 것: 기기 키, 인증서 개인키, CA 개인키, Wi-Fi 비밀번호, 보드 플래시 백업, 홍채 사진과 임베딩, 학습 데이터, 빌드 결과물. 서버 이름과 내부 주소가 들어 있으므로 이 저장소는 **비공개**로 둡니다.
