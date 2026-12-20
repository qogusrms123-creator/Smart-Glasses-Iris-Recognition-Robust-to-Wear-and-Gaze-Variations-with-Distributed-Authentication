# 제품 프로비저닝 도구 (`provision.py`)

제품 장치 한 대에 들어갈 키 파티션 두 개를 만든다. 제품 펌웨어(`IRIS_SECURITY_PRODUCT`)는 부팅할 때 이 파티션을 읽는다. 실험용 [`gen_lab_secrets.py`](../full_lab/gen_lab_secrets.py)를 대신하는 도구다.

## 만드는 것

| 파일 | 위치 (`partitions_product.csv`) | 내용 |
|---|---|---|
| `nvs_keys.bin` | `nvs_keys` 0x7E0000, 4 KiB | NVS XTS 키 64바이트와 CRC-32. **평문 키다.** 파티션에 `encrypted` 표시가 있어서, Flash Encryption을 켜는 첫 부팅에 부트로더가 암호화한다. |
| `iris_secrets.bin` | `iris_secrets` 0x7F0000, 64 KiB | 위 XTS 키로 암호화한 NVS, namespace `iris_keys` (아래 표) |
| `manifest.json` | (장치에 올리지 않음) | 공개 기록: 오프셋, 이미지 해시, 인증서 지문, 서버 주소, 키 버전, 루트 키와 장치 키의 SHA-256(덤프 평문 검사용). 비밀값과 비밀번호 해시는 넣지 않는다. |

`iris_secrets` 항목. 모두 blob이고, 텍스트는 끝에 NUL이 하나 있다.

