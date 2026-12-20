"""C GRAY8 detector adapter. No model loading, resizing or inference here."""
import ctypes
import math
import os
from pathlib import Path
import threading
import time

class Result(ctypes.Structure):
    _fields_ = [(key, ctypes.c_float) for key in
                ('cx', 'cy', 'pupil_radius', 'rx', 'ry', 'angle', 'confidence')] + [
                (key, ctypes.c_int) for key in ('x', 'y', 'size')]

class IrisDetector:
    def __init__(self):
        self.lock = threading.Lock()
        self.error = ''
        try:
            folder = Path(__file__).parent/'iris_crop'
            # Windows uses the bundled DLL; other hosts may build the same source as a shared object.
            name = 'iris_crop.dll' if os.name == 'nt' or not (folder/'libiris_crop.so').is_file() else 'libiris_crop.so'
            self.lib = ctypes.CDLL(str(folder/name))
            self.lib.iris_crop_workspace_bytes.restype = ctypes.c_size_t
            self.workspace_bytes = self.lib.iris_crop_workspace_bytes()
            self.workspace = ctypes.create_string_buffer(self.workspace_bytes)
            self.fn = self.lib.iris_crop_detect
            self.fn.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(Result)]
            self.fn.restype = ctypes.c_int
        except OSError as error:
            self.error = str(error)

    def detect(self, gray, search_roi=None):
        start = time.perf_counter_ns()
        if self.error:
            return {'detected': False, 'reason': 'detector_unavailable', 'elapsed_us': 0}
        x, y, w, h = search_roi or (0, 0, gray.width, gray.height)
        if min(w,h) < 24 or x<0 or y<0 or x+w>gray.width or y+h>gray.height:
            return {'detected': False, 'reason': 'invalid_search_roi', 'elapsed_us': 0}
        # One packed GRAY8 copy at the Python/C boundary; C reads it without copying.
        area = gray if (x,y,w,h)==(0,0,gray.width,gray.height) else gray.crop((x,y,x+w,y+h))
        pixels = area.convert('L').tobytes()
        data = ctypes.c_char_p(pixels)
        result = Result()
        with self.lock:
            code = self.fn(data,w,h,w,self.workspace,self.workspace_bytes,ctypes.byref(result))
        report = {'detected': code==1, 'elapsed_us': (time.perf_counter_ns()-start)//1000,
                  'reason': 'ok' if code==1 else 'uncertain', 'workspace_bytes': self.workspace_bytes,
                  'detector_revision': 'radial_refine_v2'}
        if code==1:
            # Presentation padding belongs to the full frame, not the search
            # rectangle. A square clipped to a short ROI would cut off the iris.
            cx,cy=result.cx+x,result.cy+y
            ca,sa=math.cos(result.angle),math.sin(result.angle)
            ex=math.hypot(result.rx*ca,result.ry*sa)
            ey=math.hypot(result.rx*sa,result.ry*ca)
            pad=.12*max(result.rx,result.ry)
            left=max(0,math.floor(cx-ex-pad));top=max(0,math.floor(cy-ey-pad))
            right=min(gray.width,math.ceil(cx+ex+pad)+1)
            bottom=min(gray.height,math.ceil(cy+ey+pad)+1)
            report.update(cx=result.cx+x,cy=result.cy+y,pupil_radius=result.pupil_radius,
                          rx=result.rx,ry=result.ry,angle=result.angle,confidence=result.confidence,
                          roi=[left,top,right-left,bottom-top])
        return report
