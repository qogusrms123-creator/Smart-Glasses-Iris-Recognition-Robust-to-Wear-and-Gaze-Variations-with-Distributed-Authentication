# 1단계 장치 보안 강화 시험: 촬영 → B4 A → Cancelable 변환 (2026-11-30)

2026년 11월 30일, 11월 26일과 같은 ESP32-S3 보드(OV5640, Flash 8 MiB, PSRAM 8 MiB)에서 시험했다. 범위는 장치 안에서 보호 템플릿을 만드는 데까지다. 서버 전송, TLS, 비밀분산은 포함하지 않는다. eFuse는 변경하지 않았다. 시험 전에 전체 플래시를 두 번 읽어 백업했고, 두 결과가 일치했다. 시험 후 백업을 복원했고 전체 해시 일치와 V3 부팅을 확인했다.

## 결과 요약

`IRIS_HARDENED_DONE result=PASS reference_pass=3/3 template_stable=1`

| 확인 항목 | 결과 |
|---|---|
| 암호화 NVS 루트 키 | `iris_secrets` 파티션을 XTS 키로 열었다. 키 버전 1을 읽었다. 앱 이미지와 파티션 이미지에 평문 루트 키가 없음을 32바이트 창 전체 해시 비교로 확인했다. |
| 하드웨어 난수 | Wi-Fi를 연결하지 않은 station 모드로 켰다. RF 엔트로피 조건을 충족한 뒤 `esp_fill_random`으로 nonce를 만들었다. |
| 네트워크 노출 | AP 0, HTTP 0. 바이너리에 `/stream`, `/infer`, `/capture`, `X-Search-Roi`, `sheet_gray8`, `httpd`, AP 이름, 특징값 JSON 키 문자열이 각각 0건이다. PC 데모용 512 KiB JPEG 보관 버퍼를 할당하지 않는다. |
| 내장 기준 JPEG 3회 | 3회 모두 템플릿을 생성했다. 3회 모두 같은 템플릿이었다(같은 키·scope). 같은 요청을 다시 보내면 모두 거부됐다. |
| 실제 카메라 1회 | 새 JPEG 27,359 B를 캡처했다. 시험 ROI에서 홍채를 검출하지 못해 status 6(추론 단계 실패)으로 중단했다. 템플릿 0건, 잔여 데이터 0. |
| 메모리 잔여 검사 | 매 요청 후 2,671,136 B를 검사했다. 회색 영상, Rubber Sheet, 마스크, 검출 작업 공간, JPEG 디코더 풀, 모델 arena(FP32 출력 포함), scratch 2개, 고정한 카메라 프레임 버퍼 512 KiB 전체가 대상이다. 4개 요청 모두 0이 아닌 바이트가 0개였다. |
| 스택 | 민감 처리 태스크의 스택이 내부 RAM에 있음을 확인했다. 요청 뒤 사용하지 않는 스택 14,216 B를 FreeRTOS 채움 값으로 다시 채웠다. |
| 장애·로그 설정 | 패닉 시 레지스터·스택을 출력하지 않고 조용히 재부팅한다. 앱·부트로더 로그는 WARN. 코어덤프 구성은 빌드에 없다. 시험 결과 줄에는 영상·특징·키·템플릿 값을 출력하지 않는다. |
| 플랫폼 상태 | Secure Boot 0, Flash Encryption 0. 시험 빌드는 `lab_override=1`로 계속 진행한다. |

## RAM

모두 바이트다. 카메라는 켜져 있고 Wi-Fi는 연결하지 않은 station 상태다. 입력은 같은 내장 JPEG다. 요청마다 영역별 최저 여유를 기록했다.

| 그룹 | 소요 ms | 내부 시작 여유 | 내부 최저 여유 | 내부 감소 상한 | PSRAM 시작 여유 | PSRAM 최저 여유 | 태스크 스택 최소 여유 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 보호 없음(촬영+추론) | 4,494.0 | 168,107 | 161,959 | 6,148 | 5,423,436 | 5,423,252 | 12,808 |
| 강화 1회차 | 4,586.0 | 168,107 | 161,959 | 6,148 | 5,423,436 | 5,423,252 | 12,184 |
| 강화 2회차 | 4,589.3 | 168,107 | 161,959 | 6,148 | 5,423,436 | 5,423,436 | 12,168 |
| 강화 3회차 | 4,590.2 | 168,107 | 161,959 | 6,148 | 5,423,436 | 5,423,436 | 12,248 |
| 실제 카메라(미검출) | 725.2 | 168,107 | 168,107 | 0 | 5,423,436 | 5,423,436 | 12,296 |

