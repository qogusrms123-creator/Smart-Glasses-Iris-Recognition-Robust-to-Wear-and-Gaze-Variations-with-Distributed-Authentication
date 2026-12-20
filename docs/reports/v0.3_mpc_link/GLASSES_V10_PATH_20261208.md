# 안경 → V10 MPC 연결 경로: 구현과 검증 (2026-12-07 ~ 12-08)

작성: 보안 담당 박민우 (Claude가 구현·실험·정리). 12-08 저녁부터는 **실제 안경 보드**에서도 돌렸다(12장, 가상 eFuse 제품 이미지).
실제 eFuse는 굽지 않았다. 1–11장의 안경 쪽 실행은 QEMU 가상 보드(`virtual_board/`)이고, **QEMU 시간은 보드 시간이 아니다**. 보드 시간은 12장만 쓴다.
원본 결과(점수 포함)는 저장소 밖 `~/IrisMPCLab/maclab-20261207/`(700)에 있다. 비밀(PKI, 실험용 자격 헤더)도 저장소 밖이거나 무시 목록에 있다.

## 0. 결론 먼저

1. **안경이 직접 V10에 붙는 경로가 끝까지 동작한다.** 실제 안경 사진 → (QEMU) C2 임베딩 → HD3 회전 + Q10 → 복제 조각 → Ed25519 서명 요청 → 공개 Funnel mTLS → A/B/C MPC → 서명된 영수증 3개 검증 → 3-of-3 판정. QEMU 임베딩은 보드와 **8/8 비트 일치**, MPC 판정은 평문 계산과 **5/5 일치**(나머지 3번은 서버 잠금이 정상적으로 막음, 4장).
2. **서버는 아무것도 믿지 않고 기기도 서버를 믿지 않는다.** 기기는 서버 응답을 다시 직렬화하지 않고 받은 바이트 그대로 서명을 검증한다. 위조 4종(티켓·준비·예약·결과 영수증)은 모두 ABORT.
3. **입구는 공개 인터넷에 열려 있지만 인증서 없이는 아무것도 못 한다.** Funnel TCP 통과 → 서버 안의 mTLS 프록시. 클라이언트 인증서, 인증서 CN = 요청 기기, 경로 허용 목록, 인증서별·IP별 속도 제한, 폐기 목록. 음성 시험 6종 모두 차단.
4. **QEMU 에뮬레이터의 암호 가속기 두 개가 틀렸다**(SHA는 틀린 해시, AES-DMA는 영원히 대기). 보드 문제가 아니다. QEMU 이미지에서만 끄고 보드 설정은 그대로 둔다(6장).
5. **서버 쪽 구멍 하나를 막았다:** 중간에 버려진 인증 세션의 조각이 다음 등록 때까지 남았다. 정리 패치를 A/B/C에 적용했고, 남아 있던 조각을 지운 뒤 새로 버려진 세션도 1–2분 안에 자동으로 지운다(7장). 팀원 시험 79/79.

## 1. 경로

```
안경(ESP32-S3)                                   공개 인터넷                    MPC 서버 A/B/C (각자)
C2 임베딩 128-D float
 └ HD3(K_dev,v) + Q10  ── 기기 키 회전(취소 가능)
 └ 복제 조각 A=[a,b] B=[b,c] C=[c,a]
 └ Ed25519 서명 1번(정규 메시지)
 └ keep-alive mTLS 4개 ─────────────────►  Tailscale Funnel TCP 통과  ──►  iris-ingress(127.0.0.1)
    (서버 CA 고정, 기기 인증서)               (TLS를 풀지 않음,                 mTLS 종료, CN=기기, 경로·속도·폐기
                                              PROXY v1로 원래 IP 전달)          └► 노드(tailnet IP)
 ◄── 서명된 영수증 3개(PREPARED/RESERVED/최종) 검증, iris_final 소스 해시 고정, 3-of-3
```

프로토콜 순서: 티켓(A 코디네이터, `/session/start`) → `/nonce` ×3 → 서명 1번 → `/auth/prepare` ×3 → `/auth/reserve` → `/auth/run` → `GET /status`(Bearer 상태 토큰) → 최종 영수증 3개. 등록은 stage → activate.
같은 단계의 세 서버 호출은 병렬이다(작업 태스크 4개).

## 2. 기기 클라이언트 (`iris_security/v10_device/`)

- C99, 힙을 쓰지 않는다. 작업 공간은 정적(ESP에서는 PSRAM).
- Ed25519는 Monocypher 4.0.2(소스 고정, `SOURCE.txt`에 sha256).
- JSON은 엄격한 스캐너로 읽는다(중복 키, 남는 바이트, 잘못된 base64 거부).
- 티켓 키 9개 고정, 영수증의 세션·역할·단계·조각 해시·프로그램·소스 해시를 모두 대조한다.
- 실패하면 세 서버 모두에 취소를 보낸다. 예약 혼잡(503 `mpc_busy`)은 잡은 노드를 풀고 새 세션으로 최대 3번까지 다시 한다.
- 첫 연결 TLS 실패에 대비해 티켓 요청만 1번 다시 한다.
- 임베딩은 한 번 쓰고 지운다. QEMU에서 `/infer` 없이 두 번째로 부르면 `dev:no_embedding:run_infer_first`.

## 3. 바이트 일치 검증 (Mac)

| 항목 | 결과 |
|---|---|
| SHA-256 / HMAC | 170/170 |
| base64(엄격) | 70/70 |
| Ed25519 | RFC 8032 벡터 + `cryptography`와 무작위 200건 일치 |
| 서버 봉투 위조 | 모든 변형 100% 거부 |
| HD3 + Q10 | 2,062/2,062 바이트 일치(실제 C2 62건 포함), 전부 회로 노름 범위 안, 내적 오차 ≤ 0.0013 |

