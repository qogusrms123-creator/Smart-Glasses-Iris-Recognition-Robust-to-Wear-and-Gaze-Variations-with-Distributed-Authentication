# -*- coding: utf-8 -*-
r"""
main.py — 128차원 INT8 벡터 → 캔슬러블 템플릿 → 3자(A/B/C) SY/SPDZ-wise 방식 보안 매칭 (단일 파일)

────────────────────────────────────────────────────────────────────────────
■ 처리 흐름 (기존 Iris-MPC-Final 흐름 유지, 사진 → 벡터 변환은 이 파일 밖에서)

  [클라이언트]  main.py와 같은 폴더의 벡터 바이너리 EYE_ENROLL.bin (등록) / EYE_AUTHENTICATION.bin (인증)
        │       (양자화 결과 128차원 INT8, −128~127. 사진→벡터는 별도 AI 도구가 담당.
        │        읽을 때마다 확인용 EYE_….view.json 을 만들고 바이너리↔JSON 일치를 검증)
        │  ① 캔슬러블 변환 : 키 기반 ±1 투영 → 부호 → XOR 마스크 → 128비트 보호 템플릿
        │  ② 비밀분산     : 템플릿 = A ⊕ B ⊕ C  (A, B 무작위, C = A⊕B⊕템플릿)
        ▼
  [참여자 A·B·C]  각자 자기 XOR 조각만 '입력'
        │  ③ SY/SPDZ-wise 연산 : 복제 비밀분산(Z_2^104) + 정보이론 MAC(α·x)
        │     - 입력 비트 검사, XOR→산술 변환, ±1 변환
        │     - (등록) MAC 붙은 등록 템플릿 조각 저장
        │     - (인증) 저장 템플릿 MAC 검사 → 128개 곱 → 내적 → 비밀 비교(내적 ≥ 2·M−128)
        │       M = 최소 일치 비트: AI_THRESHOLDS.json 의 코사인 임계값 환산값, 없으면 96
        │  ④ MAC 검사 후 판정 비트 1개만 공개
        ▼
  승인(PASS) / 거부(FAIL)

■ 반드시 알아둘 점 (정직한 범위 설명)

  · MP-SPDZ(C++) 엔진을 호출하지 않습니다. MP-SPDZ의 sy-rep-ring-party.x가 쓰는
    SY/SPDZ-wise(복제 비밀분산 + MAC, 정직한 다수, 악의적 1명 탐지) 절차를
    Python으로 '모방 구현'한 엔진입니다. 아래에서 '엔진'은 이 파일의 SYEngine을 뜻합니다.
    MP-SPDZ와 바이트 단위로 같지 않고, 일부 세부는 단순화했습니다(각 절에 표시).
  · A·B·C는 하나의 Windows 프로세스 안의 서로 다른 Party 객체입니다. 각 Party는
    '자기 상태 + 자기에게 온 메시지'만 사용하며, 메시지는 메모리 안의 Network 객체로만
    오갑니다(소켓·서버 간 통신 없음). 한 PC·한 프로세스이므로 운영자는 모든 조각을 볼 수
    있고, 실제 서버 분리 보안을 제공하지 않습니다.
  · 판정은 MPC 안에서 계산되어 공개된 판정 비트를 사용합니다(평문 비교로 대체하지 않음).

■ 연구용 전체 과정 출력 모드  (--research)
  · 이 모드는 키·MAC 키·모든 참여자의 조각·복원값까지 콘솔에 전부 출력합니다.
    비밀정보를 공개하는 연구용 실행이며, 비밀성이 유지되는 실행이 아닙니다.
  · 배열은 축약 없이 인덱스와 함께 전체 원소를 출력합니다. 각 출력 머리에
    [단계][ID][참여자/클라이언트/공개][변수명][자료형][크기]를 표시합니다.
  · MPC 내부 상태(각 참여자가 실제로 가진 조각)와, 사람이 확인하려고 세 조각을 합친 값을
    구분합니다. 후자는 [연구용 디버그 복원값] 으로 표시하며 판정에는 쓰지 않습니다.
    (디버그 복원은 프로토콜 밖에서 세 Party 메모리를 직접 읽어 더한 값입니다.)
  · 출력은 콘솔만 사용합니다. 연구용 모드에서는 결과 JSON·입력 조각 사본 같은 기록 파일을
    만들지 않습니다(등록 후 인증에 꼭 필요한 키·등록 조각만 저장).
    콘솔 내용을 파일로 보관하려면 사용자가 직접  python main.py ... > 기록.txt  로 돌리세요.
  · 미지원 항목: 이 엔진에는 Beaver triple 같은 '오프라인 전처리' 단계가 없습니다.
    곱셈에 쓰는 상관 난수(PRF 영 분산 ρ)를 온라인에서 만들며, 이것을 전처리 데이터 대신
    전부 출력합니다. MP-SPDZ의 edaBit/daBit 전처리, TLS 통신 바이트는 존재하지 않습니다.

■ 의존성
  · 없음. Python 3.8+ 표준 라이브러리만 사용합니다(설치 불필요, C++ 연동 불필요).
    104비트 링 연산은 Python 임의 정밀도 정수로 정확히 계산합니다.
  · 입력은 양자화된 128차원 INT8 벡터 바이너리입니다(형식은 1절 주석). 사진에서 벡터를 만드는
    일(MobileNetV2·양자화 등)은 이 파일이 하지 않습니다. 등록·인증 벡터는 같은 방법으로 만든 것이어야 합니다.

■ 벡터 파일 (AI 도구 capstone_AI 출력에 맞춤)
  · 권장: AI `infer --output` 폴더를 그대로 바탕화면에 EYE_ENROLL\ , EYE_AUTHENTICATION\ 로 둠
          (embedding.int8.bin + metadata.json → 규격·payload hash·등록 호환성 검사)
  · AI 임계값: `evaluate --adapter … --split val` 의 *.thresholds.json 을 AI_THRESHOLDS.json 으로 두면
          코사인 임계값을 비트 일치 기준으로 환산해 사용 (1-1절 참고, 근사)
  · 그 밖에: EYE_ENROLL.bin / EYE_AUTHENTICATION.bin  (IMPC v1 바이너리, 또는 헤더 없는 128바이트)
  · 정수 128개 JSON(예: [-1, -12, 5, ...])만 있으면 실행 시 자동으로 같은 이름의 .bin 으로 변환합니다.
  · 변환 명령:  python main.py tobin EYE_ENROLL.json     (JSON → 바이너리, 검증 포함)
                python main.py tojson EYE_ENROLL.bin     (바이너리 → 확인용 EYE_ENROLL.view.json, 검증 포함)

■ 자동 실행 (권장)
  main.py 를 더블클릭하거나 인자 없이  python main.py  로 실행하면 명령어 입력 없이:
    1) 등록: EYE_ENROLL.bin 으로 등록. 이미 같은 파일로 등록돼 있으면 생략,
       파일이 바뀌었으면 새 키로 재등록(이전 등록은 revoked_ 폴더에 보관)
    2) 인증: EYE_AUTHENTICATION.bin 으로 인증 → PASS/FAIL
    각 단계는 파트별 창을 하나씩 열며 진행하고, 파트가 끝날 때마다 실행 창에서 next 입력:
      입력 벡터 → 캔슬러블 변환 → A/B/C 비밀분산 → 참여자 A·B·C (세 창 동시)
      → 등록 결과 / 최종 비교 및 승인·거부 결과
    3) 실행 창과 모든 파트 창은 'exit' 입력 때까지 열려 있음

■ 수동 실행 방법 (명령 프롬프트, 바탕화면에서)
  python main.py enroll  [--research | --windows] [--reissue] [--vector 파일.json]
  python main.py auth    [--research | --windows] [--vector 파일.json]
  python main.py selftest
  python main.py tobin <벡터.json> [--id EYE_ENROLL]  /  python main.py tojson <벡터.bin>
  (--vector 를 생략하면 EYE_ENROLL.bin / EYE_AUTHENTICATION.bin 을 사용)

■ 단계별 독립 CMD 창 모드 (--windows)  — 연구용 전체 출력과 같은 내용을 파트별 창으로 분리
  창: 입력 및 특징 벡터 / 캔슬러블 변환 / A/B/C 비밀분산 / 참여자 A·B·C의 MPC 처리 /
      최종 비교 및 승인·거부 결과(등록은 '등록 결과'). 제목 = 파트명 | ID | 참여자.
  · 파트 창은 차례대로 하나씩 열리고(A·B·C는 동시에), 파트가 끝나면 실행 창에서
    next 를 입력해야 다음 파트가 열리고 계산이 이어집니다. 창 출력은 실시간입니다.
  · 완료·오류와 관계없이 창은 열려 있고, 마지막에 처리 상태와 안내가 표시됩니다.
    exit 를 입력한 창만 닫히며 Enter·다른 문자열은 무시합니다. 창 하나를 닫아도
    다른 창과 계산에는 영향이 없습니다.
  · Windows 콘솔 한계: 창 스크롤 버퍼는 최대 32,766줄이며 긴 줄은 접혀 여러 줄을 차지합니다.
    출력은 생략 없이 전부 하지만, 한 창의 표시량이 이 한도를 넘으면 앞부분은 창에서
    위로 밀려납니다(Windows Terminal은 설정의 '기록 크기'가 한도).

■ 실행 데이터 (바탕화면\IrisMPC_main_data)
  client\transform.key, client\enrollment.json,
  client\reference_int8.bin (+ reference_int8.view.json) 등록 INT8 바이너리(연구 출력용)
  (source_sha256 = 등록에 쓴 벡터 파일의 SHA-256. 자동 실행에서 같은 파일이면 재등록 생략)
  party_A|B|C\keys.json (PRF 시드), party_A|B|C\enrollment.json (등록 조각)
  일반 모드에서만: results\<세션>.json, party_X\inputs\<세션>.txt
  revoked_<시각>\  (--reissue 시 이전 등록을 삭제하지 않고 보관)
────────────────────────────────────────────────────────────────────────────
"""
import argparse
import hashlib
import hmac
import json
import os
import secrets
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

# ════════════════════════════════════════════════════════════════════════
# 0. 상수
# ════════════════════════════════════════════════════════════════════════
# MP-SPDZ SY 링 설정과 같은 크기: 값 비트 K=64, 통계 보안 S=40 → Z_2^104.
K_BITS, S_BITS = 64, 40
RING_BITS = K_BITS + S_BITS
MOD = 1 << RING_BITS
SHARE_BYTES = RING_BITS // 8            # 조각 1개 = 13바이트

N_BITS = 128                             # 템플릿 길이
MIN_MATCHES = 96                         # 기존 코드와 같은 미보정 기준
THRESHOLD_DOT = 2 * MIN_MATCHES - N_BITS  # 내적 = 2·일치수 − 128 ≥ 64

CMP_BITS = 10                            # 비교 회로 비트 수 (|내적−64| < 2^9)
CMP_MASK_BITS = S_BITS                   # 비교 마스크 상위부 크기(통계적 은닉 2^-40)

NAMES = ('A', 'B', 'C')                  # 참여자 0,1,2 = 기존 서버0/1/2
ID_ENROLL, ID_AUTH = 'EYE_ENROLL', 'EYE_AUTHENTICATION'

BASE = Path(__file__).resolve().parent   # main.py 위치(바탕화면)
DATA_DIR = BASE / 'IrisMPC_main_data'


class SecurityAbort(Exception):
    """조각 불일치·MAC 검사 실패 등 '부정행위 또는 손상'이 탐지되면 즉시 중단(판정 없음)."""


def log(msg, part='final'):
    """메인 콘솔 출력 + (창 모드이면) 해당 파트 창으로도 전달.
    콘솔 창이 닫혀 출력이 실패해도 진행 중인 처리는 중단하지 않습니다."""
    try:
        print(msg, flush=True)
    except (OSError, ValueError):
        pass
    if HUB is not None:
        HUB.send(part, msg)


def hx(v):
    """Z_2^104 원소(조각) 표기: 26자리 16진수."""
    return f'0x{v % MOD:026x}'


def signed(v):
    """Z_2^104 원소를 부호 있는 정수로 해석(2^103 이상은 음수)."""
    v %= MOD
    return v - MOD if v >= MOD // 2 else v


# ════════════════════════════════════════════════════════════════════════
# 0-1. 연구용 출력기 (Tracer)
# ════════════════════════════════════════════════════════════════════════
DEBUG = '[연구용 디버그 복원값] '