| 상시 항목 | 측정 |
|---|---:|
| 암호화 키 파티션 열기 | 내부 RAM 2,360 감소(250,539 → 248,179), PSRAM 0 |
| 보호 작업 구조체(정적) | 374 |
| 카메라 + Wi-Fi station 시작 | 내부 RAM 80,072 감소, PSRAM 590,568 감소 |
| PC 데모 JPEG 버퍼 제거 | PSRAM 약 512 KiB 절약. 키 파티션 열기 전 여유가 6,014,028로 11월 26일 같은 지점 5,489,708보다 524,320 많음 |

해석:
- **요청 중 힙.** 강화 요청은 보호 없는 요청과 같은 내부 힙 최저점에 도달했다. 보호 단계는 힙을 새로 할당하지 않고, 정적 구조체 374 B와 스택을 사용한다. 최저 여유가 같다는 사실만으로 추가 메모리가 0이라고 단정하지는 않는다.
- **스택.** 강화 요청의 스택 최소 여유는 보호 없는 요청보다 560~640 B 작았다. 키 파생, HMAC, 희소투영의 스택 사용으로 보인다.
- **시간.** 요청 시간은 약 92~96 ms 늘었다. 대부분 민감 버퍼 약 2.6 MB를 지우는 데 든 시간으로 보인다. 단계별 시간은 따로 측정하지 않았다.
- **11월 26일과의 비교.** 그날 AP를 켠 진단에서 내부 RAM 최저 여유는 158,515 B였다. 이번 station 구성에서는 161,959 B다. 무선 구성이 달라서 같은 조건의 비교는 아니다.
- **1 MB 예산.** 이번 수치에는 TLS와 실제 전송이 빠져 있다. 1 MB 예산의 최종 판정은 서버 연결 단계에서 한다.

## 이번에 적용한 통제와 근거 위치

| 위협 | 적용 | 코드 |
|---|---|---|
| Wi-Fi 원격 접근(S1) | 데모 HTTP·AP·스트림을 컴파일 단계에서 제외. station은 연결하지 않음 | `firmware_live/main/iris_wifi.cpp`의 `IRIS_SECURITY_HARDENED` |
| 로그·개발 경로(S6) | 로그 WARN, 결과 줄에 민감 값 없음, PC JPEG 버퍼 미할당 | `full_lab/build_hardened.sh`, `iris_extract.cpp` |
| 메모리 잔여(S5) | 모든 민감 버퍼 정리 후 잔여 검사. 카메라 버퍼는 지운 뒤 계속 붙잡아 두어 다음 영상이 저장되지 않음. Rubber Sheet 변환표를 해제 전에 지움. 스택 재채움. 조용한 패닉 | `iris_hardened_lab.cpp`, `iris_board_pipeline.c` |
| 키 보관(S2·S9) | 암호화 NVS 루트 키, scope·키 버전으로 키 파생, 사용 직후 지움 | `iris_security/esp`, `core/iris_template.c` |
| 요청 위조·재생(S7·S8) | 하드웨어 난수 nonce, 일회성, 만료, 프레임 나이 2초, 품질 검사, 실패 3회 시 30초 잠금 | `core/iris_request.c`, `core/iris_auth_flow.c` |
| 변환 전 유출 | 변환 직후 원본 정리. 정리 뒤 만료되면 템플릿 폐기 | `iris_capture_protect` |

Mac 테스트 8개가 통과했다. 기존 6개에 보호 템플릿까지만 만드는 경로(`protect_only`)와 실패 잠금(`limiter`) 테스트가 추가됐다.

## 아직 완벽하지 않은 부분