## 4. 실서버 결과

| 경로 | 결과 | 시간(한 번 인증) |
|---|---|---|
| 테일넷 직접(Mac, C 클라이언트) | v7 HD3 등록 1.8 s, 인증 7/7 평문 일치, 위조 4종 ABORT | 2.83 s (파이썬 클라이언트 6.9 s) |
| 공개 Funnel mTLS(Mac) | 본인 ACCEPT ×3, 타인 DENY, 위조 4종 ABORT | 2.5–2.7 s |
| **QEMU 안경 이미지 → 공개 Funnel mTLS** | 8/8 검출, 임베딩 8/8 보드와 비트 일치, MPC = 평문 5/5 | 4.6–4.7 s(첫 번 6.5 s), QEMU 값 |

QEMU 실행의 판정 내용:
- 실제 사진이 남아 있는 P1(본인) 장면은 3장뿐이고 모두 어려운 조건(preset 3·5)이다. 평문 점수도 임계값 719,557 아래(18만–66만)라 **DENY가 맞다**. 경로가 아니라 모델 정확도 문제다(`MPC_EVAL_20261207.md` 4.2).
- 연속 5번 거부 뒤 6번째부터 A가 `device_locked_retry_after_899s`로 막았다. **12-07에 넣은 기기 잠금이 공개 경로에서도 동작한다.** 실험 기기는 15분 뒤 자동으로 풀린다.
- 메모리(QEMU): 내부 RAM 최소 여유 145 KB, PSRAM 여유 4.43 MB. 한 번 인증은 HTTP 요청 25–34개다.
- QEMU에서 예약 단계가 2.6 s 걸린 것은 5초 간격으로 연달아 인증해서 직전 MPC가 아직 정리 중이었기 때문이다(`mpc_busy` 재시도). 한 사람이 쓰는 경우에는 Mac 시험처럼 0.15 s다.
- QEMU 시간은 소프트웨어 SHA/AES와 에뮬레이션이 섞인 값이라 보드 시간으로 쓰지 않는다. 보드 시간은 보드 로그로만 잰다.

## 5. 공개 입구 (`server/iris_ingress.py`)

- Funnel `--tcp` + `--proxy-protocol 1`: Tailscale은 TLS를 풀지 않는다. TLS 종료와 인증서 검사는 우리 서버 안에서만 한다.
- 인증서 두 계열: **서버 CA**(기기에 고정, ts.net 서버 인증서 서명), **기기 CA**(프록시가 신뢰). P-256.
- 검사: 클라이언트 인증서 필수, CN = 요청 본문의 기기, 경로 허용 목록(관리 경로 없음), 청크 본문 거부, 인증서별·IP별 토큰 버킷, 폐기 일련번호 파일(바뀌면 다시 읽음).
- systemd: DynamicUser, LoadCredential(키는 서비스만 읽음), 노출 점수 1.2.
- 음성 시험 6종 차단: 인증서 없음, 관리 경로, 인증서-기기 불일치, 신뢰하지 않는 서버, 청크 본문, 폐기된 일련번호.
- 배치: A 443(노드)·8443(코디네이터), B 443, C 443. 이전 serve 설정은 세 대 모두 비어 있었다(백업 `~/tailscale_serve_before_ingress_20261207.json`).

## 6. QEMU에서 찾은 에뮬레이터 한계 (보드와 무관)

처음에는 QEMU 이미지의 모든 연결이 `-0x2700`(인증서 검증 실패)이었다. 같은 mbedTLS 3.6.6을 Mac에서 컴파일하면 같은 체인을 받아들였다.
기기 안에서 검증을 쪼개 봤다(`iris_v10_virtual.cpp`의 `X509_SELFCHECK` / `X509_SPLIT`, 네트워크 없이 1번):

| 설정 | SHA 가속기 = 소프트웨어 SHA | 소프트웨어 해시로 ECDSA | 결과 |
|---|---|---|---|
| HW SHA 켬 | **아니오** (430바이트 TBS) | 통과 | 체인 거부 flags 0x8 |
| HW SHA 끔 | 예 | 통과 | 체인 통과 |

SHA를 끄자 핸드셰이크가 더 나아갔지만 멈췄다. gdb로 QEMU에 붙어 보니 CPU1이 `aes_hal_wait_done()`에서 돌고 있었다(Finished 메시지를 GCM으로 암호화할 때, PSRAM 버퍼, AES-DMA가 끝났다고 알리지 않음).
→ `build_hardened.sh`에서 **`IRIS_V10=1` 가상 이미지에만** `MBEDTLS_HARDWARE_SHA`, `MBEDTLS_HARDWARE_AES`를 끈다. MPI 가속기는 QEMU에서도 맞아서 켜 둔다.
보드 이미지 설정은 바뀌지 않는다. 12-01 보드 TLS 실험은 하드웨어 가속기로 P-256 ECDSA와 PSRAM 풀을 통과했다. 다만 **이 V10 클라이언트 자체는 아직 실제 보드에서 돌려 보지 않았다**(8장).

디버깅용으로 `run_virtual_board.sh`에 `VBOARD_GDB=1`(QEMU gdb 스텁 127.0.0.1:1234)을 추가했다.

## 7. 서버 쪽 발견과 적용: 버려진 PREPARED 세션의 조각 (12-08 01:29 적용)

