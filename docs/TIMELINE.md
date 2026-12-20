# 작업 경과: v0.1 ~ v1.0 (2026-11-22 ~ 12-20, 박민우)

다섯 단계로 나눠 진행했습니다. 단계마다 보고서를 `docs/reports/<버전>/` 폴더에 모았습니다. 보고서 파일 이름 끝의 `_YYYYMMDD`는 작성일이고, 날짜는 모두 `YYYY-MM-DD` 형식으로 적었습니다. 모든 숫자는 실제 보드 시리얼 로그나 실서버 시험에서 나왔고, 원본 로그는 `docs/evidence/board_logs/`에 있습니다.

| 버전 | 기간 | 목표 | 보고서 폴더 |
|---|---|---|---|
| v0.1 | 2026-11-22 ~ 11-26 | cancelable 템플릿 기반, 보안 라이브러리 첫 보드 탑재 | [reports/v0.1_foundation](reports/v0.1_foundation) |
| v0.2 | 2026-11-30 ~ 12-03 | 장치 보안 강화 (TLS 메모리, 오류 경로, Secure Boot·Flash Encryption 리허설) | [reports/v0.2_device_security](reports/v0.2_device_security) |
| v0.3 | 2026-12-04 ~ 12-08 | 안경 → MPC 서버 3곳 연결, 실 클러스터 평가, 서버 하드닝 | [reports/v0.3_mpc_link](reports/v0.3_mpc_link) |
| v0.4 | 2026-12-19 | ESP32-CAM QR 무선 트리거, 처음부터 끝까지 보안 평가 | [reports/v0.4_qr_trigger](reports/v0.4_qr_trigger) |
| v1.0 | 2026-12-20 | 팀 모델 교체 뒤 재검증, 결제 시연 | [reports/v1.0_final](reports/v1.0_final) |

## v0.1 기반 (2026-11-22 ~ 11-26)

| 날짜 | 한 일 | 위치 |
|---|---|---|
| 2026-11-22 | FP32 임베딩 → INT8 변환과 cancelable 변환 연결, 보드 실측 | `glasses_s3/cancelable_fp32_bridge/` |
| 2026-11-22 | 희소 랜덤 투영(sparse projection) C 구현과 보드 측정 | `glasses_s3/sparse_projection_c/` |
| 2026-11 | 촬영 → 추론 → 변환 전체 파이프라인 RAM 측정 도구 | `glasses_s3/cancelable_pipeline_profile/` |
| 2026-11-26 | 실제 안경 보드에서 단계별 보안 시험 (보안 라이브러리 첫 탑재) | `BOARD_TEST_20261126.md` |

## v0.2 장치 보안 강화 (2026-11-30 ~ 12-03)

| 날짜 | 한 일 | 보고서 |
|---|---|---|
| 2026-11-30 | 촬영 → 모델 → cancelable 변환 경로에 장치 보안 적용 | `PHASE1_REPORT_20261130.md` |
| 2026-12-01 | TLS의 RAM 사용과 단편화: 내부 RAM / PSRAM / 보안 풀 비교 | `TLS_LAB_RESULT_20261201.md` |
| 2026-12-01 | 해제한 메모리에 남는 비밀 비교 → PSRAM 보안 풀만 잔여 0 | `RESIDUE_RESULT_20261201.md` |
| 2026-12-01 | 제품 빌드에 TLS 전송과 PSRAM 보안 풀 적용 | `PRODUCT_TLS_20261201.md` |
| 2026-12-02 | TLS 오류 경로(끊김, 잘못된 인증서 등)의 누수·잔여 시험 | `ERROR_PATH_RESULT_20261202.md`, `BOARD_RESULT_20261202_EVENING.md` |
| 2026-12-02 | eFuse(Secure Boot V2, Flash Encryption) 리허설, 가상 eFuse로 굽지 않음 | `PHASE2_REHEARSAL_20261202.md`, `BOARD_DAY_KIT_20261202.md` |
| 2026-12-03 | 오류 경로 확대, 보안 개선 1·2, 보드를 손에 넣은 공격자 시험 | `FAULTS_WIDER_20261203.md`, `HARDENING_20261203.md`, `ATTACKER_CHECK_20261203.md` |

같은 기간에 팀 모델(B4 C, C2)을 보드에 올리고 검증하는 일도 도왔습니다: [reports/model_support](reports/model_support).

## v0.3 안경 → MPC 서버 연결 (2026-12-04 ~ 12-08)

| 날짜 | 한 일 | 보고서 |
|---|---|---|
| 2026-12-04 | 연결 방식 비교 (직접 TLS, 프록시, Funnel 등) | `MPC_LINK_COMPARE_20261204.md` |
| 2026-12-07 | 내 보안 설계와 팀원 V10 MPC 서버를 합친 최적안 | `MPC_SECURITY_PLAN_20261207.md` |
| 2026-12-07 | 실 클러스터 평가: 정확도, 공격 15종, 응답 시간, 서버 하드닝 | `MPC_EVAL_20261207.md` (스크립트 `glasses_s3/iris_security/mpc_eval/`) |
| 2026-12-08 | 안경 V10 클라이언트: mTLS ingress, 서명, 회로 해시 고정, 3-of-3 판정 검증 | `GLASSES_V10_PATH_20261208.md` (코드 `glasses_s3/iris_security/v10_device/`) |

## v0.4 QR 트리거와 보안 평가 (2026-12-19)

| 날짜 | 한 일 | 보고서 |
|---|---|---|
| 2026-12-19 | CAM → 안경 무선 트리거. ESP-NOW, BLE, SoftAP, UDP를 RAM과 보안으로 비교해 ESP-NOW + HMAC + 카운터 선택 | `QR_TRIGGER_20261219.md` (코드 `glasses_s3/iris_security/qr_link/`) |
| 2026-12-19 | QR부터 MPC 판정까지 위험 평가, 바로 고칠 것 반영 | `SECURITY_REVIEW_20261219.md` |

## v1.0 최종 (2026-12-20)

| 날짜 | 한 일 | 보고서 |
|---|---|---|
| 2026-12-20 | 안경 모델을 팀 V10 카메라 파이프라인(ESP-DL INT8)으로 교체하고 보안 경로 재검증 | `V10CAM_MODEL_20261220.md` |
| 2026-12-20 | 결제 시연: CAM이 실제 QR을 읽어 안경에 전달, 상점·관리자 화면, MPC 유사도 표시, USB 없이 무선 동작 | `PAY_DEMO_20261220.md` (코드 `cam_esp32/`, `pay_demo/`) |
| 2026-12-20 | 템플릿 정리와 v10 재등록, 시연 설정을 모두 되돌려 엄격 모드로 복구(잠금·회로·회로 해시·CAM 엄격 빌드) | `FINAL_STATE_20261220.md`, `PAY_DEMO_20261220.md` 4절 |
