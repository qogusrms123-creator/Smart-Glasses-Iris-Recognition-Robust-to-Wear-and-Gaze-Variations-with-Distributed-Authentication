# 홍채 AI 학습 코드

MobileNetV3-Small 기반의 128차원 홍채 임베딩을 학습한다. 데이터 준비, 사용자 단위 분할, B0/B1 학습, 검증·테스트, 재개용 체크포인트, FP32 ONNX export, 출력 INT8 기준 구현을 제공한다.

`INT8[128]`은 최종 출력 규격이다. 현재 PyTorch 학습 모델은 부동소수점 임베딩을 반환한다. `calibrate-output`은 **출력만 INT8로 변환**하는 비교용 구현이며 전체 CNN의 INT8 변환과 구분한다. `export-espdl`은 별도 ESP-PPQ 환경에서 실행하는 변환 어댑터이고, 실제 보드 배포 완료 여부는 독립적으로 검증한다.

## 확인한 실행 결과 — 2026-09-28

- Windows CPU에서 모델 역전파, 실제 이미지 3개 미니배치 학습, validation/test, 출력 INT8 calibration·평가와 FP32 ONNX export를 확인했다.
- 모델 파라미터는 1,000,576개이며 입출력은 `[B,1,160,160] → [B,128]`이다.
- 원본 20,000장을 decode하고 같은 눈의 픽셀 중복 48장을 manifest에서 제외했다. 원본 파일은 보존했다. 최종 train/val/test는 **15,958 / 1,997 / 1,997장**, 사용자는 **800 / 100 / 100명**이다.
- calibration은 train의 512장이다. 이번 smoke 출력 scale은 `1/512`이지만 학습 완료 모델에서는 다시 calibration한다.
- 실제 입력 1장의 PyTorch/ONNX Runtime 출력 최대 절대오차는 약 `2.98e-8`이었다. 전체 데이터의 수치 일치나 보드 정확도를 증명하는 값은 아니다.
- 자동 테스트 **14개가 통과**했다. 분할 누출, 중복, sampler/miner, 역전파, INT8 수치 규칙, 추론 payload, epoch 경계 재개의 동일성을 검사한다.
- 단일 실제 눈 이미지에서 dtype `int8`, shape `[128]`, 크기 **128바이트**인 기준 payload 생성을 확인했다.

`outputs/smoke/`의 가중치는 실행 점검용이다. 학습 3 step 및 평가 사용자 2명으로 만든 결과여서 인증 모델로 사용하지 않는다. 전체 GPU 학습, CUDA 환경, ESP-PPQ 변환 실행과 보드 메모리·지연은 아직 미검증이다.

## 로컬 실행

명령은 이 `ai/` 폴더에서 실행한다. 새로 clone한 환경에서는 아래 '새 환경 설치'를 먼저 수행한다. 가상환경·데이터·manifest·가중치는 저장소에 포함되어 있지 않다. 데이터는 상위 폴더의 `IRIS_archive/`에 둔다.

```powershell
# 데이터 manifest가 이미 있으면 재생성하지 않는다.
.\.venv\Scripts\python.exe -m iris_ai prepare --data-root ..\IRIS_archive --output manifests

# 실제 이미지 소량으로 학습·검증·체크포인트 경로 확인
.\.venv\Scripts\python.exe -m iris_ai train --config configs/smoke.yaml

# 같은 run 폴더에서 다음 epoch로 재개
.\.venv\Scripts\python.exe -m iris_ai train --config configs/smoke.yaml --resume outputs/smoke/last.pt --epochs 2

# 검증 데이터에서 threshold 선택
.\.venv\Scripts\python.exe -m iris_ai evaluate --checkpoint outputs/smoke/best.pt --split val --output outputs/smoke/val.json

# 위 threshold를 변경하지 않고 테스트에 적용
.\.venv\Scripts\python.exe -m iris_ai evaluate --checkpoint outputs/smoke/best.pt --split test --thresholds outputs/smoke/val.thresholds.json --output outputs/smoke/test.json
```

`smoke.yaml`은 3개 미니배치, validation/test 각 2명만 사용하는 실행 점검용 설정이다. 결과를 모델의 인증 성능으로 해석하지 않는다. 재실행 시에는 `--resume` 또는 새 `--output` 디렉터리를 지정한다. 기존 run을 조용히 덮어쓰지 않는다.

