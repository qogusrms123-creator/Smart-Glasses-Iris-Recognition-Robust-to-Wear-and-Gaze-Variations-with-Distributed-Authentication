# B4 A 단계별 보안 시험

B4 A 보드 펌웨어의 출력은 FP32 특징값 128개다. 이 프로젝트에서는 한 요청에서 촬영과 추론을 끝낸 뒤, 그 출력 포인터를 보호 모듈에 넘긴다. 보드 원본을 읽는 작업과 외부로 조각을 보내는 작업 사이에 버퍼 정리 단계를 둔다.

| 단계 | 모듈 | 현재 시험 |
|---|---|---|
| 요청 신선도 | `iris_issue`, `iris_consume` | 요청 ID를 발급하고 재사용, 만료, 용도·계정 범위 불일치를 거절한다. 한 인증 작업에서 요청을 직렬로 처리한다. |
| 촬영 정책 | `iris_check_frame` | 사용 가능한 촬영 시각과 품질을 확인한다. PAD가 필수인데 결과가 없거나 실패하면 거절한다. 실제 PAD 알고리즘과 센서 평가는 별도다. |
| 템플릿 보호 | `iris_protect` | FP32 양자화와 희소투영을 조합한다. 장치 키로부터 등록 범위와 버전에 묶인 변환 키를 만들고 임시 값을 지운다. |
| 비밀분산 | `iris_split`, `iris_send_shares` | 시험용 3-of-3 XOR 조각을 새 난수로 만들고 순차 전달한다. 최종 MPC 거리 계산과 서버 규격은 팀의 합의가 필요하다. |
| 요청 전체 | `iris_authenticate` | 요청 소비, 촬영, 추론, 변환, 원본 버퍼 정리, 조각 전송을 연결한다. 실패하면 이후 단계를 중단하고 작업 버퍼를 지운다. |
| 키 저장 | `iris_esp_keys_open`, `iris_esp_key_read` | 보안 초기화 설정을 받은 암호화 NVS 파티션에서 읽기 전용으로 키 버전을 조회한다. 보드별 키 주입과 파티션 설정이 필요하다. |
| 전송 | `iris_esp_send_tls` | 서로 다른 세 호스트의 인증서를 검증하고 장치 인증서를 제시한다. 조각 하나를 전송할 때마다 HTTPS 연결을 닫는다. 아직 실서버 연동 전이다. |
| 플랫폼 | `iris_esp_platform_protected` | Secure Boot와 Flash Encryption 상태를 읽는다. 배포 시 eFuse 설정과 복구 절차는 별도다. |

## Mac에서 실행

워크스페이스 루트에서 실행한다. Linux에서는 OpenSSL 개발 라이브러리가 필요하다.

```sh
bash glasses_s3/iris_security/tests/run.sh all
bash glasses_s3/iris_security/tests/run.sh request
bash glasses_s3/iris_security/tests/run.sh capture
bash glasses_s3/iris_security/tests/run.sh template
bash glasses_s3/iris_security/tests/run.sh shares
bash glasses_s3/iris_security/tests/run.sh flow
bash glasses_s3/iris_security/tests/run.sh deadline
bash glasses_s3/iris_security/tests/run.sh send_budget
bash glasses_s3/iris_security/tests/run.sh lockout_persist
```

`flow`는 전송 전에 원본 버퍼가 지워지는지, 조각이 각 호출에 하나씩 전달되는지, 중간 전송이 실패하면 나머지 전송을 중단하고 같은 요청을 다시 받지 않는지 확인한다. 합성 입력, 고정 시험 키, 모의 난수·전송을 사용한다.
`deadline`은 추론이나 전송 중 요청이 만료되면 후속 조각 전송을 중단하는지 확인한다. 서버는 수신 시에도 만료를 검증해야 한다. 장치의 성공 반환은 조각 전달 성공을 뜻하며, 인증 판정은 MPC가 별도로 반환한다.
`send_budget`은 전송 함수가 요청의 남은 시간을 받는지(`send_within`) 확인한다. `lockout_persist`는 재부팅 뒤에도 잠금이 유지되는지(`iris_attempt_save`/`restore`) 확인한다.

