B4 A FP32 스마트글래스 펌웨어

대상은 8 MB Flash와 8 MB Octal PSRAM을 사용하는 ESP32-S3 보드다.
V2 보드 프로젝트의 카메라와 Wi-Fi 데모를 기반으로 B4 A안 seed 42 학습
결과를 탑재했다. 보드 이름은 iris_s3_b4_a, Wi-Fi 데모 프로토콜은 13이다.

추론과 참고 파일

- 입력은 펼친 홍채 512×64 GRAY8을 크기 변경 없이 FP32로 정규화한
  [1, 1, 64, 512] 텐서다. 출력은 L2 정규화된 FP32 값 128개다.
- models/iris_fp32_A.onnx는 B4 A 학습 결과에서 가져온 원본 ONNX다.
  models/interface_fp32.json에 모델 해시와 메모리 계획을 기록했다.
- firmware_live/main/iris_extract.cpp에 카메라로부터의 추론 경로가 있다.
  iris_wifi.cpp에서 추론 성공 직후 network_model->output()으로
  특징값을 읽는다. 보호 변환을 연결할 때 이 지점에서 포인터를 빌려 쓸 수 있다.
- Wi-Fi 데모는 테스트 장치에서 프리뷰와 결과를 PC로 보내고 저장한다.
  보호 변환·비밀분산·MPC 통합과 1 MB 실측은 별도 작업이다.

재빌드와 검증

ESP-IDF v5.5.5를 사용한다.
https://github.com/espressif/esp-idf/releases/tag/v5.5.5

소스 루트에서 ESP-IDF 환경을 활성화한 뒤 다음을 실행한다.

    idf.py -C firmware_live build

변환된 가중치, 모델 프로그램 헤더, 자체 점검용 기준 출력이 포함되어
있으므로 소스만 다시 빌드할 때는 ONNX 변환 과정이 필요 없다. 모델을
다시 변환하거나 C 엔진의 출력을 검증하려면, 별도의 Python 환경에서
다음을 실행한다.

    python -m pip install -r requirements.txt
    python tools/fp32_model_export.py
    python tools/verify_engine.py

B4 C 모델

빌드할 때 IRIS_MODEL=A|C로 모델을 고른다(기본 C, 12월 2일부터). 변환과 검증은
tools/export_b4_onnx.py, tools/fp32_model_export.py --variant C,
tools/verify_engine.py --variant C로 한다. 자세한 내용은
reports/MODEL_C_20261202.md에 있다.

보드 업로드와 확인

firmware_live/prebuilt에는 앱, 부트로더, 파티션 테이블과 플래시 설정이 있다.
현재 보드의 프로젝트를 대체하므로 팀의 복원용 V3 이미지를 확보한 후
업로드한다. USB 포트는 장치에 맞게 바꾼다. 본 문서의 esptool 명령은
ESP-IDF v5.5.5 환경 기준이다.

    cd firmware_live/prebuilt
    python -m esptool --chip esp32s3 --port /dev/cu.usbmodemXXXX write_flash @flash_args

부팅 로그에서 B4_A_FP32_NATIVE, protocol=13, input=512x64와
OUTPUT PASS를 확인한다. 카메라와 Wi-Fi가 준비된 뒤에는 동봉한 PC 클라이언트로
프리뷰와 SHOT을 확인할 수 있다. Wi-Fi 설정은 firmware_live/main/wifi_config.h를
참조한다. 소스 루트에서 다음을 실행한다.

    python tools/live_app.py

Mac 또는 Linux에서 PC의 조준 가이드가 필요하면 Python과 같은 아키텍처의
C 컴파일러로 아래 공유 라이브러리도 만든다.

    cc -O2 -shared -fPIC tools/iris_crop/iris_crop.c -lm -o tools/iris_crop/libiris_crop.so

PC 검증 수치는 reports/host_verification.json에 있다. 실기기 플래시와
카메라·무선·통합 RAM 시험은 별도로 확인해야 한다.