- 준비(prepare)까지 하고 그 뒤 기기가 사라지면, 서버는 그 세션의 조각 쌍을 만료시키지 않았다. 다음 등록 때까지 남았다. 적용 전 서버마다 2개 남아 있었다(위조 시험 때 생김).
- 조각 하나로는 아무것도 알 수 없지만(복제 3분할), 필요 없는 생체 유래 데이터가 DB에 남는 것은 최소 보관 원칙에 어긋난다.
- 패치 `iris_security/mpc_eval/server_patches_20261208/patch_share_sweep.py`
  - `party_node.py`에 `sweep_expired_shares()`를 추가하고, 하트비트 스레드에서 30 s마다(시작할 때 1번) 돌린다.
  - 인증 PREPARED는 nonce 만료 + 5 s 뒤 `EXPIRED`로 바꾸고 `share_pair=''`로 지운다. 등록 PREPARED는 만료 + 등록 대기 창(3600 s) + 5 s 뒤에 같게 처리한다.
  - **nonce 행이 이미 없는 PREPARED는 바로 지운다.** 서버는 nonce 행을 만료 2시간 뒤에 지우고, prepare·reserve·run·stage는 nonce 행이 없으면 모두 거부한다. 처음 패치는 이 경우를 놓쳤다. 서버의 버려진 세션 2개가 모두 이 경우라서 배포 직전 읽기 전용 점검에서 찾아 고쳤다.
  - `MANIFEST_SHA256.json` 해시도 정확히 바꾼다. `party_node.py` `a48d5f15…` → `605849c4…`.
- 논리 시험(`test_share_sweep.py`) 통과:
  - 지움: 죽은 인증·등록 세션, nonce 행 없는 인증·등록 세션.
  - 그대로: 살아 있는 세션, 유예 중, STAGED, 창 안의 등록.
  - 두 번째 실행은 (0, 0).

| 단계 | 결과 |
|---|---|
| 백업 | 서버마다 `~/share_sweep_backup_20261208/`(700): 원래 `party_node.py`, 매니페스트, 패치, 배포 스크립트 |
| 적용 순서 | B → A → C, 한 대씩 `iris4-party-*` 재시작. `verify_release.py` 3/3 통과 |
| 시작 때 정리 | 세 서버 모두 `SWEEP expired prepared sessions auth=2 enroll=0`. PREPARED 0, 조각 남은 세션 0 |
| 공개 Funnel 실인증(패치 뒤) | 본인 ACCEPT 3/3(2.5 s), 평문과 3/3 일치, 위조 4종 ABORT |
| 자동 정리 | prepare 위조 시험이 일부러 남긴 세션을 약 1–2분 뒤 세 서버가 각자 지움(`auth=1`) |
| 팀원 시험 `run_tests.py`(B, 임시 복사본) | **79/79** |
| Mac 팀원 패키지 사본 | 같은 최종 패치 적용(`605849c4…`), `verify_release.py` 통과 |

- 시험 중 실험 기기(`mac-lab-20261207-0001`)가 연속 DENY 6회로 잠겼다(QEMU 5회 + Mac 1회, 규칙대로). 세 서버에서 `unlock-device`로 감사 사유를 남기고 풀었다. 그 뒤 본인 ACCEPT로 연속 횟수도 0이다. 팀원 기기는 건드리지 않았다.
- 되돌리기: 서버마다 `cp -p ~/share_sweep_backup_20261208/{party_node.py,MANIFEST_SHA256.json} ~/MP-SPDZ/iris-secure-v10/ && sudo systemctl restart iris4-party-<a|b|c>`. 이미 지운 조각은 되돌아오지 않는다(의도된 결과).

## 8. 남은 일과 이번에 못 본 것

1. **실제 보드에서 V10 클라이언트 실행.** 하드웨어 SHA/AES/MPI로 TLS 4개, 보드 로그로 시간 측정. 인계 상태를 깨므로 사용자 결정이 필요하다.
2. ~~자격 증명 공급~~ → 11장에서 암호화 NVS로 옮겼다. 남은 것: 실제 보드의 flash encryption(가상 eFuse 리허설 이미지)에서 같은 경로 확인.
3. 기기 인증서 폐기 운영: 폐기 일련번호 파일을 세 서버에 같이 배포하는 절차.
4. 공개 SSH 22는 사용자 결정으로 열어 둔 상태다.

## 9. 되돌리기

- 입구: `sudo systemctl disable --now iris-ingress` (A/B/C).
- Funnel: `sudo tailscale funnel --tcp=443 off` (A는 `--tcp=8443`도).
- QEMU 전용 설정: `build_hardened.sh`의 `IRIS_V10` 블록(가상 모드에서만 적용).
- 실험 기기 템플릿: 서버에는 v7(HD3)만 남아 있다.

## 10. 파일

| 위치 | 내용 |
|---|---|
| `iris_security/v10_device/include`, `src` | 기기 클라이언트 |
| `iris_security/v10_device/esp` | ESP-IDF 전송(mTLS keep-alive 4개), 암호화 NVS 자격 증명 읽기 |
| `iris_security/provision/provision.py` `"v10"` 절, `v10_kit.py` | V10 자격 증명 공급 |
| `iris_security/v10_device/host` | Mac 클라이언트(libcurl), 위조 주입 `--tamper` |
| `iris_security/v10_device/server` | 입구 프록시, PKI 도구, 설치 스크립트 |
| `iris_security/v10_device/tests` | 기준 구현, 벡터 시험, 실서버 시험, QEMU 시험 |
| `b4_a_esp32s3_firmware/firmware_live/main/iris_v10_virtual.*` | QEMU 전용 `/v10/auth`, `/v10/enroll` |
| `iris_security/mpc_eval/server_patches_20261208/` | 조각 정리 패치, 논리 시험 |
| `~/IrisMPCLab/maclab-20261207/live_v10_*.json`(12-08 패치 뒤 실행 포함), `vboard_v10_20261208.json` | 결과 원본(저장소 밖) |

## 11. 자격 증명을 이미지에서 암호화 NVS로 (12-08 저녁)

