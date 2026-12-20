"""B4_A_FP32_NATIVE: local Wi-Fi preview + SHOT application (FP32 model, 128 x FP32 vector).

On SHOT the ESP32-S3 does everything that decides the vector: it decodes its own
captured JPEG, finds the iris, unwraps it to the 512x64 Rubber Sheet and runs the
model on that sheet. The PC never sends model pixels; it displays, verifies and
saves what the board reports. The preview overlay is a PC-side aiming guide only.
"""
import argparse
import io
import base64
from collections import OrderedDict
from datetime import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import struct
import threading
import time
from urllib.parse import urlparse
import webbrowser
import zlib

ROOT = Path(__file__).resolve().parents[1]
# FP32 weights embedded in the firmware; their SHA-256 is the board's model_sha256.
# --model picks the variant the board was built with (IRIS_MODEL, default C since 2026-12-02).
MODEL_FILES = {'A': ROOT/'models/iris_fp32_weights.bin', 'C': ROOT/'models/b4_c/iris_fp32_weights.bin',
               'C2': ROOT/'models/b4_c2/iris_fp32_weights.bin'}   # C trained further (2026-12-03)
MODEL_FILE = MODEL_FILES['C']
from PIL import Image, ImageChops, ImageOps, ImageDraw, ImageStat
from auto_iris import IrisDetector
from rubber_sheet import unwrap
from model_preprocess import INPUT_WIDTH, INPUT_HEIGHT, PIPELINE, normalize_gray8
WIDTH, HEIGHT = 1024, 768
CAPTURE_WIDTH, CAPTURE_HEIGHT = 1024, 768
VIEW_WIDTH, VIEW_HEIGHT = HEIGHT, WIDTH
SHEET_WIDTH, SHEET_HEIGHT = 512, 64
SHEET_BYTES = SHEET_WIDTH * SHEET_HEIGHT
MASK_BYTES = SHEET_BYTES // 8
MIN_SEARCH = 24
DETECTOR_REVISION = 'radial_refine_v2'
# The board (TJpgDec) and the PC (libjpeg) decode the same JPEG with small pixel
# differences, so the PC re-check of the board's Rubber Sheet uses a tolerance.
HOST_CHECK_MEAN_TOLERANCE = 2.0
INPUT_PNG = f'input_{INPUT_WIDTH}x{INPUT_HEIGHT}.png'
MEMORY_LOG = ROOT/'reports/memory_log.txt'
PHASE_NAMES = {'before_model': '모델 로드 전', 'after_model': '모델 로드 후', 'after_inference': '첫 추론(자체 점검) 후',
               'after_pipeline_buffers': '크롭·펼치기 버퍼 확보 후', 'after_crop_selftest': '크롭 자체 점검 후'}


def _b(value):
    """Bytes with KB/MB, for people reading the log in Notepad."""
    if not isinstance(value, int):
        return '—'
    if value >= 1024*1024:
        return f'{value:,} 바이트 ({value/1024/1024:.2f} MB)'
    return f'{value:,} 바이트 ({value/1024:.1f} KB)'


