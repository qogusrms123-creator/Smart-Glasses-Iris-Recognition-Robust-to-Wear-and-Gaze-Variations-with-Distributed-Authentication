# 안경 → V10 MPC 연결 경로 메모 (2026-12-07 ~ 12-08)

## 구성
- `include/iris_v10.h`, `glasses_s3/`: 기기용 V10 클라이언트(C99, 힙 없음). HD3+Q10, 복제 조각, Ed25519 서명(Monocypher 4.0.2), 모든 영수증 검증, 3-of-3 판정.
- `esp/`: ESP-IDF 전송(대상별 keep-alive mTLS esp_http_client, 작업 태스크 4개로 병렬).
- `host/v10_host.c`: Mac 빌드(libcurl). 같은 라이브러리로 실제 클러스터 시험.
- `server/iris_ingress.py`, `install_ingress.sh`, `make_ingress_pki.py`: 공개 mTLS 입구(Funnel TCP 통과 → 127.0.0.1 프록시 → 노드).
- `tests/`: `hd3_spec.py`(기준 구현), `test_vectors.py`, `creds_test.c`(자격 증명 판독기), `live_v10.py`, `vboard_v10.py`(QEMU).

## 확인된 결과
- 바이트 일치: SHA-256/HMAC/base64, Ed25519(RFC 8032 + cryptography 200건), 봉투 위조 거부, HD3+Q10 2,062건(실제 C2 62건 포함) 모두 일치.
- 실서버(테일넷): v7 HD3 등록 성공 1.8 s, 인증 7/7 평문과 일치, 위조 4종 모두 ABORT, 인증 2.83 s(파이썬 클라이언트 6.9 s).
- 공개 Funnel mTLS 경로: 인증 2.5–2.7 s, 평문과 일치, 위조 4종 ABORT. 첫 연결 1회 TLS 실패 → 티켓 요청 1회 재시도 추가.
- 입구 프록시: 인증서 없음/관리 경로/인증서-기기 불일치/청크/폐기 일련번호 모두 차단. systemd 노출 점수 1.2.
- QEMU 안경 이미지 → 공개 Funnel mTLS: 8/8 검출, 임베딩 보드와 8/8 비트 일치, MPC = 평문 5/5, 5번 연속 거부 뒤 기기 잠금 동작.
- QEMU의 SHA·AES-DMA 가속기 에뮬레이션 오류 → QEMU V10 이미지에서만 끔(보드 설정 그대로).
- 자격 증명은 앱 이미지가 아니라 암호화 NVS(`iris_secrets`의 `v10_*`, `provision.py` v10 절 / `v10_kit.py`)에서 읽음. 판독기 시험 22/22, 공급 시험 8/8, 이미지·플래시 평문 검색 없음.

## 서버 상태(되돌리기)
- A/B/C: `iris-ingress.service`(127.0.0.1:18443, A는 18444도). 끄기: `systemctl disable --now iris-ingress`.
- Funnel: A 443/8443, B·C 443 (`--proxy-protocol 1`). 끄기: `tailscale funnel --tcp=443 off` (A는 8443도). 이전 설정 백업 `~/tailscale_serve_before_ingress_20261207.json`(비어 있었음).
- 실험 기기는 v7(HD3)만 남음(v6 삭제됨).
- 버려진 PREPARED 조각 자동 정리 패치 적용(12-08, `party_node.py` `605849c4…`, 백업 `~/share_sweep_backup_20261208/`).

## 남은 일
- 실제 보드에서 V10 클라이언트 실행·시간 측정(인계 상태라 사용자 결정 필요).
- 실제 보드 flash encryption(가상 eFuse) 이미지에서 NVS 자격 증명 경로 확인.
- C 서버 공개 경로 복구 확인(12-08 18:00 미도달) 뒤 QEMU NVS 이미지로 전체 인증 재시험.
- 비밀(`~/IrisMPCLab/ingress_pki`, `glasses_s3/.full_lab_secrets/v10`)은 저장소 밖/무시됨. 커밋 안 함.
- 전체 정리: `../full_lab/GLASSES_V10_PATH_20261208.md`.