**전:** QEMU V10 이미지가 실험용 헤더(`iris_v10_lab_creds.h`)를 컴파일해 넣었다. 기기 Ed25519 씨앗, HD3 회전 루트, 기기 TLS 키가 앱 이미지 안에 평문으로 있었다.
**후:** 제품과 같은 키 저장소를 쓴다. 앱 이미지에는 비밀이 없다.

| 위치 | 내용 |
|---|---|
| `nvs_keys` (0x7E0000, 4 KiB, `encrypted`) | NVS XTS 키. 제품에서는 flash encryption이 보호한다. QEMU에는 flash encryption이 없어서 평문(실험 전용) |
| `iris_secrets` (0x7F0000, 64 KiB, NVS 암호화) | 네임스페이스 `iris_keys`의 `v10_*` 14개: 기기 ID·버전, 회전 루트, Ed25519 씨앗, 코디네이터·A/B/C 공개키 고정, `iris_final.mpc` 해시, URL 4개, 입구 서버 CA, 기기 인증서·키 |

- **기기:** `v10_device/src/iris_v10_creds.c`가 항목 14개를 엄격하게 읽는다.
  - 정확한 길이, NUL 1개로 끝나는 텍스트, https URL, 소문자 hex, PEM 틀을 검사한다. 전부 0인 비밀은 거부한다.
  - 하나라도 틀리면 구조체 전체를 지우고 틀린 항목 이름을 돌려준다.
  - `esp/iris_v10_esp_creds.c`는 `nvs_keys`에서 XTS 키를 읽어 `iris_secrets`를 열고, 읽은 뒤 바로 닫는다(XTS 키 사본도 지운다). 이미 평문으로 열린 파티션은 거부한다.
  - 자격 증명은 첫 `/v10` 호출 때 내부 RAM에 한 번 읽는다(PSRAM 아님).
- **공급:** `provision/provision.py`에 `"v10"` 절을 추가했다.
  - 기존 공유 수신자 절과 Wi-Fi는 이제 선택이다. 둘 중 하나(기존 절 또는 v10)는 있어야 한다.
  - 기기 규칙으로 미리 검사한다: ID `[A-Za-z0-9_-]{1,48}`, 인증서 CN = 기기 ID, P-256, clientAuth, 공개키 4개가 모두 다름, URL https.
  - 씨앗·루트는 주어지지 않으면 새로 만든다. 매니페스트에 서버에 등록할 Ed25519 공개키를 적는다.
  - 다른 경우처럼 독립 판독기로 복호화해 되읽고, 이미지 안에 평문 비밀이 없는지 확인한다.
  - `provision/v10_kit.py`: 실험 기기 자료로 QEMU용 두 파티션을 만든다(`glasses_s3/.provision/v10-virtual`, 무시됨, 700).
- **QEMU:** `partitions_virtual_v10.csv`(제품과 같은 위치). `run_virtual_board.sh`는 `IRIS_V10=1`이면 키트를 매니페스트 오프셋 검사 뒤 같이 굽는다.

| 시험 | 결과 |
|---|---|
| 기기 판독기 호스트 시험 `tests/creds_test.c` (정상 1 + 잘못된 항목 21) | **22/22** |
| `provision/test_provision.py` (기존 7 + V10 1: 항목·되읽기·새 씨앗·거부 11종) | **8/8** |
| 앱 이미지(.bin, .elf)에서 씨앗·루트·TLS 키(PEM 줄, 원시 스칼라) 평문 검색 | 없음 |
| QEMU 8 MB 플래시 전체에서 같은 검색 | 없음 (QEMU에서는 XTS 키만 평문, 제품은 flash encryption) |
| QEMU 부팅 → 첫 호출에 NVS에서 읽기 | `device mac-lab-20261207-0001 v7`, 40 ms |
| NVS에서 읽은 인증서로 공개 mTLS | 코디네이터 티켓 성공, A/B 연결 성공 |
| 전체 인증 (18:00 1차) | C 서버 미도달로 ABORT(`C:/nonce:transport`). C(Azure VM)가 꺼져 있었다 |
| 전체 인증 (19:20 재실행, C 재부팅 뒤) | **2/2 판정 완료, 평문과 2/2 일치, 임베딩 2/2 비트 일치.** P1·P2 모두 DENY(이 QEMU 프레임은 평문도 DENY, 8프레임 실행과 같음). NVS 읽기 41.6 ms. QEMU 벽시계 6.31 s / 4.66 s(보드 시간 아님). `vboard_v10_nvs_20261208.json` |
| 서버 기록 확인(읽기 전용) | A/B/C 모두 같은 결정 기록, 연속 DENY 2회(잠금 한도 5 미만) |

- 옛 헤더 방식은 더 쓰지 않는다. `tools/make_lab_header.py`와 `glasses_s3/.full_lab_secrets/v10/iris_v10_lab_creds.h`(무시됨)는 남아 있다.

## 12. 실제 안경 보드에서 V10 (12-08 19:20–20:10)

보드가 다시 연결돼 있어(`/dev/cu.usbmodem1201`) QEMU 대신 실제 보드에서 돌렸다. 이 장의 시간은 모두 **보드 시리얼 로그**에서 잰 값이다.

### 12.1 바꾼 것

