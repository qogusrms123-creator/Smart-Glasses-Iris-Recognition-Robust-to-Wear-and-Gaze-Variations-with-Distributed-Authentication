# 2단계(eFuse) 리허설 (2026-12-02, 굽지 않음)

2단계에서는 Secure Boot V2와 Flash Encryption을 켠다. 둘 다 eFuse를 굽는 일이라 되돌릴 수 없다. 이 리허설은 굽기 전에 확인할 수 있는 것을 모두 확인했고, 실제 보드에는 아무것도 굽지 않았다.

- **보드에서 한 일:** eFuse 읽기(`espefuse summary`, `check_error`)만 했다. 플래시에도 쓰지 않았다.
- **빌드:** 보호 빌드는 만들기만 했다. 이 이미지의 부트로더는 첫 부팅에 eFuse를 굽는다. 그래서 `board.py`에는 이 이미지를 올리는 명령이 없다.

## 1. 보드의 현재 eFuse (읽기 전용)

`espefuse summary`의 원본은 `glasses_s3/.efuse/summary_20261202.{txt,json}`에 있다. MAC이 들어 있어서 git에서 제외했다.

| 항목 | 값 | 의미 |
|---|---|---|
| `SECURE_BOOT_EN` | False | Secure Boot 꺼짐 |
| `SPI_BOOT_CRYPT_CNT` | 0 (Disable) | Flash Encryption 꺼짐 |
| `KEY_PURPOSE_0..5`, `BLOCK_KEY0..5` | 모두 USER, 0, 읽기·쓰기 가능 | 키 블록 6개가 모두 비어 있음 |
| `SECURE_BOOT_KEY_REVOKE0..2` | 모두 False | 취소된 키 없음 |
| `DIS_DOWNLOAD_MODE`, `ENABLE_SECURITY_DOWNLOAD` | False, False | ROM 다운로드 모드 열림 (일반 모드) |
| `DIS_USB_JTAG`, `DIS_PAD_JTAG`, `SOFT_DIS_JTAG` | False, False, 0 | JTAG 열림 |
| `DIS_USB_SERIAL_JTAG` | False | USB 시리얼 사용 가능 |
| `WR_DIS`, `RD_DIS` | 0, 0 | 쓰기·읽기 보호 없음 |
| `VDD_SPI_FORCE`, `VDD_SPI_TIEH` | True, 3.3 V | 모듈 제조사가 이미 구운 값. 건드리지 않는다. |
| `PSRAM_CAP`, `PSRAM_VENDOR` | 8 MB, AP_3v3 | 공장 기록 |
| `check_error` | 오류 없음 | |

판단:
- 보안 eFuse는 모두 공장 상태다. 첫 부팅 흐름(아래 3절)이 그대로 동작할 수 있다.
- 필요한 키 블록은 2개다. Flash Encryption 키(XTS-AES-128) 1개와 Secure Boot 공개키 다이제스트 1개다. 남는 블록은 4개다.

## 2. 보호 빌드 (빌드만)

`build_hardened.sh`에 두 모드를 추가했다.

| 모드 | 폴더 | 내용 |
|---|---|---|
| `product_secure` (`FE_MODE=development`) | `.build-product_secure-development` | 제품 + Secure Boot V2(RSA-3072) + Flash Encryption 개발 모드 |
| `product_secure` (`FE_MODE=release`) | `.build-product_secure-release` | 위와 같고 Flash Encryption release 모드. ROM 다운로드는 Secure 모드로 바뀐다. |
| `product_virtual` | `.build-product-virtual` | 개발 모드 + 가상 eFuse(`EFUSE_VIRTUAL_KEEP_IN_FLASH`). eFuse 쓰기를 플래시의 `efuse_em` 파티션에 기록한다. 아무것도 굽지 않고, 실제로 암호화하지도 않는다. |

- **서명 키:** 시험용 RSA-3072 키 `glasses_s3/.secure_boot_test/test_signing_key.pem`(git 제외)이다. 제품 키는 팀이 정한다(5절).
- **설정은 꺼진 값도 직접 적는다.** 스크립트는 "is not set" 줄까지 명시하고, 다음 값을 정해 둔다.
  - 기본 `nvs` 암호화: 꺼짐
  - ROM 다운로드 모드: release는 Secure 모드
