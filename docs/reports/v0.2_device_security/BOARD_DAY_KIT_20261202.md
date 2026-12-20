# 보드 없이 준비한 것 (2026-12-02)

안경 보드가 없는 동안 코드와 도구를 미리 만들었다. 보드에 올리는 단계는 하나도 실행하지 않았다. 아래 3절의 순서는 보드가 돌아온 뒤에 쓴다.

> 3절 A, A-2, B는 12월 2일 저녁에 실행했다. 결과는 [BOARD_RESULT_20261202_EVENING.md](BOARD_RESULT_20261202_EVENING.md)에 있다.

## 1. 바뀐 것

| 항목 | 위치 | 내용 |
|---|---|---|
| 요청 시간 안에서 전송 | `iris_auth_ops.send_within`, `iris_esp_send_tls_within` | 전송 함수가 요청의 남은 시간을 받는다. HTTP 대기(연결, 핸드셰이크, 응답)마다 `min(5 s, 남은 시간)`으로 제한한다. 12월 2일 오류 경로 실험에서 마지막 수신 서버가 멈추면 약 11.2 s가 걸렸고, 요청 수명은 12 s였다. 이 여유를 장치 쪽에서 줄인다. 제품과 TLS 실험 펌웨어(전체 경로)가 이 함수를 쓴다. |
| 재부팅해도 남는 잠금 | `iris_attempt_save` / `iris_attempt_restore`, `iris_esp_attempts_load` / `_store` | 연속 실패 수와 잠금 여부를 `iris_secrets`(NVS 암호화, namespace `iris_state`, key `attempts`)에 저장한다. 12월 3일 전에는 기본 `nvs`였다([HARDENING_20261203.md](HARDENING_20261203.md)). 기록이 없으면 잠긴 상태로 시작한다. 부팅하면 다시 읽는다. 잠금 중에 재부팅하면 잠금 30 s를 처음부터 다시 센다. 저장값이 깨졌거나 범위를 벗어나면 잠긴 상태로 시작한다. 읽기나 쓰기에 실패하면 제품이 멈춘다(`attempt_state`). |
| release 빌드의 모드 확인 | `iris_product_main.cpp` | `FE_MODE=release`로 빌드한 이미지는 칩이 개발 모드면 실행을 거부한다(`flash_encryption_mode`). 개발 모드 빌드는 영향이 없다. |
| 리허설용 시리얼 트리거 | `main/iris_product_test_trigger.cpp` | `product_virtual` 빌드에만 들어간다. USB 시리얼로 `verify` 또는 `enroll`을 보내면 고정 범위로 요청을 한 번 만든다. 가상 eFuse 설정이 없으면 컴파일되지 않는다(`#error`). `build_hardened.sh`가 링크된 앱에 트리거가 있는지 확인한다. `product_secure`에 있거나 `product_virtual`에 없으면 빌드를 실패시킨다. |
| 가상 실행용 장치 이미지 | `provision/virtual_kit.py` | 실험 CA로 장치 인증서를 만든다. 새 XTS 키를 `nvs_keys.bin`에 넣고, 보드가 붙을 Wi-Fi와 PC의 수신 서버 주소를 넣는다. Wi-Fi 비밀번호는 사용자가 직접 두 번 입력한다(화면에 안 보임). |
| 2단계 보드 도구 | `full_lab/phase2_board.py` | 오프라인 검사, eFuse 읽기, 가상 실행, 잠금 확인, 굽는 날 단계. 보드에 쓰는 단계는 모두 승인 변수가 있어야 하고, 쓰기 전에 이미지를 다시 검사한다(2절). |
| 도구 시험 | `full_lab/test_phase2_board.py` | 잘못된 빌드나 이미지 11종을 만들어, 모두 쓰기 전에 거부되는지 확인한다. |

### 준비 중에 찾은 문제
- **트리거가 링크되지 않았다.** `iris_product_wait_trigger`의 weak 기본 함수가 같은 정적 라이브러리(`main`) 안에 있었다. 그래서 다른 파일의 강한 정의가 담긴 오브젝트를 링커가 가져오지 않았다. 컴파일은 됐지만 이미지에는 빠져 있었다.
  - `check_virtual`이 앱 바이너리를 직접 보고 잡아냈다.
  - 트리거 빌드에서는 weak 기본 함수를 빼도록 고쳤다.
  - **팀 참고:** 실제 UI 트리거를 다른 파일에 넣을 때도 같은 일이 생긴다. 그 파일에 다른 곳에서 부르는 함수가 함께 있어야 한다. 아니면 weak 기본 함수를 지워야 한다.
- 빌드 스크립트의 트리거 검사도 처음에는 오브젝트 파일이 있는지만 봤다. 링크된 앱의 문자열을 보도록 바꿨다.

## 2. 안전장치

