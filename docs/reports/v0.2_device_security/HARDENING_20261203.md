# 보안 개선 1, 2 (2026-12-03, 실제 안경 보드, B4 C)

[ATTACKER_CHECK_20261203.md](ATTACKER_CHECK_20261203.md)에서 찾은 잠금 기록 문제를 고쳤다. TLS 설정도 강화했다. 둘 다 보드에서 확인했다. 실제 eFuse는 굽지 않았다.

- 백업 `20261203_161825`: sha `ffe417b4…6918867`, 오늘 아침 백업과 같다.
- 실험이 끝날 때마다 복원하고 해시를 확인했다(3번 모두 일치). 마지막에 eFuse가 공장 상태임을 확인했다. 가상 실행에 쓴 키는 `provision.py wipe`로 지웠다.

## 1. 잠금 기록을 암호화 영역으로 옮김

### 문제 (ATTACKER_CHECK D절)
- 연속 실패 수와 잠금 여부가 기본 `nvs`(namespace `iris_state`)에 저장됐다.
- 이 파티션은 어떤 칩에서도 암호화되지 않는다.
- 기록이 없으면 "첫 부팅"으로 보고 깨끗한 상태로 시작했다. 그래서 USB로 이 영역을 지우면 잠금이 풀렸다.

### 바꾼 것
| 파일 | 내용 |
|---|---|
| `esp/iris_esp_services.c` | 기록을 `iris_secrets` 파티션(NVS 암호화. 그 키는 실제로 구우면 Flash Encryption이 보호)의 `iris_state` namespace에 읽고 쓴다(`nvs_open_from_partition`). **기록이 없거나, 읽을 수 없거나, 크기가 다르면 잠긴 상태로 시작한다.** |
| `include/iris_security_esp.h` | 주석: 위치, `iris_esp_keys_open` 다음에 불러야 한다는 점, 없으면 잠금 |
| `provision/provision.py` | `iris_secrets`를 만들 때 깨끗한 기록(`failures=0, locked=0`, uint32 두 개)을 함께 넣는다. 다시 읽어서 확인하는 항목에도 넣었다. |
| `provision/test_provision.py` | 기록이 들어갔는지 확인한다. 7/7 PASS |
| `full_lab/attacker_check.py` | `lockout_erase` 단계를 추가했다(아래 시험) |

- 잠금 정책(3번 실패 → 30 s 잠금)과 `iris_attempt_*` 코어는 그대로다. 호스트 시험(`tests/run.sh`, `lockout_persist` 포함)도 PASS다.
- **예전 방식으로 만든 장치 이미지:** 기록이 없어서 부팅할 때마다 30 s 잠긴 상태로 시작한다. 첫 요청이 끝나면 기록이 생긴다. 지금 쓰는 장치 이미지는 모두 이번 `provision.py`로 다시 만든다.

### 보드 시험: `attacker_check.py PORT lockout_erase` → `LOCKOUT_ERASE_CHECK PASS`
가상 eFuse `product_virtual` 이미지를 썼다. STA 네트워크에 연결했고, 카메라 앞에는 눈이 없었다.

| 단계 | 결과 | 판정 |
|---|---|---|
| 첫 부팅 | `attempts failures=0 locked=0`: 프로비저닝 때 넣은 기록을 읽음 | PASS |
| 실패 3번 → 4번째 요청 | INFERENCE ×3 → POLICY | PASS |
| **공격 1:** 기본 `nvs` 지우기(0xD000/0x6000). 어제는 이 방법으로 잠금이 풀렸다 | 부팅 `locked=1`, 요청 POLICY | PASS |
| 32 s 뒤 | INFERENCE: 잠금은 정상적으로 풀린다 | PASS |
| **공격 2:** 키는 그대로 두고 기록만 뺀 `iris_secrets`를 써 넣기 | 부팅 `failures=0 locked=1`, 요청 POLICY | PASS |

- 로그: `logs/lockout_erase_{start,nvs,missing}_20261203_*.txt`, `logs/virtual_first_boot_20261203_164942.txt`

### 남은 한계
- **예전 암호문을 다시 써 넣는 공격(rollback)은 막지 못한다.** 공격자가 실패 0회일 때의 `iris_secrets` 암호문을 덤프해 두었다가, 잠긴 뒤에 다시 쓰는 방식이다. NVS 암호화에는 버전 개념이 없다.
- 막으려면 단조 증가 카운터가 필요하다(eFuse 비트를 소모하는 방식). 또는 **수신 서버(MPC) 쪽에서 장치별로 시도 횟수를 제한**해야 한다. 후자가 권한 있는 기준점이라 MPC 통합 때 팀과 정한다.
- 지금 정책에서는 rollback으로 얻는 이득도 작다. 잠금이 30 s이고 실패 수는 잠글 때 0으로 돌아가기 때문에, 정상 속도(30 s마다 3번)보다 조금 빠른 정도다.