1. **XTS 키는 시험 대체다.** NVS를 여는 XTS 키가 앱 이미지에 들어 있다. Flash Encryption이 꺼진 지금은 플래시를 덤프하면 키와 파티션을 함께 얻는다. 2단계에서 Flash Encryption 또는 HMAC eFuse로 옮겨야 한다.
2. **USB-JTAG가 켜져 있다.** 실행 중 디버거로 메모리를 읽을 수 있다. 펌웨어 교체도 막지 못한다. 2단계 eFuse 항목이다.
3. ~~카메라 DMA 내부 버퍼~~ → 같은 날 추가 작업으로 해결했다. 요청 사이에 캡처를 멈추고 DMA 버퍼를 지운다. 아래 추가 작업 절 참조. 센서 자체는 계속 켜져 있으므로, 소비전력과 센서 대기는 별도 과제다.
4. ~~시험용 JPEG가 이미지에 있다~~ → 제품 빌드(`IRIS_SECURITY_PRODUCT`)를 만들어 시험 이미지·기준값·lab 키를 제외했다. 시험 강화 빌드에는 비교 측정 때문에 계속 남아 있다.
5. **요청 트리거.** `trigger=lab_automation`이다. 실제 버튼이나 인증된 앱 요청을 어떻게 받을지는 하드웨어와 팀 결정이 필요하다.
6. **PAD 없음.** `pad=unavailable`이고, 정책의 필수 여부는 꺼져 있다.
7. **잠금 상태는 RAM에만 있다.** 재부팅하면 초기화된다.
8. **플랫폼 미보호 시 거부 정책.** 시험 빌드는 경고만 하고 계속 진행한다. 제품 빌드에서는 거부해야 한다.
9. **잔여 검사 범위.** 목록에 있는 영역만 검사했다. 해제된 힙 블록, 라이브러리 내부 정적 버퍼, CPU 레지스터·캐시는 검사하지 않았다.
10. **보호 템플릿은 결정적이다.** 같은 키·scope에서 매번 같은 16 B가 나온다. 템플릿 자체를 식별자로 취급하고, 전송 단계의 비밀분산과 서버 정책에서 다뤄야 한다.

## 함께 확인된 기존 노출

- 복구한 V3는 부팅 자체 점검에서 FP32 특징 128개 전체를 USB 시리얼에 `IRIS_FP32=[...]`로 출력한다.
- 기본 B4 A와 V2/V3 데모는 HTTP로 JPEG·FP32·Rubber Sheet를 반환한다.
- 인증에는 데모 이미지가 아닌 강화 경로를 사용해야 한다.

## 재현

인수인계 폴더 루트에서 실행한다. 보드 단계는 ESP-IDF Python으로 실행한다.

```bash
bash glasses_s3/iris_security/tests/run.sh all
bash glasses_s3/iris_security/full_lab/build_hardened.sh
```

```bash
P=../.b4_a_build/idf-tools/python_env/idf5.5_py3.12_env/bin/python
$P glasses_s3/iris_security/full_lab/board.py /dev/cu.usbmodemXXXX boot
$P glasses_s3/iris_security/full_lab/board.py /dev/cu.usbmodemXXXX backup
$P glasses_s3/iris_security/full_lab/board.py /dev/cu.usbmodemXXXX flash
$P glasses_s3/iris_security/full_lab/board.py /dev/cu.usbmodemXXXX run
$P glasses_s3/iris_security/full_lab/board.py /dev/cu.usbmodemXXXX restore
```

- 시험 비밀값은 `glasses_s3/.full_lab_secrets`에 있다.
- 플래시 백업은 `glasses_s3/.board_backup`에 있다. 둘 다 장치 키나 NVS 내용을 포함할 수 있으므로 공유하지 않는다.
- 이번 보드 로그는 `full_lab/logs/hardened_20261130_213944.txt`다.
- 오늘 백업은 11월 26일 백업과 NVS 3개 섹터(0xb000–0xd000, 0xe000–0xf000)만 달랐다.

## 추가 작업: 카메라 일시정지와 제품 빌드 (같은 날, 브랜치 `phase1/camera-standby-product-build`)

### 카메라 일시정지

**문제.** 프레임 버퍼를 붙잡아 둬도 카메라 드라이버는 계속 동작한다. 내부 RAM의 DMA 버퍼(16 KiB)에 최신 JPEG 조각이 계속 들어온다.

**드라이버 수정.** 내장한 `esp32-camera` 드라이버에 세 함수를 추가했다. `IRIS patch` 주석으로 표시했고, 기존 함수의 동작은 바꾸지 않았다.
- `esp_camera_capture_pause`: 캡처를 멈추고 DMA 버퍼를 지운다.
- `esp_camera_capture_resume`: 캡처를 다시 시작한다.
- `esp_camera_dma_ring`: 시험에서 잔여 검사를 하도록 DMA 버퍼 위치를 알려 준다.

**강화 경로.** 요청을 마치면 프레임 버퍼를 지우고 붙잡은 뒤 캡처를 멈춘다. 다음 요청에서 캡처를 재개하고 새 프레임을 받는다.

| 항목 | 결과 |
|---|---|
| DMA 버퍼 정리 | 16,384 B |
| 잔여 검사 범위 | 2,687,520 B(DMA 버퍼 포함). 실제 카메라 2회와 기준 3회, 총 5개 요청 모두 0이 아닌 바이트 0 |
| 정지 유지 | 마지막 일시정지 뒤 약 14초 동안 진행된 기준 3회의 검사에서도 DMA 버퍼가 0. 정지 중 새 데이터가 들어오지 않았다. |
| 재개 → 새 프레임 | 88.6 ms, 89.8 ms. 일시정지 뒤 두 번째 실제 촬영도 정상(JPEG 27,481 B) |
| 실제 카메라 요청 시간 | 0.725초 → 0.770~0.773초. 일시정지 대기 40 ms 포함 |
| 기준 요청 RAM | 내부 최저 여유 161,959 B, 내부 감소 상한 6,148 B로 변화 없음 |
| 스택 최소 여유 | 11,960~12,056 B. 오전 시험보다 약 200 B 작다. lab 코드 변경을 포함한 값이다. |