| 단계 | 승인 | 쓰기 전에 다시 확인하는 것 |
|---|---|---|
| `check_virtual`, `check_secure`, `efuse_check` | 필요 없음(읽기만) | — |
| `flash_virtual` | `IRIS_APPROVED_VIRTUAL_RUN=1` | 앱과 부트로더 `sdkconfig.h`에 보안 옵션과 `EFUSE_VIRTUAL`, `KEEP_IN_FLASH`가 있는지. `efuse_em` 파티션(0x7D0000/0x2000), 서명 검증, 트리거가 링크됐는지. 프로비저닝 이미지 해시와 오프셋. 실제 eFuse가 공장 상태인지. 오늘 백업이 있는지. |
| `run_virtual` | — | 첫 부팅을 기록한 뒤 실제 eFuse를 다시 읽는다. 공장 상태가 아니면 실패로 끝낸다. |
| `flash_burn` | `IRIS_APPROVED_BURN=<그 보드의 MAC>` | 위 검사에 더해, 가상 eFuse 설정이 없는지. 시험 서명 키가 아닌지(공개키 digest로 비교). 트리거가 없는지. `efuse_em`이 없는지. 다른 보드의 MAC이면 거부한다. |

- 서명된 이미지는 `flasher_args.json`의 옵션(`--flash_size keep`)으로 쓴다. esptool이 헤더를 고쳐 서명을 깨뜨리지 않게 하기 위해서다.
- 굽는 단계는 `--after no_reset`으로 쓴다. 첫 부팅은 `run_burn`이 리셋하면서 처음부터 기록한다.
- 전체 시리얼 로그와 eFuse 덤프에는 MAC이 들어 있다. 가상 실행에서는 에뮬레이션한 키 블록도 들어 있다. 그래서 `glasses_s3/.efuse/`(git 제외, 0700)에만 둔다. `full_lab/logs`에는 걸러낸 로그만 남긴다. 긴 16진수가 있는 줄은 뺀다.

## 3. 보드가 돌아오면 (순서)

### A. 승인 없이 할 수 있는 것
1. 백업한다: `board.py PORT backup`.
2. 오류 경로 실험을 다시 돌린다. 이제 전체 경로가 `send_within`을 쓴다.
   ```sh
   python glasses_s3/iris_security/full_lab/run_tls_lab.py PORT --allocs pool_psram --faults
   ```
   - 확인할 것: 각 고장의 요청 시간과 `over_lifetime`(요청 수명을 넘긴 횟수)
   - 12월 2일 결과(`ERROR_PATH_RESULT_20261202.md`)와 비교한다.
3. 복원하고 해시를 확인한다: `board.py PORT restore`.

### A-2. B4 C 모델 확인 (승인 필요 없음)
[MODEL_C_20261202.md](../../b4_a_esp32s3_firmware/reports/MODEL_C_20261202.md) 7절. 데모 빌드로 `OUTPUT PASS`와 추론 시간을 확인하고, `IRIS_MODEL=C`로 TLS 실험을 돌려 요청 시간을 본다. A와 같은 날 비교한다.

### B. 가상 eFuse 실행 (따로 승인 필요)
필요한 것: 명시적 승인, 보드가 붙을 STA Wi-Fi, 같은 네트워크에 있는 PC의 IP.
1. 이미지를 만든다. 비밀번호는 사용자가 직접 입력한다.
   ```sh
   python glasses_s3/iris_security/provision/virtual_kit.py <SSID> <PC_IP>
   python glasses_s3/iris_security/full_lab/phase2_board.py check_virtual glasses_s3/.provision/virtual-run
   ```
2. 읽기만 한다: `phase2_board.py PORT efuse_check`. 공장 상태여야 한다.
3. 백업한다: `board.py PORT backup`.
4. 이미지를 쓴다: `IRIS_APPROVED_VIRTUAL_RUN=1 phase2_board.py PORT flash_virtual glasses_s3/.provision/virtual-run`. `efuse_em`을 지우고 쓴다.
5. 첫 부팅을 기록한다: `phase2_board.py PORT run_virtual`.
   - 확인할 것: 부트로더가 가상으로 굽는 eFuse 목록, 서명 검증
   - 확인할 것: `IRIS_PRODUCT attempts failures=0 locked=0`, `ready network=1`, `trigger_wait`
   - 끝나면 실제 eFuse가 그대로인지 자동으로 다시 확인한다.
6. 잠금 확인: `phase2_board.py PORT lockout_check`. 카메라 앞에 눈이 없어야 한다.
   - 실패 3번 → 4번째 POLICY → 리셋 뒤 `locked=1` → 바로 요청하면 POLICY → 32 s 뒤에는 POLICY가 아님
   - 실패는 네트워크가 있을 때만 센다.
7. (선택) 실제 전송: PC에서 `mtls_servers.py`를 실행한다. 안경을 쓰고 `phase2_board.py PORT request verify`를 실행한다. 제품 경로의 mTLS 전송을 확인한다.
8. 정리한다.
   - `phase2_board.py PORT erase_virtual`
   - `board.py PORT restore`(해시 확인)
   - `provision.py wipe glasses_s3/.provision/virtual-run`