- **제품 이미지에 V10 경로** (`firmware_live/main/iris_product_main.cpp`, `IRIS_V10_PRODUCT`): `build_hardened.sh product_virtual` + `IRIS_V10=1` (빌드 폴더 `.build-product-virtual-c2-v10`). 가상 eFuse 리허설 이미지에서만 허용(CMake가 막는다).
  - 부팅: 모델 해시 → Secure Boot·FE 확인 → TLS 풀 → 암호화 `iris_secrets`에서 V10 자격 증명 14개를 읽기(옛 수신기 설정은 쓰지 않음) → Wi-Fi.
  - 요청 1번: 촬영 → B4 C2 → 기기에서 HD3(K_dev,v)+Q10 → **바로 사진·시트·마스크·모델 메모리 지움** → V10.
  - TLS: 연결 4개(코디네이터, A, B, C)의 mbedTLS 메모리는 **모두 PSRAM 보안 풀(256 KiB)** 에서만 나온다(풀 주인 = V10 I/O 태스크 4개, `iris_v10_esp_tasks`). 요청이 끝나면 연결을 닫고 풀을 지우고 다시 읽어 확인한다. 남은 할당(leaked)이나 잔여 바이트가 있으면 기기가 멈춘다(옛 경로보다 엄격: leaked는 다음 요청의 use-after-free가 된다).
  - 기기 잠금: ACCEPT만 성공, DENY·ABORT·검출 실패는 실패로 센다(3번이면 30 s, 기록은 암호화 NVS).
- **키트**: `v10_kit.py --board --wifi-ssid <SSID>` → `glasses_s3/.provision/v10-board`(무시됨, 0700). 제품 파티션 표(`partitions_product_virtual.csv`) + Wi-Fi. 비밀번호는 사용자가 터미널에서 직접 입력(화면에 안 보임).
- **굽기 도구**: `phase2_board.py`가 `IRIS_V10=1`이면 `-v10` 빌드를 쓰고, 키트에 V10 절이 있는지 맞춰 본다.

### 12.2 순서

| 단계 | 결과 |
|---|---|
| 보드 전체 백업 | `.board_backup/20261208_192325` (8 MiB, 다시 읽어 해시 일치) = 인계 이미지 |
| 빌드 | 성공. `TLS_HARDENING_CHECK PASS`, `SECURITY_OPTION_CHECK PASS`(가상 eFuse). 앱 0x6E1000, 11% 여유 |
| `check_virtual` → `flash_virtual` → `run_virtual` | 서명·표·키트 해시 통과. 첫 부팅 약 50 s(가상 FE) 뒤 `trigger_wait`. 자격 증명 읽기 16.7 ms, `network=1` |
| 실제 eFuse | 쓰기 전후 모두 공장 상태(`efuse_check`) |
| v7 인증 1번 | **DENY**(3자 판정 완료). v7은 PC 쪽 사진으로 등록한 템플릿이라 보드 카메라와 맞지 않는다 |
| 서버 v8 승인 | A/B/C DB 백업(`~/v8_backup_20261208/`, 무결성 ok) 뒤 `authorize-version --version 8` |
| 보드로 v8 등록 | **ACCEPT**(서버 3곳 활성, v7 템플릿 삭제). 검출 실패 2번 뒤 성공 |
| 보드로 v8 인증 | **ACCEPT**. 서버 3곳 기록 `auth v8 COMPLETE ACCEPT`, 템플릿은 v8 하나 |
| 같은 v8로 다시 등록 | 서버가 거부 `A:/enroll/prepare:version_already_enrolled` → ABORT (설계대로) |

### 12.3 보드 시간 (시리얼 로그)

| 단계 | v7 인증 (DENY) | v8 등록 | **v8 인증 (ACCEPT)** |
|---|---|---|---|
| 촬영 | 276 ms | 305 ms | 269 ms |
| B4 C2 추론 (디코드 ~0.5 s, 검출 ~0.16 s 포함) | 7 228 ms | 7 223 ms | 7 222 ms |
| HD3 + Q10 | 161 ms | 154 ms | 154 ms |
| V10 | 18 482 ms | 17 086 ms | **7 992 ms** |
| 　티켓 | 12 748 | 12 775 | 2 330 |
| 　nonce ×3 | +2 737 | +2 734 | +2 723 |
| 　prepare → 결과 | +2 954 | +1 532 | +2 896 |
| **눈 → 판정** | 26.1 s | 24.8 s | **15.6 s** |
| TLS 풀 최대 / 남은 할당 / 실패 | 115 236 / 0 / 0 | 113 860 / 0 / 0 | 115 284 / 0 / 0 |
| 내부 RAM 최저 여유 | 8 056 B | 8 056 B | 8 040 B |

### 12.4 찾은 문제

1. **첫 TLS 연결이 멈춘다.** 코디네이터 첫 연결이 A ingress의 핸드셰이크 제한(10 s)에 걸려 끊겼고(`-0x7280`, 서버 로그 `handshake failed`), 재시도는 1.9 s에 성공했다. → **원인은 기기가 아니라 ingress 코드였다(12.6).** 이것만 없애면 V10은 약 8 s, 눈 → 판정은 약 15.6 s.
2. **내부 RAM 여유가 8 KB까지 내려간다.** → 영역별 최저값을 더한 측정 오류였다. 실제로는 일반 DRAM이 TLS 연결 4개로 바닥나 예약 영역을 썼고, 스택·버퍼를 줄여 고쳤다(12.8).
3. **검출 실패가 잦다.** 7번 중 3번이 홍채를 찾지 못했다(서버로는 안 보냄). 착용 위치와 촬영 시점 문제다. 시리얼 포트를 열면 보드가 재부팅되므로, 요청은 부팅해 둔 뒤 Enter로 보내는 방식이 낫다. 제품 이미지는 검출 허용치 0(데모·QEMU는 0.20).
4. **추론 7.2 s가 가장 길다.** V10 네트워크(8 s)와 비슷한 크기다.

### 12.5 지금 상태와 되돌리기