class Tracer:
    """연구용 콘솔 출력. on=False(일반 모드)면 단계 상태 줄만 출력합니다.

    모든 블록 머리 형식:
      ▶ [단계 S] [ID EYE_…] [참여자 A | 클라이언트 | 공개 | 디버그] 변수=… | 자료형=… | 크기=…
    배열은 '[인덱스] 값' 으로 한 줄씩, 행렬은 행마다 '열인덱스:값' 을 전부 출력합니다.
    """

    def __init__(self):
        self.on = False
        self.rid = '-'
        self.part = 'final'           # 직전 머리가 속한 파트(이어지는 원소 줄도 같은 창으로)
        self.start = self.last = time.perf_counter()

    @staticmethod
    def route(stage, who):
        """출력이 갈 파트(창) 결정.
        단계 0·1 → 입력·특징 / 2 → 캔슬러블 변환 / 3 → A/B/C 비밀분산
        단계 4 이후: 참여자 A/B/C 자신의 값 → 그 참여자 창, 공개값·디버그 복원 → 최종 창"""
        s = str(stage).split('-')[0]
        if s in ('0', '1'):
            return 'input'
        if s == '2':
            return 'transform'
        if s == '3':
            return 'share'
        return who if who in NAMES else 'final'

    def _w(self, line, part=None):
        part = part or self.part
        if HUB is not None:
            HUB.send(part, line)          # 창 모드: 해당 파트 창으로만
            return
        try:
            sys.stdout.write(line + '\n')
        except (OSError, ValueError):
            pass

    def head(self, stage, who, name, dtype, size, tag=''):
        if self.on:
            self.part = self.route(stage, who)
            who = f'참여자 {who}' if who in NAMES else who
            self._w(f'\n▶ [단계 {stage}] [ID {self.rid}] [{who}] {tag}변수={name} | 자료형={dtype} | 크기={size}')

    def vector(self, stage, who, name, dtype, values, fmt=str, tag=''):
        if not self.on:
            return
        self.head(stage, who, name, dtype, f'{len(values)}', tag)
        for i, v in enumerate(values):
            self._w(f'    [{i:5d}] {fmt(v)}')

    def scalar(self, stage, who, name, dtype, value, tag=''):
        if not self.on:
            return
        self.head(stage, who, name, dtype, '1 (스칼라)', tag)
        self._w(f'    {value}')

    def matrix(self, stage, who, name, dtype, rows, fmt=str, rl='r', cl='j', tag=''):
        if not self.on:
            return
        self.head(stage, who, name, dtype, f'{len(rows)}×{len(rows[0]) if rows else 0}', tag)
        for r, row in enumerate(rows):
            self._w(f'    {rl}={r:4d} | ' + ' '.join(f'{cl}{j}:{fmt(v)}' for j, v in enumerate(row)))

    def text(self, line, part=None):
        if self.on:
            self._w(line, part)

    def status(self, stage, msg):
        """단계별 실행 상태와 소요 시간 (일반·연구 모드 모두 출력).
        창 모드에서는 메인 콘솔 + 해당 파트 창(MPC 단계는 A·B·C·최종 창 모두)에 표시."""
        now = time.perf_counter()
        line = f'[단계 {stage}] [ID {self.rid}] {msg}  (단계 {now - self.last:.4f}s, 누적 {now - self.start:.4f}s)'
        self.last = now
        try:
            print(line, flush=True)
        except (OSError, ValueError):
            pass
        if HUB is not None:
            part = self.route(stage, None)
            for target in (['A', 'B', 'C', 'final'] if part == 'final' else [part]):
                HUB.send(target, '\n■ ' + line)


TR = Tracer()
HUB = None          # 창 모드일 때 WindowHub 인스턴스


# ════════════════════════════════════════════════════════════════════════
# 0-2. 단계별 독립 CMD 창 (--windows, 자동 실행)
#
#  · 별도 .bat/.cmd/.ps1/로그 파일 없이, main.py 가 자기 자신을
#      python main.py --viewer "<창 제목>" <버퍼 폭>
#    형태로 실행해 새 콘솔 창(CREATE_NEW_CONSOLE)을 엽니다.
#  · 단계별 진행(next):
#      ① 입력 벡터 → ② 캔슬러블 변환 → ③ A/B/C 비밀분산
#      → ④ 참여자 A·B·C의 MPC 처리 (세 창이 동시에 열리고 함께 진행)
#      → ⑤ 최종 비교 및 승인·거부 결과 (등록 단계에서는 '등록 결과')
#    한 파트의 계산과 창 출력이 끝나면 그 창에 완료 상태가 표시되고, 실행 창(메인)에
#    'next를 입력하세요'가 나옵니다. next 를 입력해야 다음 파트의 창이 열리고 계산이 이어집니다.
#  · 계산하는 메인 프로세스 → 각 창 프로세스: 익명 파이프(stdin)로 줄 단위 실시간 전달.
#    아직 열리지 않은 파트로 가는 줄(예: MPC 도중 생기는 공개값·디버그 복원값)은
#    메모리에 모아 두었다가 그 파트 창이 열릴 때 출력합니다.
#  · 창 하나를 닫아도 그 창의 파이프만 끊기고 다른 창과 계산은 계속됩니다.
#    각 창은 마지막에 처리 상태와 '종료하려면 exit를 입력하세요.'를 띄우고 exit 입력 때만 닫힙니다.
#  · 단계 소요 시간에는 next 를 기다린 시간이 포함되지 않습니다.
# ════════════════════════════════════════════════════════════════════════
PARTS = [  # (파트 키, 파트명, 창 제목의 참여자 표시)
    ('input', '입력 벡터 (128차원 INT8)', '클라이언트'),
    ('transform', '캔슬러블 변환', '클라이언트'),          # 긴 줄(128열 행렬) → 버퍼 폭 250
    ('share', 'A/B/C 비밀분산', '클라이언트'),
    ('A', '참여자 A의 MPC 처리', 'A'),
    ('B', '참여자 B의 MPC 처리', 'B'),
    ('C', '참여자 C의 MPC 처리', 'C'),
    ('final', '최종 비교 및 승인·거부 결과', '공개·디버그'),
]
PART_NAMES = {k: n for k, n, _ in PARTS}
_END = '\x00END\x00'          # 처리 종료 표시(뒤에 상태 문자열)


def wait_for_word(word, prompt):
    """실행 창(메인)에서 word(next/exit) 입력을 기다림. Enter·다른 입력은 무시.
    콘솔 입력이 없는 환경(EOF)이면 기다리지 않고 진행합니다."""
    try:
        print(prompt, flush=True)
    except (OSError, ValueError):
        return
    while True:
        try:
            typed = input()
        except EOFError:
            return
        except KeyboardInterrupt:
            continue
        if typed.strip().lower() == word:
            return
        print(f'{word} 를 입력하세요.', flush=True)


class WindowHub:
    """한 단계(ID)의 파트별 CMD 창을 필요할 때 열고, 줄 단위로 전달."""

    def __init__(self, rid):
        self.rid = rid
        self.channels = {}                      # 열린 파트: key → (proc, queue, thread)
        self.pending = {k: [] for k, _, _ in PARTS}   # 아직 안 열린 파트로 온 줄
        self.active = []                        # 현재 진행 중인 파트
        self.closed = set()

    @staticmethod
    def _popen_kwargs():
        # Windows: 창마다 새 콘솔. (다른 OS에서는 같은 터미널을 공유 — 개발 확인용)
        if os.name == 'nt':
            return {'creationflags': subprocess.CREATE_NEW_CONSOLE}
        return {}

    def _title(self, key):
        name, who = next((n, w) for k, n, w in PARTS if k == key)
        if key == 'final' and self.rid == ID_ENROLL:
            name = '등록 결과'
        return f'{name} | ID {self.rid} | 참여자 {who}'

    def open(self, keys):
        """파트 창들을 (동시에) 열고, 모아 둔 줄을 먼저 보낸 뒤 실시간 전달 시작."""
        for key in keys:
            if key in self.channels:
                continue
            width = '250' if key == 'transform' else '0'   # 128열 행렬 창만 넓게, 0 = 기본 폭
            proc = subprocess.Popen([sys.executable, '-u', str(Path(__file__).resolve()),
                                     '--viewer', self._title(key), width],
                                    stdin=subprocess.PIPE, **self._popen_kwargs())
            q = queue.Queue()
            for line in self.pending.pop(key, []):
                q.put(line)
            th = threading.Thread(target=self._pump, args=(proc, q), daemon=False)
            th.start()
            self.channels[key] = (proc, q, th)
            self.active.append(key)

    @staticmethod
    def _pump(proc, q):
        """송신 스레드: 큐의 줄을 창 프로세스 stdin(파이프)으로 보냄. 창이 닫히면 이후 줄은 버림."""
        alive = True
        while True:
            line = q.get()
            if line is None:
                break
            if alive:
                try:
                    proc.stdin.write((line + '\n').encode('utf-8'))
                    if q.empty():
                        proc.stdin.flush()
                except (OSError, ValueError):
                    alive = False       # 사용자가 이 창을 닫음 → 계산·다른 창에는 영향 없음
        try:
            proc.stdin.close()
        except (OSError, ValueError):
            pass

    def send(self, part, line):
        pieces = str(line).split('\n')
        if part in self.closed:
            return                                  # 이미 완료된 파트(해당 없음)
        ch = self.channels.get(part)
        if ch is not None:
            for piece in pieces:
                ch[1].put(piece)
        elif part in self.pending:
            self.pending[part].extend(pieces)

    def close_active(self, status):
        """진행 중인 파트 창에 처리 상태를 보내고, 전달이 끝날 때까지 대기(창은 열어 둠)."""
        for key in self.active:
            self.channels[key][1].put(_END + status)
            self.channels[key][1].put(None)
        for key in self.active:
            self.channels[key][2].join()
            self.closed.add(key)
        self.active = []

    def advance(self, keys):
        """현재 파트 완료 → 실행 창에서 next 입력 대기 → 다음 파트 창(들) 열기."""
        done = ', '.join(PART_NAMES[k] for k in self.active)
        nxt = ', '.join(self._title(k).split(' | ')[0] for k in keys)
        self.close_active(f'이 단계 완료 ({done}). 다음 단계는 실행 창에서 next 를 입력하면 진행됩니다.')
        paused = time.perf_counter()
        wait_for_word('next', f'\n▶ [ID {self.rid}] 「{done}」 완료. 다음 「{nxt}」 단계로 진행하려면 next를 입력하세요.')
        waited = time.perf_counter() - paused
        TR.start += waited                          # 소요 시간에서 대기 시간 제외
        TR.last += waited
        self.open(keys)

    def finish(self, status):
        """단계(ID) 종료: 최종 창이 아직 안 열렸으면(오류 등) 열어서 상태를 보여 준 뒤 모두 마감."""
        if 'final' not in self.channels:
            self.open(['final'])
        for key in self.active:
            self.channels[key][1].put(f'\n■ [ID {self.rid}] 처리 상태: {status}')
        self.close_active(status)


def gate(keys):
    """파트 경계: 창 모드이면 next 입력을 받고 다음 파트 창을 엶(일반·연구 모드에서는 아무것도 안 함)."""
    if HUB is not None:
        HUB.advance(keys)


def run_viewer(title, width=0):
    """출력 창 프로세스. 파이프로 받은 줄을 실시간 출력하고, 끝나면 exit 입력 때까지 유지."""
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)      # Ctrl+C로 창이 닫히지 않게
    except (ValueError, AttributeError):
        pass
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    if os.name == 'nt':
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.SetConsoleTitleW(title)

            class _CSBI(ctypes.Structure):
                _fields_ = [('dwSize', wintypes._COORD), ('dwCursorPosition', wintypes._COORD),
                            ('wAttributes', wintypes.WORD), ('srWindow', wintypes.SMALL_RECT),
                            ('dwMaximumWindowSize', wintypes._COORD)]
            handle = k32.GetStdHandle(-11)
            info = _CSBI()
            if k32.GetConsoleScreenBufferInfo(handle, ctypes.byref(info)):
                # 스크롤 버퍼를 콘솔 최대치(32,766줄)로 확장. 긴 줄이 많은 창은 폭도 넓혀
                # 줄 접힘을 줄임(가로 스크롤로 확인) → 등록+인증 전체가 버퍼 안에 남도록.
                k32.SetConsoleScreenBufferSize(handle, wintypes._COORD(max(info.dwSize.X, width), 32766))
        except Exception:
            pass
    out = sys.stdout
    out.write(f'=== {title} ===\n')
    status = '연결 끊김: 메인 처리가 완료 표시 없이 종료됨(오류 가능)'
    count = 0
    for raw in sys.stdin.buffer:
        line = raw.decode('utf-8', errors='replace').rstrip('\r\n')
        if line.startswith(_END):
            status = line[len(_END):]
            continue
        try:
            out.write(line + '\n')
            count += 1
            if count % 200 == 0:
                out.flush()
        except (OSError, ValueError):
            pass
    try:
        out.write(f'\n──────────────────────────────\n처리 상태: {status}\n이 창에 출력한 줄 수: {count:,}\n')
        out.write('종료하려면 exit를 입력하세요.\n')
        out.flush()
    except (OSError, ValueError):
        pass
    try:
        console = open('CONIN$' if os.name == 'nt' else '/dev/tty', 'r', encoding='utf-8', errors='replace')
    except OSError:
        return 0              # 콘솔 입력이 없는 환경(개발 확인용)에서는 그대로 종료
    while True:
        try:
            typed = console.readline()
        except (KeyboardInterrupt, EOFError):
            continue
        if typed == '':
            time.sleep(0.5)
            continue
        if typed.strip().lower() == 'exit':
            return 0
        print('종료하려면 exit를 입력하세요.', flush=True)