- **개발 모드는 항상 USB 재기록을 허용한다.** IDF 5.5는 개발 모드를 고르면 `SECURE_FLASH_UART_BOOTLOADER_ALLOW_ENC`를 강제로 켠다(Kconfig `select`). release 모드는 이를 끈다. 따라서 이 선택은 모드 선택과 같다(5절).
- **빌드 뒤 검사:** 앱과 부트로더 양쪽의 `sdkconfig.h`에 `SECURE_BOOT`, `SECURE_BOOT_V2_ENABLED`, `SECURE_FLASH_ENC_ENABLED`가 켜져 있는지 확인한다. 가상 빌드는 `EFUSE_VIRTUAL`과 `EFUSE_VIRTUAL_KEEP_IN_FLASH`도 확인한다.
  - 하나라도 빠지면 `bootloader.bin`을 지우고 실패한다. 가상 eFuse라고 믿고 올린 이미지가 실제로 굽는 일을 막기 위해서다.
  - 이 검사가 실제로 한 번 작동했다. 스크립트의 변수 이름 충돌로 보안 설정이 빠진 가상 빌드를 걸러냈다.

### 빌드 결과

| 빌드 | 부트로더 (서명 포함) | 앱 / 앱 영역 | 서명 검증 (부트로더, 앱) | 설정 검사 |
|---|---|---|---|---|
| product_secure development | 0x8440 → 0xA000 (한도 0xC000) | 0x4D1000 / 0x7C0000 (38% 여유) | 성공, 성공 | PASS |
| product_secure release | 0x8450 → 0xA000 | 0x4D1000 / 0x7C0000 | 성공, 성공 | PASS |
| product_virtual | 0x99F0 → 0xB000 (8% 여유) | 0x4D1000 / 0x7B0000 (37% 여유) | 성공, 성공 | PASS (가상 eFuse 포함) |
| product (보호 없음) | 0x48B0 | 0x4CA720 / 0x7C0000 | 서명 없음 | - |

- 서명은 `espsecure verify_signature --version 2`로 시험 키 대비 확인했다(서명 블록 0 유효).
- 시험 키의 공개키 다이제스트는 `1a04d8bf…d958`이다. 첫 부팅에 이 값이 키 블록에 구워진다. 제품 키로 바꾸면 이 값도 바뀐다.
- 파티션 표를 옮긴 뒤 기존 빌드(hardened, `tls pool_psram`)도 다시 빌드했다. 두 빌드는 자기 파티션 표(0x8000)를 그대로 쓴다.
- **새 배치의 보드 확인:** 보호 없는 제품 이미지를 새 배치(파티션 표 0xC000, 앱 0x20000)로 올렸다(`board.py backup` → `flash_product` → `run_product` → `restore`).
  - 결과는 부팅 2.9초에 `IRIS_PRODUCT refused reason=platform_unprotected`로, 지난번과 같다. 로그는 `logs/product_20261202_035941.txt`다.
  - 보드는 V3로 되돌렸고, 전체 플래시 해시 `dca3bc7f…`가 백업과 일치했다. eFuse는 건드리지 않았다.

## 3. 첫 부팅에 부트로더가 하는 일 (IDF 5.5.5 소스 기준)

보호 빌드의 부트로더를 처음 부팅하면 다음을 한 번에 한다. 이 시점부터 되돌릴 수 없다.

**Secure Boot V2** (`secure_boot_v2/secure_boot.c`, `esp32s3/secure_boot_secure_features.c`):
- 부트로더 서명 블록의 공개키 다이제스트를 키 블록에 굽는다(`SECURE_BOOT_DIGEST0`).
- **쓰지 않은 다이제스트 슬롯 1, 2를 취소한다(`SECURE_BOOT_KEY_REVOKE1/2`).** 그래서 서명 키를 나중에 추가할 수 없다.
  - 키를 여러 개 두려면 첫 부팅 전에 부트로더를 키 여러 개(최대 3개)로 서명해야 한다.
- `DIS_DIRECT_BOOT`, `DIS_USB_JTAG`, `HARD_DIS_JTAG`, `SOFT_DIS_JTAG`, `SECURE_BOOT_EN`을 굽는다.
- ROM 다운로드 모드:
  - 개발 모드 빌드는 열어 둔다(IDF가 `SECURITY COMPROMISED` 경고를 낸다).
  - release 빌드는 Secure 다운로드 모드로 바꾼다(`ENABLE_SECURITY_DOWNLOAD`).

**Flash Encryption** (`flash_encryption/flash_encrypt.c`, `esp32s3/flash_encryption_secure_features.c`):
- 칩 안에서 난수로 XTS-AES-128 키를 만들어 키 블록에 굽는다. 읽기와 쓰기를 모두 막는다. 이 키는 칩 밖으로 나오지 않는다.
- 다음 파티션을 제자리에서 암호화한다.
  - 부트로더, 파티션 표, 앱
  - `encrypted` 표시가 있는 파티션. 우리 표에서는 **`nvs_keys`**다.