- 보드: `.build-product-virtual-c2-v10` + `v10-board` 키트(v8, 시험용 핫스팟). **가상 eFuse라 플래시를 덤프하면 키트의 비밀(기기 키, HD3 루트, TLS 키, Wi-Fi 비밀번호)이 드러난다.** 시험이 끝나면 핫스팟 비밀번호를 바꾼다.
- 인계 이미지로 되돌리기: `phase2_board.py PORT erase_virtual` 뒤 `board.py PORT restore`(가장 최근 백업 `20261208_192325`가 인계 이미지).
- 서버: 실험 기기 템플릿은 v8만 남았다. 되돌릴 필요가 있으면 각 서버의 `~/v8_backup_20261208/party_state.sqlite3`(서비스를 멈추고 복사).
- 기록: 걸러낸 보드 로그 `full_lab/logs/virtual_*_20261208_*.txt`, `v10_interactive_20261208_201012.txt`(MAC 없음). 원본은 `glasses_s3/.efuse/`(무시됨).

### 12.6 첫 연결 멈춤의 원인: ingress의 PROXY 헤더 경쟁 (12-08 20:30–21:10)

**좁혀 간 순서**

| 확인 | 결과 |
|---|---|
| 기기 쪽 (ping/cping 약 45번 부팅, 카메라 사용 여부, 내부 RAM 67 KB·최대 블록 31 KB) | 기기 원인 아님. 멈춤은 특정 순간에만, 대상과 상관없이 생겼다 |
| 서버 쪽 시각 대조 | 보드 멈춤 3번(19:35:06, 19:50:03, 20:26:46)이 모두 A ingress `handshake failed`와 같은 초 |
| A의 lo:18444를 타이밍만 기록 (`lo_sniff.py`, 내용 없음) | PROXY 헤더(51 B)와 ClientHello(163 B)가 **2 ms 간격으로 도착해 ACK까지 됐는데 ServerHello가 끝내 안 나갔다.** 4 s 뒤 기기가 끊었다. 정상일 때는 1 ms 안에 ServerHello |
| A 부하·메모리 | 정상 (tailscaled 경로 변경 로그가 같은 때 있었지만 바이트는 이미 ingress에 도착해 있었다) |
| **재현** (`proxy_race.py`, A의 운영 ingress에 PROXY+ClientHello) | 두 번 나눠 쓰면 1–4 ms에 응답, **한 번에 쓰면 4번 중 4번 무응답** |

**원인.** `iris_ingress.py`는 PROXY 줄을 `StreamReader.readuntil`로 읽은 뒤 `start_tls`를 불렀다. ClientHello가 PROXY 줄과 같은 읽기에 들어오거나 `start_tls` 전에 도착하면(`wait_for`가 별도 태스크라 이벤트 루프 한 바퀴가 끼어든다) 그 바이트는 StreamReader 버퍼에 남고 TLS 층은 받지 못한다. 서버는 ClientHello를 기다리고, 기기는 ServerHello를 기다리다 시간 초과. Funnel이 두 조각을 얼마나 붙여 보내느냐에 따라 확률적으로 나서 "첫 연결"·"A만"처럼 보였다. B·C도 같은 코드다(해시 `915c3d98…`).

**고침** (`v10_device/server/iris_ingress.py`): 직접 accept하고, PROXY 줄은 커널 버퍼를 `MSG_PEEK`로 보고 **그 줄 길이만큼만** 꺼낸 뒤(최대 107 B), 소켓을 `loop.connect_accepted_socket(ssl=…)`에 넘긴다. ClientHello는 커널에 남아 있다가 TLS 층이 직접 읽는다. 나머지(인증서 확인, 경로 제한, 속도 제한, 로그)는 그대로.

**오프라인 시험** (A의 임시 폴더, 일회용 PKI, 포트 18544/18545, 운영 서비스와 무관, 끝나고 삭제)

| 경우 | 기존 | 고친 것 |
|---|---|---|
| PROXY, 200 ms 뒤 ClientHello | 200 | 200 |
| PROXY+ClientHello 한 번에 | **무응답 ×2** | 200 (46 ms) ×2 |
| PROXY 앞 10 B, 300 ms 뒤 나머지+ClientHello | **무응답** | 200 |
| PROXY 아닌 헤더 | 닫음 | 닫음 |

**기기 쪽 보완** (이미 보드에 있음): 촬영·추론 동안 4개 대상에 미리 연결(`iris_v10_esp_warm_start/wait`, 4 s, 1번 재시도). ingress를 고치면 미리 연결이 실패할 일이 없어지고, 성공하면 V10에서 TLS 핸드셰이크 4번(약 2 s)이 빠진다.

**배포 (12-08 21:05–21:06).** A/B/C 모두 `/opt/iris-ingress/iris_ingress.py.bak_20261208_915c3d98`로 백업 → 새 파일(해시 `1d60b353…`) 설치 → `systemctl restart iris-ingress` → `active`. `proxy_race.py`로 한 번에/나눠 쓰기 모두 1–3 ms에 응답(A 18443·18444, B·C 18443). **되돌리기:** 백업 파일을 `install -m 644 -o root -g root`로 다시 놓고 재시작.

**배포 뒤 보드 (시리얼 로그)**

| 시험 | 결과 |
|---|---|
| 재부팅 4번, 부팅 직후 ping (4개 대상) | 16번 모두 성공, 새 연결 1.3–3.1 s |
| 재부팅 2번, 눈 없이 verify (미리 연결) | `warm_ok=4` 2번, 촬영 뒤 기다림 268 / 49 ms (고치기 전: `warm_ok=2`, 6 945 ms) |
| 실제 눈 verify 4번 | 검출 실패 2번(서버로 안 보냄, 둘 다 `warm_ok=4`), **DENY 1번(3자 판정 완료)**, 그 뒤 기기 잠김 1번 |
| 서버 3곳 `handshake failed` (보드 쪽, 재시작 이후) | 0 |

**V10 시간 비교 (보드)**