# ════════════════════════════════════════════════════════════════════════
# 1. 클라이언트: 128차원 INT8 벡터 입력 (양자화 결과 = 바이너리 저장)
#
#    사진 → 특징 추출 → 양자화(INT8)는 이 파일 밖(AI 도구)에서 합니다. 양자화 결과인
#    128차원 INT8 벡터는 '바이너리'로 저장하고, 연구자가 볼 수 있는 JSON 은 그 바이너리를
#    다시 읽어 만듭니다. (키·MPC 조각 등 그 이후의 데이터는 기존처럼 JSON 으로 저장)
#
# ■ IMPC 벡터 바이너리 형식 v1  (확장자 .bin)
#   공통 규칙
#   · 바이트 순서: 모든 다바이트 정수는 리틀엔디언(little-endian).
#   · 길이·크기 필드는 부호 없는 정수(u8/u16/u32 = 1/2/4바이트).
#   · 문자열은 UTF-8, 앞에 u8 길이. NUL 종료 없음.
#   · 파일 끝 32바이트 = 그 앞 전체의 SHA-256 (손상·변조 확인).
#
#   off  크기  내용
#   0    4     magic = b'IMPC'
#   4    2     u16 형식 버전 = 1
#   6    2     u16 플래그 = 0 (예약, 0이 아니면 거부)
#   8    1+n   u8 길이 + UTF-8  등록·인증 ID ('EYE_ENROLL' / 'EYE_AUTHENTICATION')
#   ..   1     u8 참여자: 0=A, 1=B, 2=C, 255=클라이언트 (양자화 벡터는 클라이언트 데이터 → 255)
#   ..   1     u8 자료형: 1 = INT8 (부호 있는 8비트, 2의 보수, 원소당 1바이트, 범위 −128~127)
#   ..   1     u8 차원 수 = 1
#   ..   4     u32 배열 크기 = 128
#   ..   4     u32 데이터 길이 = 128 (바이트)
#   ..   128   데이터: 원소 0..127 순서대로 1바이트씩 (값 v<0 은 256+v 바이트로 저장)
#   끝   32    SHA-256(위 전체)
#   → 전체 186 + len(ID) 바이트. 비트 패킹은 사용하지 않습니다(원소 1개 = 1바이트).
#
# ■ AI 도구의 기존 바이너리(embedding.int8.bin)
#   AI 도구는 헤더 없이 signed INT8 128바이트를 그대로 저장합니다.
#   (capstone_AI 저장소 deployment/infer.py: payload.write_bytes(quantized.tobytes()),
#    quantized = np.int8[128], docs/ai-interface.md: signed two's complement 128바이트, 순서 0..127)
#   main.py 는 이 형식을 '정확히 128바이트'일 때 그 규격대로
#   (struct '<128b', 바이트 → −128~127) 읽고, 형식을 바꾸지 않습니다. 다른 길이·형식은
#   추측하지 않고 오류로 처리합니다. (AI infer.py 의 저장 규격이 바뀌면 이 부분도 맞춰야 함)
#   MP-SPDZ 등 C++ 엔진 파일은 main.py 가 읽지 않습니다.
#
# ■ 확인용 JSON (<이름>.view.json, 같은 폴더)
#   · .bin 을 디스크에서 다시 읽어 만든 값만 기록(메모리 원본 사용 안 함). 프로그램은 읽지 않음.
#   · 128개 값 전체 + 원시 바이트 전체(raw_hex) + 헤더 필드 + 파일 SHA-256.
#   · 저장 → 재읽기 → JSON 변환 → JSON 재해석 후 원본과 비교한 결과를 출력합니다.
# ════════════════════════════════════════════════════════════════════════
import struct

VEC_MAGIC = b'IMPC'
VEC_VERSION = 1
VEC_PARTY_CLIENT = 255
VEC_DTYPE_INT8 = 1
INT8_MIN, INT8_MAX = -128, 127


def _check_int8_vector(vector, where):
    if not isinstance(vector, list) or len(vector) != N_BITS:
        raise ValueError(f'{where}: 정수 128개여야 합니다 (현재 '
                         f'{len(vector) if isinstance(vector, list) else type(vector).__name__}).')
    bad = [i for i, x in enumerate(vector) if type(x) is not int or not INT8_MIN <= x <= INT8_MAX]
    if bad:
        raise ValueError(f'{where}: −128~127 정수가 아닌 값이 있습니다 (인덱스 {bad[:10]}).')
    if not any(vector):
        raise ValueError(f'{where}: 모든 값이 0인 벡터는 사용할 수 없습니다.')


def build_vector_bin(rid, vector):
    """INT8 벡터 → IMPC v1 바이트열 (위 형식표 그대로)."""
    _check_int8_vector(vector, rid)
    rb = rid.encode('utf-8')
    data = struct.pack(f'<{N_BITS}b', *vector)                 # 2의 보수 1바이트씩
    body = (VEC_MAGIC + struct.pack('<HH', VEC_VERSION, 0) + struct.pack('<B', len(rb)) + rb
            + struct.pack('<BBB', VEC_PARTY_CLIENT, VEC_DTYPE_INT8, 1)
            + struct.pack('<II', N_BITS, len(data)) + data)
    return body + hashlib.sha256(body).digest()


def parse_vector_bin(raw, name='파일'):
    """바이트열 → {format, id, party, dtype, shape, data_length, data, vector, sha256}.
    IMPC v1 또는 AI 원시 형식(헤더 없는 128바이트)만 인정, 그 외는 오류."""
    # 길이가 정확히 128바이트면 AI 원시 형식(IMPC 파일은 헤더·SHA-256 때문에 항상 180바이트 이상).
    # 값 73,77,80,67 로 시작하는 AI 벡터가 'IMPC' 로 오인되지 않도록 길이를 먼저 봅니다.
    if len(raw) == N_BITS or raw[:4] != VEC_MAGIC:
        if len(raw) == N_BITS:
            return {'format': 'AI raw INT8 (헤더 없음, 128바이트)', 'version': None, 'id': None,
                    'party': None, 'dtype': 'INT8', 'shape': [N_BITS], 'data_length': N_BITS,
                    'data': raw, 'vector': list(struct.unpack(f'<{N_BITS}b', raw)),
                    'sha256': hashlib.sha256(raw).hexdigest(), 'size': len(raw)}
        raise ValueError(f'{name}: IMPC 형식도, 128바이트 AI 원시 INT8 형식도 아닙니다 ({len(raw)}바이트).')
    body, digest = raw[:-32], raw[-32:]
    if len(raw) < 32 + 8 or hashlib.sha256(body).digest() != digest:
        raise ValueError(f'{name}: SHA-256 불일치 — 파일이 손상되었거나 변경되었습니다.')
    version, flags = struct.unpack_from('<HH', body, 4)
    if version != VEC_VERSION or flags != 0:
        raise ValueError(f'{name}: 지원하지 않는 형식 버전/플래그 ({version}/{flags}).')
    pos = 8
    (ln,) = struct.unpack_from('<B', body, pos); pos += 1
    rid = body[pos:pos + ln].decode('utf-8'); pos += ln
    party, dtype, nd = struct.unpack_from('<BBB', body, pos); pos += 3
    if dtype != VEC_DTYPE_INT8 or nd != 1:
        raise ValueError(f'{name}: INT8 1차원 배열이 아닙니다 (자료형 {dtype}, 차원 {nd}).')
    size, dlen = struct.unpack_from('<II', body, pos); pos += 8
    data = body[pos:pos + dlen]; pos += dlen
    if size != N_BITS or dlen != N_BITS or len(data) != dlen or pos != len(body):
        raise ValueError(f'{name}: 배열 크기·데이터 길이가 128이 아닙니다 (크기 {size}, 길이 {dlen}).')
    return {'format': 'IMPC', 'version': version, 'id': rid, 'party': party, 'dtype': 'INT8',
            'shape': [size], 'data_length': dlen, 'data': data,
            'vector': list(struct.unpack(f'<{N_BITS}b', data)), 'sha256': digest.hex(), 'size': len(raw)}


def view_json_path(bin_path):
    bin_path = Path(bin_path)
    return bin_path.with_name(bin_path.stem + '.view.json')


def bin_to_view_json(bin_path):
    """디스크의 .bin 을 다시 읽어 확인용 JSON 을 저장. 반환: (해석 결과, JSON 경로)."""
    bin_path = Path(bin_path)
    raw = bin_path.read_bytes()
    p = parse_vector_bin(raw, bin_path.name)
    party = {0: 'A', 1: 'B', 2: 'C', 255: '클라이언트'}.get(p['party'], p['party'])
    obj = {'_설명': '이 JSON은 아래 .bin 파일을 디스크에서 다시 읽어 만든 확인용 사본입니다. 프로그램은 이 파일을 읽지 않습니다.',
           'source_file': str(bin_path), 'file_size': p['size'], 'file_sha256': hashlib.sha256(raw).hexdigest(),
           'format': p['format'], 'format_version': p['version'], 'byte_order': 'little-endian',
           'id': p['id'], 'party': party, 'dtype': 'INT8 (signed, 2의 보수, 1바이트/원소)',
           'shape': p['shape'], 'data_length': p['data_length'],
           'raw_hex': p['data'].hex(),
           'values': [{'index': i, 'value': v, 'byte_hex': f'{p["data"][i]:02x}'} for i, v in enumerate(p['vector'])]}
    jpath = view_json_path(bin_path)
    tmp = jpath.with_name(jpath.name + '.part')
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(tmp, jpath)
    return p, jpath


def verify_vector_files(bin_path, original=None):
    """.bin 재읽기 → JSON 변환·저장 → JSON 재해석 → (원본과) 비교. 결과를 출력하고 벡터 반환."""
    p, jpath = bin_to_view_json(bin_path)
    back = json.loads(jpath.read_text(encoding='utf-8'))
    from_json = [e['value'] for e in back['values']]
    json_ok = (from_json == p['vector'] and bytes.fromhex(back['raw_hex']) == p['data']
               and [e['index'] for e in back['values']] == list(range(N_BITS))
               and all(bytes.fromhex(e['byte_hex'])[0] == p['data'][i] for i, e in enumerate(back['values'])))
    bin_ok = original is None or p['vector'] == list(original)
    _check_int8_vector(p['vector'], Path(bin_path).name)
    log(f'[바이너리 검증] {Path(bin_path).name} ({p["format"]}, {p["size"]}바이트) — '
        + (f'저장값과 재읽기 일치 {"✓" if bin_ok else "✗"}, ' if original is not None else '')
        + f'JSON 변환 일치 {"✓" if json_ok else "✗"} → {jpath.name}', 'input')
    if not (bin_ok and json_ok):
        raise RuntimeError(f'바이너리/JSON 검증 실패: {bin_path}')
    return p['vector']


