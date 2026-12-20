# QEMU 가상 보드 (2026-12-03)

실제 ESP32-S3 보드 없이 B4 데모 펌웨어를 Mac에서 돌리는 환경이다. 펌웨어는 Espressif QEMU(ESP32-S3 에뮬레이터)에서 실행된다.

- 검출, 펼치기, 전처리, FP32 모델, HTTP API는 보드와 같은 코드로 돈다.
- 카메라와 Wi-Fi만 바꿔 끼운다.

## 바꿔 끼운 것 (`IRIS_VIRTUAL_BOARD` 빌드에만)

| 실제 보드 | 가상 보드 | 파일 |
|---|---|---|
| OV5640 카메라 | PC가 `POST /virtual/frame`으로 올린 1024×768 JPEG를 카메라 프레임으로 돌려준다. 부팅 직후에는 자체 점검용 눈 사진이 들어 있다. 버퍼는 카메라 프레임 버퍼와 같은 크기(512 KiB, PSRAM)다. | `firmware_live/main/iris_wifi.cpp` |
| Wi-Fi AP (192.168.4.1) | QEMU 가상 이더넷(openeth). Mac의 `127.0.0.1:18080`(제어)과 `18081`(스트림)으로 연결된다. API는 보드와 같다. | `iris_wifi.cpp` |
| USB-Serial-JTAG 콘솔 | UART0. QEMU에는 USB-JTAG 장치가 없다. | `build_hardened.sh virtual` |
| 부팅 때 앱 이미지 검증(`esp_image_verify`) | 이미지·세그먼트 헤더에서 같은 길이를 계산한다. 메모리 보고의 `app_bytes`에만 쓰인다. QEMU 9.2.2에서는 이 검증이 플래시를 매핑하는 주소가 비어 있어 스택이 깨진다. | `firmware_live/main/app_main.cpp` |
| 스트림 프레임 간격 5 ms | 200 ms. 같은 프레임을 반복해 보내므로 에뮬레이터 부하만 줄인다. | `iris_wifi.cpp` |

- 가상 보드는 `/status`에 `"virtual_board":true`를 넣는다.
- live_app은 이 값을 보고 촬영 폴더 이름 앞에 `VBOARD_`를 붙인다. 그래서 실제 보드 사진(`reports/shots/`)과 섞이지 않는다.
- 기본 빌드(데모, 제품, 실험실)는 바뀌지 않는다. 가상 보드 코드는 `#ifdef IRIS_VIRTUAL_BOARD` 안에만 있다.
- **가상 보드 이미지는 실제 보드에 굽지 않는다.** 카메라와 Wi-Fi가 꺼진다.

## 사용법 (핸드오프 루트에서)

```bash
# 1회: QEMU 설치 (Apple silicon Mac, 이 Mac은 이미 됨)
bash glasses_s3/b4_a_esp32s3_firmware/virtual_board/setup_qemu_macos.sh

# 빌드: 모델 C, 허용치 0 또는 0.20 (빌드 폴더 .build-virtual-c, .build-virtual-c-edge0.20)
IRIS_MODEL=C bash glasses_s3/iris_security/full_lab/build_hardened.sh virtual
IRIS_MODEL=C IRIS_EDGE_SLACK=0.20 bash glasses_s3/iris_security/full_lab/build_hardened.sh virtual

# 실행: 이 터미널에 콘솔이 나온다 (끝내기: Ctrl-A 다음 X)
bash glasses_s3/b4_a_esp32s3_firmware/virtual_board/run_virtual_board.sh
# 또는 백그라운드 (로그: glasses_s3/.virtual_board_run/serial_*.log)
IRIS_EDGE_SLACK=0.20 bash glasses_s3/b4_a_esp32s3_firmware/virtual_board/run_virtual_board.sh --background
bash glasses_s3/b4_a_esp32s3_firmware/virtual_board/run_virtual_board.sh --stop
```