결과: `IRIS_HARDENED_DONE result=PASS reference_pass=3/3 template_stable=1`. 로그는 `logs/hardened_20261130_220823.txt`.

### 제품 빌드 (`IRIS_SECURITY_PRODUCT=ON`)

**포함한 것.** 강화 경로와 같은 촬영 → B4 A → Cancelable 변환 흐름과 같은 메모리 정리.

**제외한 것.**
- 내장 눈 사진, 기준 Rubber Sheet, 기준 FP32 출력, 부팅 자체 점검
- lab XTS 키, 측정·잔여 검사 출력
- 데모 HTTP와 AP

**부팅 순서.**
1. 플래시의 모델 가중치를 SHA-256으로 확인한다.
2. Secure Boot와 Flash Encryption이 모두 켜져 있지 않으면 거부한다. 이 단계 전에는 카메라, 무선, 키 파티션을 건드리지 않는다.
3. 암호화된 `nvs_keys` 파티션에서 XTS 키를 읽어 `iris_secrets`를 연다.
4. 카메라를 일시정지 상태로, 무선을 연결하지 않은 station 상태로 시작한다.
5. 승인된 요청을 기다린다.

**팀이 정할 부분.** 요청 트리거와 결과 전달은 `iris_product_wait_trigger`와 `iris_product_deliver`라는 weak 함수로 남겼다. (12월 1일 갱신: 결과 전달은 상호 TLS 전송으로 바뀌었고 `iris_product_deliver`는 없어졌다. [PRODUCT_TLS_20261201.md](PRODUCT_TLS_20261201.md) 참조.) 기본 구현은 트리거를 발생시키지 않고, 받은 템플릿은 지운다. 파티션은 `partitions_product.csv`에 정의했다(`nvs_keys`는 encrypted 플래그, `iris_secrets`는 64 KiB).

**바이너리 검사.**

| 검사 항목 | 강화 lab 이미지 | 제품 이미지 |
|---|---:|---:|
| lab XTS 키 | 있음 | 없음 |
| 내장 눈 JPEG | 있음 | 없음 |
| 기준 Rubber Sheet / FP32 | 없음 | 없음 |
| 루트 키 평문 | 없음 | 없음 |
| HTTP 경로, AP 이름 | 없음 | 없음 |
| `IRIS_RAM`, `IRIS_LAB`, `lab_override` | 있음 | 없음 |
| 앱 크기 | 4,960,768 B | 4,892,736 B |

**보드 결과.** 이 보드에서 부팅 2.8초에 `IRIS_PRODUCT refused reason=platform_unprotected secure_boot=0 flash_encryption=0`으로 멈췄다. 가중치 검사는 통과했다(실패했다면 이유가 `model_weights`로 나온다). 무선 시작 로그가 없어 카메라·무선·키를 시작하지 않았음을 확인했다. 로그는 `logs/product_20261130_220928.txt`.

**가중치 검사의 의미.** Secure Boot가 없으면 공격자가 검사 코드까지 바꿀 수 있다. 따라서 이 검사는 보안 통제가 아니라 손상 탐지이고, Secure Boot를 켠 뒤에야 변조 방지 의미가 생긴다.

### 회귀 확인

- 다섯 빌드(기본 B4 A, 내장 JPEG 시험, 카메라·무선 진단, 강화 lab, 제품) 모두 경고 없이 빌드됐다.
- 기본 B4 A와 카메라·무선 진단의 앱 크기는 드라이버 수정 전과 같다.
- Mac 테스트 8개가 통과했다.
- 보드는 V3로 복원했다. 전체 해시가 백업과 일치했고, V3 부팅·추론·자동 초점·Wi-Fi를 확인했다.

### 재현 (추가분)

```bash
bash glasses_s3/iris_security/full_lab/build_hardened.sh product
```

```bash
P=../.b4_a_build/idf-tools/python_env/idf5.5_py3.12_env/bin/python
$P glasses_s3/iris_security/full_lab/board.py /dev/cu.usbmodemXXXX flash_product
$P glasses_s3/iris_security/full_lab/board.py /dev/cu.usbmodemXXXX run_product
```