def save_vector_bin(path, rid, vector):
    """INT8 벡터를 IMPC 바이너리로 저장 → 재읽기·JSON 변환·비교 검증."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.part')
    tmp.write_bytes(build_vector_bin(rid, list(vector)))
    os.replace(tmp, path)
    return verify_vector_files(path, vector)


def json_to_bin(json_path, rid):
    """정수 128개 JSON → 같은 이름의 .bin (변환 후 검증)."""
    json_path = Path(json_path)
    vector = json.loads(json_path.read_text(encoding='utf-8-sig'))
    _check_int8_vector(vector, json_path.name)
    out = json_path.with_suffix('.bin')
    save_vector_bin(out, rid, vector)
    log(f'[변환] {json_path.name} → {out.name}', 'input')
    return out


def load_vector(path, rid):
    """벡터 파일 읽기: .bin(IMPC 또는 AI 원시 128바이트) → 검증·JSON 확인본 생성 / .json(정수 128개)."""
    path = Path(path)
    if not path.exists():
        raise RuntimeError(f'벡터 파일이 없습니다: {path}  (128차원 INT8 바이너리 {path.stem}.bin 을 두세요)')
    if path.suffix.lower() == '.json':
        try:
            vector = json.loads(path.read_text(encoding='utf-8-sig'))
        except ValueError as e:
            raise ValueError(f'{path.name}: JSON 형식이 아닙니다 ({e})')
        _check_int8_vector(vector, path.name)
        return vector
    return verify_vector_files(path)


def get_vector(args, stem, stage):
    """입력: 벡터 파일(+AI metadata) → 출력: (list[int] 128개, AI 식별 정보 또는 None)."""
    path, meta_path = resolve_input(args, stem)
    vec = load_vector(path, stem)
    ai = check_ai_metadata(meta_path, path) if meta_path else None
    TR.scalar(stage, '클라이언트', 'source', 'file',
              f'{path}  SHA256={hashlib.sha256(path.read_bytes()).hexdigest()}')
    if ai:
        log(f'[{stem}] AI metadata.json 규격·payload 일치 확인 (scale {ai["scale"]}, '
            f'checkpoint {ai["checkpoint_sha256"][:12]}…)', 'input')
        TR.scalar(stage, '클라이언트', 'ai_metadata (호환성 식별 정보)', 'json',
                  json.dumps(ai, ensure_ascii=False))
    TR.vector(stage, '클라이언트', 'int8_vector (원본 128차원 INT8)', 'int8', vec)
    return vec, ai


# ════════════════════════════════════════════════════════════════════════
# 1-1. AI 도구(capstone_AI) 출력과의 연결
#
#  AI 의 `python -m iris_ai infer ... --output <폴더>` 는 그 폴더에
#    embedding.int8.bin  : signed INT8 128바이트 (위 'AI 원시 형식')
#    metadata.json       : 모델·adapter·입력·payload hash, dtype, shape, scale, 전처리 등
#  을 만듭니다(deployment/infer.py). main.py 는 바탕화면의 EYE_ENROLL\ / EYE_AUTHENTICATION\
#  폴더를 이 출력 폴더로 보고 그대로 읽습니다.
#
#  ① 규격 검사: metadata 가 AI 의 INT8 출력 규격(pipeline·dtype·shape·range·rounding·zero_point·
#     2의 거듭제곱 scale)과 같고, payload_sha256 이 실제 embedding.int8.bin 과 일치해야 합니다.
#  ② 등록 호환성: 등록 때 모델·adapter hash, 전처리, scale 등을 저장하고, 인증 입력이 하나라도
#     다르면 비교 전에 거부합니다(서로 다른 모델의 벡터는 비교 의미가 없음).
#  ③ 임계값: AI 의 `evaluate --adapter ... --split val` 이 만든 *.thresholds.json 을
#     바탕화면에 AI_THRESHOLDS.json 으로 두면, 그 코사인 임계값 t 를 보호 템플릿의
#     비트 일치 기준으로 환산합니다.
#       무작위 초평면(부호) 투영에서 비트가 다를 확률 ≈ θ/π,  θ = arccos(cosine)
#       → 최소 일치 비트 M = ceil(128 × (1 − arccos(t)/π))
#     ※ 근사입니다(±1 투영·128비트 표본 변동). 정확한 기준은 보호 템플릿 점수로 validation
#       분포를 다시 측정해 정해야 합니다. INT8 의 scale 은 양의 공통 상수라 코사인·부호에 영향 없음.
#     파일이 없으면 기존 기본값(96/128, 미보정)을 씁니다.
# ════════════════════════════════════════════════════════════════════════
import math

AI_PIPELINE = 'fp32_output_only_int8'
AI_THRESHOLDS = BASE / 'AI_THRESHOLDS.json'
AI_IDENTITY_KEYS = ('pipeline', 'checkpoint_sha256', 'adapter_sha256', 'preprocessing', 'scale',
                    'zero_point', 'rounding', 'range', 'dtype', 'shape')


def resolve_input(args, stem):
    """입력 위치 결정 → (벡터 .bin 경로, metadata.json 경로 또는 None).
    우선순위: --vector  >  AI 출력 폴더 <stem>\\  >  <stem>.bin  >  <stem>.json(→ .bin 변환)."""
    v = getattr(args, 'vector', None)
    if v:
        v = Path(v)
        if v.is_dir():
            m = v / 'metadata.json'
            return v / 'embedding.int8.bin', (m if m.exists() else None)
        m = v.with_name('metadata.json')
        return v, (m if v.name == 'embedding.int8.bin' and m.exists() else None)
    d = BASE / stem
    if d.is_dir():
        m = d / 'metadata.json'
        return d / 'embedding.int8.bin', (m if m.exists() else None)
    b, j = BASE / f'{stem}.bin', BASE / f'{stem}.json'
    if not b.exists() and j.exists():
        log(f'[{stem}] {b.name} 가 없어 {j.name} 를 바이너리로 변환합니다.', 'input')
        json_to_bin(j, stem)
    return b, None


def vector_file(args, stem):
    return resolve_input(args, stem)[0]


def check_ai_metadata(meta_path, bin_path):
    """AI metadata.json 규격 검사 + payload 일치 확인. 반환: 호환성 식별 정보(dict)."""
    meta = json.loads(Path(meta_path).read_text(encoding='utf-8-sig'))
    need = {'pipeline': AI_PIPELINE, 'dtype': 'int8', 'shape': [N_BITS], 'payload_bytes': N_BITS,
            'zero_point': 0, 'rounding': 'floor(x + 0.5)', 'range': [INT8_MIN, INT8_MAX]}
    bad = [k for k, v in need.items() if meta.get(k) != v]
    if not str(meta.get('encoding', '')).startswith("signed two's complement"):
        bad.append('encoding')
    scale = meta.get('scale')
    if not (isinstance(scale, (int, float)) and math.isfinite(scale) and scale > 0
            and math.isclose(math.log2(scale), round(math.log2(scale)), abs_tol=1e-10)):
        bad.append('scale')
    for k in ('checkpoint_sha256', 'adapter_sha256', 'payload_sha256', 'preprocessing'):
        if not meta.get(k):
            bad.append(k)
    if bad:
        raise RuntimeError(f'{Path(meta_path).parent.name}\\metadata.json 이 AI INT8 출력 규격과 다릅니다: {", ".join(bad)}')
    if meta['payload_sha256'] != hashlib.sha256(Path(bin_path).read_bytes()).hexdigest():
        raise RuntimeError(f'{Path(bin_path).name} 이 metadata.json 의 payload_sha256 과 다릅니다(다른 추론 결과가 섞임).')
    return {k: meta[k] for k in AI_IDENTITY_KEYS}


def compare_ai_identity(enrolled, probe):
    """등록 때 저장한 AI 식별 정보와 인증 입력 비교. 다르면 비교 전에 거부."""
    if enrolled and probe:
        diff = [k for k in AI_IDENTITY_KEYS if enrolled.get(k) != probe.get(k)]
        if diff:
            raise RuntimeError('인증 벡터의 AI 모델·전처리·양자화가 등록과 다릅니다 → 비교하지 않음: ' + ', '.join(diff))
        return 'AI 모델·전처리·양자화 일치 확인'
    if enrolled and not probe:
        raise RuntimeError('등록은 AI metadata.json 으로 했는데 인증 입력에는 metadata.json 이 없습니다.')
    if probe and not enrolled:
        return '주의: 등록에 AI 정보가 없어 모델 호환성을 확인하지 못함'
    return '주의: AI metadata.json 없이 입력됨 — 모델 호환성 미확인'


def match_policy(ai_model, far=None):
    """판정 기준(최소 일치 비트). AI_THRESHOLDS.json 이 있으면 코사인 임계값을 환산."""
    if not AI_THRESHOLDS.exists():
        return {'min_matches': MIN_MATCHES, 'source': '기본값(미보정, AI 임계값 파일 없음)'}
    doc = json.loads(AI_THRESHOLDS.read_text(encoding='utf-8-sig'))
    if doc.get('source_split') != 'val' or doc.get('score') != 'cosine':
        raise RuntimeError('AI_THRESHOLDS.json 은 validation 코사인 임계값 파일이어야 합니다.')
    if doc.get('pipeline') != AI_PIPELINE:
        raise RuntimeError(f'AI_THRESHOLDS.json 의 pipeline 이 {doc.get("pipeline")} 입니다. '
                           f'INT8 출력 기준({AI_PIPELINE}, evaluate --adapter)으로 만든 파일을 쓰세요.')
    if ai_model and (doc.get('checkpoint_sha256') != ai_model['checkpoint_sha256']
                     or doc.get('adapter_sha256') != ai_model['adapter_sha256']):
        raise RuntimeError('AI_THRESHOLDS.json 이 등록에 쓰인 모델/adapter 와 다릅니다.')
    points = doc.get('operating_points') or {}
    if not points:
        raise RuntimeError('AI_THRESHOLDS.json 에 operating_points 가 없습니다.')
    key = str(far) if far is not None else min(points, key=float)      # 기본: 가장 엄격한 FAR
    if key not in points:
        raise RuntimeError(f'AI_THRESHOLDS.json 에 FAR {key} 기준이 없습니다 (있는 값: {", ".join(points)}).')
    t = float(points[key]['threshold'])
    theta = math.acos(max(-1.0, min(1.0, t)))
    m = max(0, min(N_BITS, math.ceil(N_BITS * (1 - theta / math.pi))))
    return {'min_matches': m, 'cosine_threshold': t, 'target_far': key, 'angle_deg': math.degrees(theta),
            'validation_far': points[key].get('validation_far'), 'validation_tar': points[key].get('validation_tar'),
            'partial_evaluation': doc.get('partial_evaluation'),
            'source': f'AI 임계값 환산(FAR {key}, cosine ≥ {t:.6f} → 일치 ≥ {m}/128, 근사)'}


# ════════════════════════════════════════════════════════════════════════
# 2. 클라이언트: 캔슬러블 변환 → XOR 비밀분산
# ════════════════════════════════════════════════════════════════════════
def cancelable_transform(vector, key, stage=None):
    """캔슬러블 변환 (기존 client.py transform과 동일한 계산).

    입력 : vector(128 INT8), key(32바이트 비밀 키)
    출력 : 128비트 보호 템플릿 list[0|1]
    계산 : 행 r마다 HMAC-SHA256(key, 'projection/r')의 128비트로 ±1 가중치 W[r]를 만들고
           bit_r = [Σ_j vector_j·W[r][j] ≥ 0] XOR mask_r  (mask도 key에서 유도)
    성질 : 같은 키면 방향이 비슷한 두 벡터는 대부분 같은 비트가 됩니다(무작위 초평면 해싱).
           키를 바꾸면 완전히 다른 템플릿이 되어 재발급이 가능하고, 부호만 남기므로
           키가 있어도 원래 벡터로 정확히 되돌릴 수 없습니다.
    stage가 주어지고 연구 모드면 키·투영 행렬·투영 결과·부호·마스크·템플릿을 전부 출력합니다.
    """
    mask_bytes = hmac.digest(key, b'iris-cancel-v1/output-mask', 'sha256')
    W, dots, signs, masks, bits = [], [], [], [], []
    for row in range(N_BITS):
        w = hmac.digest(key, b'iris-cancel-v1/projection/' + row.to_bytes(4, 'big'), 'sha256')
        weights = [1 if (w[j // 8] >> (j % 8)) & 1 else -1 for j in range(N_BITS)]
        dot = sum(x * s for x, s in zip(vector, weights))
        sign = int(dot >= 0)
        m = (mask_bytes[row // 8] >> (row % 8)) & 1
        W.append(weights); dots.append(dot); signs.append(sign); masks.append(m); bits.append(sign ^ m)
    if stage and TR.on:
        TR.scalar(stage, '클라이언트', 'transform_key', 'bytes[32] (hex)', key.hex())
        TR.matrix(stage, '클라이언트', 'projection_matrix W (HMAC-SHA256 유도 ±1)', 'int(±1)', W)
        TR.vector(stage, '클라이언트', 'projection_result Σ_j x_j·W[r][j]', 'int', dots)
        TR.vector(stage, '클라이언트', 'sign_bit [투영합 ≥ 0]', 'bit', signs)
        TR.vector(stage, '클라이언트', 'xor_mask (HMAC-SHA256 유도)', 'bit', masks)
        TR.vector(stage, '클라이언트', 'protected_template = sign ⊕ mask', 'bit', bits)
    return bits


def xor_split(bits, stage=None):
    """XOR 비밀분산 (기존 client.py distribute와 동일).

    입력 : 보호 템플릿 128비트
    출력 : (A, B, C) 각 128비트. A·B는 새 무작위 비트(= 비밀분산 난수), C = A⊕B⊕템플릿.
    성질 : 조각 하나·둘로는 템플릿 정보가 0. A는 참여자 A에게만, B는 B, C는 C에게만 전달.
    """
    A = [secrets.randbits(1) for _ in bits]
    B = [secrets.randbits(1) for _ in bits]
    C = [a ^ b ^ t for a, b, t in zip(A, B, bits)]
    assert [a ^ b ^ c for a, b, c in zip(A, B, C)] == bits
    if stage and TR.on:
        TR.vector(stage, '클라이언트', '비밀분산 난수 rand_A (= 조각 A)', 'bit', A)
        TR.vector(stage, '클라이언트', '비밀분산 난수 rand_B (= 조각 B)', 'bit', B)
        TR.vector(stage, '클라이언트', '조각 C = rand_A ⊕ rand_B ⊕ 템플릿', 'bit', C)
        for name, s in zip(NAMES, (A, B, C)):
            TR.vector(stage, name, f'xor_share_{name} (참여자 {name} 입력)', 'bit', s)
        TR.vector(stage, '클라이언트', '검산 A⊕B⊕C (= 템플릿)', 'bit', [a ^ b ^ c for a, b, c in zip(A, B, C)])
    return A, B, C


# ════════════════════════════════════════════════════════════════════════
# 3. 통신 계층 (메모리 안의 메시지 전달)
# ════════════════════════════════════════════════════════════════════════
class Network:
    """A·B·C 사이 메시지 전달(소켓 없음). send로 보낸 것은 recv로만 꺼낼 수 있습니다.
    통신량: 정수 1개 = 13바이트, 해시 32바이트, bytes는 길이. rounds = 메시지 묶음 수."""

    def __init__(self):
        self.queues = {}
        self.bytes_sent = [0, 0, 0]
        self.messages = 0
        self.rounds = 0

    def send(self, src, dst, tag, payload):
        assert src != dst
        if isinstance(payload, (bytes, bytearray)):
            size, payload = len(payload), bytes(payload)
        else:
            payload = list(payload)
            size = sum(SHARE_BYTES if isinstance(v, int) else len(v) for v in payload)
        self.queues.setdefault((src, dst, tag), []).append(payload)
        self.bytes_sent[src] += size
        self.messages += 1

    def recv(self, dst, src, tag):
        queue = self.queues.get((src, dst, tag))
        if not queue:
            raise SecurityAbort(f'메시지 누락: {NAMES[src]}→{NAMES[dst]} {tag}')
        return queue.pop(0)


def _h(values):
    """일관성 검사용 해시: 정수 목록을 13바이트 리틀엔디언으로 이어 SHA-256."""
    return hashlib.sha256(b''.join(v.to_bytes(SHARE_BYTES, 'little') for v in values)).digest()


def _prf(seed, label):
    """PRF: HMAC-SHA256(seed, label) 앞 13바이트 = Z_2^104 원소.
    같은 seed를 가진 두 참여자는 통신 없이 같은 난수를 만듭니다(상관 난수)."""
    return int.from_bytes(hmac.digest(seed, label.encode(), 'sha256')[:SHARE_BYTES], 'little')


# ════════════════════════════════════════════════════════════════════════
# 4. 참여자(Party)
# ════════════════════════════════════════════════════════════════════════
class Party:
    """참여자 i(0=A, 1=B, 2=C)의 로컬 상태.

    ◆ 복제 비밀분산: 비밀값 x = s0 + s1 + s2 (mod 2^104). 참여자 i는 (s_i, s_{i+1}).
        A: (s0, s1)   B: (s1, s2)   C: (s2, s0)
      한 참여자는 성분 하나가 비어 x를 모르고, 각 성분은 두 참여자가 가지므로
      한 명이 거짓 성분을 보내면 다른 보유자와 비교해 탐지됩니다.
    ◆ SPDZ-wise MAC: MAC 키 α = α0+α1+α2 도 같은 방식으로 분산. 모든 비밀값 x에 대해
      α·x 조각도 함께 보관: mem[h] = [x_i, x_{i+1}, m_i, m_{i+1}].
    ◆ PRF 시드: seed_j는 참여자 j와 j−1이 공유. 참여자 i는 seed_i, seed_{i+1}을 가짐.
    """

    def __init__(self, idx, seeds):
        self.idx = idx
        self.name = NAMES[idx]
        self.seeds = seeds
        self.alpha = (_prf(seeds[idx], 'mac-key-alpha'), _prf(seeds[(idx + 1) % 3], 'mac-key-alpha'))
        self.mem = {}
        self.opened = []

    def prf(self, j, label):
        return _prf(self.seeds[j], label)


# ════════════════════════════════════════════════════════════════════════
# 5. SY/SPDZ-wise 연산 엔진 (연구 모드에서는 내부 값을 전부 출력)
# ════════════════════════════════════════════════════════════════════════
class SYEngine:
    def __init__(self, parties, net, session):
        self.P = parties
        self.net = net
        self.session = session
        self._next = 0
        self._op = 0
        self._batch = 0
        self.stage = '3'
        self.tamper = None
        self.public_log = []

    # ── 도우미 ──
    def _handle(self):
        self._next += 1
        return self._next

    def _label(self, kind):
        self._op += 1
        return f'{self.session}|{kind}|{self._op}'

    @staticmethod
    def _ref(p, ref):
        if ref[0] == 'alpha':
            return p.alpha
        x0, x1, m0, m1 = p.mem[ref[1]]
        return (x0, x1) if ref[0] == 'x' else (m0, m1)

    # ── 연구용 출력: MPC 내부 상태 / 디버그 복원 ──
    def dump(self, name, hs, stage=None):
        """MPC 내부 상태: 각 참여자가 실제로 보관한 값 조각 2성분과 MAC 조각 2성분."""
        if not TR.on:
            return
        stage = stage or self.stage
        for p in self.P:
            i, j = p.idx, (p.idx + 1) % 3
            TR.head(stage, p.name, f'{name} [MPC 내부 조각]', 'Z_2^104 (hex)',
                    f'{len(hs)}×4 (값 s{i}, 값 s{j}, MAC m{i}, MAC m{j})')
            for k, h in enumerate(hs):
                x0, x1, m0, m1 = p.mem[h]
                TR.text(f'    [{k:5d}] s{i}={hx(x0)} s{j}={hx(x1)} | m{i}={hx(m0)} m{j}={hx(m1)}')

    def debug(self, name, hs, stage=None):
        """[연구용 디버그 복원값]: 프로토콜 밖에서 세 참여자의 s_i를 직접 더한 값.
        MAC도 같이 복원해 α·값 과 같은지 표시합니다. 판정에는 쓰지 않습니다."""
        if not TR.on:
            return None
        stage = stage or self.stage
        alpha = sum(p.alpha[0] for p in self.P) % MOD
        vals = []
        TR.head(stage, '디버그', name, 'int (부호 있는 정수) + MAC 복원', f'{len(hs)}', DEBUG)
        for k, h in enumerate(hs):
            v = sum(p.mem[h][0] for p in self.P) % MOD
            m = sum(p.mem[h][2] for p in self.P) % MOD
            vals.append(signed(v))
            TR.text(f'    [{k:5d}] 값={signed(v)}  MAC={hx(m)}  α·값과 일치={m == alpha * v % MOD}')
        return vals

    def dump_keys(self, stage):
        """MAC 키 조각과 PRF 시드(참여자별) + 디버그 복원 α."""
        if not TR.on:
            return
        for p in self.P:
            i, j = p.idx, (p.idx + 1) % 3
            TR.vector(stage, p.name, 'prf_seeds (쌍별 공유 시드)', 'bytes[32] (hex)',
                      [f'seed{i}={p.seeds[i].hex()}', f'seed{j}={p.seeds[j].hex()}'])
            TR.vector(stage, p.name, 'mac_key_shares (α 조각 = PRF(seed,"mac-key-alpha"))', 'Z_2^104 (hex)',
                      [f'α{i}={hx(p.alpha[0])}', f'α{j}={hx(p.alpha[1])}'])
        TR.scalar(stage, '디버그', 'mac_key α = α0+α1+α2', 'Z_2^104 (hex)',
                  hx(sum(p.alpha[0] for p in self.P)), DEBUG)

    # ── 로컬 선형 연산 ──
    def lin(self, terms, const=0):
        """Σ coef·[h] + const. 공개 상수 c: 값은 성분 s0에만(A의 x0, C의 x1), MAC은 각자 c·α_i."""
        h = self._handle()
        const %= MOD
        for p in self.P:
            x0 = x1 = m0 = m1 = 0
            for coef, src in terms:
                a, b, c, d = p.mem[src]
                x0 += coef * a; x1 += coef * b; m0 += coef * c; m1 += coef * d
            if const:
                if p.idx == 0: x0 += const
                if p.idx == 2: x1 += const
                m0 += const * p.alpha[0]; m1 += const * p.alpha[1]
            p.mem[h] = [x0 % MOD, x1 % MOD, m0 % MOD, m1 % MOD]
        return h

    def const(self, c):
        return self.lin([], c)

    # ── 곱셈 ──
    def _raw_mul(self, pairs, what='곱셈'):
        """복제 분산 곱셈 1라운드.
        1) 참여자 i: t_i = x_i·y_i + x_i·y_{i+1} + x_{i+1}·y_i + ρ_i,
           ρ_i = PRF(seed_i) − PRF(seed_{i+1})  (ρ0+ρ1+ρ2 = 0, 상관 난수)
        2) t_i 를 참여자 i−1 에게 송신   3) 참여자 i 는 (t_i, t_{i+1}) 보유
        연구 모드: 각 참여자의 ρ_i, t_i, 수신한 t_{i+1}을 원소별로 전부 출력."""
        labels = [self._label('mul') for _ in pairs]
        self._batch += 1
        out, rhos = {}, {}
        for p in self.P:
            i = p.idx
            ts, rs = [], []
            for k, (rx, ry) in enumerate(pairs):
                x0, x1 = self._ref(p, rx)
                y0, y1 = self._ref(p, ry)
                rho = (p.prf(i, labels[k]) - p.prf((i + 1) % 3, labels[k])) % MOD
                t = x0 * y0 + x0 * y1 + x1 * y0 + rho
                if self.tamper and self.tamper[0] == i and self.tamper[1] == labels[k]:
                    t += 1
                ts.append(t % MOD); rs.append(rho)
            out[i], rhos[i] = ts, rs
            self.net.send(i, (i - 1) % 3, 'mul', ts)
        self.net.rounds += 1
        result = {}
        for p in self.P:
            i = p.idx
            nxt = self.net.recv(i, (i + 1) % 3, 'mul')
            result[i] = list(zip(out[i], nxt))
            if TR.on:
                j = (i + 1) % 3
                TR.head(self.stage, p.name, f'곱셈 배치#{self._batch} ({what}) 상관난수 ρ{i}·로컬곱 t{i}·수신 t{j}',
                        'Z_2^104 (hex)', f'{len(pairs)}×3')
                for k in range(len(pairs)):
                    TR.text(f'    [{k:5d}] ρ{i}={hx(rhos[i][k])} t{i}={hx(out[i][k])}→{NAMES[(i - 1) % 3]} '
                            f'| 수신 t{j}={hx(nxt[k])}←{NAMES[j]}')
        return result

    def mul(self, xs, ys, what='곱셈'):
        """MAC 포함 곱셈: z = x·y, α·z = (α·x)·y (두 곱을 같은 라운드에서)."""
        n = len(xs)
        pairs = [(('x', a), ('x', b)) for a, b in zip(xs, ys)] + \
                [(('m', a), ('x', b)) for a, b in zip(xs, ys)]
        res = self._raw_mul(pairs, f'{what}: 앞 {n}개 값 x·y, 뒤 {n}개 MAC (α·x)·y')
        hs = [self._handle() for _ in range(n)]
        for p in self.P:
            r = res[p.idx]
            for k, h in enumerate(hs):
                p.mem[h] = [r[k][0], r[k][1], r[n + k][0], r[n + k][1]]
        return hs

    # ── 입력 ──
    def input(self, owner, values, what='입력'):
        """참여자 owner의 값을 비밀분산 입력.
        1) owner: v = s0 + s1 + s2 (s0, s1 무작위)   2) 참여자 j에게 (s_j, s_{j+1}) 송신
        3) 성분 s_j의 두 보유자(j, j−1)가 해시 비교   4) [α·v] = [α]·[v] 곱셈으로 MAC 생성"""
        hs = [self._handle() for _ in values]
        o = self.P[owner]
        comps = []
        for v in values:
            s0, s1 = secrets.randbelow(MOD), secrets.randbelow(MOD)
            comps.append((s0, s1, (v - s0 - s1) % MOD))
        if TR.on:
            TR.head(self.stage, o.name, f'{what} 입력 비밀분산 난수 (입력자 {o.name})',
                    'int 입력값 + Z_2^104 성분(hex)', f'{len(values)}×4 (v, s0, s1, s2)')
            for k, (v, c) in enumerate(zip(values, comps)):
                TR.text(f'    [{k:5d}] v={signed(v)} s0={hx(c[0])} s1={hx(c[1])} s2=v−s0−s1={hx(c[2])}')
        for j in range(3):
            pair = [(c[j], c[(j + 1) % 3]) for c in comps]
            if j == owner:
                for h, (a, b) in zip(hs, pair):
                    o.mem[h] = [a, b, 0, 0]
            else:
                self.net.send(owner, j, 'input', [x for ab in pair for x in ab])
        self.net.rounds += 1
        for p in self.P:
            if p.idx != owner:
                flat = self.net.recv(p.idx, owner, 'input')
                for k, h in enumerate(hs):
                    p.mem[h] = [flat[2 * k], flat[2 * k + 1], 0, 0]
        for p in self.P:
            self.net.send(p.idx, (p.idx - 1) % 3, 'input-check', [_h([p.mem[h][0] for h in hs])])
        self.net.rounds += 1
        for p in self.P:
            digest = self.net.recv(p.idx, (p.idx + 1) % 3, 'input-check')[0]
            ok = digest == _h([p.mem[h][1] for h in hs])
            TR.scalar(self.stage, p.name, f'{what} 입력 일관성 검사 (s{(p.idx + 1) % 3} 해시 비교)', 'bool', ok)
            if not ok:
                raise SecurityAbort(f'입력 조각 불일치(입력자 {NAMES[owner]})')
        res = self._raw_mul([(('alpha',), ('x', h)) for h in hs], f'{what} MAC 생성 α·v')
        for p in self.P:
            for k, h in enumerate(hs):
                p.mem[h][2], p.mem[h][3] = res[p.idx][k]
        return hs

    # ── 공개 ──
    def open(self, hs, record=True, what=''):
        """비밀값 공개: 참여자 i는 빠진 s_{i+2}를 i+1에게서 값으로, i+2에게서 해시로 받아 비교."""
        for p in self.P:
            self.net.send(p.idx, (p.idx - 1) % 3, 'open', [p.mem[h][1] for h in hs])
            self.net.send(p.idx, (p.idx + 1) % 3, 'open-hash', [_h([p.mem[h][0] for h in hs])])
        self.net.rounds += 1
        views = []
        for p in self.P:
            vals = self.net.recv(p.idx, (p.idx + 1) % 3, 'open')
            digest = self.net.recv(p.idx, (p.idx + 2) % 3, 'open-hash')[0]
            ok = _h(vals) == digest
            view = [(p.mem[h][0] + p.mem[h][1] + v) % MOD for h, v in zip(hs, vals)]
            if TR.on:
                m = (p.idx + 2) % 3
                TR.head(self.stage, p.name, f'공개({what or "내부 검사"}) 수신 s{m} 및 공개값',
                        'Z_2^104 (hex) / int', f'{len(hs)}')
                for k, (v, w) in enumerate(zip(vals, view)):
                    TR.text(f'    [{k:5d}] 수신 s{m}={hx(v)}←{NAMES[(p.idx + 1) % 3]}  공개값={signed(w)}')
                TR.scalar(self.stage, p.name, f'공개({what or "내부 검사"}) 해시 검증 ({NAMES[m]} 해시와 비교)', 'bool', ok)
            if not ok:
                raise SecurityAbort(f'공개 단계 조각 불일치({p.name} 수신)')
            views.append(view)
        if not views[0] == views[1] == views[2]:
            raise SecurityAbort('참여자별 공개값 불일치')
        if record:
            for p in self.P:
                p.opened.extend(zip(hs, views[p.idx]))
            if what:
                self.public_log.append({'what': what, 'count': len(hs)})
        return views[0]

    # ── 공동 동전 ──
    def _coin(self, what):
        """공개 난수: 각자 r_i를 해시로 약속(commit)한 뒤 공개, seed = SHA256(r0‖r1‖r2)."""
        rs = [secrets.token_bytes(16) for _ in self.P]
        for i in range(3):
            for j in range(3):
                if i != j:
                    self.net.send(i, j, 'commit', hashlib.sha256(rs[i]).digest())
        self.net.rounds += 1
        for i in range(3):
            for j in range(3):
                if i != j:
                    self.net.send(i, j, 'reveal', rs[i])
        self.net.rounds += 1
        for j in range(3):
            for i in range(3):
                if i != j:
                    c = self.net.recv(j, i, 'commit'); r = self.net.recv(j, i, 'reveal')
                    if hashlib.sha256(r).digest() != c:
                        raise SecurityAbort('공동 난수 약속 위반')
        seed = hashlib.sha256(b''.join(rs)).digest()
        if TR.on:
            for p, r in zip(self.P, rs):
                TR.scalar(self.stage, p.name, f'{what} 공동난수 r (약속 SHA256={hashlib.sha256(r).hexdigest()})',
                          'bytes[16] (hex)', r.hex())
            TR.scalar(self.stage, '공개', f'{what} 공동난수 seed', 'bytes[32] (hex)', seed.hex())
        return seed

    def _zero_check(self, sig, what):
        h = self._handle()
        for p in self.P:
            p.mem[h] = [sig[p.idx][0], sig[p.idx][1], 0, 0]
            if TR.on:
                i, j = p.idx, (p.idx + 1) % 3
                TR.vector(self.stage, p.name, f'{what} σ 조각', 'Z_2^104 (hex)',
                          [f'σ{i}={hx(sig[p.idx][0])}', f'σ{j}={hx(sig[p.idx][1])}'])
        sigma = self.open([h], record=False, what=f'{what} σ')[0]
        TR.scalar(self.stage, '공개', f'{what} σ (0이어야 통과)', 'int', signed(sigma))
        if sigma != 0:
            raise SecurityAbort(f'MAC 검사 실패: {what}')

    def mac_check(self):
        """공개된 값 v_j 전부에 대해 Σ χ_j·(m_j − α·v_j) = 0 확인 (χ_j: 공동 난수, < 2^40).
        [단순화] MP-SPDZ SY의 2^k 링 전용 세부(α 범위 등)는 생략."""
        entries = list(self.P[0].opened)
        if not entries:
            return
        seed = self._coin('MAC 검사')
        chis = [_prf(seed, f'chi|{k}') % (1 << S_BITS) for k in range(len(entries))]
        TR.vector(self.stage, '공개', 'MAC 검사 계수 χ (공개값 순서대로)', 'int (<2^40)', chis)
        sig = {}
        for p in self.P:
            if [h for h, _ in p.opened] != [h for h, _ in entries]:
                raise SecurityAbort('공개 기록 불일치')
            s0 = s1 = 0
            for chi, (h, v) in zip(chis, p.opened):
                _, _, m0, m1 = p.mem[h]
                s0 += chi * (m0 - p.alpha[0] * v)
                s1 += chi * (m1 - p.alpha[1] * v)
            sig[p.idx] = (s0 % MOD, s1 % MOD)
        self._zero_check(sig, f'MAC 검사(공개값 {len(entries)}개)')
        for p in self.P:
            p.opened.clear()
        self.public_log.append({'what': 'MAC 검사 합 σ (=0)', 'count': 1})

    def check_stored(self, hs):
        """저장된 등록 조각 검사: Σ χ_j·(m_j − α·x_j) = 0 (α·x_j는 곱셈 1라운드)."""
        ax = self._raw_mul([(('alpha',), ('x', h)) for h in hs], '저장 템플릿 검사용 α·x')
        seed = self._coin('저장 템플릿 검사')
        chis = [_prf(seed, f'stored|{k}') % (1 << S_BITS) for k in range(len(hs))]
        TR.vector(self.stage, '공개', '저장 템플릿 검사 계수 χ', 'int (<2^40)', chis)
        sig = {}
        for p in self.P:
            s0 = s1 = 0
            for chi, h, (a0, a1) in zip(chis, hs, ax[p.idx]):
                _, _, m0, m1 = p.mem[h]
                s0 += chi * (m0 - a0); s1 += chi * (m1 - a1)
            sig[p.idx] = (s0 % MOD, s1 % MOD)
        self._zero_check(sig, '저장된 등록 템플릿 MAC 검사')
        self.public_log.append({'what': '등록 템플릿 MAC 검사 합 (=0)', 'count': 1})

    # ── 회로 ──
    def input_bits(self, per_party_bits, what):
        """A·B·C가 각자 비트를 입력하고 [b·(b−1)]=0 공개로 0/1 여부 검사."""
        hs = [self.input(i, bits, f'{what}(입력자 {NAMES[i]})') for i, bits in enumerate(per_party_bits)]
        for i, group in enumerate(hs):
            self.dump(f'{what}: 참여자 {NAMES[i]}의 입력', group)
        flat = [h for group in hs for h in group]
        minus1 = [self.lin([(1, h)], -1) for h in flat]
        checks = self.open(self.mul(flat, minus1, f'{what} 비트 검사 b·(b−1)'),
                           what=f'{what} 비트 검사 b(b−1) (=0)')
        if any(checks):
            raise SecurityAbort(f'{what}: 0/1이 아닌 입력')
        return hs

    def xor(self, xs, ys, what='XOR'):
        """산술 XOR: x ⊕ y = x + y − 2xy."""
        prods = self.mul(xs, ys, f'{what} 곱 x·y')
        return [self.lin([(1, a), (1, b), (-2, c)]) for a, b, c in zip(xs, ys, prods)]

    def template_from_xor_shares(self, hA, hB, hC, name):
        """A ⊕ B ⊕ C → 템플릿 비트 → ±1 (0→−1, 1→+1)."""
        ab = self.xor(hA, hB, f'{name} A⊕B')
        self.dump(f'{name} A⊕B (0/1)', ab); self.debug(f'{name} A⊕B (0/1)', ab)
        bits = self.xor(ab, hC, f'{name} (A⊕B)⊕C')
        self.dump(f'{name} 템플릿 비트 A⊕B⊕C (0/1)', bits); self.debug(f'{name} 템플릿 비트 (0/1)', bits)
        pm = [self.lin([(2, b)], -1) for b in bits]
        self.dump(f'{name} ±1 값 (2·bit−1)', pm); self.debug(f'{name} ±1 값', pm)
        return pm

    def greater_equal_zero(self, a):
        """[a ≥ 0] 비밀 비교 (a ∈ [−2^9, 2^9)).
        b = a + 2^9, 마스크 r = Σ 2^i·r_i + 2^10·R, c = b + r 공개(통계적 은닉),
        bit9(b) = c_9 ⊕ r_9 ⊕ [c mod 2^9 < r mod 2^9].
        [단순화] MP-SPDZ의 edaBit·64비트 비교 대신 값 범위를 이용한 10비트 비교."""
        b = self.lin([(1, a)], 1 << (CMP_BITS - 1))
        self.dump('비교 b = a + 2^9', [b]); self.debug('비교 b = a + 2^9', [b])
        rand_bits = [[secrets.randbits(1) for _ in range(CMP_BITS)] for _ in self.P]
        for p, bits in zip(self.P, rand_bits):
            TR.vector(self.stage, p.name, '비교 마스크용 자기 무작위 비트', 'bit', bits)
        hA, hB, hC = self.input_bits(rand_bits, '비교 마스크 비트')
        r_bits = self.xor(self.xor(hA, hB, '마스크 A⊕B'), hC, '마스크 (A⊕B)⊕C')
        self.dump('비교 마스크 비트 r_i', r_bits); self.debug('비교 마스크 비트 r_i', r_bits)
        high_vals = [secrets.randbelow(1 << CMP_MASK_BITS) for _ in range(3)]
        for p, v in zip(self.P, high_vals):
            TR.scalar(self.stage, p.name, '비교 마스크 상위부 자기 난수 (<2^40)', 'int', v)
        highs = [self.input(i, [high_vals[i]], f'마스크 상위부(입력자 {NAMES[i]})')[0] for i in range(3)]
        terms = [(1 << i, h) for i, h in enumerate(r_bits)] + [(1 << CMP_BITS, h) for h in highs]
        r_all = self.lin(terms)
        self.debug('비교 마스크 r 전체', [r_all])
        masked = self.lin([(1, b), (1, r_all)])
        self.dump('비교 c = b + r', [masked])
        c = self.open([masked], what='비교용 마스크 값 c = b + r (통계적 은닉)')[0]
        TR.scalar(self.stage, '공개', '비교용 마스크 값 c', 'int', c)
        TR.vector(self.stage, '공개', 'c의 하위 비트 c_0..c_9', 'bit', [(c >> i) & 1 for i in range(CMP_BITS)])
        lt = self.const(0)
        for i in range(CMP_BITS - 1):
            ci = (c >> i) & 1
            prod = self.mul([r_bits[i]], [lt], f'비교 borrow 단계 {i}: r_{i}·lt')[0]
            lt = self.lin([(1, lt), (1, r_bits[i]), (-1, prod)]) if ci == 0 else prod
            self.dump(f'비교 borrow 누적 lt (비트 0..{i})', [lt]); self.debug(f'비교 borrow 누적 lt (비트 0..{i})', [lt])
        x = self.xor([r_bits[CMP_BITS - 1]], [lt], '비교 r_9 ⊕ borrow')[0]
        top = (c >> (CMP_BITS - 1)) & 1
        acc = x if top == 0 else self.lin([(-1, x)], 1)
        self.dump('비교 결과 accepted = c_9 ⊕ r_9 ⊕ borrow', [acc])
        self.debug('비교 결과 accepted', [acc])
        return acc


# ════════════════════════════════════════════════════════════════════════
# 6. 저장 (실행 데이터)
# ════════════════════════════════════════════════════════════════════════
def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.part')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)


def _party_dir(i):
    return DATA_DIR / f'party_{NAMES[i]}'


def setup_parties(net):
    """참여자 j가 seed_j를 만들어 j−1에게 전송 → 참여자 i는 seed_i, seed_{i+1} 보유."""
    own = [secrets.token_bytes(32) for _ in range(3)]
    for j in range(3):
        net.send(j, (j - 1) % 3, 'seed', own[j])
    net.rounds += 1
    return [Party(i, {i: own[i], (i + 1) % 3: net.recv(i, (i + 1) % 3, 'seed')}) for i in range(3)]


def load_parties():
    parties = []
    for i in range(3):
        data = json.loads((_party_dir(i) / 'keys.json').read_text(encoding='utf-8'))
        parties.append(Party(i, {int(j): bytes.fromhex(s) for j, s in data['seeds'].items()}))
    return parties


def _session_id():
    return time.strftime('%Y%m%dT%H%M%S') + '-' + secrets.token_hex(4)


def _save_logs(session, mode, shares, engine, net, extra):
    """일반 모드 전용 기록(결과 JSON, 입력 조각 사본). 연구 모드에서는 만들지 않습니다."""
    if TR.on:
        return
    for i, bits in enumerate(shares):
        path = _party_dir(i) / 'inputs' / f'{session}.txt'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(map(str, bits)) + '\n', encoding='ascii')
    _write_json(DATA_DIR / 'results' / f'{session}.json',
                {'session': session, 'mode': mode, 'public_values': engine.public_log,
                 'bytes_sent': {NAMES[i]: b for i, b in enumerate(net.bytes_sent)},
                 'messages': net.messages, 'rounds': net.rounds, **extra})


def _print_traffic(stage, net):
    TR.vector(stage, '공개', '참여자별 송신 바이트 (A, B, C)', 'int', net.bytes_sent)
    TR.scalar(stage, '공개', '메시지 수 / 라운드 수', 'int', f'{net.messages} / {net.rounds}')


def _source_sha(args, stem):
    """등록 벡터 파일의 SHA-256. 자동 실행에서 '같은 파일이면 재등록 생략' 판단용."""
    try:
        return hashlib.sha256(vector_file(args, stem).read_bytes()).hexdigest()
    except OSError:
        return None


# ════════════════════════════════════════════════════════════════════════
# 7. 등록 (EYE_ENROLL)
# ════════════════════════════════════════════════════════════════════════
def enroll(args):
    """등록: INT8 벡터 → 새 키로 캔슬러블 변환 → A/B/C 분산 → MPC(검사·±1 변환·MAC) → 조각 저장."""
    TR.rid = ID_ENROLL
    client = DATA_DIR / 'client'
    if (client / 'enrollment.json').exists() and not args.reissue:
        raise RuntimeError('이미 등록되어 있습니다. 새 키로 재발급하려면 --reissue 를 붙이세요.')
    session = _session_id()
    TR.status('0', f'등록 시작 (세션 {session})' + (' — 연구용 전체 출력 모드: 비밀정보까지 공개됨' if TR.on else ''))

    vector, ai_model = get_vector(args, ID_ENROLL, '1')
    TR.status('1', '특징 벡터 입력 완료 (128-D INT8)' + (' + AI metadata 확인' if ai_model else ''))
    gate(['transform'])
    key = secrets.token_bytes(32)
    transform_id = hashlib.sha256(b'iris-cancel-v1/id' + key).hexdigest()[:32]
    template = cancelable_transform(vector, key, '2')
    TR.status('2', f'캔슬러블 변환 완료 (템플릿 1의 개수 {sum(template)})')
    gate(['share'])
    shares = xor_split(template, '3')
    TR.status('3', 'XOR 비밀분산 완료 → A/B/C 조각')
    gate(['A', 'B', 'C'])                      # 참여자 A·B·C 창 동시에

    net = Network()
    parties = setup_parties(net)
    eng = SYEngine(parties, net, session)
    eng.stage = '4-1'
    eng.dump_keys('4-1')
    TR.status('4-1', '참여자 준비 (PRF 시드 교환, MAC 키 조각 유도)')
    eng.stage = '4-2'
    hA, hB, hC = eng.input_bits(shares, '등록 조각')
    TR.status('4-2', 'A/B/C 입력·MAC 생성·비트 검사 완료')
    eng.stage = '4-3'
    reg = eng.template_from_xor_shares(hA, hB, hC, '등록 템플릿')
    TR.status('4-3', 'MPC 안에서 A⊕B⊕C → ±1 변환 완료')
    eng.stage = '4-4'
    eng.mac_check()
    TR.status('4-4', 'MAC 검사 통과')

    # 저장 (각 참여자는 자기 조각만). --reissue면 이전 등록을 옮겨 보관(삭제 안 함).
    if (client / 'enrollment.json').exists():
        revoked = DATA_DIR / ('revoked_' + time.strftime('%Y%m%dT%H%M%S'))
        revoked.mkdir(parents=True)
        for name in ['client'] + [f'party_{n}' for n in NAMES]:
            if (DATA_DIR / name).exists():
                shutil.move(str(DATA_DIR / name), str(revoked / name))
        log(f'[재발급] 이전 등록을 {revoked.name} 로 옮겼습니다.')
    for p in parties:
        _write_json(_party_dir(p.idx) / 'keys.json',
                    {'party': p.name, 'seeds': {str(j): s.hex() for j, s in p.seeds.items()}})
        _write_json(_party_dir(p.idx) / 'enrollment.json',
                    {'party': p.name, 'enrollment_id': session, 'transform_id': transform_id,
                     'shares': [[format(v, 'x') for v in p.mem[h]] for h in reg]})
    client.mkdir(parents=True, exist_ok=True)
    (client / 'transform.key').write_bytes(key)
    save_vector_bin(client / 'reference_int8.bin', ID_ENROLL, vector)   # 양자화 결과 → 바이너리
    _write_json(client / 'enrollment.json', {'enrollment_id': session, 'transform_id': transform_id,
                                             'created': time.strftime('%Y-%m-%d %H:%M:%S'),
                                             'source_sha256': _source_sha(args, ID_ENROLL),
                                             'ai_model': ai_model})
    _save_logs(session, 'enroll', shares, eng, net, {'decision': 'ENROLLED', 'transform_id': transform_id})
    _print_traffic('5', net)
    TR.status('5', f'등록 완료 — 각 참여자 등록 조각 저장 (통신 {sum(net.bytes_sent):,} 바이트, {net.rounds} 라운드)')
    gate(['final'])
    log('최종: ENROLLED (등록 완료)')
    return 0


# ════════════════════════════════════════════════════════════════════════
# 8. 인증 (EYE_AUTHENTICATION)
# ════════════════════════════════════════════════════════════════════════
def authenticate(args):
    """인증: INT8 벡터 → 같은 키로 변환 → 새 A/B/C → 저장 조각 검사 → 곱·내적·비교 → 판정 공개."""
    TR.rid = ID_AUTH
    client = DATA_DIR / 'client'
    if not (client / 'enrollment.json').exists():
        raise RuntimeError('등록 정보가 없습니다. 먼저 enroll 을 실행하세요.')
    meta = json.loads((client / 'enrollment.json').read_text(encoding='utf-8'))
    key = (client / 'transform.key').read_bytes()
    if hashlib.sha256(b'iris-cancel-v1/id' + key).hexdigest()[:32] != meta['transform_id']:
        raise RuntimeError('변환 키와 등록 버전이 다릅니다.')
    session = _session_id()
    TR.status('0', f'인증 시작 (세션 {session}, 등록 {meta["enrollment_id"]})'
              + (' — 연구용 전체 출력 모드: 비밀정보까지 공개됨' if TR.on else ''))

    # 1. 원본 INT8: 인증 벡터 + (연구용) 등록 때 저장한 등록 INT8
    vector, ai_probe = get_vector(args, ID_AUTH, '1')
    compat = compare_ai_identity(meta.get('ai_model'), ai_probe)      # 다르면 여기서 거부
    log(f'[{ID_AUTH}] {compat}', 'input')
    policy = match_policy(meta.get('ai_model') or ai_probe, getattr(args, 'far', None))
    threshold_dot = 2 * policy['min_matches'] - N_BITS
    log(f'[{ID_AUTH}] 판정 기준: {policy["source"]}', 'final')
    if policy.get('partial_evaluation'):
        log('    주의: AI 임계값이 일부 피험자만 평가한 결과(partial_evaluation)입니다.', 'final')
    ref_bin, ref_old = client / 'reference_int8.bin', client / 'reference.int8.json'
    reference = (verify_vector_files(ref_bin) if ref_bin.exists() else
                 json.loads(ref_old.read_text(encoding='utf-8')) if ref_old.exists() else None)
    if TR.on:
        TR.rid = ID_ENROLL
        if reference is not None:
            TR.vector('1', '클라이언트', 'int8_vector (등록 때 저장한 원본 128차원 INT8)', 'int8', reference)
        else:
            TR.text('    (미지원: 이 등록은 등록 INT8을 저장하지 않은 이전 버전이라 출력할 수 없음)', 'input')
        TR.rid = ID_AUTH
    TR.status('1', '특징 벡터 입력 완료')
    gate(['transform'])

    template = cancelable_transform(vector, key, '2')
    ref_template = None
    if TR.on and reference is not None:
        TR.rid = ID_ENROLL
        ref_template = cancelable_transform(reference, key, '2')   # 클라이언트가 같은 키로 재계산
        TR.rid = ID_AUTH
    TR.status('2', '캔슬러블 변환 완료 (등록과 같은 키)')
    gate(['share'])
    shares = xor_split(template, '3')
    TR.status('3', 'XOR 비밀분산 완료 → 새 A/B/C 조각')
    gate(['A', 'B', 'C'])                      # 참여자 A·B·C 창 동시에

    net = Network()
    parties = load_parties()
    eng = SYEngine(parties, net, session)
    eng.stage = '4-1'
    eng.dump_keys('4-1')
    reg = [eng._handle() for _ in range(N_BITS)]
    for p in parties:
        data = json.loads((_party_dir(p.idx) / 'enrollment.json').read_text(encoding='utf-8'))
        if data['enrollment_id'] != meta['enrollment_id'] or data['transform_id'] != meta['transform_id']:
            raise SecurityAbort(f'{p.name}: 등록 버전 불일치')
        for h, comp in zip(reg, data['shares']):
            p.mem[h] = [int(v, 16) for v in comp]
    eng.dump('저장된 등록 템플릿 ±1', reg)
    eng.check_stored(reg)
    TR.status('4-1', '저장된 등록 조각 로드 및 MAC 검사 통과')

    eng.stage = '4-2'
    hA, hB, hC = eng.input_bits(shares, '인증 조각')
    TR.status('4-2', 'A/B/C 입력·MAC 생성·비트 검사 완료')
    eng.stage = '4-3'
    probe = eng.template_from_xor_shares(hA, hB, hC, '인증 템플릿')
    TR.status('4-3', 'MPC 안에서 A⊕B⊕C → ±1 변환 완료')

    eng.stage = '5-1'
    products = eng.mul(reg, probe, '매칭 곱 등록×인증')
    eng.dump('곱셈 결과 등록(±1)×인증(±1)', products)
    dot = eng.lin([(1, h) for h in products])
    eng.dump('내적 Σ곱', [dot])
    a = eng.lin([(1, dot)], -threshold_dot)
    eng.dump(f'a = 내적 − {threshold_dot}', [a])
    if TR.on:
        reg_v = eng.debug('등록 템플릿 ±1', reg)
        probe_v = eng.debug('인증 템플릿 ±1', probe)
        prod_v = eng.debug('곱셈 결과', products)
        dot_v = eng.debug('내적', [dot])[0]
        TR.head('5-1', '디버그', '원소별 비교', '표', f'{N_BITS}', DEBUG)
        TR.text('    [ i ] 등록비트(클라이언트) 인증비트(클라이언트) | 등록±1 인증±1 곱 누적합 일치')
        run = 0
        for i in range(N_BITS):
            run += prod_v[i]
            rb = ref_template[i] if ref_template else '-'
            TR.text(f'    [{i:5d}] {rb} {template[i]} | {reg_v[i]:+d} {probe_v[i]:+d} {prod_v[i]:+d} {run:+d} '
                    f'{"O" if prod_v[i] == 1 else "X"}')
        TR.scalar('5-1', '디버그', '합산 점수(내적) / 일치 비트 수', 'int',
                  f'내적={dot_v}, 일치={(dot_v + N_BITS) // 2}/{N_BITS}', DEBUG)
        TR.scalar('5-1', '공개', '임계값', 'int', f'내적 ≥ {threshold_dot}  (일치 ≥ {policy["min_matches"]}/{N_BITS})')
        TR.scalar('5-1', '공개', '임계값 출처', 'json', json.dumps(policy, ensure_ascii=False))
    TR.status('5-1', '128개 곱·내적 계산 완료 (비밀 상태)')

    eng.stage = '5-2'
    accepted = eng.greater_equal_zero(a)
    TR.status('5-2', f'비밀 비교 [내적 ≥ {threshold_dot}] 완료 (조각 복원 없음)')
    eng.stage = '5-3'
    decision_bit = eng.open([accepted], what='최종 판정 비트')[0]
    eng.mac_check()
    if decision_bit not in (0, 1):
        raise SecurityAbort('판정 비트가 0/1이 아님')
    TR.scalar('5-3', '공개', 'MPC 공개 판정 비트 (실제 판정에 사용)', 'bit', decision_bit)
    _save_logs(session, 'authenticate', shares, eng, net,
               {'decision': 'PASS' if decision_bit else 'FAIL', 'decision_bit': decision_bit,
                'enrollment_id': meta['enrollment_id']})
    _print_traffic('6', net)
    TR.status('6', f'판정 공개 및 MAC 검사 통과 (통신 {sum(net.bytes_sent):,} 바이트, {net.rounds} 라운드)')
    gate(['final'])
    log(f'최종: {"PASS (승인)" if decision_bit else "FAIL (거부)"}  — MPC에서 계산·공개된 판정 비트 {decision_bit}')
    return 0 if decision_bit == 1 else 1


# ════════════════════════════════════════════════════════════════════════
# 9. 자체 검사 (파일 저장 없음)
# ════════════════════════════════════════════════════════════════════════
def selftest():
    """1) 비교 회로 전 구간  2) 일치 수 경계  3) 곱셈 오류 주입 탐지."""
    ok = True

    def fresh(tag):
        net = Network()
        return SYEngine(setup_parties(net), net, 'selftest-' + tag)

    bad = 0
    for dot in range(-N_BITS, N_BITS + 1, 2):
        eng = fresh(f'cmp{dot}')
        h = eng.input(0, [dot % MOD])[0]
        bit = eng.open([eng.greater_equal_zero(eng.lin([(1, h)], -THRESHOLD_DOT))])[0]
        eng.mac_check()
        bad += bit != int(dot >= THRESHOLD_DOT)
    ok &= bad == 0
    log(f'  비교 회로: 내적 −128~128 전체 129개 중 오류 {bad}개')
    for matches in [128, 97, 96, 95, 64]:
        t1 = [secrets.randbits(1) for _ in range(N_BITS)]
        flip = set(secrets.SystemRandom().sample(range(N_BITS), N_BITS - matches))
        t2 = [b ^ (i in flip) for i, b in enumerate(t1)]
        eng = fresh(f'match{matches}')
        r = eng.template_from_xor_shares(*eng.input_bits(xor_split(t1), 'r'), 'r')
        q = eng.template_from_xor_shares(*eng.input_bits(xor_split(t2), 'q'), 'q')
        dot = eng.lin([(1, h) for h in eng.mul(r, q)])
        bit = eng.open([eng.greater_equal_zero(eng.lin([(1, dot)], -THRESHOLD_DOT))])[0]
        eng.mac_check()
        good = bit == int(matches >= MIN_MATCHES)
        ok &= good
        log(f'  일치 {matches:3d}/128 → {"PASS" if bit else "FAIL"}  {"OK" if good else "오류"}')
    eng = fresh('tamper')
    h = eng.input(0, [5, 7])
    eng.tamper = (1, f'{eng.session}|mul|{eng._op + 1}')
    z = eng.mul([h[0]], [h[1]])
    eng.tamper = None
    eng.open(z)
    try:
        eng.mac_check()
        log('  부정행위 탐지 실패'); ok = False
    except SecurityAbort as e:
        log(f'  참여자 B 곱셈 오류 주입 → 탐지됨: {e}  OK')
    log('자체 검사 ' + ('모두 통과' if ok else '실패'))
    return 0 if ok else 1


# ════════════════════════════════════════════════════════════════════════
# 10. main()
# ════════════════════════════════════════════════════════════════════════
def main(argv=None):
    """등록·인증·자체검사 실행과 세 참여자 실행·결과 수집을 모두 관리.
    반환: 0 = PASS/등록 완료/검사 통과, 1 = FAIL, 2 = 오류·부정행위 탐지(판정 없음)."""
    global HUB
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ['--viewer']:                       # 파트별 출력 창 프로세스
        return run_viewer(argv[1] if len(argv) > 1 else 'Iris MPC',
                          int(argv[2]) if len(argv) > 2 and argv[2].isdigit() else 0)
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    if not argv:                                       # 더블클릭·인자 없음 → 전체 자동 실행
        return auto_run()
    parser = argparse.ArgumentParser(description='홍채 캔슬러블 템플릿 + 3자 SY/SPDZ-wise 모방 매칭')
    parser.add_argument('mode', choices=['enroll', 'auth', 'selftest', 'tobin', 'tojson'])
    parser.add_argument('file', nargs='?', type=Path, help='tobin: 정수 128개 JSON / tojson: 벡터 .bin')
    parser.add_argument('--id', default=None, help='tobin 시 기록할 ID (기본: 파일 이름)')
    parser.add_argument('--far', default=None, help='AI_THRESHOLDS.json 의 FAR 기준 선택 (예: 0.01). 기본: 가장 엄격한 값')
    parser.add_argument('--vector', type=Path, help='EYE_ENROLL.bin / EYE_AUTHENTICATION.bin 대신 쓸 벡터 파일(.bin 또는 .json)')
    parser.add_argument('--research', action='store_true',
                        help='연구용 전체 과정 출력(키·조각·복원값까지 공개, 콘솔 전용)')
    parser.add_argument('--reissue', action='store_true', help='새 키로 재등록(이전 등록은 보관)')
    parser.add_argument('--windows', action='store_true',
                        help='연구용 전체 출력을 파트별 CMD 창으로 분리, 파트마다 next 입력으로 진행')
    args = parser.parse_args(argv)
    TR.on = args.research or args.windows
    TR.start = TR.last = time.perf_counter()
    if args.mode == 'selftest':
        TR.on = False
        return selftest()
    if args.mode in ('tobin', 'tojson'):
        TR.on = False
        if not args.file:
            log('변환할 파일을 지정하세요. 예) python main.py tobin EYE_ENROLL.json')
            return 2
        try:
            if args.mode == 'tobin':
                json_to_bin(args.file, args.id or args.file.stem)
            else:
                verify_vector_files(args.file)
            return 0
        except (OSError, ValueError, RuntimeError, struct.error) as e:
            log(f'[오류] {e}')
            return 2
    if args.windows:
        code, status = run_phase(args.mode, args)
    else:
        code, status = run_plain(args)
    return code


def run_plain(args):
    """창 없이(일반·--research) 한 단계 실행."""
    try:
        code = enroll(args) if args.mode == 'enroll' else authenticate(args)
        return code, 'ok'
    except SecurityAbort as e:
        log(f'[중단] 부정행위 또는 데이터 손상 탐지: {e}  → 판정하지 않음')
    except (OSError, ValueError, RuntimeError, KeyError) as e:
        log(f'[오류] {e}')
    return 2, 'error'


def run_phase(mode, args):
    """창 모드로 한 단계(등록 또는 인증)를 실행. 입력 창부터 열고, 파트 경계마다 next 입력.
    반환: (코드, 처리 상태 문자열)."""
    global HUB
    rid = ID_ENROLL if mode == 'enroll' else ID_AUTH
    HUB = WindowHub(rid)
    TR.start = TR.last = time.perf_counter()
    print(f'\n[{rid}] 「입력 및 특징 벡터」 창을 엽니다.', flush=True)
    HUB.open(['input'])
    code, status = 2, '오류: 처리 중단'
    try:
        code = enroll(args) if mode == 'enroll' else authenticate(args)
        status = ('정상 완료: ENROLLED (등록 완료)' if mode == 'enroll' else
                  '정상 완료: ' + ('PASS (승인)' if code == 0 else 'FAIL (거부)'))
    except SecurityAbort as e:
        status = f'중단: 부정행위 또는 데이터 손상 탐지 — {e} (판정하지 않음)'
        log('[' + status + ']')
    except Exception as e:
        status = f'오류: {type(e).__name__}: {e}'
        log('[' + status + ']')
    finally:
        HUB.finish(status)
        HUB = None
        print(f'[{rid}] 처리 상태: {status}', flush=True)
    return code, status


def auto_run():
    """인자 없이 실행(더블클릭): 등록(필요 시) → 인증을 파트별 창으로 한 단계씩(next) 진행.
    필요한 파일: main.py 옆의 EYE_ENROLL.bin, EYE_AUTHENTICATION.bin (또는 같은 이름의 .json, 자동 변환)."""
    try:
        if os.name == 'nt':
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW('Iris MPC 실행 창 | EYE_ENROLL → EYE_AUTHENTICATION (next 입력)')
    except Exception:
        pass

    TR.on = True
    print('Iris MPC 자동 실행 (연구용 전체 출력 — 비밀정보까지 공개됨)\n'
          '파트가 끝날 때마다 이 창에서 next 를 입력하면 다음 파트 창이 열립니다.', flush=True)
    args = argparse.Namespace(vector=None, research=True, windows=True, reissue=False, far=None)
    code, results = 2, []
    meta_path = DATA_DIR / 'client' / 'enrollment.json'
    try:
        meta = json.loads(meta_path.read_text(encoding='utf-8')) if meta_path.exists() else None
    except (OSError, ValueError):
        meta = None
    photo_sha = _source_sha(args, ID_ENROLL)
    enroll_ok = True
    # 1) 등록: 같은 벡터 파일로 이미 등록돼 있으면 생략, 아니면 (재)등록
    if meta and photo_sha and meta.get('source_sha256') == photo_sha:
        print(f'\n[{ID_ENROLL}] 같은 벡터 파일로 이미 등록되어 있어 등록 단계를 생략합니다 (등록 {meta["enrollment_id"]}).',
              flush=True)
        results.append('등록: 기존 등록 사용')
    else:
        args.reissue = meta is not None
        ecode, estatus = run_phase('enroll', args)
        enroll_ok = estatus.startswith('정상 완료')
        results.append('등록: ' + (('ENROLLED' + (' (벡터 파일 변경 → 새 키로 재등록)' if args.reissue else ''))
                                  if enroll_ok else estatus))
        if enroll_ok:
            wait_for_word('next', f'\n▶ 등록 단계 완료. 인증({ID_AUTH}) 단계로 진행하려면 next를 입력하세요.')
    # 2) 인증
    if enroll_ok:
        code, astatus = run_phase('authenticate', args)
        results.append('인증: ' + (('PASS (승인)' if code == 0 else 'FAIL (거부)')
                                  if astatus.startswith('정상 완료') else astatus))
    final = ' / '.join(results)
    wait_for_word('exit', f'\n──────────────────────────────\n처리 상태: {final}\n종료하려면 exit를 입력하세요.')
    return code


if __name__ == '__main__':
    raise SystemExit(main())
