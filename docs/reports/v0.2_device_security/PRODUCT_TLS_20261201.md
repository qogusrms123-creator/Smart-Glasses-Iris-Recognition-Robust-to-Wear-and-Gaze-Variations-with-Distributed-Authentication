# 제품 빌드에 TLS 전송과 PSRAM 보안 풀 적용 (2026-12-01)

TLS 실험([TLS_LAB_RESULT_20261201.md](TLS_LAB_RESULT_20261201.md))과 잔여 비교([RESIDUE_RESULT_20261201.md](RESIDUE_RESULT_20261201.md))에서 고른 방식(pool_psram)을 제품 빌드(`IRIS_SECURITY_PRODUCT`)에 넣었다.

## 바뀐 것

**제품 요청 흐름.** 트리거 → 촬영 → B4 A → Cancelable 템플릿 → 3개 조각 → 서버 3곳에 상호 TLS 순차 전송.
- 예전에는 템플릿을 만든 뒤 weak 함수 `iris_product_deliver`가 지우기만 했다. 이 함수는 없앴다.
- 한 요청의 mbedTLS 메모리는 모두 PSRAM 보안 풀(128 KiB)에서 할당한다. 마지막 연결이 닫힌 뒤 풀을 지우고, PSRAM에 기록한 다음 다시 읽어 확인한다.
- 지우기를 확인하지 못하면(잔여가 0이 아니거나 PSRAM 기록이 실패하면) 장치를 멈춘다(`halt tls_pool_residue`).
- 네트워크가 없으면 촬영하지 않는다. 보낼 수 없는 요청 때문에 눈을 찍지 않기 위해서다.

**부팅 순서.** 아래 단계 중 하나라도 실패하면 장치는 멈춘다.
1. 모델 가중치 해시
2. Secure Boot와 Flash Encryption 확인
3. 보안 풀 설치. PSRAM 배치가 아니면 멈춘다.
4. NVS 키 열기
5. 전송 설정 읽기
6. 카메라와 무선 시작
7. Wi-Fi 설정

**설정은 이미지 밖에 둔다.** 아래 항목은 모두 암호화 NVS `iris_secrets`(namespace `iris_keys`)에서 읽는다.

| 이름 | 내용 |
|---|---|
| `tls_cert`, `tls_key` | 장치 클라이언트 인증서와 개인키 (PEM, NUL 종료) |
| `tls_ca` | 세 서버를 서명한 CA (PEM, NUL 종료) |
| `mpc0`, `mpc1`, `mpc2` | `"host port [name]"`: 서버 주소, 포트, 검증할 인증서 이름. 경로는 `/share`(wire v1)다. |
| `wifi_ssid`, `wifi_pass` | 접속할 Wi-Fi (텍스트, NUL 종료, 비밀번호 8–63자) |

- 세 서버는 검증되는 이름이 서로 달라야 한다. 같으면 설정을 거부한다.
- 제품 이미지에서 lab CA(`Iris Lab`), 시험 주소, `iris.test`, 시험 이미지 문자열이 모두 0건인 것을 확인했다.

**공통 코드.** 제품과 TLS 실험이 같은 함수를 쓴다.
- `iris_esp_delivery_open` / `_close`(`iris_tls_transport.c`): 설정을 읽고 검사한다. 실패하면 읽은 내용을 지운다.
- `iris_esp_authenticate_pooled`: 풀 세션 시작, `iris_authenticate`, 풀 지우기와 확인을 한 번에 한다.
- `iris_parse_endpoint`(`core/iris_endpoint.c`): 주소 문자열을 검사한다. Mac 테스트 `endpoint`가 이 함수를 확인한다.
- TLS 실험의 full 단계는 이제 위 함수를 그대로 쓴다. 실험에서 다른 점은 서버 호스트를 실행 중 찾은 Mac 주소로 바꾸는 것뿐이다. lab CA는 더 이상 실험 이미지에 들어가지 않고 NVS에서 읽는다.
- `gen_lab_secrets.py`가 `tls_ca`와 `mpc0..2`도 만든다. 이 때문에 12월 1일 22시에 시험 비밀값을 새로 만들었다.