## ESP32-S3에서 B4 A와 연결하는 시험

ESP-IDF v5.5.5 활성화 후 워크스페이스 루트에서 배포용 빌드와 다른 빌드 폴더를 사용한다.

```sh
lab_build="$PWD/src/.b4_a_build/security-output"
mkdir -p "$lab_build"
cp glasses_s3/b4_a_esp32s3_firmware/firmware_live/sdkconfig "$lab_build/sdkconfig"
idf.py -C glasses_s3/b4_a_esp32s3_firmware/firmware_live -B "$lab_build" \
  -D SDKCONFIG="$lab_build/sdkconfig" -D IRIS_SECURITY_LAB=ON build
```

이 빌드는 부팅할 때 고정 JPEG 자체 점검 자료를 B4 A 펌웨어와 같은 디코딩·전처리·추론에 통과시킨 뒤 보호 경로를 한 번 실행한다. 실제 카메라, Wi-Fi, TLS, MPC 서버를 사용하지 않는다. 부팅 결과는 `IRIS_SECURITY_FIXTURE`, 내부 RAM과 PSRAM은 `IRIS_RAM` 로그에서 확인할 수 있다. 작업 공간 크기와 보드 전체 피크, 실통신 피크는 각각 구분해 기록한다. 기본 B4 A 빌드는 `IRIS_SECURITY_LAB=OFF`다.

카메라와 Wi-Fi가 켜진 상태에서 계측하려면 다른 빌드 경로를 주고 `-D IRIS_SECURITY_RADIO_LAB=ON`을 추가한다. 이 빌드는 실물 프레임을 한 번 캡처해 보드 안에서 처리하고, 이어서 동일한 내장 JPEG로 보호 적용 전후를 비교한다. 원본 전송용 HTTP 경로는 열리지 않는다. Wi-Fi AP는 활성 상태이고 조각 전송은 모의 처리한다. `IRIS_SECURITY_RADIO_DONE`과 그룹별 `IRIS_RAM`으로 결과를 확인한다.

## 실제 경로와 연결할 때

- 허가된 등록·인증 요청에만 발급을 열고, 카메라 콜백은 발급 후 새 프레임을 획득한다. 촬영 품질 검사와 PAD는 카메라 측정값으로 채운다. 앱이 갖고 있는 JPEG, AI 작업 버퍼 및 DMA 반환 전후의 소유권을 확인하고 정리한다.
- `scope`는 서비스·모델·등록 대상에 묶인 32바이트 고정 식별자다. 등록·비교에서 같은 범위와 키 버전을 사용한다. 새 키로 바꾸면 서비스에서 이전 버전을 폐기하고 재등록한다.
- 템플릿 키는 전용 암호화 NVS 파티션 `iris_secrets`에 등록한다. 네임스페이스는 `iris_keys`이며 키 버전 1의 32바이트 루트 키 엔트리는 `v00000001`이다. 부팅 시 이 파티션을 먼저 열도록 구성한다. 장치 TLS 인증서와 키는 템플릿 키와 별도로 주입한다.
- 전송 모듈의 시험 프레임은 71바이트다. 형식 버전 1바이트, 등록 또는 인증 1바이트, 수신 서버 인덱스 1바이트, big-endian 키 버전 4바이트, 요청 ID 16바이트, 범위 32바이트, 조각 16바이트 순서다. 서버의 형식과 다르면 이 전송 어댑터를 교체한다.
- 각 수신 서버는 장치·등록 범위·역할을 검증하고 같은 요청 ID의 재등록이나 재처리를 막는다. 일부 조각만 도착한 요청을 만료시키고, 전체가 일치할 때만 결과를 확정한다.
- 보호가 필요한 인증 경로는 카메라 프리뷰나 FP32 출력 데모 경로와 분리한다. 실제 1 MB 실험에서는 같은 B4 A와 통신 조건에서 보호 적용 전후를 비교하고 첫 연결, 반복 인증, 재연결을 모두 포함한다.