| 단계 | 12.3 v8 인증 (미리 연결 없음) | 배포 뒤 v8 인증 (미리 연결) |
|---|---|---|
| 촬영 | 269 ms | 302 ms |
| 추론 (그중 JPEG 디코드) | 7 222 (497) | **9 123 (2 373)** |
| HD3 + Q10 | 154 | 158 |
| V10 | 7 992 | **3 873** |
| 　티켓 | 2 330 | 435 |
| 　nonce ×3 | +2 723 (누적 약 5 053) | 누적 924 |
| 　prepare → 결과 | +2 896 | 누적 3 872 (polls 5) |
| **눈 → 판정** | 15.6 s | **13.5 s** |
| TLS 풀 최대 / 남은 할당 | 115 284 / 0 | 121 292 / 0 |
| 내부 RAM 최저 여유 | 8 040 B | 8 080 B |

- 미리 연결 덕분에 V10은 약 4.1 s 줄었지만, **JPEG 디코드가 0.5 s → 2.4 s로 늘어** 순이득은 약 2.1 s였다. 핸드셰이크 4개(우선순위 5, 코어 고정 없음)가 디코드하는 메인 태스크(낮은 우선순위)를 밀어낸 것으로 보인다. 신경망 부분(약 6.7 s)은 그대로였다(핸드셰이크가 디코드 동안 끝남).
- 판정이 DENY인 것은 이번 촬영이 v8 템플릿과 맞지 않았기 때문이다(연결 문제와 무관). 서버 잠금 기준(5번 DENY → 15분)에는 1번으로 들어간다.
### 12.7 미리 연결의 CPU 자리 (12-08 21:15–22:00)

I/O 태스크(TLS 4개)를 어디서 돌릴지 세 가지를 보드에서 비교했다(`iris_v10_esp.c`).

| 방식 | 디코드 | 추론 전체 (신경망 부분) | 미리 연결 | V10 | 눈 → 판정 |
|---|---|---|---|---|---|
| 미리 연결 없음 (12.3) | 497 ms | 7 222 (약 6.56 s) | - | 7 992 | 15.6 s |
| 우선순위 5, 코어 고정 없음 | 2 373 | 9 123 (약 6.58 s) | 2.1–3.4 s, 4/4 | 3 873 | 13.5 s |
| 미리 연결 동안 우선순위 0 (눈 없이만) | 536 | - | **4.2–4.5 s** | - | - |
| **우선순위 5, CPU1 고정 (지금 보드)** | **535** | 8 985 (**약 8.25 s**) | 4.3–4.8 s, 4/4 | 3 862 | **13.3 s** |

- 우선순위 0은 추론 중(두 코어 모두 우선순위 5) 핸드셰이크가 굶을 위험이 있어 실제 눈 시험 전에 버렸다.
- CPU1 고정은 디코드를 되돌렸지만, 그만큼 신경망이 약 1.7 s 느려졌다. **핸드셰이크 4개에 드는 CPU(약 3.6 s 코어 시간, 소프트웨어 ECC + PSRAM 풀)는 어디에 두든 추론과 겹친다.** 그래서 두 방식의 전체 시간은 거의 같다(13.5 vs 13.3 s). 디코드가 흔들리지 않는 CPU1 고정을 남겼다.
- 더 줄이려면 핸드셰이크 CPU 자체를 줄여야 한다: 같은 서버 A로 가는 연결 2개(코디네이터·파티)를 하나로 합치기, mbedTLS ECC 설정(고정점 최적화·창 크기), 풀 위치. 세션 재개는 보안 설정상 끈 상태라 후보에서 뺐다.
- 실제 눈 인증 결과: DENY(3자 판정 완료). 12-08 21:13의 DENY와 합쳐 서버 잠금 기준(5번 → 15분)에 2번이 쌓였다. 등록(`e`)은 검출 실패와 기기 잠금으로 서버까지 가지 않았다. v8은 이미 등록돼 있어 다시 등록하려면 서버에서 v9 승인(`authorize-version --version 9`)이 먼저 필요하다.
- 보드: `.build-product-virtual-c2-v10`(CPU1 고정) + v8 키트. 되돌리기는 `WORKER_CORE` 고정을 `xTaskCreate`로 바꾸고 다시 빌드.


### 12.8 내부 RAM "8 KB"의 정체와 조치 (12-08 22:00–23:20)

**측정이 틀렸다.** 요청 로그의 `internal_min_free`는 `heap_caps_get_minimum_free_size(INTERNAL)`, 즉 내부 RAM 영역 4개 **각각의 부팅 이후 최저값의 합**이었다. 영역마다 최저 시점이 달라 실제 어느 순간보다도 훨씬 낮게 나온다(예: 부팅 구간 합계 34 KB, 요청 구간 합계 41 KB인데 전체는 8.9 KB). 그래서 다음을 넣었다(`iris_product_main.cpp`, V10 제품 이미지).
- `ram boot` (준비 직후), `ram request` / `ram ping` (요청마다): 준비 이후 또는 직전 요청 이후로 다시 잰 최저값(`heap_caps_monitor_local_minimum_free_size_*`), 단계별 최저값(촬영·추론·미리 연결·V10), I/O 태스크와 메인 태스크의 최소 스택 여유, 부팅 이후 할당 실패 수(`heap_caps_register_failed_alloc_callback`).
- 시험 트리거 이미지에서만 요청 뒤 영역별 표(`heap_caps_print_heap_info`)를 찍는다.

**실제 모습** (보드, 고치기 전, 실제 눈 auth 1번, DENY지만 V10 끝까지)

| 영역 | 크기 | 요청 전 여유 | 요청 중 최저 |
|---|---|---|---|
| 일반 DRAM | 207 KB | 27.9 KB | **240 B** |
| 내부 예약(`SPIRAM_MALLOC_RESERVE_INTERNAL`) | 32 KB | 32 KB | 25.9 KB (6.1 KB 사용) |
| RTC fast | 8 KB | 7.8 KB | 7.8 KB |
| 부팅 정적 | 22 KB | 0 | 0 |
| 합계 | | 66.4 KB | 33.9 KB |