**빌드.** `build_hardened.sh product`가 `CONFIG_MBEDTLS_CUSTOM_MEM_ALLOC`를 켜고, 풀을 PSRAM에 128 KiB로 둔다. 이 설정 없이 제품을 빌드하면 컴파일 오류가 난다.

## 보드에서 확인한 것

제품은 보호되지 않은 보드에서 실행을 거부한다. 그래서 전송 경로는 같은 코드를 쓰는 TLS 실험으로 확인했다. 실행 조건은 다음과 같다.
- 보드 AP 구성
- `run_tls_lab.py --allocs pool_psram,internal --runs 10`
- 로그는 `logs/tls_*_20261201_215131.*`에 있다.

| 할당 방식 | 단계 | 성공 | 내부 RAM 최저 | 풀 최고/누수/잔여 | 해제 메모리 잔여 (조각/nonce/키/PEM) |
|---|---|---:|---:|---|---|
| pool_psram | full (제품 경로) | 3/3 | 144,587 | 32,180 / 0 / 0 | 0 / 0 / 0 / 0 |
| pool_psram | seq | 10/10 | 146,139 | 32,180 / 0 / 0 | 0 / 0 / 0 / 0 |
| pool_psram | conc | 10/10 | 105,491 | 91,028 / 0 / 0 | 0 / 0 / 0 / 0 |
| internal | full (제품 경로, 풀 없음) | 3/3 | 115,031 | - | 0 / 0 / 0 / 0 |
| internal | conc | 10/10 | 14,899 | - | 0 / 0 / 0 / 0 |

- **설정 읽기:** NVS에서 CA, 주소, 장치 신원을 읽었다(`identity=1`). 세 서버 모두 그 CA로 검증되었다.
- **서버 쪽 결과:** 두 방식 모두 요청 23건을 받았고, 거부와 재전송은 0건이었다. 23건 모두 템플릿이 일치했다.
- **full 단계 풀 상태:** 모든 실행에서 `pool_clean=1`이었다.
- **대조 실험:** 지난 실험과 같았다. internal에서는 지우지 않은 값이 해제 후 남았고, pool_psram에서는 지운 뒤 0이었다.
- **제품 이미지:** 보드에 올리면 `IRIS_PRODUCT refused reason=platform_unprotected`로 멈춘다. 카메라, 무선, 키 파티션에 손대기 전이다. 결과는 아래 "제품 이미지 거부 확인"에 있다.
- **보드 복구:** 실행 뒤 V3로 되돌렸고, 전체 플래시 해시가 이번 백업과 일치했다.
  - 이번 백업은 12월 1일 오후 백업(`e4ba081e…`)과 V3 NVS 섹터(0xb000, 0xc000, 0xe000)만 달랐다.
  - V3가 부팅할 때 NVS에 기록하기 때문이다. 펌웨어 영역은 같다.

## 제품 이미지 거부 확인

- 순서: `board.py backup` → `flash_product` → `run_product` → `restore`. 로그는 `logs/product_20261201_220853.txt`다.
- 결과는 부팅 2.9초에 `IRIS_PRODUCT refused reason=platform_unprotected secure_boot=0 flash_encryption=0`이었다.
  - 보안 풀 설치, 키 열기, 무선 시작보다 앞에서 멈췄다.
- 복구한 해시(`dca3bc7f…`)는 백업과 일치했다.

## 확인하지 못한 것

- **제품 이미지 자체의 전송:** 플랫폼 보호가 켜진 보드(2단계)가 있어야 돌릴 수 있다. 공통 코드 밖에서 제품만 쓰는 부분은 아래와 같고, 보드에서 돌려 보지 않았다.
  - Wi-Fi 접속(`configure_network`, `network_ready`)
  - 부팅 순서
  - 멈춤 처리
- **공유기 망(station):** 실험은 보드 AP 구성에서만 했다.
- **실제 MPC 서버:** 팀 서버와는 아직 연동하지 않았다. 조각 방식도 실험용 3-of-3 XOR이다.
- **제품 프로비저닝 도구:** 이 문서를 쓸 때는 없었다. 12월 2일에 [`provision/provision.py`](../provision/README.md)를 추가했다.
- **실패 횟수 제한:** 전송 실패도 실패로 센다. 서버가 멈추면 3번 실패 뒤 30초 동안 요청을 받지 않는다.