| 이름 | 내용 | 도구가 검사하는 것 (펌웨어 규칙과 같음) |
|---|---|---|
| `v00000001` | 템플릿 루트 키 32바이트. 빌드할 때마다 새로 만든다. | 키 버전 1–4294967295 (`key_version`) |
| `tls_cert` | 장치 클라이언트 인증서 | 1개, 지금 유효, CA 아님, EKU가 있으면 clientAuth 포함, 1534바이트 이하 |
| `tls_key` | 장치 개인키 (PKCS#8) | EC P-256, 인증서와 짝이 맞음, 암호 없는 PEM |
| `tls_ca` | 세 서버를 서명한 CA (여러 개 가능) | 모두 CA 인증서, 지금 유효, 합쳐서 1534바이트 이하 |
| `mpc0`–`mpc2` | `"host port [name]"` | `iris_parse_endpoint`와 같은 규칙, 94자 이하, 검증 이름 세 개가 서로 다름(대소문자 무시) |
| `wifi_ssid` | Wi-Fi 이름 | 1–32바이트 |
| `wifi_pass` | WPA2 비밀번호 | 출력 가능한 ASCII 8–63자 |

## 비밀값 다루기

- 루트 키와 XTS 키는 메모리에서 만들고, 두 이미지 안에만 쓴다. 중간 파일을 만들지 않는다. NVS 이미지는 ESP-IDF 생성기를 메모리에서 호출해 만든다.
- 쓰기 전에 두 이미지를 별도 구현으로 다시 읽는다. XTS 복호화, CRC 확인, blob 재조립을 거쳐 입력과 같은지 확인한다. 루트 키, 장치 키, 비밀번호, XTS 키가 `iris_secrets.bin`에 평문으로 없는지도 확인한다.
- Wi-Fi 비밀번호는 두 번 입력받거나(화면에 안 보임) `--wifi-pass-file`에서 읽는다. 명령줄 인자로는 받지 않는다.
- 출력 폴더는 기본 `glasses_s3/.provision/<device_id>`(git 제외, 권한 0700)이고 파일 권한은 0600이다.
- 같은 폴더에 이미지가 있으면 다시 만들지 않는다. 다시 만들면 루트 키가 바뀌어 등록한 템플릿이 맞지 않게 된다. 의도한 경우에만 `wipe`를 먼저 한다.
- Python은 해제한 메모리를 지운다고 보장할 수 없다. 신뢰할 수 있는 Mac에서, 디스크 암호화(FileVault)를 켠 채로 실행한다.

## 사용 순서

ESP-IDF Python으로 handoff 루트에서 실행한다.

```sh
P=../.b4_a_build/compile-tools/python_env/idf5.5_py3.12_env/bin/python
```

1. 장치 키와 CSR을 만든다. `device.key`(0600)와 `device.csr`가 생긴다.
   ```sh
   $P glasses_s3/iris_security/provision/provision.py csr glasses-0001
   ```
2. 세 서버가 클라이언트 인증에 믿는 CA가 `device.csr`에 서명한다. 받은 인증서는 같은 폴더에 `device.pem`으로 둔다.
   - 서버가 장치 인증서의 CN을 확인한다면, CN은 `device_id`다.
3. 같은 폴더에 `device.json`을 쓴다. 경로는 이 파일 기준이다.
   ```json
   {
     "device_id": "glasses-0001",
     "device_cert": "device.pem",
     "device_key": "device.key",
     "receiver_ca": "receiver_ca.pem",
     "receivers": ["mpc0.example.org 443", "10.0.0.5 8443 mpc1.example.org", "mpc2.example.org 443"],
     "wifi_ssid": "Team14",
     "key_version": 1
   }
   ```
4. 이미지를 만든다. Wi-Fi 비밀번호를 두 번 묻는다.
   ```sh
   $P glasses_s3/iris_security/provision/provision.py build glasses_s3/.provision/glasses-0001/device.json
   ```
5. 올리기(2단계에서만): 아래 "2단계에서 올리는 순서"를 따른다.
6. 올린 직후 키 자료를 지운다. `nvs_keys.bin`, `iris_secrets.bin`, `device.key`를 0으로 덮어쓰고 지운다. `manifest.json`과 인증서는 남긴다.
   ```sh
   $P glasses_s3/iris_security/provision/provision.py wipe glasses_s3/.provision/glasses-0001
   ```

## 2단계에서 올리는 순서 (아직 하지 않음)

이 순서는 eFuse를 굽는 2단계의 일이다. 팀 동의 전에는 하지 않는다.

- `nvs_keys.bin`은 평문 키다. 부트로더가 Flash Encryption을 켜는 **첫 부팅에** `encrypted` 표시가 있는 파티션을 암호화한다.
  - 그래서 부트로더, 파티션 표, 앱, `nvs_keys.bin`, `iris_secrets.bin`을 **한 번에** 올리고, 바로 첫 부팅을 한다.
- `iris_secrets`는 Flash Encryption 대상이 아니다. 이미 NVS 암호화가 되어 있다.
- Release 모드에서는 첫 부팅 뒤 평문을 다시 올릴 수 없다. 첫 부팅 전에 모든 파일이 맞는지 `manifest.json` 해시로 확인한다.
- 2단계에서 따로 확인할 것:
  - 제품 sdkconfig의 `CONFIG_NVS_ENCRYPTION` 설정에서 기본 `nvs` 파티션이 같은 `nvs_keys`를 쓰는지
  - 첫 부팅 뒤 `nvs_keys`를 읽은 값이 평문과 다른지(암호화되었는지)
  - 제품 이미지가 `IRIS_PRODUCT ready`까지 가는지
- 이 순서를 그대로 실행하고 검사하는 도구는 `full_lab/phase2_board.py`(`check_secure`, `flash_burn`, `run_burn`, `efuse_verify`)다. 가상 eFuse 리허설용 장치 이미지는 [`virtual_kit.py`](virtual_kit.py)로 만든다. 순서는 [BOARD_DAY_KIT_20261202.md](../full_lab/BOARD_DAY_KIT_20261202.md)에 있다.

## 확인한 것

- **Mac 테스트** `test_provision.py`. 시험용 키와 인증서만 쓰며, 7개 항목이 모두 통과했다.
  - **정상 경로:** csr → CA 서명 → build → 다시 읽기 → wipe. 파일 권한, 매니페스트에 비밀값 없음, 재빌드 거부도 확인한다.
  - **생성기 CLI 비교:** 메모리 경로로 만든 이미지가 실험 때 쓴 ESP-IDF 생성기 CLI 경로(파일 준비 방식) 이미지와 바이트 단위로 같다.
  - **실험 이미지 읽기:** 보드에서 실제로 읽혔던 실험 이미지를 이 도구의 읽기 함수로 읽으면 항목이 모두 나온다.
  - **거부 경로:**
    - 서버 주소 규칙. C `endpoint_test`와 같은 사례를 쓴다.
    - 이름 중복
    - Wi-Fi 길이와 문자
    - 키 불일치, P-384, RSA
    - 만료된 인증서, serverAuth 전용 인증서
    - CA가 아닌 `tls_ca`, PEM 크기 초과
    - 모르는 설정, 잘못된 키 버전
    - 이미지 손상과 잘못된 키
    - 파티션 표에서 `encrypted` 표시 누락
- **보드:** [아래 결과](#보드-확인-2026-12-02)를 본다.

```sh
$P glasses_s3/iris_security/provision/test_provision.py
```

## 보드 확인 (2026-12-02)

제품 이미지는 보호되지 않은 보드에서 실행을 거부한다. 그래서 TLS 실험 펌웨어에 이 도구가 만든 `iris_secrets.bin`을 올려 확인했다. TLS 실험 펌웨어는 제품과 같은 `iris_esp_keys_open`과 `iris_esp_delivery_open`으로 이 파티션을 읽는다.

**준비** ([`lab_check.py`](lab_check.py)):
1. `provision.py csr iris-device-lab`로 새 장치 키를 만들었다. 시험 서버는 이 CN을 기대한다.
2. 실험 CA가 CSR에 서명했다.
3. `provision.py build`로 이미지를 만들었다.
   - 실험 펌웨어에 들어 있는 실험 XTS 키를 썼다(`--test-xts-key`, 매니페스트에 `test_xts_key: true`로 기록된다).
   - 루트 키와 장치 키는 도구가 새로 만든 것이다. 실험용 `gen_lab_secrets.py`의 값과 다르다.

**실행:**
```sh
$P glasses_s3/iris_security/full_lab/run_tls_lab.py /dev/cu.usbmodem11201 --allocs pool_psram --runs 3 \
    --secrets glasses_s3/.provision/lab-check/iris_secrets.bin
```
로그는 `full_lab/logs/tls_*_20261202_032349.*`에 있다.

| 항목 | 결과 |
|---|---|
| 키와 설정 읽기 | `keys=1 key_v1=1 identity=1`. 루트 키, 장치 인증서와 키, CA, 서버 주소 3개를 읽었다. |
| full (제품 경로 `iris_esp_authenticate_pooled`) | 3/3 성공, `pool_clean=1`, 풀 누수와 잔여 0, 해제 메모리 잔여 0 |
| seq / conc | 3/3, 3/3 |
| 서버 | 수락 27, 거부 0, complete 9, template_match 9, mismatch 0 |
| 재부팅, 패닉 | 0 |
| 보드 복구 | V3로 되돌렸고, 전체 플래시 해시 `dca3bc7f…`가 백업과 일치 |

- 서버가 요청을 수락했다. 따라서 도구가 넣은 장치 인증서와 키로 상호 TLS가 성립했고, 도구가 넣은 CA와 이름으로 세 서버를 검증했다.
- 같은 범위의 요청 9건의 템플릿이 서로 일치했다. 도구가 넣은 루트 키로 템플릿을 만들었다는 뜻이다.

**보드에서 확인하지 못한 것:**
- **`nvs_keys.bin`:** 플랫폼 보호가 켜진 보드에서만 의미가 있다. 형식(키 64바이트, CRC-32, 나머지 0xFF)은 `nvs_flash_read_security_cfg`의 검사와 같게 만들고 Mac에서 확인했다.
- **`wifi_ssid`, `wifi_pass`:** TLS 실험 펌웨어는 이 항목을 읽지 않는다. 제품의 `configure_network`가 읽는다.
  - 형식은 다른 텍스트 항목과 같다(blob, 끝에 NUL 하나).
  - Mac 다시 읽기에서 값과 NUL 위치를 확인했다.
- **제품 이미지가 이 파티션들로 부팅하는 것:** 2단계 일이다.