def memory_report_text(memory, session, port):
    """Readable summary of the board's RAM/flash report (from /status)."""
    m = memory
    lines = [f'=== {datetime.now():%Y-%m-%d %H:%M:%S}  보드 연결 · {port} · session {session} ===']
    model_file = MODEL_FILE
    lines += ['[용량 - 플래시에 들어가는 크기]',
              f'  모델 가중치 FP32 (보드 보고) : {_b(m.get("model_bytes"))}',
              f'  모델 가중치 FP32 (PC 파일)   : {_b(model_file.stat().st_size) if model_file.is_file() else "—"}',
              f'  펌웨어 앱 전체 (모델 포함)   : {_b(m.get("app_bytes"))}',
              f'  앱 파티션 크기               : {_b(m.get("partition_bytes"))}']
    if isinstance(m.get('app_bytes'), int) and isinstance(m.get('partition_bytes'), int):
        lines.append(f'  앱 파티션 여유               : {_b(m["partition_bytes"]-m["app_bytes"])}')
    lines += [f'  플래시 칩 전체               : {_b(m.get("flash_bytes"))}',
              '',
              '[모델 RAM - FP32 모델 자체 사용량 (가중치는 플래시에서 바로 읽음)]',
              f'  합계        PSRAM {_b(m.get("model_total_psram"))} / 내부 RAM {_b(m.get("model_total_internal"))} / 플래시 {_b(m.get("model_total_flash"))}',
              f'  중간 계산값 PSRAM {_b(m.get("model_variable_psram"))} / 내부 RAM {_b(m.get("model_variable_internal"))}   (레이어 사이 텐서, 부팅 때 한 번 확보)',
              f'  가중치      PSRAM {_b(m.get("model_parameter_psram"))} / 내부 RAM {_b(m.get("model_parameter_internal"))} / 플래시 {_b(m.get("model_parameter_flash"))}',
              '',
              f'[부팅 단계별 남은 메모리]  PSRAM 전체 {_b(m.get("psram_total"))}, 내부 RAM 전체 {_b(m.get("internal_total"))}']
    phases = m.get('phases') or []
    for p in phases:
        lines.append(f'  {PHASE_NAMES.get(p.get("name"), p.get("name")):<22}: PSRAM 남음 {_b(p.get("psram_free"))}, '
                     f'최대 연속 {_b(p.get("psram_largest"))} / 내부 RAM 남음 {_b(p.get("internal_free"))}')
    by = {p.get('name'): p for p in phases}
    def used(a, b, key):
        if a in by and b in by and isinstance(by[a].get(key), int) and isinstance(by[b].get(key), int):
            return by[a][key] - by[b][key]
    lines += ['',
              '[실측 사용량 - 남은 메모리의 차이]',
              f'  모델 로드로 쓴 PSRAM         : {_b(used("before_model", "after_model", "psram_free"))}',
              f'  모델 로드로 쓴 내부 RAM      : {_b(used("before_model", "after_model", "internal_free"))}',
              f'  크롭·펼치기 버퍼 PSRAM       : {_b(used("after_inference" if "after_inference" in by else "after_model", "after_pipeline_buffers", "psram_free"))}']
    now = m.get('now') or {}
    lines += ['',
              '[지금 (카메라·Wi-Fi 동작 중)]',
              f'  PSRAM 남음 {_b(now.get("psram_free"))}, 부팅 후 최저 {_b(now.get("psram_min_free"))}, 최대 연속 {_b(now.get("psram_largest"))}',
              f'  내부 RAM 남음 {_b(now.get("internal_free"))}, 부팅 후 최저 {_b(now.get("internal_min_free"))}',
              '',
              '[SHOT별 기록]']
    return '\n'.join(lines) + '\n'


