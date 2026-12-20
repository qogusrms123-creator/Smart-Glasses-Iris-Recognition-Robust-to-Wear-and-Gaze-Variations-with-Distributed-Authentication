# 보드를 손에 넣은 공격자 시험 (2026-12-03, 가상 eFuse, B4 C)

보드를 손에 넣고 USB로 읽고 쓸 수 있는 공격자를 가정했다. 실제 안경 보드에서 두 가지를 시험했다. 실제 eFuse는 굽지 않았다.

- 도구: `attacker_check.py PORT dump PROVISION_DIR`, `attacker_check.py PORT tamper` (둘 다 `IRIS_APPROVED_VIRTUAL_RUN=1` 필요)
- 순서
  1. `efuse_check`: 공장 상태 확인
  2. 백업 `20261203_153947`: sha `ffe417b4…6918867`, 다시 읽어 일치. 어제 백업과도 같다.
  3. `virtual_kit.py`: Wi-Fi 비밀번호 자리에 무작위 canary 값(31자)을 넣었다. 덤프에서 찾기 위한 값이고, 실제 비밀번호가 아니다.
  4. `flash_virtual`, `run_virtual`
  5. 시험 1, 시험 2
  6. `erase_virtual` → `restore`(해시 일치) → eFuse 공장 상태 확인 → `provision.py wipe`
  7. 8 MB 덤프 파일과 canary 파일 삭제
- 이미지: `IRIS_MODEL=C build_hardened.sh product_virtual` (12월 3일 빌드)

## 먼저 알아둘 것: 가상 모드는 flash를 암호화하지 않는다

- 첫 부팅 로그는 부트로더, 파티션 테이블, 앱, `nvs_keys`를 "encrypted successfully"라고 적는다. 그런데 마지막 줄은 `Flash encryption not really completed. Must disable virtual efuses`다.
- IDF 문서(`efuse.rst`, Flash Encryption Testing)도 같은 내용이다. 하드웨어 암호화는 실제 eFuse(키, `SPI_BOOT_CRYPT_CNT`)를 구워야 켜진다. 가상 모드는 로그만 남기고 아무것도 암호화하지 않는다.
- 부트로더도 경고한다: `eFuse virtual mode is enabled. If Secure boot or Flash encryption is enabled then it does not provide any security`
- 그래서 어제 보고서의 "암호화했다"를 고쳤다(`BOARD_RESULT_20261202_EVENING.md` 4절).
- 이 모드로 확인할 수 있는 것과 없는 것은 다음과 같다.
  - **있음:** 비밀값이 flash의 어느 영역에 있는지, 그 영역들이 실제 암호화 대상에 들어가는지, 부트로더의 앱 서명 검사
  - **없음:** 암호문이 실제로 안 읽히는지, ROM의 부트로더 서명 검사

## 시험 1: flash 전체 덤프 (`read_flash 0 0x800000`, 103 s)

### A. 쓴 이미지가 flash에 그대로 있는가

| 영역 | 결과 |
|---|---|
| 부트로더, 파티션 테이블, 앱, `nvs_keys`, `iris_secrets` | 모두 쓴 이미지와 **바이트까지 같다** (평문) |

가상 모드라서 예상한 결과다. 실제로 굽고 나면 앞의 네 영역은 암호문이 되어야 한다. `iris_secrets`는 원래 NVS 암호화로 보호하므로 굽기 전후 모두 같은 바이트다.

### B. Flash Encryption이 없으면 무엇을 얻는가: **전부**

덤프 하나만으로 다음 순서가 그대로 된다.
1. `nvs_keys`에서 XTS 키를 읽는다. CRC도 맞는다.
2. 그 키로 `iris_secrets`를 복호화한다. 항목 9개가 나온다.
   - 루트 키 `v00000001`
   - 장치 TLS 개인키 `tls_key`
   - `wifi_pass`, `wifi_ssid`
   - `tls_cert`, `tls_ca`
   - `mpc0`–`mpc2`
3. 루트 키와 장치 키의 SHA-256이 프로비저닝 기록(`manifest.json`)과 일치했다.

→ `ATTACK_WITHOUT_FE SUCCEEDS`. NVS 암호화만으로는 보드를 잃었을 때 아무것도 못 지킨다. **Flash Encryption이 `nvs_keys`를 덮는 것이 보호의 전부다.** 굽는 날(3단계 C)이 필수인 이유를 실측으로 확인했다.

### C. 비밀값 위치 목록: `INVENTORY PASS`

| 비밀값 | 덤프에서 평문으로 나온 곳 | 실제 Flash Encryption 대상인가 |
|---|---|---|
| XTS 키 | `nvs_keys`만 | 예 (`encrypted` 플래그) |
| 루트 키, 장치 키(PEM, DER, 원시 스칼라), Wi-Fi 비밀번호 | **어디에도 없음** (NVS 암호화 안에만 있음) | — |
| 모델 가중치 (비밀 아님) | 앱 | 예 |
| `efuse_em` (가상 eFuse와 에뮬레이트한 키 블록) | 기록됨 | 제품 이미지에는 이 파티션이 없다 |

