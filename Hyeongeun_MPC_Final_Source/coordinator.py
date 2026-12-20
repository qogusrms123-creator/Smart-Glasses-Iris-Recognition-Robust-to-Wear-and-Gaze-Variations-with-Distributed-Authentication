#!/usr/bin/env python3
"""GCP issues signed tickets ONLY; it cannot issue device signatures or MPC results."""
import argparse
import json
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
import secrets
import time
import threading
from iris_common import *

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path=='/health': return self.answer(200,{'status':'UP','role':'GCP_COORDINATOR_ONLY','v':4,'service_release':'10'})
        return self.answer(404,{'error':'not_found'})
    def answer(self,status,body):
        raw=canonical(body)
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(raw)))
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(raw)
    def do_POST(self):
        if self.path!='/session/start':return self.answer(404,{'error':'not_found'})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if n<2 or n>4096: raise ValueError('bad_content_length')
            req=json.loads(self.rfile.read(n))
            dev=req['device']; version=req['version']; operation=req['operation']
            ip=self.client_address[0]
            with self.server.rate_lock:
                now=time.monotonic()
                bucket=self.server.rate.setdefault(ip,[])
                bucket[:]=[x for x in bucket if now-x<60]
                if len(bucket)>=20:raise ValueError('rate_limited')
                bucket.append(now)
                if len(self.server.rate)>5000:self.server.rate.clear()
            if not isinstance(dev,str) or not DEVICE_RE.fullmatch(dev):raise ValueError('bad_device')
            if type(version) is not int or not 1<=version<=1000:raise ValueError('bad_version')
            if operation not in ('enroll','auth'):raise ValueError('bad_operation')
            now=int(time.time())
            ticket=signed(self.server.key,{'v':4,'purpose':'iris-session-v4','session':secrets.token_hex(16),
                'device':dev,'version':version,'operation':operation,'gcp_nonce':secrets.token_hex(32),
                'issued':now,'expires':now+120})
            self.answer(201,{'ticket':ticket})
        except (ValueError,TypeError,KeyError,UnicodeDecodeError) as e:
            self.answer(400,{'error':str(e)})

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--bind',default='192.0.2.1')
    ap.add_argument('--port',type=int,default=18810)
    ap.add_argument('--key',default='iris-secure-secrets/gcp_session.key.pem')
    args=ap.parse_args()
    srv=ThreadingHTTPServer((args.bind,args.port),Handler)
    srv.key=private_key(args.key)
    srv.rate={};srv.rate_lock=threading.Lock()
    print(f'COORDINATOR GCP {args.bind}:{args.port}',flush=True)
    srv.serve_forever()
if __name__=='__main__':main()
