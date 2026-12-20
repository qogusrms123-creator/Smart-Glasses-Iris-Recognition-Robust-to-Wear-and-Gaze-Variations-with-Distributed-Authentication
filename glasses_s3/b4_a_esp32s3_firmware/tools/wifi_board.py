"""Binary MJPEG receiver and B4_A_FP32_NATIVE board client (protocol 13, FP32 vector).

Only the newest preview frame is retained for display. SHOT inference sends no
pixels: the board decodes its own captured frame, finds the iris, unwraps it to
the Rubber Sheet and extracts the vector from that sheet.
"""
import base64
import json
import threading
import time
import urllib.request
import urllib.error
from urllib.parse import urlparse

from model_preprocess import INPUT_WIDTH, INPUT_HEIGHT, INPUT_BYTES

PROTOCOL = 13
SHEET_WIDTH, SHEET_HEIGHT = 512, 64


def read_part(response):
    for _ in range(4):
        line=response.readline(256)
        if line==b'--irisframe\r\n': break
        if not line: raise EOFError('MJPEG stream closed')
    else: raise ValueError('Invalid MJPEG boundary')
    headers={}
    for _ in range(12):
        line=response.readline(256)
        if line==b'\r\n': break
        if not line or len(line)>=256 or b':' not in line: raise ValueError('Invalid MJPEG header')
        key,value=line.decode('ascii').split(':',1);headers[key.lower()]=value.strip()
    else: raise ValueError('Too many MJPEG headers')
    length=int(headers.get('content-length','0'))
    if not 4<=length<=2*1024*1024: raise ValueError('Invalid JPEG size')
    data=response.read(length)
    if len(data)!=length or response.read(2)!=b'\r\n': raise EOFError('Incomplete JPEG')
    if not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9'): raise ValueError('Invalid JPEG markers')
    return {'session':int(headers['x-session']),'id':int(headers['x-frame']),
            'width':1024,'height':768,'jpeg':base64.b64encode(data).decode()}


class WiFiBoard:
    demo=False
    virtual=False
    def __init__(self,host,model_hash):
        parsed=urlparse('http://'+host)
        if not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            raise ValueError('Use only a board IP or hostname, for example 192.168.4.1 (or 127.0.0.1:18080 for the virtual board)')
        self.host=host;self.base='http://'+host;self.port='Wi-Fi '+host
        self.model_hash=model_hash;self.session=None;self.selftest={};self.memory=None;self.condition=threading.Condition()
        self.latest=None;self.received_at=0;self.last_id=0;self.stream_error=''
        self.stop=threading.Event();self.worker=None
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def request(self,path,data=None,headers=None):
        req=urllib.request.Request(self.base+path,data=data,headers=headers or {})
        try:
            with self.opener.open(req,timeout=120) as response:
                payload=response.read(3*1024*1024+1)
                if len(payload)>3*1024*1024: raise RuntimeError('Board response exceeds limit')
                return payload,response.headers
        except urllib.error.HTTPError as error:
            try:message=json.loads(error.read(2048)).get('error','HTTP error')
            except Exception:message=str(error)
            raise RuntimeError('Board error: '+message) from error
    def connect(self):
        self.close();self.stop=threading.Event();self.latest=None;self.last_id=0
        data,_=self.request('/status');status=json.loads(data)
        if (status.get('protocol')!=PROTOCOL or status.get('model_input_source')!='rubber_sheet'
                or status.get('sheet_width')!=SHEET_WIDTH or status.get('sheet_height')!=SHEET_HEIGHT
                or status.get('input_width')!=INPUT_WIDTH or status.get('input_height')!=INPUT_HEIGHT or status.get('input_bytes')!=INPUT_BYTES
                or status.get('width')!=1024 or status.get('height')!=768 or status.get('capture_width')!=1024 or status.get('capture_height')!=768
                or status.get('model_sha256')!=self.model_hash
                or status.get('embedding_dtype')!='float32' or status.get('embedding_dim')!=128):
            raise RuntimeError(f"B4_A_FP32_NATIVE 펌웨어가 필요합니다. 필요한 protocol={PROTOCOL}, 보드에서 홍채 검출·펼치기 수행; 현재 보드 protocol={status.get('protocol')}, model_input={status.get('model_input_source')}, SHOT={status.get('capture_width')}x{status.get('capture_height')}, model_match={status.get('model_sha256')==self.model_hash}")
        if not status.get('ready') or not status.get('autofocus'): raise RuntimeError('Camera/autofocus not ready. Check USB log.')
        self.selftest=status.get('selftest') or {}
        self.memory=status.get('memory')
        self.virtual=status.get('virtual_board') is True   # QEMU virtual board (virtual_board/README.md)
        self.session=status['session'];self.worker=threading.Thread(target=self.receive,args=(self.stop,),daemon=True);self.worker.start()
        return status
    def receive(self,stop):
        parsed=urlparse(self.base)
        # Real board: control on port 80, stream on 81. A host:port (the QEMU virtual board,
        # e.g. 127.0.0.1:18080) has its stream on the next port.
        stream_url='http://'+parsed.hostname+':'+str(parsed.port+1 if parsed.port else 81)+'/stream'
        while not stop.is_set():
            try:
                with self.opener.open(stream_url,timeout=8) as response:
                    while not stop.is_set():
                        frame=read_part(response)
                        if frame['session']!=self.session: raise RuntimeError('Board restarted; reconnect.')
                        with self.condition:
                            if stop.is_set(): return
                            self.latest=frame;self.received_at=time.monotonic();self.stream_error='';self.condition.notify_all()
            except Exception as error:
                with self.condition:
                    if stop.is_set(): return
                    self.stream_error=str(error);self.condition.notify_all()
                stop.wait(1)
    def close(self):
        self.stop.set()
        with self.condition:self.latest=None;self.condition.notify_all()
    def preview(self):
        deadline=time.monotonic()+15
        with self.condition:
            while time.monotonic()<deadline and not self.stop.is_set():
                if self.latest and self.latest['id']>self.last_id and time.monotonic()-self.received_at<5:
                    self.last_id=self.latest['id'];return dict(self.latest)
                self.condition.wait(.2)
        raise RuntimeError('Wi-Fi stream unavailable: '+self.stream_error)
    def capture(self,session,preview_id):
        jpeg,headers=self.request('/capture',data=b'',headers={'X-Session':str(session)})
        return {'session':int(headers['X-Session']),'id':int(headers['X-Frame']),
                'width':1024,'height':768,'focused':None,'jpeg':base64.b64encode(jpeg).decode()}
    def infer(self,session,frame,search_roi):
        """Board-side detect + unwrap + inference for the frame returned by capture().
        search_roi is [x,y,w,h] in display coordinates (768x1024). No pixels are sent."""
        payload,_=self.request('/infer',data=b'',headers={'X-Session':str(session),'X-Frame':str(frame),'X-Search-Roi':','.join(map(str,search_roi))})
        return json.loads(payload)