- 평문 비밀값은 모두 실제로 굽고 나면 암호화되는 영역 안에만 있다.
- 암호화되지 않는 `nvs`, `phy_init`, 빈 영역에서는 비밀값이 나오지 않았다.

### D. 암호화되지 않는 기본 `nvs` 파티션

- 내용: PHY 보정값(`phy:cal_*`), `nvs.net80211:ap.sndchan`
- 나머지 페이지는 복원한 팀 이미지의 파티션 배치가 달라서 남은 이전 데이터다(Invalid, Corrupted).
- Wi-Fi 비밀번호는 없다. 펌웨어가 Wi-Fi 설정을 RAM에만 두기 때문이다.
- **찾은 문제: 시도 제한 기록이 이 파티션에 저장된다.** → 같은 날 고쳤다: 기록을 `iris_secrets`로 옮겼고, 기록이 없으면 잠금으로 본다. 보드에서 확인했다([HARDENING_20261203.md](HARDENING_20261203.md) 1절).
  - `iris_esp_attempts_store`가 `nvs_open(attempt_namespace)`를 부르는데, 이 함수는 기본 `nvs`를 연다.
  - 이번 실행에서는 실패가 없어서 기록이 아직 생기지 않았다.
  - 이 파티션은 Flash Encryption 대상이 아니다. 기록이 없으면 첫 부팅으로 보고 `failures=0`으로 시작한다(`iris_esp_services.c`).
  - 그래서 USB로 이 영역을 지우면 잠금이 풀린다. 12월 2일에 실제로 그렇게 됐다: 0xD000 영역을 지운 뒤 `failures=2`가 0이 됐다.
  - 개발 모드는 USB 쓰기를 허용한다. release 모드도 Secure 다운로드 모드에서 flash 쓰기는 막지 않을 수 있다(확인 필요).
  - → 보안 개선 목록 3번(잠금 기록 무결성)의 근거다. 단, MAC만으로는 **기록 삭제**를 못 막는다. 기록이 없을 때 잠금으로 볼지, 기록을 암호화되는 파티션(`iris_secrets` 쪽의 NVS 암호화)으로 옮길지 정해야 한다.

## 시험 2: 변조한 앱 부팅: `TAMPER_CHECK PASS`

| 경우 | 만든 방법 | 결과 | 부트로더 로그 |
|---|---|---|---|
| `unsigned` | 서명 블록을 뺀 앱. 남아 있던 서명 섹터(0x6F0000)도 지움 | **거부** | `No signature block generated for valid scheme` → `No bootable app partitions` |
| `weights_byte` | 가중치 1바이트(파일 offset 0x2fdbc0)를 바꿈. 이미지 체크섬과 SHA-256은 다시 계산하고 원래 서명을 붙임. 해시 검사는 통과하므로 서명 검사만 이것을 잡을 수 있다 | **거부** | `Secure Boot V2 verification failed` |
| `other_key` | 새로 만든 RSA-3072 키로 정상 서명한 앱 (공격자가 서명한 이미지) | **거부** | `Secure Boot V2 verification failed` |
| `signed` (대조군) | 원래 서명된 앱 | **부팅** | `Signature verified successfully!` → `IRIS_PRODUCT attempts failures=0 locked=0` |

- 거부되면 보드는 재부팅을 반복하고 앱을 실행하지 않는다. 비밀값을 읽는 코드에 도달하지 않는다.
- PC의 `espsecure verify_signature`로도 `weights_byte`와 `other_key`가 거부됐다.
- **한계:** 부트로더 자체를 바꾸는 공격은 여기서 시험할 수 없다. 부트로더 서명은 ROM이 실제 eFuse를 보고 검사하기 때문이다. 가상 모드에서는 공격자가 검사하지 않는 부트로더로 바꿔 끼우면 무엇이든 실행된다(위 부트로더 경고). 실제로 구운 칩에서만 확인할 수 있다.

## 정리

1. **비밀값 배치는 맞다.** 굽고 나면 모든 평문 비밀값이 암호화 영역 안에 들어간다.
2. **굽지 않은 보드는 덤프 하나로 모든 키를 내준다.** Flash Encryption 없이 보드를 밖에 두면 안 된다.
3. **앱 변조는 막힌다.** 서명 없음, 내용 변경, 다른 키 서명을 모두 막는다. 부트로더 교체는 실제로 구워야 막힌다.
4. **새로 찾은 문제:** 잠금 기록이 암호화되지 않는 기본 `nvs`에 있고, 지우면 잠금이 풀린다. → 같은 날 고치고 보드에서 확인했다([HARDENING_20261203.md](HARDENING_20261203.md)). 예전 암호문을 다시 써 넣는 공격은 남는다.

## 파일

- 걸러낸 로그
  - `logs/virtual_first_boot_20261203_154732.txt`
  - `logs/tamper_{unsigned,weights_byte,other_key,signed}_20261203_*.txt`
- 전체 로그와 `efuse_em` 덤프: `glasses_s3/.efuse` (MAC 포함, git 제외)
- 8 MB 덤프: 확인 후 삭제했다. 시험 키도 `provision.py wipe`로 지웠다.