## 2. TLS 클라이언트 설정 강화

### 바꾼 것 (`build_hardened.sh`, 데모를 뺀 모든 이미지)
| 항목 | 전 | 후 |
|---|---|---|
| TLS 역할 | 서버와 클라이언트 | **클라이언트만** |
| 키 교환 | RSA, ECDHE-RSA, ECDHE-ECDSA, ECDH-ECDSA, ECDH-RSA | **ECDHE-ECDSA만** (수신 서버 인증서가 P-256 ECDSA다. 전방 비밀성이 없는 방식과 쓰지 않는 인증서 종류를 뺐다) |
| renegotiation | 켜짐 | 꺼짐 |
| session ticket | 켜짐 | 꺼짐 (요청 사이에 세션 비밀이 남지 않게) |
| 곡선 | 192/224/256/384/521 R1, 192/224/256 K1, Brainpool 3종, X25519 | **P-256, P-384, X25519** |
| stack protector | 없음 | **STRONG** |

- 빌드 직후 `TLS_HARDENING_CHECK`가 `sdkconfig.h`를 확인한다. Kconfig가 값을 조용히 버려서 빠진 옵션이 있으면 빌드를 실패시킨다.
- 바꾸지 않은 것
  - **CBC 암호 방식은 남아 있다.** 전역으로 끄면 다른 구성 요소에 영향이 있을 수 있어서다. 상대가 인증된 수신 서버이고, 서버는 GCM을 고른다. 세션별 암호 목록 지정은 IDF 5.5의 `esp_http_client` 설정에 없다.
  - TLS 1.3은 메모리가 달라져서 따로 시험해야 한다.

### 보드 결과
**정상 경로** (`pool_psram`, 순차와 동시 각 50번, `logs/tls_summary_20261203_161825.md`)

| | 12월 2일 (C) | 12월 3일 강화 후 |
|---|---:|---:|
| 성공 (full/seq/conc) | 3/3, 50/50, 50/50 | 3/3, 50/50, 50/50 |
| 서버 템플릿 일치 | 103/103 | 103/103 |
| 내부 RAM 최저 (full/seq/conc) | 144,587 / 146,139 / 105,467 | 140,423 / 141,883 / 101,499 |
| 최대 연속 블록 (seq/conc) | 110,592 / 65,536 | 106,496 / 61,440 |
| 연결 평균, 순차 / 동시 | 794 / 1,572 ms | 803 / 1,715 ms |
| 풀 최고 (conc) | 91,332 | 91,328 |
| 풀 누수, 잔여, 비밀값 발견 | 0 | 0 |

**오류 경로** (`internal --faults`, `logs/tls_summary_20261203_163250.md`): 7가지 고장 모두 PASS

| 고장 | 12월 2일 15 s 재실행 요청 최대 | 12월 3일 |
|---|---:|---:|
| untrusted / wrong_name / reset / refused | 8,116–8,407 ms | 8,215–8,709 ms |
| http_error / no_response | 9,018 / 8,914 ms | 8,920 / 8,879 ms |
| stall | 13,164 ms | 13,413 ms |

- 수명 초과 0, 비밀값과 버퍼 잔여 0, 복구 7/7
- 내부 RAM 최저: 115,255 → 110,507 B

### 해석
- **핸드셰이크가 성공했다는 것은 ECDHE-ECDSA로 협상됐다는 뜻이다.** 다른 키 교환은 이미지에 컴파일되지 않았다.
- **내부 RAM이 약 4.2 KB 줄었다.** 세 측정 모두 같은 크기이고, 최대 연속 블록도 4 KB 줄었다.
  - 원인은 따로 확인하지 않았다. stack protector가 늘린 코드와 정적 데이터로 추정한다.
  - 동시 요청에서도 최저 101 KB가 남아 여유는 충분하다.
- 동시 요청의 연결 시간이 약 9% 늘었다. 순차 요청은 거의 같다. 요청 전체 시간은 15 s 수명 안에 충분히 들어간다(stall 최악 13.4 s).

## 이미지 크기
| 이미지 | 전 | 후 |
|---|---:|---:|
| TLS lab `pool_psram` (C) | 7,163,728 B | 7,170,688 B |
| `product_virtual` (C, 서명·패딩 포함) | 7,147,520 B | 7,147,520 B |