- 다음 eFuse를 굽는다.
  - `DIS_DOWNLOAD_ICACHE/DCACHE`, `DIS_DIRECT_BOOT`
  - JTAG 차단
  - `WR_DIS_RD_DIS`
  - `DIS_DOWNLOAD_MANUAL_ENCRYPT`: `ALLOW_ENC`가 꺼져 있을 때만 굽는다.
- `SPI_BOOT_CRYPT_CNT`:
  - 개발 모드는 1이다.
  - release 모드는 최댓값으로 굽고 쓰기를 막는다. 다운로드 모드 암호화도 끄고, Secure 다운로드 모드로 바꾼다.
- `DIS_USB_SERIAL_JTAG`는 굽지 않는다. 따라서 USB 시리얼 로그와 다운로드 포트는 남는다.

## 4. 리허설에서 찾아 고친 것

| 문제 | 원인 | 조치 |
|---|---|---|
| 보호 부트로더가 들어가지 않음 | 서명된 부트로더는 0xA000바이트다(가상 빌드는 INFO 로그 때문에 0xB000). 파티션 표 위치 0x8000보다 크다. | 제품 파티션 표를 **0xC000**으로, 앱을 **0x20000**으로 옮겼다. 앱 영역은 64 KiB 줄었지만 38% 여유가 남는다. `nvs`(24 KiB)와 `nvs_keys`, `iris_secrets` 위치는 그대로라서 프로비저닝 도구에는 영향이 없다. `board.py flash_product`는 빌드의 `flasher_args.json`에서 오프셋을 읽는다. |
| 가상 빌드 컴파일 실패 | `EFUSE_VIRTUAL_KEEP_IN_FLASH`에서 `esp_secure_boot.h`가 `esp_efuse.h`를 포함하는데, `iris_security` 컴포넌트가 `efuse`를 의존성으로 선언하지 않았다. | `REQUIRES`에 `efuse`를 추가했다. |
| 보안 설정이 빠진 채 빌드됨 | 스크립트 안 Python에서 할당 방식 반복문이 `mode` 변수를 덮어썼다. | 변수 이름을 바꿨다. 빌드 뒤 검사가 이 문제를 잡았다. |
| `ALLOW_ENC`가 기본값(`n`)과 다르게 켜짐 | IDF 5.5의 개발 모드가 이 설정을 `select`로 강제한다. | 모드 선택의 일부로 문서화했다(5절). 설정은 꺼진 값도 명시하도록 스크립트를 바꿨다. |

확인 사항:
- 제품 펌웨어는 Wi-Fi 설정을 RAM에만 둔다(`esp_wifi_set_storage(WIFI_STORAGE_RAM)`). 그래서 기본 `nvs` 파티션에는 PHY 보정값만 남는다. 기본 `nvs`를 암호화하지 않아도 Wi-Fi 비밀번호가 평문으로 플래시에 남지 않는다.

## 5. 팀이 정해야 하는 것 (굽기 전에)

1. **보호 뒤 펌웨어를 고칠 방법.** 지금 제품 파티션에는 OTA가 없다.
   - release 모드로 구우면 USB로 새 펌웨어를 올릴 수 없다. 보드가 그 펌웨어로 고정된다.
   - 선택지:
     - **(가) 개발 모드:** 서명된 이미지를 USB로 다시 올릴 수 있다(`idf.py encrypted-flash`). Secure Boot가 서명되지 않은 코드는 막는다.
       - **약점:** ROM이 공격자가 고른 평문도 암호화해서 쓴다. 보드를 손에 넣은 공격자는 `nvs_keys`에 자기 XTS 키를 쓸 수 있다. 그 키로 만든 `iris_secrets`도 쓸 수 있다.
       - 그러면 장치가 공격자의 서버 주소, CA, 루트 키를 쓰게 된다. 사용자의 눈을 찍은 템플릿 조각이 공격자에게 가고, 변환 키도 공격자가 안다.
       - 기존 키를 읽어 내지는 못한다.
       - 캡스톤 시연용으로는 이 약점을 적어 두고 쓸 수 있다.
     - **(나) release 모드 + OTA:** OTA 파티션과 서명 업데이트 코드를 추가한다. 위 공격을 막는 제품 수준의 방식이지만 일이 크다.
     - **(다) release 모드, 업데이트 없음:** 고정을 받아들인다. 시연 직전에 한 번만 굽는 경우다.