- TLS 연결 1개가 일반 DRAM을 약 6.3 KB(esp_http_client 버퍼·구조체, esp-tls, 소켓) 쓴다. 4개를 미리 열면 일반 DRAM이 바닥나고, 그 뒤 추론이 만드는 B4 작업 스택(2 × 8 KB)이 Wi-Fi·DMA용 예약 영역으로 넘어갔다. 할당 실패는 0, 요청마다 새는 메모리도 없다(같은 부팅에서 첫 요청만 약 0.8 KB, 그 뒤 일정).
- I/O 태스크는 8 KB 스택 중 최대 약 3.6 KB, 메인 태스크는 16 KB 중 약 4.9 KB를 썼다.

**조치** (`iris_v10_esp.c`): I/O 태스크 스택 8 → 6 KB(`WORKER_STACK`), HTTP 수신 버퍼 2 → 1 KB(`HTTP_RX_BUFFER`, 응답은 원래 조각으로 받는다). 스택 넘침은 FreeRTOS 카나리(`CHECK_STACKOVERFLOW_CANARY`)가 잡아 멈춘다.

**조치 뒤** (보드, ping 2번 + 눈 없이 verify 1번)

| 값 | 전 | 후 |
|---|---|---|
| 준비 직후 내부 여유 | 67.7 KB | **75.9 KB** |
| 연결 1개당 일반 DRAM | 6.3 KB | 5.3 KB |
| 미리 연결 중 일반 DRAM 최저 | 1.1 KB | **13.4 KB** |
| 미리 연결 중 합계 최저 | 40.9 KB | **53.2 KB** |
| 예약 영역 최저 | 32 KB (눈 auth 25.9) | 32 KB |
| I/O 스택 최소 여유 | 4.6 KB / 8 | 2.6 KB / 6 |
| 할당 실패 / 연결 실패 | 0 / 0 | 0 / 0 |

- 실제 눈 auth 전체 경로에서 I/O 스택 사용은 미리 연결과 같았다(약 3.6 KB). 6 KB면 약 2.5 KB가 남는다.
- 추론 때 B4 작업 스택 16 KB는 일반 DRAM 13 KB 여유를 넘으므로 예약 영역을 약 3 KB 쓸 것으로 본다(눈 auth로 재지 않음: 서버 DENY가 3번 쌓여 잠금 기준 5번에 가깝다).
- 남은 후보: B4 작업 스택을 부팅 때 한 번 만들어 두기, 연결 1개의 5.3 KB 중 esp_http_client 버퍼 외 부분 확인.

### 12.9 A로 가는 연결 2개를 하나로 (12-08 23:30–00:10)

코디네이터는 파티 A와 같은 노드에 있고, `/session/start`는 요청 첫머리에 혼자 한 번만 불린다. 그래서 TLS 연결 하나를 같이 쓴다.

- **ingress** (`server/iris_ingress.py`, A/B/C 배포, 해시 `b550276c…`): 파티 리스너 설정에 `coordinator_upstream`이 있으면 `POST /session/start`만 코디네이터로 넘긴다. 인증서 CN = 요청 기기 검사는 그대로이고, 다른 경로·메서드는 전과 같다. A만 설정을 켰다(18443에 18444와 같은 코디네이터 주소). 8443 리스너는 남겨 예전 펌웨어도 동작한다. 백업: `/opt/iris-ingress/iris_ingress.py.bak_20261208_1d60b353`, `/etc/iris-ingress/ingress.json.bak_20261208`.
  - 오프라인 시험(A 임시 폴더, 일회용 PKI): 연결 하나로 `/health`(파티)·`/session/start`(코디네이터)·`/nonce`(파티)가 모두 200. 다른 기기 이름은 403, GET은 404. 설정이 없는 파티 리스너와 코디네이터 리스너는 전과 같다. PROXY 경쟁 시험도 통과.
- **펌웨어** (`esp/iris_v10_esp.c`): 코디네이터 URL의 호스트가 A와 같으면 코디네이터 요청을 A의 작업자·연결로 보내고, 코디네이터용 I/O 태스크는 만들지 않는다(부팅 로그 `coordinator on party A's connection`). `IRIS_V10_SEPARATE_COORDINATOR`로 빌드하면 예전처럼 따로 연결한다. TLS 풀 주인은 실제 태스크 3개.

**보드** (시리얼 로그)

| 값 | 연결 4개 (12.7·12.8) | **연결 3개** |
|---|---|---|
| 미리 연결 (눈 없이) | 3.6–4.0 s | 2.6–2.8 s |
| 준비 직후 내부 RAM 여유 | 75.9 KB | 82.5 KB |
| 미리 연결 중 내부 RAM 최저 | 53.2 KB | 65.1 KB |
| 추론 포함 내부 RAM 최저 (눈) | 33.9 KB (8 KB 스택 때) | 59.2 KB |
| TLS 풀 최대 | 약 116–121 KB | 88–89 KB |
| 추론 (눈, 미리 연결과 겹침) | 8 985 ms | 8 521 ms |
| I/O 스택 최소 여유 | - | 2.6 KB / 6 KB |

- **등록 시험** (실제 눈, DENY를 늘리지 않으려고 등록으로): 티켓이 합친 연결로 **404 ms**에 나왔다(`/session/start`가 A 443 경유로 통과). nonce ×3까지 892 ms, 이어서 서버가 `A:/enroll/prepare:version_already_enrolled`로 거부했다(설계대로, v8은 이미 등록). 연결 실패와 할당 실패는 0, 풀에 남은 할당도 0.
- 인증 전체 시간(눈 → 판정)은 이번에 재지 않았다. 추론이 약 0.5 s 줄어든 만큼 약 12.8 s로 예상한다.