- 부팅 후 1초 안팎에 `VIRTUAL_BOARD_READY`가 나오고, 이어서 `VIRTUAL_NET ip=10.0.2.15`가 나온다.
- 시작할 때마다 새 8 MB 플래시 이미지를 만든다. 굽고 난 직후처럼 NVS가 비어 있다.
- eFuse는 QEMU 기본값(칩 리비전 0.3, 아무것도 굽지 않음)이다.

**실제 보드 사진 다시 돌려 보기**
```bash
cd glasses_s3/b4_a_esp32s3_firmware
python3 virtual_board/vboard_check.py --out reports/VBOARD_CHECK_20261203.json
```
- `reports/shots/`의 실제 보드 촬영을 하나씩 가상 보드에 넣는다. 보드가 해독한 JPEG 원본을 그대로 쓰고, 같은 검색 영역으로 `/capture`와 `/infer`를 거친다.
- 벡터, 펼친 영상, 검출 값을 보드가 낸 값과 비교한다.
- 다른 모델로 찍은 사진은 건너뛴다.
- 결과 JSON에는 일치 여부, 차이, 시간만 들어간다. 사진이나 벡터는 넣지 않는다.

**live_app 연결**
```bash
cd glasses_s3/b4_a_esp32s3_firmware
arch -arm64 ../../../.b4_a_build/model_env/bin/python tools/live_app.py --model C --host 127.0.0.1:18080
```
- 미리보기에는 마지막으로 올린 프레임이 나온다.
- 프레임 바꾸기:
  ```bash
  curl --data-binary @사진.jpg -H 'Content-Type: image/jpeg' http://127.0.0.1:18080/virtual/frame
  ```
  센서 방향 1024×768 baseline JPEG, 512 KiB 이하만 받는다.

## 실제 보드와 같은 것, 다른 것 (12월 3일 확인)

### 같은 것
| 항목 | 결과 |
|---|---|
| 부팅 자체 점검 | CROP SELF TEST PASS (bit-exact), OUTPUT PASS, cosine 1.0000000, max_abs_diff 1.49e-07. 보드 로그와 같은 값이다. |
| 실제 보드 촬영 20장 다시 돌리기 (12월 2–3일, 모델 C, 허용치 0.20 빌드) | **20/20 일치**. 128차원 FP32 벡터가 비트 단위로 같다. 펼친 영상(512×64)과 유효 화소 수도 같다. 검출 값(중심, 반지름, 각도, 신뢰도) 차이는 0이다. |
| 허용치 0 빌드로 같은 20장 | 11장은 비트 단위로 일치했다. 나머지 9장은 미검출이다. 홍채가 화면 밖으로 나간 사진이라, 허용치 0.20 보드에서만 검출되는 것이 맞다. |
| live_app 연결 | `--host 127.0.0.1:18080`으로 연결, 미리보기, 촬영(검출, 128차원 벡터)이 동작했다. 저장 폴더 이름에 `VBOARD_`가 붙었다. 시험 폴더는 확인 뒤 지웠다. |
| PSRAM 사용량 (모델 로드, 버퍼 할당 단계) | 부팅 각 단계에서 보드와 4바이트 이내로 같다. 예: `after_pipeline_buffers` 사용 3,269,044 바이트, 보드는 3,269,048 바이트. |
| 모델 메모리 | 가중치 6,086,880 바이트(플래시에서 바로 읽음), 활성값 PSRAM 1,398,816 바이트, 레이어 80개. 보드와 같다. |