2. **제품이 release 모드를 요구할지.** 지금 제품 코드는 Flash Encryption이 켜져 있는지만 본다(`esp_flash_encryption_enabled()`). 그래서 개발 모드에서도 실행된다. (나)나 (다)를 고르면 `esp_get_flash_encryption_mode() == RELEASE`도 요구하도록 바꾼다.
3. **서명 키 관리.**
   - 누가 갖고, 어디에 백업할지 정한다. 키를 잃으면 업데이트할 수 없다.
   - 빈 슬롯은 첫 부팅에 취소되므로, 예비 키를 쓰려면 첫 부팅 전에 부트로더를 여러 키로 서명해야 한다.
   - 시험 키 `test_signing_key.pem`은 절대 쓰지 않는다.
4. **몇 대를 구울지.** 보호를 켠 보드에서는 지금 같은 실험 펌웨어(평문 이미지)를 돌릴 수 없다. 개발용으로 보호하지 않은 보드를 한 대 남길 것을 권장한다.
5. **Flash Encryption 키 크기.** 기본은 XTS-AES-128(키 블록 1개)이다. XTS-AES-256은 키 블록 2개가 필요하고 블록은 충분하다.

## 6. 굽는 날 순서 (팀 동의 뒤)

1. 위 5절의 결정을 반영해 빌드한다.
   - `FE_MODE`, 제품 서명 키(`SB_SIGNING_KEY`)
   - `SECURITY_OPTION_CHECK PASS`가 나와야 한다.
2. 프로비저닝 도구로 장치 이미지를 만든다(`provision/README.md`). `manifest.json`의 오프셋이 0x7E0000, 0x7F0000인지 확인한다.
3. 보드의 eFuse를 다시 읽는다(`espefuse summary`). 1절과 같은 공장 상태인지 확인한다.
4. 백업한다(`board.py backup`).
   - 이 백업은 보호를 켠 뒤에는 되돌릴 수 없다. Flash Encryption 뒤에는 평문 이미지가 부팅되지 않는다.
   - 기록용으로만 남긴다.
5. **한 번에 올린다:** 부트로더(0x0), 파티션 표(0xC000), 앱(0x20000), `nvs_keys.bin`(0x7E0000), `iris_secrets.bin`(0x7F0000).
6. 바로 첫 부팅을 하고 시리얼 로그를 끝까지 기록한다. 암호화에는 수십 초가 걸린다. 이때 전원을 끊지 않는다.
7. `espefuse summary`로 다음을 확인한다.
   - `SECURE_BOOT_EN`
   - `SPI_BOOT_CRYPT_CNT`
   - 키 블록 2개의 용도와 읽기 보호
   - 취소된 슬롯
8. 제품 로그에서 `IRIS_PRODUCT ready`를 확인한다. 실험 서버로 요청 한 번을 보내 본다.
9. `provision.py wipe`로 키 파일을 지운다.

## 7. 다음 리허설 후보: 가상 eFuse 보드 실행 (승인 필요)

> 12월 2일: 이 실행에 필요한 도구와 순서를 미리 만들었다(실행은 하지 않음). [BOARD_DAY_KIT_20261202.md](BOARD_DAY_KIT_20261202.md) 3절 B를 본다. 굽는 날 도구는 3절 C에 있다.

`product_virtual` 이미지를 이 보드에 올리면 실제 eFuse를 굽지 않고 6절의 4–8단계를 돌려 볼 수 있다. 이렇게 확인할 수 있는 것은 다음과 같다.
- 첫 부팅에 부트로더가 굽으려는 eFuse 전체 목록. 로그와 `efuse_em` 파티션에서 확인한다.
- 서명 검증
- 제품 이미지의 부팅 순서와 키 파티션 읽기. 가상 eFuse에서는 `esp_flash_encryption_enabled()`와 `esp_secure_boot_enabled()`가 참을 돌려준다.
- 실험 서버로 보내는 제품 전송

한계와 위험:
- IDF 문서에 따르면 이 모드는 플래시를 실제로 암호화하지 않는다. 따라서 Flash Encryption 자체(그리고 PSRAM 암호화)는 확인할 수 없다.
- 설정이 하나라도 빠지면 첫 부팅이 실제로 굽는다. 빌드 뒤 검사가 이를 막지만 되돌릴 수 없는 위험이다. 그래서 따로 승인을 받고 진행한다.
- 이 모드의 `nvs_keys`는 평문 그대로 읽힌다.