### C. 굽는 날 (팀 동의 뒤, 되돌릴 수 없음)
`PHASE2_REHEARSAL_20261202.md` 5절의 결정이 먼저다: 개발 모드인지 release인지, 서명 키를 누가 관리하는지, 몇 대를 구울지.
1. 팀 서명 키로 빌드한다: `SB_SIGNING_KEY=… FE_MODE=… build_hardened.sh product_secure`.
2. 제품 장치 이미지를 만든다(`provision.py csr` → 팀 CA 서명 → `provision.py build`).
3. `FE_MODE=… phase2_board.py check_secure <장치 폴더>`. 시험 키로 서명했으면 여기서 거부된다.
4. `phase2_board.py PORT efuse_check`. 출력된 MAC을 팀과 확인한다.
5. `board.py PORT backup`. 기록용이다. 보호를 켠 뒤에는 이 백업으로 되돌릴 수 없다.
6. `IRIS_APPROVED_BURN=<MAC> FE_MODE=… phase2_board.py PORT flash_burn <장치 폴더>`
7. `phase2_board.py PORT run_burn`. 첫 부팅에서 암호화가 끝날 때까지 전원을 끊지 않는다.
8. `FE_MODE=… phase2_board.py PORT efuse_verify`. 다음을 확인한다.
   - `SECURE_BOOT_EN`, `SPI_BOOT_CRYPT_CNT`
   - XTS 키 블록이 읽기 보호됐는지
   - 서명 키 digest가 일치하는지
   - 빈 슬롯 1, 2가 취소됐는지
   - `DIS_DIRECT_BOOT`, JTAG
   - release 빌드면 보안 다운로드 모드
   - release 모드에서는 보안 다운로드 모드 때문에 `espefuse summary`가 막힐 수 있다. 그러면 `esptool get_security_info`로 확인한다.
9. `provision.py wipe <장치 폴더>`

## 4. 한계
- 잠금 상태는 암호화하지 않은 기본 `nvs`에 있다. 비밀값은 아니다. 하지만 플래시를 직접 쓸 수 있는 공격자는 지우거나 되돌려 실패 횟수를 0으로 만들 수 있다.
  - Flash Encryption은 `nvs` 데이터 파티션을 암호화하지 않는다.
  - 막으려면 상태를 `iris_secrets`처럼 암호화 NVS에 두어야 한다. 그러면 그 파티션을 읽기 전용으로 여는 지금 구조를 바꿔야 한다. 또는 MAC을 붙여야 한다.
  - 지금은 USB나 앱을 통한 반복 시도와 재부팅으로 잠금을 푸는 것만 막는다.
- 잠금이 끝난 뒤 다음 요청 전에 재부팅하면, 저장된 `locked=1` 때문에 잠금이 한 번 더 걸린다. 보수적인 쪽이라 그대로 둔다.
- `send_within`의 제한은 대기 하나하나에 걸린다. 전체 시간에 걸리지 않는다. 그래서 바이트를 조금씩 흘려 보내는 서버는 요청 수명을 넘길 수 있다. 수신 서버의 만료 검사가 마지막 방어선이다.
- 가상 eFuse 모드는 플래시를 실제로 암호화하지 않는다. Flash Encryption 자체와 PSRAM 암호화는 굽는 날에만 확인할 수 있다.
- 제품의 요청 트리거(UI)는 팀 몫이다. 리허설 트리거는 고정 범위 하나만 쓴다.

## 5. 확인한 것 (보드 없이)
- Mac C 시험 11/11 PASS. 새 시험은 다음 두 개다.
  - `send_budget`: 남은 시간이 900 → 650 → 400 ms로 줄어든다. 만료된 요청은 전송하지 않는다. `send`도 `send_within`도 없으면 거부한다.
  - `lockout_persist`: 저장과 복원, 재부팅 뒤 잠금을 처음부터 다시 셈, 깨진 값 3종과 NULL은 잠금, 설정이 없는 제한기는 ARGUMENT.
- `PROVISION_TEST` 7/7 PASS.
- `PHASE2_BOARD_TEST` PASS: 기준 통과, 거부 11종.
  - 가상 옵션 누락, FE 누락, 가상 빌드로 굽기, 부트로더 없음, 서명 변조, 트리거 없음, `efuse_em` 없음
  - 이미지 해시 불일치, 오프셋 불일치, lab XTS 키 이미지, 시험 키로 굽기
- 빌드 7종 모두 성공: `product`, `hardened`, `product_virtual`, `product_secure` 개발 모드와 release, `tls pool_psram`, `tls internal --faults`.
  - 보호 빌드 3종 모두 `SECURITY_OPTION_CHECK PASS`.
  - 앱 바이너리 확인: 트리거 문자열은 `product_virtual`에만 있다(1/0/0/0). release 모드 검사는 release 빌드에만 있다.
- 가상 실행용 이미지(Wi-Fi 자리표시 값)로 `check_virtual` PASS를 확인한 뒤 지웠다(`provision.py wipe`).