## 강화된 장치 경로 (1단계, 11월 30일)

`IRIS_SECURITY_HARDENED=ON` 빌드는 촬영 → B4 A → Cancelable 변환까지를 장치 안에서만 수행한다. 서버 전송과 비밀분산은 하지 않는다.

- 루트 키는 암호화 NVS `iris_secrets` 파티션에서 읽는다.
- nonce는 하드웨어 난수로 만든다. AP·HTTP는 열지 않는다.
- 요청마다 민감 버퍼를 지우고, 0이 아닌 바이트가 남았는지 검사한다. 카메라 프레임 버퍼는 지운 뒤 계속 붙잡아 둔다.
- 사용하지 않는 스택 영역을 다시 채운다. 패닉은 조용히 재부팅한다. 로그는 WARN이다.
- 핵심 API는 `iris_capture_protect`와 `iris_attempt_*`다.
- 빌드는 `full_lab/build_hardened.sh`, 보드 단계는 `full_lab/board.py`가 맡는다.
- 요청 사이에는 카메라 캡처를 멈추고 드라이버 DMA 버퍼를 지운다(`esp_camera_capture_pause`/`resume`, 내장 드라이버의 `IRIS patch`).
- `IRIS_SECURITY_PRODUCT=ON`은 시험 이미지·기준값·lab 키를 뺀 제품 빌드다. Secure Boot와 Flash Encryption이 꺼져 있으면 실행을 거부한다. 빌드는 `build_hardened.sh product`로 한다.
  - 12월 1일부터 제품 빌드는 조각을 상호 TLS로 세 서버에 보낸다. 설계와 보드 확인 결과는 [제품 TLS 전송](full_lab/PRODUCT_TLS_20261201.md)에 있다.
  - mbedTLS 메모리는 PSRAM에 둔 보안 풀(128 KiB)에서만 할당한다. 요청이 끝나면 풀을 지우고 다시 읽어 확인하며, 확인에 실패하면 장치를 멈춘다.
  - 접속 정보(장치 인증서와 키, 서버 CA, 서버 주소 3개, Wi-Fi)는 이미지에 넣지 않고 암호화 NVS `iris_secrets`에서 읽는다.
  - 2단계(eFuse) 리허설은 [PHASE2_REHEARSAL_20261202.md](full_lab/PHASE2_REHEARSAL_20261202.md)에 있다. 굽지 않고 eFuse 읽기와 보호 빌드만 했다. 보호 부트로더가 들어가도록 제품 파티션 표를 0xC000, 앱을 0x20000으로 옮겼다.
  - 12월 2일부터 제품용 `iris_secrets`와 `nvs_keys`는 [프로비저닝 도구](provision/README.md)로 만든다. 도구는 펌웨어와 같은 규칙으로 입력을 검사하고, 만든 이미지를 다시 읽어 확인한다.
  - 12월 2일부터 B4 C 모델을 빌드할 때 고를 수 있다(`IRIS_MODEL=A|C`). 12월 2일 저녁 보드 확인 뒤 기본을 C로 바꿨다. 변환·검증·빌드 결과와 보드에서 확인할 것은 [MODEL_C_20261202.md](../b4_a_esp32s3_firmware/reports/MODEL_C_20261202.md)에 있다.
  - 보드 없이 준비한 것과 보드가 돌아온 뒤의 순서는 [BOARD_DAY_KIT_20261202.md](full_lab/BOARD_DAY_KIT_20261202.md)에 있다. 요청 수명 안에서 전송하는 함수, 재부팅해도 남는 잠금, 가상 eFuse 실행과 굽는 날 도구(`full_lab/phase2_board.py`)를 다룬다.
- 결과와 남은 과제는 [1단계 보고서](full_lab/PHASE1_REPORT_20261130.md)에 있다. XTS 키를 앱 이미지에 넣은 것은 시험용 대체이며, eFuse 기반 보호는 2단계에서 다룬다.
