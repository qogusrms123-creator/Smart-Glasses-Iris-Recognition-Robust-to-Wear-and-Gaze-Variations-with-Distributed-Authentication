# AI 출력과 서버 연결 경계

이 문서는 현재 AI 구현의 계약을 정리한다. 보호 변환·share 생성·서버 전송 기능은 이 저장소의 AI 코드에 포함되어 있지 않다.

## AI 추론 결과

| 항목 | 규격 |
|---|---|
| 전처리 | 전체 제공 눈 영상, PIL grayscale L, bilinear 160×160 resize |
| 픽셀 정규화 | `(pixel / 255 - 0.5) / 0.5` |
| 모델 출력 | L2 정규화한 FP32 `[B,128]` |
| 단일 이미지 양자화 출력 | signed INT8 `[128]` |
| 성분 순서 | dimension 0~127 |
| 정수 범위 | `[-128,127]` |
| zero-point | 0 |
| scale | calibration으로 정한 양의 2의 거듭제곱, metadata 값 사용 |
| 양자화 | `clip(floor(z / scale + 0.5), -128, 127)` |
| payload | `embedding.int8.bin`, signed two's complement 128바이트 |
| metadata | 모델·adapter·입력·payload hash, dtype, shape, scale, 전처리 등 |

기본 PyTorch 모델 및 FP32 ONNX 출력은 정수 벡터가 아니다. 단순 정수 cast 대신 출력 adapter를 거쳐야 한다. 현재 adapter는 출력 기준 구현이며 전체 CNN INT8 또는 보드 출력을 검증했다는 의미는 아니다.

바이너리는 다음처럼 signed 정수로 읽는다.

```python
from pathlib import Path
import struct

payload = Path("embedding.int8.bin").read_bytes()
if len(payload) != 128:
    raise ValueError("Expected exactly 128 bytes")
vector = list(struct.unpack("128b", payload))
```

`list(payload)`는 음수를 unsigned 값으로 해석한다. JSON 배열을 사용하는 소비자와 연결하려면 `vector`를 JSON으로 직렬화해야 하며, 파일 확장자만 바꾸어서는 안 된다. `metadata.json`은 벡터 파일이 아니다.

## 서버 담당과 맞출 항목

현재 별도로 검토한 서버 시연 코드와 연결하려면 다음을 합의해야 한다.

1. **직렬화:** AI는 바이너리를 생성하고 시연 서버는 정수 JSON 배열을 읽는다. 경계 adapter 또는 서버 로더를 추가한다.
2. **정수 범위:** 시연 서버의 `[-127,127]` 검증을 현재 AI 계약 `[-128,127]`과 일치시킨다. 임의 clipping으로 맞추지 않는다.
3. **점수·임계값:** AI 평가는 cosine similarity다. 보호 템플릿의 비트 일치 수를 사용하는 서버는 보호 변환 이후 validation 평가와 별도 임계값이 필요하다.
4. **등록 호환성:** 사용자/눈 ID, 모델 hash, 전처리·양자화·변환 버전 및 임계값 정책을 등록과 질의에 연결한다. 호환되지 않는 입력은 비교 전에 구분한다.
5. **전송 경계:** 원본 INT8 벡터, 128비트 보호 템플릿, 참여자별 share는 서로 다른 표현이다. 실제 전송은 서버 담당과 정한 share 계약에 따른다.

AI 출력만 맞는다고 전체 분산 인증이 완료된 것은 아니다. 서버 프로토콜 검증, 키·로그·데이터 보존 정책, 실제 통신 및 보드 검증은 해당 구성요소에서 별도로 수행한다.