### 다른 것
| 항목 | 가상 보드 | 실제 보드 | 이유 |
|---|---|---|---|
| 추론 시간 (부팅 자체 점검) | 366 ms | 6,496 ms | QEMU는 명령어를 번역해 실행한다. 플래시·PSRAM 대기와 실제 클럭을 흉내 내지 않는다. **시간 수치는 의미가 없다.** |
| 추론 시간 (SHOT) | 183–215 ms | 4,706–5,299 ms | 위와 같다. |
| SHOT 중 PSRAM 여유 | 약 4,593,400 바이트 | 4,525,292–4,525,468 바이트 | 보드는 Wi-Fi/lwIP 버퍼(`SPIRAM_TRY_ALLOCATE_WIFI_LWIP`)와 카메라 드라이버가 PSRAM을 약 68 KB 더 쓴다. |
| 내부 RAM 여유 (부팅 직후) | 319,667 바이트 | 257,403 바이트 | 가상 보드에는 Wi-Fi 라이브러리가 링크되지 않는다. 그 정적 메모리만큼 차이가 난다. 앱 크기도 6,647,392 바이트로, 보드의 7,146,064 바이트보다 작다. |
| 카메라 | 없음 | OV5640 | 노출, 초점, 화질은 재현되지 않는다. |
| 무선 | 없음 | Wi-Fi AP | 무선 지연과 전송 시간은 재현되지 않는다. |

- 단계별 배율, 내부 RAM, 오류 경로, 100회 연속 촬영, QEMU `-icount` 시험 결과는 `../reports/VIRTUAL_BOARD_DIFF_20261204.md`에 있다. 요약하면 다음과 같다.
  - 시간 배율은 단계마다 3–33배로 제각각이다.
  - `-icount`로도 모든 단계를 동시에 보드 시간에 맞출 수 없다.
  - 내부 RAM 여유는 가상 보드가 약 2배 많게 나온다.
- 실제 보드 이미지 그대로는 QEMU에서 돌지 않는다. 콘솔(USB-JTAG), 앱 이미지 검증, 카메라, Wi-Fi 때문이다.
- 보안 이미지(Secure Boot, 플래시 암호화, mTLS 제품 경로)는 아직 가상 보드로 옮기지 않았다.

## 실제 보드 실측값 (시간 수치는 이 값을 쓴다)

모델 C, 데모 이미지 기준이다. 출처는 `iris_security/full_lab/logs/demo_20261203_*.txt`와 `reports/shots/*/result.json`(12월 2–3일 SHOT 20회)이다.

| 항목 | 값 |
|---|---|
| 부팅 자체 점검 추론 | 6,495.9 ms (2코어) |
| SHOT 단계 시간 (최소 / 중앙값 / 최대) | JPEG 해독 495 / 514 / 524 ms<br>검출 165 / 175 / 186 ms<br>펼치기 32 / 34 / 36 ms<br>전처리 10.6 ms<br>추론 4,706 / 4,920 / 5,299 ms |
| SHOT 왕복 (PC 기준) | 5.7 / 5.9 / 6.6 s |
| 촬영 전송 | 0.22 / 0.29 / 0.41 s |
| PSRAM (8 MB) | 모델 로드 뒤 여유 6,987,360 바이트<br>버퍼 할당 뒤 여유 5,119,560 바이트<br>SHOT 중 여유 약 4,525,300 바이트, 최저 4,412,564 바이트 |
| 내부 RAM (SHOT 중) | 여유 약 123,900 바이트, 최저 85,644 바이트 |
| 앱 크기 | 7,146,064 바이트 / 파티션 8,323,072 바이트 |

## 파일

| 파일 | 내용 |
|---|---|
| `run_virtual_board.sh` | 플래시·eFuse 이미지를 만들고 QEMU를 실행한다. |
| `vboard_check.py` | 실제 보드 촬영을 다시 돌려 비교한다. 표준 라이브러리만 쓴다. |
| `setup_qemu_macos.sh` | QEMU를 내려받고(SHA-256 확인), libgcrypt를 빌드하고, 화면 라이브러리 대체본을 만든다. |
| `mini_pixman.c` | QEMU가 부르는 pixman 함수 15개. 화면은 쓰지 않는다. |
| `../reports/VBOARD_CHECK_20261203.json` | 12월 3일 비교 결과 (20/20). |