def append_memory_log(path, text):
    """Notepad-friendly: UTF-8 with BOM, CRLF line endings, appended."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.replace('\r\n', '\n').replace('\n', '\r\n')
    with open(path, 'ab') as handle:
        if handle.tell() == 0:
            handle.write('\ufeff'.encode('utf-8'))
        handle.write(data.encode('utf-8'))

def infrared_style_jpeg(jpeg):
    """Visible-light display effect only; never used as the model input."""
    with Image.open(io.BytesIO(jpeg)) as image:
        gray = ImageOps.autocontrast(image.transpose(Image.Transpose.ROTATE_90).convert('L'), cutoff=1)
        gray = gray.point([round(255 * (v / 255) ** 0.85) for v in range(256)])
        output = io.BytesIO()
        gray.save(output, format='JPEG', quality=95)
        return output.getvalue()

def png_gray8(width, height, pixels):
    if len(pixels) != width * height:
        raise ValueError('Wrong grayscale image size')
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    raw = b''.join(b'\0' + pixels[y*width:(y+1)*width] for y in range(height))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 0, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')

def iris_cutout_png(image, detection):
    """Presentation-only transparent ellipse from the same captured frame."""
    if not detection.get('detected'):
        return None
    x,y,w,h=detection['roi']
    tile=image.crop((x,y,x+w,y+h)).convert('RGBA')
    mask=Image.new('L',tile.size,0)
    points=[]
    ca,sa=math.cos(detection['angle']),math.sin(detection['angle'])
    for k in range(180):
        t=2*math.pi*k/180
        u,v=detection['rx']*math.cos(t),detection['ry']*math.sin(t)
        points.append((detection['cx']-x+u*ca-v*sa,detection['cy']-y+u*sa+v*ca))
    ImageDraw.Draw(mask).polygon(points,fill=255)
    tile.putalpha(mask)
    output=io.BytesIO()
    tile.save(output,format='PNG')
    return output.getvalue()

def boundary_overlay_png(image, detection):
    """Review aid on the captured frame; never used as training pixels."""
    overlay = image.convert('RGB')
    draw = ImageDraw.Draw(overlay)
    if detection.get('detected'):
        d = detection
        ca, sa = math.cos(d['angle']), math.sin(d['angle'])
        points = []
        for k in range(181):
            t = 2 * math.pi * k / 180
            u, v = d['rx'] * math.cos(t), d['ry'] * math.sin(t)
            points.append((d['cx'] + u * ca - v * sa, d['cy'] + u * sa + v * ca))
        draw.line(points, fill=(0, 255, 120), width=2)
        cx, cy, r = d['cx'], d['cy'], d['pupil_radius']
        draw.ellipse((cx-r, cy-r, cx+r, cy+r), outline=(255, 195, 60), width=2)
    output = io.BytesIO()
    overlay.save(output, format='PNG')
    return output.getvalue()

def validate_roi(roi):
    if not isinstance(roi, list) or len(roi) != 4 or any(type(v) is not int for v in roi):
        raise ValueError('눈 영역 좌표는 정수 4개여야 합니다.')
    x, y, w, h = roi
    if not (w > 0 and h > 0 and x >= 0 and y >= 0 and x + w <= VIEW_WIDTH and y + h <= VIEW_HEIGHT):
        raise ValueError('눈 영역을 768×1024 화면 안에 지정하세요.')
    return roi

def validate_search_roi(roi):
    x, y, w, h = validate_roi(roi)
    if min(w, h) < MIN_SEARCH:
        raise ValueError(f'눈 영역은 가로·세로 {MIN_SEARCH}픽셀 이상이어야 합니다.')
    return roi

def validate_detection(detection):
    """Boundaries reported by the board, in display coordinates."""
    if not isinstance(detection, dict):
        raise RuntimeError('보드가 홍채 경계를 보고하지 않았습니다.')
    values = {}
    for key in ('cx', 'cy', 'pupil_radius', 'rx', 'ry', 'angle', 'confidence'):
        value = detection.get(key)
        if type(value) not in (int, float) or not math.isfinite(value):
            raise RuntimeError('보드의 홍채 경계 값이 올바르지 않습니다.')
        values[key] = float(value)
    roi = detection.get('roi')
    if (not isinstance(roi, list) or len(roi) != 4 or any(type(v) is not int for v in roi)
            or roi[2] <= 0 or roi[3] <= 0 or roi[0] < 0 or roi[1] < 0
            or roi[0] + roi[2] > VIEW_WIDTH or roi[1] + roi[3] > VIEW_HEIGHT):
        raise RuntimeError('보드의 홍채 크롭 영역이 올바르지 않습니다.')
    if not (0 < values['pupil_radius'] < min(values['rx'], values['ry'])):
        raise RuntimeError('보드의 동공·홍채 경계가 올바르지 않습니다.')
    return {'detected': True, **values, 'roi': list(roi)}

def pack_mask(mask):
    """512x64 'L' mask (0/255) -> 1 bit per pixel, row-major, MSB first."""
    return mask.convert('1').tobytes()

def unpack_mask(bits):
    return Image.frombytes('1', (SHEET_WIDTH, SHEET_HEIGHT), bits).convert('L')

def png_bytes(image):
    output = io.BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()

def host_sheet_check(image, detection, strip):
    """Re-create the Rubber Sheet on the PC from the same frame and the board's
    boundaries. Confirms the board unwrapped the captured frame it returned."""
    try:
        host_strip, _ = unwrap(image, detection)
    except ValueError as error:
        return {'consistent': False, 'error': str(error)}
    difference = ImageChops.difference(strip, host_strip)
    mean = ImageStat.Stat(difference).mean[0]
    return {'consistent': mean <= HOST_CHECK_MEAN_TOLERANCE, 'mean_abs_diff': round(mean, 4),
            'max_abs_diff': difference.getextrema()[1], 'mean_tolerance': HOST_CHECK_MEAN_TOLERANCE,
            'method': 'PC unwrap of the same JPEG with the board boundaries; decoders differ slightly'}


class CropDetectionError(ValueError):
    """A retake/selection issue; the board connection is still usable."""


class DemoBoard:
    """Explicit UI test mode. No board access and no AI inference occur here.
    The PC reference (same detector source, tools/rubber_sheet.py and native sheet normalization) stands in for the board pipeline; the vector is a placeholder."""
    demo = True
    port = 'UI TEST'
    selftest = {'status': 'demo'}
    def __init__(self):
        self.session = 100
        self.seq = 0
        self.model_hash = hashlib.sha256(MODEL_FILE.read_bytes()).hexdigest()
        self.calls = 0
        self.captures = 0
        self.detector = IrisDetector()
        self.captured = None
        with Image.open(ROOT/'test_data_v1/selftest/eye_sensor_1024x768.jpg') as source:
            output = io.BytesIO()
            source.resize((WIDTH, HEIGHT)).save(output, format='JPEG', quality=90)
            self.jpeg = output.getvalue()
            output = io.BytesIO()
            source.resize((CAPTURE_WIDTH, CAPTURE_HEIGHT)).save(output, format='JPEG', quality=95)
            self.still_jpeg = output.getvalue()
    def close(self): pass
    def connect(self):
        self.session += 1
        self.captured = None
        return {'session': self.session, 'model_sha256': self.model_hash}
    def preview(self):
        time.sleep(.08)
        self.seq += 1
        return {'session': self.session, 'id': self.seq, 'width': WIDTH, 'height': HEIGHT,
                'jpeg': base64.b64encode(self.jpeg).decode()}
    def capture(self, session, preview_id):
        self.captures += 1
        self.seq += 1
        self.captured = self.seq
        return {'session':session, 'id':self.seq, 'width':CAPTURE_WIDTH, 'height':CAPTURE_HEIGHT, 'focused':None,
                'jpeg':base64.b64encode(self.still_jpeg).decode()}

    def infer(self, session, frame, search_roi):
        if frame != self.captured:
            raise RuntimeError('Board error: STALE_CAPTURE')
        self.captured = None
        self.calls += 1
        time.sleep(.3)
        base = {'session': session, 'id': frame, 'search_roi': list(search_roi), 'decode_us': 0, 'detect_us': 0}
        with Image.open(io.BytesIO(self.still_jpeg)) as source:
            image = source.transpose(Image.Transpose.ROTATE_90).convert('L')
        detection = self.detector.detect(image, search_roi)
        if not detection['detected']:
            return {**base, 'detected': False, 'reason': detection.get('reason', 'uncertain')}
        try:
            strip, mask = unwrap(image, detection)
        except ValueError:
            return {**base, 'detected': False, 'reason': 'invalid_geometry'}
        mask_bits = pack_mask(mask)
        return {**base, 'detected': True,
                'detection': {key: detection[key] for key in ('cx', 'cy', 'pupil_radius', 'rx', 'ry', 'angle', 'confidence', 'roi')},
                'valid_pixels': sum(bin(byte).count('1') for byte in mask_bits),
                'unwrap_us': 0, 'preprocess_us': 0, 'inference_us': 0, 'psram_free': 0,
                'model_input_source': 'rubber_sheet', 'stage': 'pc_reference_demo', 'crop_revision': DETECTOR_REVISION,
                'embedding_dtype': 'float32', 'embedding': [0.0]*128,
                'sheet_gray8': base64.b64encode(strip.tobytes()).decode(),
                'mask_bits': base64.b64encode(mask_bits).decode()}

class LiveApp:
    def __init__(self, board, shots_dir=None, memory_log=None):
        self.board = board
        self.memory_log = memory_log or MEMORY_LOG
        self.lock = threading.RLock()
        self.ready = False
        self.connecting = False
        self.error = ''
        self.frames = OrderedDict()
        self.shots_dir = shots_dir or ROOT/'reports/shots'
        self.count = 0
        self.detector = IrisDetector()

    def status(self):
        return {'ready': self.ready, 'connecting': self.connecting, 'error': self.error,
                'port': self.board.port, 'demo': self.board.demo, 'shots': self.count,
                'board_selftest': getattr(self.board, 'selftest', {}),
                'preview_guide': not self.detector.error}

    def connect(self):
        with self.lock:
            self.ready = False
            self.connecting = True
            self.frames.clear()
            try:
                status = self.board.connect()
                self.ready = True
                self.error = ''
                memory = getattr(self.board, 'memory', None)
                if isinstance(memory, dict):
                    try:
                        append_memory_log(self.memory_log, memory_report_text(memory, status.get('session'), self.board.port))
                    except OSError as error:
                        print('메모리 기록 저장 실패:', error, flush=True)
            except Exception as error:
                self.error = str(error)
                self.board.close()
            finally:
                self.connecting = False
            return self.status()

    def require_ready(self):
        if not self.ready:
            raise RuntimeError('먼저 보드를 연결하세요. ' + self.error)

    def fail(self, error):
        self.error = str(error)
        self.ready = False
        self.frames.clear()
        self.board.close()

    def preview(self, roi=None):
        """Newest preview frame. The overlay is a PC-side aiming guide; it never
        reaches the board and is not used for the vector."""
        search_roi = list(validate_roi(roi)) if roi is not None else [0, 0, VIEW_WIDTH, VIEW_HEIGHT]
        with self.lock:
            self.require_ready()
            try:
                f = self.board.preview()
                if f.get('session') != self.board.session or f.get('width') != WIDTH or f.get('height') != HEIGHT:
                    raise RuntimeError('미리보기 세션/크기가 일치하지 않습니다.')
                if type(f.get('id')) is not int or f['id'] <= 0:
                    raise RuntimeError('프레임 번호가 올바르지 않습니다.')
                jpeg = base64.b64decode(f['jpeg'], validate=True)
                if not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9'):
                    raise RuntimeError('미리보기 JPEG가 손상됐습니다.')
                with Image.open(io.BytesIO(jpeg)) as image:
                    if image.size != (WIDTH, HEIGHT):
                        raise RuntimeError('JPEG 원본이 1024×768가 아닙니다. Wi-Fi 1024 펌웨어를 확인하세요.')
                    image.verify()
                detection = {'detected': False, 'reason': 'guide_unavailable', 'elapsed_us': 0}
                if not self.detector.error and min(search_roi[2], search_roi[3]) >= MIN_SEARCH:
                    with Image.open(io.BytesIO(jpeg)) as original:
                        gray = original.transpose(Image.Transpose.ROTATE_90).convert('L')
                        detection = self.detector.detect(gray, search_roi)
                f = {**f, 'width': VIEW_WIDTH, 'height': VIEW_HEIGHT,
                     'detection': detection, 'search_roi': search_roi,
                     'detection_source': 'pc_preview_guide',
                     'jpeg': base64.b64encode(infrared_style_jpeg(jpeg)).decode()}
                self.frames[(f['session'], f['id'])] = f
                while len(self.frames) > 4:
                    self.frames.popitem(last=False)
                return f
            except Exception as error:
                self.fail(error)
                raise

    def shot(self, body):
        roi = list(validate_search_roi(body.get('roi')))
        session, frame = body.get('session'), body.get('id')
        if type(session) is not int or type(frame) is not int:
            raise ValueError('프레임 정보가 올바르지 않습니다.')
        with self.lock:
            self.require_ready()
            preview = self.frames.get((session, frame))
            if preview is None:
                raise ValueError('화면이 오래됐습니다. 미리보기를 다시 시작한 뒤 촬영하세요.')
            try:
                capture_start = time.perf_counter_ns()
                captured = self.board.capture(session, frame)
                if captured.get('session') != session or type(captured.get('id')) is not int or captured['id'] <= frame or captured.get('width') != CAPTURE_WIDTH or captured.get('height') != CAPTURE_HEIGHT:
                    raise RuntimeError('새 촬영의 세션/번호/해상도가 올바르지 않습니다.')
                capture_jpeg = base64.b64decode(captured['jpeg'], validate=True)
                with Image.open(io.BytesIO(capture_jpeg)) as image:
                    if image.size != (CAPTURE_WIDTH, CAPTURE_HEIGHT):
                        raise RuntimeError('촬영 JPEG 원본이 1024×768이 아닙니다.')
                    image.verify()
                capture_us = (time.perf_counter_ns()-capture_start)//1000
                capture_id = captured['id']
                # The board decodes the frame it just returned, finds the iris inside the
                # search area, unwraps it and runs the model on the Rubber Sheet.
                board_start = time.perf_counter_ns()
                result = self.board.infer(session, capture_id, roi)
                board_us = (time.perf_counter_ns()-board_start)//1000
                if not isinstance(result, dict) or result.get('session') != session or result.get('id') != capture_id or result.get('search_roi') != roi:
                    raise RuntimeError('촬영 프레임이 일치하지 않아 결과를 저장하지 않았습니다.')
                if result.get('detected') is False and result.get('reason') in ('uncertain', 'invalid_geometry'):
                    raise CropDetectionError('보드가 홍채 경계를 확인하지 못해 벡터를 추출하지 않았습니다. 눈 영역과 초점을 조정해 다시 촬영하세요.')
                if result.get('detected') is not True or result.get('model_input_source') != 'rubber_sheet':
                    raise RuntimeError('보드 응답이 B4_A_FP32_NATIVE 규격과 다릅니다.')
                detection = validate_detection(result.get('detection'))
                vector = result.get('embedding')
                if (not isinstance(vector, list) or len(vector) != 128 or result.get('embedding_dtype') != 'float32'
                        or any(type(v) not in (int, float) or not math.isfinite(v) for v in vector)):
                    raise RuntimeError('AI 출력이 FP32 128차원이 아닙니다.')
                vector = [float(v) for v in vector]
                if not self.board.demo and abs(math.sqrt(sum(v*v for v in vector)) - 1) > 1e-3:
                    raise RuntimeError('AI 출력 벡터의 길이가 1이 아닙니다 (L2 정규화 확인 필요).')
                sheet = base64.b64decode(result.get('sheet_gray8', ''), validate=True)
                mask_bits = base64.b64decode(result.get('mask_bits', ''), validate=True)
                pixels = sheet
                if len(sheet) != SHEET_BYTES or len(mask_bits) != MASK_BYTES:
                    raise RuntimeError('보드가 보낸 Rubber Sheet/AI 입력 크기가 올바르지 않습니다.')
                strip = Image.frombytes('L', (SHEET_WIDTH, SHEET_HEIGHT), sheet)
                for field in ('decode_us', 'detect_us', 'unwrap_us', 'preprocess_us', 'inference_us', 'psram_free', 'valid_pixels'):
                    if type(result.get(field)) is not int or result[field] < 0:
                        raise RuntimeError('추론 결과의 측정값이 올바르지 않습니다.')
                host_start = time.perf_counter_ns()
                with Image.open(io.BytesIO(capture_jpeg)) as source:
                    image = source.transpose(Image.Transpose.ROTATE_90)
                    check = host_sheet_check(image, detection, strip)
                    crop_assets = {'rubber_sheet.png': png_bytes(strip),
                                   'valid_mask.png': png_bytes(unpack_mask(mask_bits)),
                                   'iris_cutout.png': iris_cutout_png(image, detection),
                                   'boundary_overlay.png': boundary_overlay_png(image, detection)}
                host_us = (time.perf_counter_ns()-host_start)//1000
                x, y, w, h = display_roi = list(detection['roi'])
                crop_detection = {**detection, 'reason': 'ok', 'elapsed_us': result['detect_us'],
                                  'detector_revision': result.get('crop_revision', DETECTOR_REVISION),
                                  'location': 'pc_reference_demo' if self.board.demo else 'esp32s3'}
                png = png_gray8(INPUT_WIDTH, INPUT_HEIGHT, pixels)
                # DEMO_: PC demo board; VBOARD_: QEMU virtual board. Neither is a real-board shot.
                name = ('DEMO_' if self.board.demo else 'VBOARD_' if getattr(self.board, 'virtual', False) else '') + datetime.now().strftime('%Y%m%d_%H%M%S_%f') + f'_frame{capture_id}'
                target = self.shots_dir/name
                target.mkdir(parents=True, exist_ok=False)
                display_jpeg = infrared_style_jpeg(capture_jpeg)
                (target/'capture_sensor_original.jpg').write_bytes(capture_jpeg)
                with Image.open(io.BytesIO(capture_jpeg)) as image:
                    image.transpose(Image.Transpose.ROTATE_90).save(target/'capture_color_original.jpg', format='JPEG', quality=95)
                (target/'capture_1mp.jpg').write_bytes(display_jpeg)
                (target/'preview.jpg').write_bytes(base64.b64decode(preview['jpeg']))
                (target/INPUT_PNG).write_bytes(png)
                (target/'input_gray8.bin').write_bytes(pixels)
                # FP32 little-endian: the exact model input and the 128-dim output (512 bytes).
                (target/'input_fp32.bin').write_bytes(normalize_gray8(pixels).astype('<f4').tobytes())
                (target/'output_fp32.bin').write_bytes(struct.pack('<128f', *vector))
                for filename, asset in crop_assets.items():
                    (target/filename).write_bytes(asset)
                record = {k: v for k, v in result.items() if k not in ('input_gray8', 'sheet_gray8', 'mask_bits', 'detection')}
                record.update(application='B4_A_FP32_NATIVE', crop_detection=crop_detection,
                              model_input_kind='native_rubber_sheet', rubber_sheet_used_for_inference=True,
                              crop_and_unwrap_on_board=not self.board.demo,
                              model_input_equals_native_rubber_sheet=True, host_sheet_check=check,
                              # Sensor-frame box of the detected iris (inverse of the 90 degree CCW display rotation).
                              roi=[CAPTURE_WIDTH-y-h, x, h, w], display_roi=display_roi, preview_id=frame, preview_roi=roi,
                              source_width=VIEW_WIDTH, source_height=VIEW_HEIGHT, sensor_width=CAPTURE_WIDTH, sensor_height=CAPTURE_HEIGHT,
                              rotation_ccw_degrees=90, focus_confirmed=None, focus_checked=False,
                              capture_transfer_us=capture_us, board_round_trip_us=board_us, host_review_us=host_us,
                              preprocessing_location='S3: TJpgDec JPEG decode + 90 degree CCW GRAY8 + radial_refine_v2 + Rubber Sheet 512x64 + FP32 (g/255-0.5)/0.5',
                              model_sha256=self.board.model_hash, pipeline=PIPELINE, input_width=INPUT_WIDTH, input_height=INPUT_HEIGHT,
                              input_dtype='float32', embedding_dtype='float32', embedding_dim=128, demo=self.board.demo,
                              inference_performed_on_board=not self.board.demo,
                              preview_frame_matches_shot=False, fresh_capture_on_shot=True,
                              display_style='IR-like grayscale contrast; not infrared acquisition',
                              model_input_display_effect_applied=False,
                              rubber_sheet_width=SHEET_WIDTH, rubber_sheet_height=SHEET_HEIGHT,
                              pupil_boundary='centered_circle_approximation',
                              iris_boundary='ellipse_concentric_with_pupil',
                              mask_method='intensity_and_bounds_only',
                              angular_direction='clockwise_from_right_in_display_coordinates',
                              radial_direction='pupil_to_limbus')
                (target/'result.json').write_text(json.dumps(record, indent=2)+'\n', encoding='utf-8')
                self.count += 1
                if isinstance(getattr(self.board, 'memory', None), dict):
                    try:
                        append_memory_log(self.memory_log,
                            f'  {datetime.now():%H:%M:%S} frame {capture_id}: 추론 {result["inference_us"]/1000:.1f} ms, '
                            f'보드 전체 {sum(result[k] for k in ("decode_us","detect_us","unwrap_us","preprocess_us","inference_us"))/1000:.0f} ms / '
                            f'PSRAM 남음 {_b(result["psram_free"])}, 최저 {_b(result.get("psram_min_free"))} / '
                            f'내부 RAM 남음 {_b(result.get("internal_free"))}, 최저 {_b(result.get("internal_min_free"))}\n')
                    except OSError:
                        pass
                extras = {}
                for field, filename in (('rubber_png', 'rubber_sheet.png'), ('valid_mask_png', 'valid_mask.png'), ('iris_cutout_png', 'iris_cutout.png')):
                    extras[field] = base64.b64encode(crop_assets[filename]).decode()
                for field, filename in (('boundary_download', 'boundary_overlay.png'), ('rubber_download', 'rubber_sheet.png'), ('mask_download', 'valid_mask.png'), ('cutout_download', 'iris_cutout.png')):
                    extras[field] = f'/shots/{name}/{filename}'
                return {**record, **extras, 'input_png': base64.b64encode(png).decode(), 'saved_dir': str(target.resolve()),
                        'download': f'/shots/{name}/result.json', 'image_download': f'/shots/{name}/{INPUT_PNG}', 'original_download': f'/shots/{name}/capture_1mp.jpg', 'capture_jpeg': base64.b64encode(display_jpeg).decode()}
            except CropDetectionError:
                raise
            except Exception as error:
                self.fail(error)
                raise


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def send(self, body, mime='application/json', code=200):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.end_headers()
            try: self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError): pass
        def valid_host(self):
            return self.headers.get('Host') in (f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}')
        def do_GET(self):
            if not self.valid_host(): return self.send({'error': 'Invalid host'}, code=403)
            path = urlparse(self.path).path
            if path == '/api/status': return self.send(app.status())
            if path in ('/', '/index.html', '/app.js', '/style.css'):
                name = 'index.html' if path in ('/', '/index.html') else path[1:]
                mime = {'index.html': 'text/html; charset=utf-8', 'app.js': 'text/javascript; charset=utf-8', 'style.css': 'text/css; charset=utf-8'}[name]
                return self.send((ROOT/'web'/name).read_bytes(), mime)
            match = re.fullmatch(r'/shots/((?:DEMO_)?\d{8}_\d{6}_\d{6}_frame\d+)/(result\.json|input_\d+x\d+\.png|preview\.jpg|capture_1mp\.jpg|boundary_overlay\.png|rubber_sheet\.png|valid_mask\.png|iris_cutout\.png)', path)
            if match:
                file = app.shots_dir/match[1]/match[2]
                if file.is_file():
                    return self.send(file.read_bytes(), {'.json': 'application/json', '.png': 'image/png', '.jpg': 'image/jpeg'}[file.suffix])
            return self.send({'error': 'Not found'}, code=404)
        def do_POST(self):
            origin = self.headers.get('Origin')
            if not self.valid_host() or (origin and origin not in (f'http://127.0.0.1:{self.server.server_port}', f'http://localhost:{self.server.server_port}')):
                return self.send({'error': 'Invalid origin'}, code=403)
            if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                return self.send({'error': 'JSON required'}, code=415)
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 2048: raise ValueError('Invalid request length')
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict): raise ValueError('Object required')
                if self.path == '/api/connect': return self.send(app.connect())
                if self.path == '/api/preview': return self.send(app.preview(body.get('roi')))
                if self.path == '/api/shot': return self.send(app.shot(body))
                return self.send({'error': 'Not found'}, code=404)
            except ValueError as error: return self.send({'error': str(error)}, code=400)
            except Exception as error: return self.send({'error': str(error)}, code=503)
    return Handler

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--host', default='192.168.4.1')
    parser.add_argument('--http-port', type=int, default=8765)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--demo', action='store_true', help='Explicit UI test; does not connect to a board or run AI')
    parser.add_argument('--model', choices=sorted(MODEL_FILES), default='C', help='B4 variant on the board (IRIS_MODEL)')
    args = parser.parse_args()
    global MODEL_FILE, PIPELINE
    MODEL_FILE = MODEL_FILES[args.model]
    PIPELINE = f'esp32s3_fp32_b4_{args.model.lower()}_512x64'
    from wifi_board import WiFiBoard
    model_hash=hashlib.sha256(MODEL_FILE.read_bytes()).hexdigest()
    app = LiveApp(DemoBoard() if args.demo else WiFiBoard(args.host,model_hash))
    server = ThreadingHTTPServer(('127.0.0.1', args.http_port), make_handler(app))
    threading.Thread(target=app.connect, daemon=True).start()
    url = f'http://127.0.0.1:{args.http_port}/'
    print(f'B4_A_FP32_NATIVE {"UI TEST MODE (NO BOARD)" if args.demo else "S3 LIVE (board crop + Rubber Sheet)"}: {url}', flush=True)
    if not args.no_browser: webbrowser.open(url)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        server.server_close()
        with app.lock: app.board.close()

if __name__ == '__main__': main()