Windows에서 서로 다른 실행 계정의 pytest 임시 폴더 권한이 충돌할 수 있어, 테스트는 매 실행마다 `ai/.pytest-tmp/run-<고유 ID>/`를 생성한다. 기존 시스템 Temp의 `pytest-of-jiwon`을 재사용하지 않고 pytest 캐시도 비활성화했다. `--basetemp`를 직접 지정하면 그 설정이 우선한다. 진단용 임시 파일은 실행 후 해당 폴더에 남는다.

## 새 환경 설치

Python 3.10~3.12를 사용한다. 현재 검증 환경은 Python 3.12, torch 2.8.0, torchvision 0.23.0이다. PyTorch와 torchvision은 대응하는 버전으로 고정했다.

CPU 환경에서는 먼저 CPU wheel을 설치한다.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install torch==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\python.exe -m pip install -e ".[dev,export]"
.\.venv\Scripts\python.exe -m pytest
```

GPU 서버에서는 서버 드라이버에 맞는 CUDA PyTorch를 먼저 준비한다. CPU wheel을 서버에 복사하지 않는다. Linux용 예시는 다음과 같으며 서버의 CUDA/드라이버 호환성을 확인한 후 사용한다.

```bash
# PyTorch 2.8 / torchvision 0.23 및 CUDA 12.8 호환 환경의 예시
python -m pip install torch==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cu128
python -m pip install -e '.[dev,export]'
python -c 'import torch; print(torch.__version__, torch.cuda.is_available())'
python -m pytest
```

Windows에서 생성한 `.venv`는 업로드하지 않고 서버에서 의존성을 설치한다. 학습과 ESP-PPQ가 서로 다른 의존성을 요구하면 양자화 환경을 별도로 만든다.

`requirements-local-cpu-lock.txt`는 이 PC에서 확인한 전체 패키지 버전 기록이다. CUDA 서버용 설치 목록으로 사용하지 않는다.

## 데이터 준비 규칙

- 실제 파일 구조: `IRIS_archive/CASIA-Iris-Thousand/CASIA-Iris-Thousand/<subject>/<L 또는 R>/*.jpg`.
- 사용자 ID의 앞자리 0을 보존한다. `001_L`, `001_R`은 다른 클래스이지만 같은 split에 둔다.
- `prepare`는 기본적으로 전체 이미지 decode와 grayscale 픽셀 중복을 검사한다. 같은 눈의 동일 이미지는 하나만 유지하고, 서로 다른 눈에 같은 이미지가 있으면 중단한다. 원본 파일은 수정하지 않는다.
- 기존 CSV의 Kaggle 경로를 로컬로 매핑하고 라벨·파일 존재를 대조한다.
- 사용자 기준 80/10/10, seed 42로 분할한다. val/test는 눈마다 1장을 등록하고 나머지를 질의로 고정한다.
- 세션·시선·착용 메타데이터는 `unknown`이다. 현재 평가 결과는 `unverified_session`으로 표시된다.
- 학습 이미지 중 512장을 calibration 대상으로 고정한다. 검증·테스트 이미지는 calibration에 사용하지 않는다.
- `manifests/audit.json`에 수량·제외 사유·분할 hash를 저장한다. `--skip-image-check`는 빠른 색인 전용이며 검사 미완료로 기록한다.
- 기존 manifest가 있으면 재생성을 거부한다. 다른 분할이 필요하면 새 디렉터리를 지정하고 설정의 manifest 경로도 바꾼다.

## 모델·학습

입력은 전체 눈 영상의 grayscale → PIL bilinear 160×160 resize → `[0,1]` 변환 → mean/std 0.5 정규화이다. MobileNetV3-Small의 첫 convolution을 1채널로 바꾸고, 분류기를 `GAP → Linear(128) → L2 normalization`으로 교체한다.

초기 설정은 외부 가중치가 필요 없는 `pretrained: false`이다. ImageNet 초기화를 쓰려면 별도 실험 설정에서 `model.pretrained: true`로 바꾸고 첫 실행 시 가중치를 받는다. 같은 비교 실험에서는 초기화 정책을 고정한다.

| 설정 | 내용 |
|---|---|
| `configs/b0.yaml` | 기본 전처리, 눈별 P×K 샘플링 |
| `configs/b1.yaml` | B0 + 회전·이동·스케일·원근·밝기·블러·가림 증강 |
| `configs/b2.yaml` | 조건 간 샘플링·positive 구성; 실제 조건 라벨 필요 |
| `configs/b3.yaml` | B1 + 조건 간 샘플링·positive 구성 |
| `configs/smoke.yaml` | CPU 파이프라인 점검, 정확도 실험 아님 |

loss는 PyTorch의 triplet margin loss를 사용한다. 배치에서 같은 눈의 positive를 구성하고 semi-hard negative를 우선 선택하며, 없으면 random negative를 사용한다. 조건별 mining 정책을 제어하기 위해 sampler/miner는 프로젝트에 구현했다. 동일 이미지가 중복 선택되어도 서로 positive로 사용하지 않는다.

기본 배치는 16개 눈×4장=64장, AdamW, learning rate 0.001, weight decay 0.0001, margin 0.2이다. B2/B3는 현재 manifest에서 실행하면 조건 라벨이 없다는 오류를 반환한다.

`last.pt`에는 model, optimizer, AMP scaler, epoch, RNG, config와 manifest hash가 들어간다. **epoch 경계에서 재개**하며, 도중 중단된 epoch는 마지막 완료 checkpoint부터 다시 실행한다. `best.pt`는 validation EER로 선택한다. config·분할이 바뀐 checkpoint로 조용히 재개하지 않는다.

## 클라우드 실행

학습 서비스는 **Gcube(gcube.ai)**를 사용한다. 아래 공통 학습 명령을 Gcube의 Linux CUDA 컨테이너에서 실행하는 구성이다. 실제 워크로드는 아직 생성하거나 접속하지 않았다.

```powershell
# 소스·설정·분할만 묶는다. 로컬 데이터·venv·checkpoint는 포함하지 않는다.
.\.venv\Scripts\python.exe scripts/package_cloud.py
```

`outputs/iris-ai-cloud.zip`과 데이터 압축파일을 별도로 전송한다. 서버에서 압축을 풀어 `ai/`와 `IRIS_archive/`를 같은 부모 폴더 아래에 둔다. 서버에서는 업로드된 manifest를 그대로 사용한다.

```bash
cd /workspace/project/ai

# 3 epochs로 실제 속도·VRAM부터 측정
bash scripts/train_cloud.sh --epochs 3 --output outputs/b0-pilot

# 실행 중단 후 마지막 완료 epoch에서 이어서 100 epochs까지
bash scripts/train_cloud.sh --epochs 100 --output outputs/b0-pilot --resume outputs/b0-pilot/last.pt

# 독립적인 B1 실험
CONFIG=configs/b1.yaml bash scripts/train_cloud.sh --output outputs/b1
```

데이터 위치가 다르면 `DATA_ROOT=/실제/IRIS_archive`를 지정한다. Windows 경로는 override할 수 있다. 장시간 작업은 `tmux` 같은 독립 세션에서 실행한다. 위 Linux 실행 스크립트는 서버 확보 후 CUDA 환경에서 별도 검증해야 한다.

run마다 `config.yaml`, `manifest.csv`, `label_mapping.json`, `environment.json`, `history.jsonl`, `latest_metrics.json`, `best.pt`, `last.pt`, `val_thresholds.json`을 보관한다. 서버를 삭제하기 전에 run 폴더와 export 산출물을 내려받는다.

### Gcube 준비와 실행

2026-09-28 공식 문서를 확인한 절차이다. 실제 GPU 재고, 이미지, 접속 주소와 비용은 대여 시 콘솔에서 확인한다.

1. **개인 백업 저장소 준비:** 저장소 관리에서 백업 저장소를 연결하고, 워크로드 등록 시 `개인 Storage`에 해당 저장소를 선택한다. 체크포인트는 설정한 마운트 경로 아래에 저장한다. Gcube는 백업 저장소 없이 워크로드를 종료하면 작업 데이터와 환경이 삭제된다고 안내한다. [저장소 설정](https://data-alliance.github.io/gai-platform-docs/user-guide/sign-up/storage-management/), [종료 시 데이터 보존](https://data-alliance.github.io/gai-platform-docs/user-guide/workload/stop-workload/)
2. **워크로드 구성:** Linux 기반 CUDA/PyTorch 학습 컨테이너와 GPU 1개로 시작한다. 현재 모델의 초기 자원 계획은 VRAM 12~16GB, RAM 32GB 수준이며 실제 필요량은 파일럿에서 측정한다. 장시간 학습에는 Tier 2를 우선 검토한다. 이는 전용 서버 구분이며 Gcube는 Tier 1/2를 더 안정적인 선택으로 안내한다. 이미지 태그는 서버 GPU·드라이버와 torch 2.8.0/torchvision 0.23.0 호환성을 확인해 고정한다. [워크로드 설정](https://data-alliance.github.io/gai-platform-docs/user-guide/workload/register-workload/), [Gcube FAQ](https://gcube.ai/ko/contact)
3. **SSH 접속:** 배포 상태가 실행이면 `컨테이너 SSH`에서 공인 IP를 등록하고 계정·주소·포트를 확인한다. 로컬 PowerShell에서 아래 명령의 자리표시자를 실제 값으로 바꿔 실행한다. [SSH 공식 안내](https://data-alliance.github.io/gai-platform-docs/user-guide/workload/ssh-terminal/)

```powershell
ssh -p SSH_PORT USER@SSH_HOST
```

4. **파일 전송:** `iris-ai-cloud.zip`과 `IRIS_archive/`를 서버로 전송한다. 해당 컨테이너가 SCP/SFTP를 지원하는지 확인한 뒤 이용하거나, 연결한 개인 Storage로 전달한다. 코드 ZIP은 서버 프로젝트 폴더에서 풀고 `ai/`와 `IRIS_archive/`를 같은 부모 아래에 둔다. 기존 manifest를 유지하며 로컬 `.venv`는 전송하지 않는다.
5. **환경 점검:** 위 '새 환경 설치'의 GPU용 의존성을 설치하고 `nvidia-smi`, CUDA 사용 여부, 패키지 검사를 확인한다. 처음에는 DataLoader worker를 0으로 두어 컨테이너 공유 메모리 제약을 피하고, 필요하면 공유 메모리를 설정한 뒤 worker 수를 늘린다.

```bash
nvidia-smi
python -c 'import torch; print(torch.__version__, torch.version.cuda); assert torch.cuda.is_available(); print(torch.cuda.get_device_name(0))'
python -m pip check
```

6. **파일럿과 본 학습:** 서버의 `ai/`에서 실행한다. 아래 `/data/data`는 공식 문서의 마운트 경로 예시이며, 반드시 자신이 설정한 실제 백업 저장소 경로로 바꾼다. `tmux`를 사용할 경우 설치 여부를 확인하고 그 세션 안에서 실행한다. `tmux`는 SSH 연결 해제에 대비하는 도구이며 워크로드 종료 후 학습을 보존하지는 않는다.

```bash
# 3 epochs: 속도·VRAM·validation 지표 확인
WORKERS=0 bash scripts/train_cloud.sh --epochs 3 --output /data/data/iris-ai-runs/b0-pilot

# 같은 run의 마지막 완료 epoch부터 총 100 epochs까지 재개
WORKERS=0 bash scripts/train_cloud.sh --epochs 100 --output /data/data/iris-ai-runs/b0-pilot --resume /data/data/iris-ai-runs/b0-pilot/last.pt
```

7. **결과 회수:** 종료 전에 run 폴더 전체를 로컬로 내려받고 백업 저장 여부를 확인한다. 계정 포인트와 GPU 공급 상태에 따라 중단될 수 있으므로 마지막 완료 epoch의 `last.pt`로 재개한다. 비용은 콘솔의 최소~최대 요금과 파일럿 소요 시간으로 계산하며 최저 표시 요금을 고정 실사용 요금으로 가정하지 않는다. [Gcube FAQ](https://gcube.ai/ko/contact)

## 검증과 테스트

cosine score에서 `score >= threshold`를 수락으로 정의한다. 동일 점수를 가진 pair는 threshold 계산에서 함께 처리한다. validation에서 FAR 목표별 threshold를 선택하고 test에서는 그 값을 고정한다. test에서 측정한 FAR은 목표값과 다를 수 있으므로 실제 FAR/TAR/FRR를 함께 보고한다.

EER은 ROC에서 선형 보간한 보고용 추정값이다. 테스트 EER로 운영 threshold를 다시 선택하지 않는다. 출력에는 pair 수, session protocol, 부분 평가 여부와 조건별 genuine TAR가 포함된다. 현재 실제 조건이 없으므로 조건은 `unknown`으로 나타난다.

```powershell
.\.venv\Scripts\python.exe -m iris_ai evaluate --checkpoint outputs/b0/best.pt --split val --output outputs/b0/val.json
.\.venv\Scripts\python.exe -m iris_ai evaluate --checkpoint outputs/b0/best.pt --split test --thresholds outputs/b0/val.thresholds.json --output outputs/b0/test.json
```

기본 학습 run은 전체 val/test를 사용한다. smoke checkpoint를 전체 split에서 점검하려면 `--full-evaluation`을 사용하되, 짧은 smoke 학습 결과라는 점은 그대로 유지된다. threshold 파일은 checkpoint hash, manifest hash, FP32/INT8 경로 및 adapter hash가 일치해야 사용할 수 있다.

## 출력 INT8와 ONNX

다음 예시는 smoke checkpoint로 변환 경로를 확인한다. 실제 모델 배포 시에는 학습 완료한 run의 경로를 사용한다.

```powershell
# 학습 split의 calibration 이미지로 고정 scale 선택
.\.venv\Scripts\python.exe -m iris_ai calibrate-output --checkpoint outputs/smoke/best.pt --output outputs/smoke/int8.json

# FP32 CNN + INT8 출력 경로의 validation threshold
.\.venv\Scripts\python.exe -m iris_ai evaluate --checkpoint outputs/smoke/best.pt --adapter outputs/smoke/int8.json --split val --output outputs/smoke/val_int8.json
.\.venv\Scripts\python.exe -m iris_ai evaluate --checkpoint outputs/smoke/best.pt --adapter outputs/smoke/int8.json --split test --thresholds outputs/smoke/val_int8.thresholds.json --output outputs/smoke/test_int8.json

# batch=1 FP32 ONNX, 실제 calibration 이미지의 PyTorch/ONNX Runtime 출력 비교
.\.venv\Scripts\python.exe -m iris_ai export-onnx --checkpoint outputs/smoke/best.pt --output outputs/smoke/onnx

# 눈 영상 한 장 → 128바이트 INT8 벡터 + metadata + FP32/INT8 npz
.\.venv\Scripts\python.exe -m iris_ai infer --checkpoint outputs/smoke/best.pt --adapter outputs/smoke/int8.json --image ../IRIS_archive/CASIA-Iris-Thousand/CASIA-Iris-Thousand/001/L/S5001L00.jpg --output outputs/smoke/single-image
```

출력 기준 양자화는 2의 거듭제곱 scale, zero-point 0, `floor(x/scale + 0.5)`, 범위 `[-128,127]`의 포화를 사용한다. 각 벡터는 실제 `int8` 128개이다. `int8.json` 및 `.npz` 시험 벡터를 저장한다. FP32 임베딩을 정수로 cast만 하는 것과 다르다. 서버 거리 계산 기준 함수는 뺄셈 전에 INT32로 승격한다.

`infer`가 만드는 `embedding.int8.bin`은 차원 0~127 순서의 signed two's complement 128바이트이다. Python에서는 `np.fromfile(path, dtype=np.int8)`로 읽는다. `metadata.json`에 모델·adapter·payload hash, scale, zero-point, 전처리와 양자화 범위를 기록한다. 이 파일은 AI 출력 기준이며 보호 템플릿, MPC share 또는 서버 전송 형식을 구현한 것은 아니다.

**이 경로의 출력 INT8 비교는 전체 CNN INT8 정확도를 검증하지 않는다.** 최종 전체 모델은 ESP-PPQ를 거쳐야 한다.

## ESP-DL 변환 경계

ESP-PPQ는 핵심 학습 의존성에서 분리했다. 공식 환경 안내에 따라 별도 환경에 설치하고 해당 버전을 기록한 후 실행한다.

```bash
# 별도 export 환경에서 esp-ppq 설치·호환성 확인 후 실행할 명령
python -m iris_ai export-espdl --checkpoint outputs/b0/best.pt --onnx outputs/b0/onnx/model.onnx --output outputs/b0/espdl --device cpu
```

이 명령은 `esp_ppq.api.espdl_quantize_onnx`를 사용한다. 타깃은 `esp32s3`, 기본은 `w8a8`이며 정해진 학습 calibration 목록과 결정적 전처리를 사용한다. ESP-PPQ의 `.json`/`.info`와 시험 I/O도 함께 보관한다.

아직 필요한 별도 검증은 **실제 export 출력 dtype/scale 추출, 전체 INT8 인증 성능, ESP32 보드 메모리·지연·출력 일치**이다. 변환 어댑터는 이를 통과했다고 표시하지 않으며 `espdl_conversion.json`에 미완료 항목을 기록한다. 출력 기준 구현의 scale을 전체 INT8 모델의 실제 scale로 재사용하지 않는다.

## 참고

- [torchvision MobileNetV3](https://github.com/pytorch/vision/blob/main/torchvision/models/mobilenetv3.py)
- [ESP-PPQ](https://github.com/espressif/esp-ppq)
- [ESP-DL 양자화 안내](https://docs.espressif.com/projects/esp-dl/en/latest/tutorials/how_to_quantize_model.html)
- [PPQ rounding 구현](https://github.com/OpenPPL/ppq/blob/master/ppq/utils/round.py)
- [프로젝트 README](../README.md): 저장소 구조·설치·현재 검증 상태
- [AI 인터페이스](../docs/ai-interface.md): 출력 규격과 서버 연결 과제
