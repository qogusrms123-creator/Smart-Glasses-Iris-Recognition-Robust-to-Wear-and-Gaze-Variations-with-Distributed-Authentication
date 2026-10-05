# Capstone AI — 스마트글래스 홍채 인증

스마트글래스 홍채 인증 프로젝트의 AI 모델 개발 코드다. 통합 프로젝트에 서버·펌웨어를 추가할 수 있도록 AI 구성요소를 `ai/` 아래에 분리했다. 현재 저장소에는 모델 학습·평가·추론·배포 변환 코드와 테스트가 포함되어 있다.

## 저장소 구조

```text
capstone_AI/
├── README.md
├── docs/
│   └── ai-interface.md          # AI 입출력과 서버 연결 경계
└── ai/
    ├── README.md                # 상세 설치·학습·평가·배포 안내
    ├── pyproject.toml
    ├── requirements-local-cpu-lock.txt
    ├── configs/                 # B0~B3 및 smoke 설정
    ├── scripts/                 # 클라우드 학습·소스 패키징
    ├── src/iris_ai/
    │   ├── data/                # 데이터 검증·분할·전처리·sampler
    │   ├── models/              # MobileNetV3-Small, 128-D embedding
    │   ├── training/            # metric learning·checkpoint·학습 재개
    │   ├── evaluation/          # cosine·EER·FAR/FRR·임계값
    │   └── deployment/          # INT8 출력·단일 이미지 추론·export
    └── tests/
```

데이터셋, 생성한 manifest, 학습 가중치, 추론 payload 및 가상환경은 Git에 포함하지 않는다. 서버 코드와 펌웨어는 향후 별도 구성요소로 추가한다.

## 모델과 출력

- 입력: 눈 ROI 영상 → grayscale·160×160 resize·픽셀 정규화.
- 모델: MobileNetV3-Small → GAP → Linear(128) → L2 정규화.
- 학습 및 기본 추론 출력: FP32 `[B,128]`.
- 기준 출력 adapter: signed INT8 `[128]`, 범위 `[-128,127]`, zero-point 0.
- 단일 이미지 추론 산출물: `embedding.int8.bin`(128바이트), `embedding.npz`, `metadata.json`.

현재 INT8 기준 경로는 FP32 CNN의 **출력만 양자화**한다. 전체 CNN INT8 변환·실물 보드 검증 및 보호 템플릿/MPC 서버 통합은 별도 과제다. 자세한 연결 규격은 [AI 인터페이스](docs/ai-interface.md)를 참고한다.

## 빠른 시작 — Windows CPU

Python 3.10~3.12를 사용한다. 아래 명령은 저장소를 clone한 폴더에서 시작한다.

```powershell
cd ai
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install torch==2.8.0 torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\python.exe -m pip install -e ".[dev,export]"
.\.venv\Scripts\python.exe -m pytest
```

테스트는 합성 fixture를 생성하므로 실제 데이터셋이나 학습 가중치가 필요하지 않다. GPU 설치·학습 재개·평가·export 명령은 [AI 상세 안내](ai/README.md)에 있다.

## 데이터 준비와 학습

사용 권한이 있는 데이터셋을 별도로 준비하고 저장소 루트의 `IRIS_archive/`에 둔다. 기본 설정의 구조는 다음과 같다.

```text
capstone_AI/
├── ai/
└── IRIS_archive/                # Git 제외
    ├── iris_thousands.csv
    └── CASIA-Iris-Thousand/
        └── CASIA-Iris-Thousand/
            └── <subject>/<L 또는 R>/*.jpg
```

`ai/`에서 실행한다. 기존 데이터 위치를 사용하려면 `--data-root`에 해당 경로를 지정한다.

```powershell
.\.venv\Scripts\python.exe -m iris_ai prepare --data-root ..\IRIS_archive --output manifests
.\.venv\Scripts\python.exe -m iris_ai train --config configs/smoke.yaml
```

데이터를 다른 위치에 둔 경우 학습 명령에도 동일한 `--data-root`를 전달한다. manifest는 최초 한 번 생성하고, 분할을 바꿀 의도가 없으면 그대로 사용한다. `smoke.yaml`은 실행 점검용이며, 실제 학습은 `configs/b0.yaml` 또는 별도 실험 설정으로 수행한다.

## 현재 검증 상태

- 2026-10-05 저장소에 복사한 코드 기준 Windows CPU 테스트 14개 통과.
- 모델 역전파, INT8 수치 규칙·payload, 데이터 분할, 평가 지표 및 epoch 경계 학습 재개를 검사한다.
- 기존 로컬 smoke 결과는 실행 점검용이며 학습 완료 모델의 인증 정확도를 의미하지 않는다.
- 전체 데이터 GPU 학습, 전체 CNN INT8 성능, ESP32 보드 실행 및 실제 분산 서버 연동은 미검증이다.
