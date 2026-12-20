"""Payment demo bridge: ESP32-CAM (USB serial) <-> browser page, plus an optional read-only S3 log.

  python bridge.py --cam /dev/cu.usbserial-120 [--s3 /dev/cu.usbmodem1101] [--port 8090]
  then open http://127.0.0.1:8090

Pages: / (customer: store and payment popup), /admin (operator: payment pipeline, MPC result,
history, live camera). Also a live MJPEG view of what the camera sees (/stream.mjpg) and server-sent
events (/events).
Orders: POST /api/order makes a one-time token "IRISPAY-XXXXXXXX" and its QR code. A "pay" order arms
the camera, so the first time it reads that QR it sends one authenticated ESP-NOW frame to the
glasses; a "test" order only measures recognition. The bridge follows the glasses' log (--s3, read
only) and turns it into one payment result with a cause the customer can understand.
POST /api/cam sends one whitelisted command to the camera. Listens on 127.0.0.1 only. Needs pyserial
(the ESP-IDF Python has it). Nothing biometric passes through here: the glasses log only decisions,
counts and timings; the MPC reveals only ACCEPT / DENY.
"""
import argparse
import base64
import http.server
import json
import os
import queue
import re
import secrets
import socket
import socketserver
import hashlib
import hmac
import urllib.request
import subprocess
import sys
import threading
import time
import zlib

import serial

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import qrgen  # noqa: E402

MAGIC = b"\xa5\x5aIV"
MAC_RE = re.compile(r"\b([0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b")
CMD_RE = re.compile(r"^(arm [01]|res (qvga|hvga|vga|svga|xga)|set [a-z_0-9]{2,16} -?\d{1,4}|preview \d{2,4} \d{1,2}|status|ping|ctr_min \d{1,9})$")
B32 = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no I/O/0/1


class Hub:
    def __init__(self):
        self.lock = threading.Lock()
        self.clients = []
        self.frame = None
        self.frame_no = 0
        self.frame_cv = threading.Condition()
        self.cam_cfg = {}
        self.cam_port_ok = False
        self.cam_net_ok = False      # camera view over the hotspot (no USB)
        self.power_only = False      # --power-only: serial ports are never opened
        self.s3_port_ok = False

    def publish(self, obj):
        data = json.dumps(obj, ensure_ascii=False)
        with self.lock:
            for q in list(self.clients):
                try:
                    q.put_nowait(data)
                except queue.Full:
                    pass

    def subscribe(self):
        q = queue.Queue(maxsize=400)
        with self.lock:
            self.clients.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)

    def set_frame(self, jpg):
        with self.frame_cv:
            self.frame = jpg
            self.frame_no += 1
            self.frame_cv.notify_all()


HUB = Hub()


def open_serial(port, baud):
    s = serial.Serial()
    s.port, s.baudrate, s.timeout = port, baud, 0.05
    s.dtr = False       # do not pulse EN / IO0 (no reset, no download mode)
    s.rts = False
    s.open()
    return s


class CamLink(threading.Thread):
    def __init__(self, port, baud):
        super().__init__(daemon=True)
        self.port, self.baud = port, baud
        self.ser = None
        self.wlock = threading.Lock()
        self.stats = {"frames": 0, "crc_bad": 0}

    def send(self, line):
        with self.wlock:
            if not self.ser:
                return False
            self.ser.write((line + "\n").encode())
            return True

    def run(self):
        while True:
            try:
                self.ser = open_serial(self.port, self.baud)
                HUB.cam_port_ok = True
                HUB.publish({"t": "port", "cam": True})
                self.told_down = False
                time.sleep(0.3)
                self.send("auto 0")          # USB host present: per-order arming instead of auto mode
                self.send("preview 120 30")
                self.send("status")
                self.loop()
            except (serial.SerialException, OSError) as e:
                if HUB.cam_port_ok or not getattr(self, "told_down", False):   # log a lost port once, not every retry
                    HUB.publish({"t": "port", "cam": False, "why": "USB 없음 (무선이면 정상)" if "No such file" in str(e) else str(e)[:120]})
                    self.told_down = True
                HUB.cam_port_ok = False
                self.ser = None
                time.sleep(2)

    def heartbeat(self):
        """The CAM falls back to wireless auto mode after 10 s without a line from us."""
        while True:
            time.sleep(3)
            try:
                if self.ser:
                    self.send("auto 0")
            except (serial.SerialException, OSError):
                pass

    def loop(self):
        buf = bytearray()
        while True:
            chunk = self.ser.read(16384)
            if chunk:
                buf += chunk
            while True:
                i = buf.find(MAGIC)
                text_end = i if i >= 0 else len(buf)
                nl = buf.rfind(b"\n", 0, text_end)
                if nl >= 0:
                    for line in bytes(buf[:nl]).split(b"\n"):
                        self.text_line(line)
                    del buf[:nl + 1]
                    continue
                if i < 0:
                    if len(buf) > 8192:
                        del buf[:-4]       # junk without newline (e.g. boot at 115200)
                    break
                if i > 0:
                    self.text_line(bytes(buf[:i]))
                    del buf[:i]
                if len(buf) < 20:
                    break
                ln = int.from_bytes(buf[4:8], "little")
                if ln > 300000:
                    del buf[:4]
                    continue
                if len(buf) < 20 + ln:
                    break
                crc = int.from_bytes(buf[16:20], "little")
                jpg = bytes(buf[20:20 + ln])
                del buf[:20 + ln]
                if zlib.crc32(jpg) == crc:
                    self.stats["frames"] += 1
                    HUB.set_frame(jpg)
                else:
                    self.stats["crc_bad"] += 1

    def text_line(self, raw):
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            return
        if line.startswith("IQS {"):
            try:
                obj = json.loads(line[4:])
            except ValueError:
                return
            if obj.get("t") == "cfg":
                HUB.cam_cfg = obj
            if obj.get("t") == "stat":
                obj["preview_frames"] = self.stats["frames"]
                obj["preview_crc_bad"] = self.stats["crc_bad"]
            if obj.get("t") == "det":
                PAY.on_det(obj)
            HUB.publish({"src": "cam", **obj})
            if obj.get("t") == "send":
                PAY.on_send(obj)
        elif line.startswith("IQS_BOOT") or "rst:" in line or "boot:" in line:
            HUB.publish({"t": "camlog", "line": MAC_RE.sub("xx:xx", line)[:200]})


EXTRACT_STATUS = {0: "통과", 1: "눈 없음", 2: "홍채 분할 실패", 3: "눈이 잘림", 4: "너무 멂", 5: "모양 이상",
                  6: "가려짐", 7: "사진 오류"}
SEC_STATUS = {1: "내부 오류(인자)", 2: "난수 오류", 3: "요청 오류", 4: "촬영 실패", 5: "시도 제한(잠김)",
              6: "홍채 처리 실패", 7: "키 오류", 8: "본인 아님", 9: "서버 연결 실패"}
DROP_CAUSE = {
    "rate": "요청이 너무 잦습니다 (1분에 6번까지). 잠시 후 다시 시도하세요.",
    "tag": "등록되지 않은 카메라 신호라서 안경이 거부했습니다.",
    "replay": "이미 사용한 신호(재전송)라서 안경이 거부했습니다.",
    "counter_store": "안경이 요청 번호를 저장하지 못했습니다.",
    "enroll_not_allowed": "이 안경은 결제(인증)만 받습니다.",
}
KV_RE = re.compile(r"(\w+)=(-?\d+)")


class Payments:
    """One payment at a time; every state change is published as {"t":"pay","order":...}."""

    def __init__(self):
        self.lock = threading.RLock()
        self.history = []
        self.cur = None
        self.seq = 0
        threading.Thread(target=self._watchdog, daemon=True).start()

    # ----- helpers -----
    def view(self, o):
        return {k: v for k, v in o.items() if k != "svg"}

    def publish(self, o):
        HUB.publish({"t": "pay", "order": self.view(o)})

    def _ms(self, o):
        return int((time.time() - o["t0"]) * 1000)

    def _step(self, o, state, key=None):
        o["state"] = state
        if key:
            o["times"][key] = self._ms(o)

    def _finish(self, o, result, cause=None, kind=None):
        if o["final"]:
            return
        o["final"] = True
        o["result"] = result            # "ok" | "fail" | "cancel"
        o["cause"] = cause
        o["cause_kind"] = kind
        o["times"]["end"] = self._ms(o)
        o["state"] = "done"
        if o["mode"] == "pay" and CAM:
            CAM.send("arm 0")
        self.publish(o)

    def active(self):
        o = self.cur
        return o if o and not o["final"] else None

    # ----- orders -----
    def new(self, mode, amount, ecl):
        with self.lock:
            if self.active():
                self._finish(self.cur, "cancel", "새 결제로 바뀜", "cancel")
            self.seq += 1
            token = "IRISPAY-" + "".join(secrets.choice(B32) for _ in range(8))
            mod = qrgen.encode(token, ecl)
            o = {"id": self.seq, "token": token, "mode": mode, "amount": amount, "ecl": ecl, "modules": len(mod),
                 "t0": time.time(), "state": "waiting_qr", "final": False, "result": None, "cause": None,
                 "cause_kind": None, "times": {}, "detail": {}, "reads": 0, "svg": qrgen.to_svg(mod),
                 "wireless": not (HUB.cam_port_ok and HUB.s3_port_ok)}
            self.cur = o
            self.history.append(o)
            del self.history[:-100]
        if mode == "pay" and CAM:
            CAM.send("arm 1")
        if mode == "pay" and MPC_SSH:
            threading.Thread(target=watch_server, args=(o,), daemon=True).start()
        self.publish(o)
        return o

    def close(self):
        with self.lock:
            o = self.active()
            if o:
                self._finish(o, "cancel", "사용자가 결제창을 닫음", "cancel")
        if CAM:
            CAM.send("arm 0")

    # ----- camera -----
    def on_det(self, det):
        with self.lock:
            o = self.cur
            if not o:
                return
            for c in det.get("codes", []):
                if c.get("ok") and c.get("text") == o["token"]:
                    det["match"] = True
                    o["reads"] += 1
                    if "qr" not in o["times"]:
                        o["times"]["qr"] = self._ms(o)
                        if not o["final"] and o["mode"] == "pay":
                            HUB.publish({"t": "note", "cls": "ok", "line": f"#{o['id']} QR 인식 성공 · 1초 뒤 홍채 인식 시작"})
                        if not o["final"]:
                            if o["mode"] == "test":
                                self._finish(o, "ok", None, "qr_only")
                                return
                            self._step(o, "qr_read")
                        self.publish(o)
                elif c.get("ok"):
                    det["match"] = det.get("match", False)

    def on_send(self, e):
        with self.lock:
            o = self.active()
            if not o or o["mode"] != "pay" or o["state"] not in ("waiting_qr", "qr_read"):
                return
            o["detail"]["send"] = {k: e.get(k) for k in ("ok", "counter", "channel", "tries", "ms")}
            if e.get("ok"):
                HUB.publish({"t": "note", "cls": "ok", "line": f"#{o['id']} 홍채 인식 시작 · 안경이 요청을 받음 (카운터 {e.get('counter')})"})
                self._step(o, "sent", "sent")
                self.publish(o)
            else:
                self._finish(o, "fail", "안경과 무선으로 연결하지 못했습니다. 안경 전원과 거리를 확인하세요.", "send")

    # ----- glasses -----
    def on_s3(self, name, g, line):
        with self.lock:
            o = self.active()
            if not o or o["mode"] != "pay" or o["state"] == "waiting_qr":
                return
            kv = {k: int(v) for k, v in KV_RE.findall(line)}
            if name == "s3_trigger":
                self._step(o, "capturing", "trigger")
            elif name == "s3_extract":
                ok, n = int(g[1]), int(g[2])
                m = re.search(r"status=([\d,]+)", line)
                st = [int(x) for x in m.group(1).split(",")] if m else []
                o["detail"]["extract"] = {"ok": ok, "n": n, "status": st, "status_text": [EXTRACT_STATUS.get(x, str(x)) for x in st],
                                          "ms": {k: kv[k] for k in ("decode_ms", "s1_ms", "s2_ms", "c2_ms", "total_ms") if k in kv}}
                if ok > 0:
                    self._step(o, "mpc", "extract")
                else:
                    why = ", ".join(sorted({EXTRACT_STATUS.get(x, str(x)) for x in st if x})) or "알 수 없음"
                    o["times"]["extract"] = self._ms(o)
                    self._finish(o, "fail", f"홍채를 찾지 못했습니다 ({why}). 안경을 바로 쓰고 다시 시도하세요.", "extract")
                    return
            elif name == "s3_decision":
                d, err = g[1], g[2]
                o["detail"]["mpc"] = {"decision": d, "error": err,
                                      "ms": {k: kv[k] for k in ("capture_ms", "infer_ms", "v10_ms", "total_ms", "warm_wait_ms") if k in kv},
                                      "hd3_us": kv.get("hd3_us")}
                o["times"]["mpc"] = self._ms(o)
                if d in ("ACCEPT", "DENY"):
                    threading.Thread(target=fetch_score, args=(o,), daemon=True).start()
                if d == "ACCEPT":
                    self._finish(o, "ok", None, "accept")
                    return
                if d == "DENY":
                    self._finish(o, "fail", "본인 확인에 실패했습니다. 등록된 홍채와 일치하지 않습니다.", "deny")
                    return
                if d == "ABORT":
                    if "locked" in err:
                        m = re.search(r"after_(\d+)s", err)
                        wait = f" {m.group(1)}초 후 다시 시도할 수 있습니다." if m else " 관리자 해제가 필요합니다."
                        self._finish(o, "fail", "인증 실패가 계속되어 서버가 이 안경을 잠갔습니다." + wait, "server_locked")
                    else:
                        self._finish(o, "fail", f"인증 서버와 통신하지 못했습니다 ({err}).", "server")
                    return
            elif name == "s3_dropped":
                self._finish(o, "fail", DROP_CAUSE.get(g[0], f"안경이 신호를 거부했습니다 ({g[0]})."), "dropped")
                return
            elif name == "s3_request":
                status, network = int(g[0]), kv.get("network", 1)
                o["detail"]["request"] = {"status": status, "network": network}
                if status == 5:          # checked first: a locked device never tries the network
                    self._finish(o, "fail", "실패가 연달아 3번 나서 안경이 30초 동안 잠겼습니다. 잠시 후 다시 시도하세요.", "device_locked")
                elif network == 0:
                    self._finish(o, "fail", "안경이 인터넷(핫스팟)에 연결되어 있지 않습니다.", "network")
                elif status == 0:
                    self._finish(o, "ok", None, "accept")
                else:
                    self._finish(o, "fail", f"안경 처리 중 문제가 생겼습니다 ({SEC_STATUS.get(status, status)}).", "device")
                return
            self.publish(o)

    def _watchdog(self):
        while True:
            time.sleep(1)
            with self.lock:
                o = self.active()
                if not o or o["mode"] != "pay":
                    continue
                now = self._ms(o)
                # Only the glasses' USB log can show the trigger; without it, party A's session (watch_server) decides.
                if o["state"] == "sent" and HUB.s3_port_ok and now - o["times"].get("sent", now) > 12000:
                    self._finish(o, "fail", "안경이 응답하지 않습니다. 안경 전원과 QR 연결을 확인하세요.", "no_trigger")
                elif o["state"] in ("capturing", "mpc") and now - o["times"].get("sent", now) > 90000:
                    self._finish(o, "fail", "시간이 초과되었습니다.", "timeout")


PAY = Payments()

# ---------------------------------------------------------------------------------------------
# Operator view of party A (read-only, over the tailnet with the operator's own SSH key).
# The score is the Q10 dot product E.P that iris_final.mpc (2026-12-20) writes to each server's
# private per-session log. It never reaches the glasses: the signed receipt carries one bit.
MPC_SSH = None                       # "user@host" of party A, from --mpc-ssh
THRESHOLD_Q = 719557                 # iris_final.mpc THRESHOLD
Q10_ONE = 1 << 20

REMOTE_SCORE = r"""
import sqlite3, os, json, sys, re
since = float(sys.argv[1])
base = os.path.expanduser('~/iris-secure-data/A')
db = sqlite3.connect('file:' + base + '/party_state.sqlite3?mode=ro', uri=True)
r = db.execute("select session, device, version, decision, completed_at from sessions where operation='auth' "
               "and completed_at >= ? order by completed_at desc limit 1", (since,)).fetchone()
out = {}
if r:
    out = {'session': r[0][:8], 'device': r[1], 'version': r[2], 'decision': r[3], 'completed_at': r[4], 'score': None}
    try:
        text = open(base + '/logs/%s-A.log' % r[0]).read()
        m = re.findall(r'(?m)^MPC_SCORE\s*=\s*(-?\d+)\s*$', text)
        out['score'] = int(m[-1]) if m else None
    except OSError:
        pass
print(json.dumps(out))
"""

REMOTE_ENROLLED = r"""
import sqlite3, os, json, sys
sys.path.insert(0, os.path.expanduser('~/MP-SPDZ/iris-secure-v10'))
base = os.path.expanduser('~/iris-secure-data/A')
db = sqlite3.connect('file:' + base + '/party_state.sqlite3?mode=ro', uri=True)
try:
    import party_node as P
except Exception:
    P = None
out = []
for dev, allowed, reg, revoked, why in db.execute(
        "select device, allowed_version, registered_at, revoked_at, revocation_reason from devices order by registered_at"):
    tpl = []
    for ver, active, ses in db.execute("select version, active, session from templates where device=? order by version", (dev,)):
        when = db.execute("select coalesce(completed_at, staged_at) from sessions where session=?", (ses,)).fetchone()
        tpl.append({'version': ver, 'active': bool(active), 'enrolled_at': when[0] if when else None})
    last = db.execute("select decision, completed_at, version from sessions where device=? and operation='auth' "
                      "and completed_at is not null order by completed_at desc limit 1", (dev,)).fetchone()
    n = db.execute("select count(*), sum(decision='ACCEPT'), sum(decision='DENY') from sessions where device=? "
                   "and operation='auth'", (dev,)).fetchone()
    active = [t['version'] for t in tpl if t['active']]
    lock = None
    if P and active and not revoked:
        try:
            lock = P.auth_lock_reason(db, dev, active[0])
        except Exception as e:
            lock = 'unknown'
    out.append({'device': dev, 'allowed_version': allowed, 'registered_at': reg, 'revoked_at': revoked,
                'revocation_reason': why, 'templates': tpl,
                'last_auth': {'decision': last[0], 'at': last[1], 'version': last[2]} if last else None,
                'auths': n[0] or 0, 'accepts': n[1] or 0, 'denies': n[2] or 0, 'lock': lock})
print(json.dumps(out))
"""


def remote(script, *args, timeout=20):
    if not MPC_SSH:
        return None
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ControlMaster=auto",
                            "-o", "ControlPath=/tmp/iris-pay-%C", "-o", "ControlPersist=120",
                            MPC_SSH, "python3", "-I", "-", *map(str, args)],
                           input=script, capture_output=True, text=True, timeout=timeout)
        return json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else None
    except (subprocess.SubprocessError, ValueError, IndexError, OSError):
        return None


def fetch_score(o):
    """After the glasses log a decision: read the matching session's score from party A."""
    since = o["t0"] + (o["times"].get("trigger", 0) / 1000.0) - 5
    for _ in range(4):
        r = remote(REMOTE_SCORE, f"{since:.0f}")
        if r and r.get("session"):
            sc = r.get("score")
            if sc is not None and sc >= 1 << 63:
                sc -= 1 << 64
            info = {"session": r["session"], "server_decision": r.get("decision"), "version": r.get("version"),
                    "score": sc, "threshold": THRESHOLD_Q, "cos_threshold": THRESHOLD_Q / Q10_ONE}
            if sc is not None:
                info["cosine"] = sc / Q10_ONE
                info["margin"] = (sc - THRESHOLD_Q) / Q10_ONE
                info["predicted"] = "ACCEPT" if sc >= THRESHOLD_Q else "DENY"
                info["consistent"] = info["predicted"] == r.get("decision")
            with PAY.lock:
                o["detail"]["score"] = info
            PAY.publish(o)
            return
        time.sleep(1.5)
    with PAY.lock:
        o["detail"]["score"] = {"error": "서버 A에서 이 세션의 점수를 찾지 못함" if MPC_SSH else "--mpc-ssh 없음"}
    PAY.publish(o)


REMOTE_WATCH = r"""
import sqlite3, os, json, sys, re
base_row = int(sys.argv[1])
base = os.path.expanduser('~/iris-secure-data/A')
db = sqlite3.connect('file:' + base + '/party_state.sqlite3?mode=ro', uri=True)
if base_row < 0:
    print(json.dumps({'max': db.execute('select coalesce(max(rowid), 0) from sessions').fetchone()[0]}))
    sys.exit()
r = db.execute("select rowid, session, device, version, state, decision, completed_at from sessions "
               "where operation='auth' and rowid > ? order by rowid limit 1", (base_row,)).fetchone()
out = {}
if r:
    out = {'row': r[0], 'session': r[1][:8], 'device': r[2], 'version': r[3], 'state': r[4], 'decision': r[5],
           'completed_at': r[6], 'score': None}
    if r[6]:
        try:
            m = re.findall(r'(?m)^MPC_SCORE\s*=\s*(-?\d+)\s*$', open(base + '/logs/%s-A.log' % r[1]).read())
            out['score'] = int(m[-1]) if m else None
        except OSError:
            pass
print(json.dumps(out))
"""
WIRELESS_WAIT_S = 75     # QR scan + 3 photos + model on the glasses, before a server session appears
SESSION_AFTER_ACK_S = 35            # wireless: give up this long after the glasses ACKed the trigger


def score_info(r):
    sc = r.get("score")
    if sc is not None and sc >= 1 << 63:
        sc -= 1 << 64
    info = {"session": r["session"], "server_decision": r.get("decision"), "version": r.get("version"),
            "score": sc, "threshold": THRESHOLD_Q, "cos_threshold": THRESHOLD_Q / Q10_ONE}
    if sc is not None:
        info["cosine"] = sc / Q10_ONE
        info["margin"] = (sc - THRESHOLD_Q) / Q10_ONE
        info["predicted"] = "ACCEPT" if sc >= THRESHOLD_Q else "DENY"
        info["consistent"] = info["predicted"] == r.get("decision")
    return info


def watch_server(o):
    """Follow the order on party A: the first auth session created after the order is this payment.
    This is the whole progress signal when the boards run on battery (no USB)."""
    first = remote(REMOTE_WATCH, -1)
    if not first:
        return
    base_row = first["max"]
    while True:
        time.sleep(1.5)
        with PAY.lock:
            if o["final"] or PAY.cur is not o:
                return
            waited = time.time() - o["t0"]
            sent_at = o["times"].get("sent")
        r = remote(REMOTE_WATCH, base_row)
        if not r or not r.get("session"):
            # The glasses ACKed the trigger: capture + extraction take ~12 s, then the session opens on A.
            # No session 35 s after the ACK means they stopped before the servers (usually no iris found).
            after_ack = sent_at is not None and time.time() - o["t0"] - sent_at / 1000 > SESSION_AFTER_ACK_S
            if o["wireless"] and (after_ack or waited > WIRELESS_WAIT_S):
                with PAY.lock:
                    if after_ack:
                        why = ("안경이 요청을 받았지만 서버로 인증 요청이 오지 않았습니다. 대개 홍채를 찾지 못한 경우입니다 "
                               "(안경을 바로 쓰고 눈을 뜬 채 다시 시도하세요). 무선 모드라 사진별 원인은 볼 수 없습니다.")
                    else:
                        why = ("안경에서 인증 요청이 오지 않았습니다. QR을 다시 비춰 보세요. 안경이 꺼졌거나, 홍채를 찾지 "
                               "못했거나, 연속 실패로 잠시(30초) 잠긴 경우에도 이렇게 보입니다.")
                    PAY._finish(o, "fail", why, "no_session")
                return
            continue
        with PAY.lock:
            if o["final"]:
                return
            o["detail"]["server"] = {"session": r["session"], "state": r["state"], "version": r["version"]}
            if not r.get("completed_at"):
                if o["state"] in ("waiting_qr", "qr_read", "sent", "capturing"):
                    if "qr" not in o["times"] and o["wireless"]:
                        o["times"]["session"] = PAY._ms(o)
                    PAY._step(o, "mpc", "extract" if "extract" not in o["times"] else None)
                    PAY.publish(o)
                continue
            o["detail"]["score"] = score_info(r)
            o["times"]["mpc"] = o["times"].get("mpc", PAY._ms(o))
            d = r.get("decision")
            if d == "ACCEPT":
                PAY._finish(o, "ok", None, "accept")
            elif d == "DENY":
                PAY._finish(o, "fail", "본인 확인에 실패했습니다. 등록된 홍채와 일치하지 않습니다.", "deny")
            else:
                PAY._finish(o, "fail", f"인증 서버에서 처리하지 못했습니다 ({r.get('state')}).", "server")
        return


class CamNet:
    """Camera view over the phone hotspot when the CAM is not on USB (cam_scanner.c "Hotspot view").
    The CAM broadcasts "IRISCAM1 <ip> <uptime_ms> <hmac>" on UDP 45454; only a beacon with a valid
    HMAC under the view key is believed. Snapshots are asked with a growing nonce and its HMAC, so
    the key itself never goes over the air."""

    PORT = 45454

    def __init__(self, key_file):
        self.key = bytes.fromhex(json.load(open(os.path.expanduser(key_file)))["vkey"])
        self.ip, self.seen, self.last_frame = None, 0.0, None
        self.nonce = int(time.time() * 1000)

    def mac(self, msg):
        return hmac.new(self.key, msg.encode(), hashlib.sha256).digest()[:16].hex()

    def listen(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", self.PORT))
        while True:
            data, src = sock.recvfrom(256)
            parts = data.decode("ascii", "replace").split(" ")
            if parts[0] == "IRISEVT1":
                self.event(parts, src[0])
                continue
            if len(parts) != 4 or parts[0] != "IRISCAM1" or parts[1] != src[0]:
                continue
            if hmac.compare_digest(self.mac(" ".join(parts[:3])), parts[3]):
                if self.ip != parts[1]:
                    HUB.publish({"t": "camlog", "line": f"CAM on the hotspot at {parts[1]}"})
                self.ip, self.seen = parts[1], time.time()

    def event(self, parts, src):
        """Signed CAM event over the hotspot (cam_scanner.c net_event): 'qr <token>' the moment a pay QR is
        read, 'send <ok> <counter> <channel> <ms>' after the 1 s wait and the ESP-NOW send. Dropped unless the
        HMAC is good and (boot, seq) is new; ignored while the CAM is on USB (USB already reports both)."""
        if len(parts) < 5 or not hmac.compare_digest(self.mac(" ".join(parts[:-1])), parts[-1]):
            return
        try:
            boot, seq = parts[1], int(parts[2])
        except ValueError:
            return
        if boot == getattr(self, "evt_boot", None) and seq <= self.evt_seq:
            return
        self.evt_boot, self.evt_seq = boot, seq
        if HUB.cam_port_ok:
            return
        kind, args = parts[3], parts[4:-1]
        if kind == "qr" and len(args) == 1:
            det = {"t": "det", "net": True, "n": 1, "codes": [{"ok": 1, "text": args[0]}]}
            PAY.on_det(det)
        elif kind == "send" and len(args) == 4:
            try:
                ok, ctr, ch, ms = (int(x) for x in args)
            except ValueError:
                return
            e = {"src": "cam", "net": True, "t": "send", "ok": ok, "kind": "verify", "counter": ctr, "channel": ch, "tries": 1, "ms": ms}
            HUB.publish(e)
            PAY.on_send(e)

    def poll(self):
        while True:
            if HUB.cam_port_ok or not self.ip or time.time() - self.seen > 8:
                if HUB.cam_net_ok:
                    HUB.cam_net_ok = False
                    HUB.publish({"t": "port", "camnet": False})
                time.sleep(1)
                continue
            self.nonce = max(self.nonce + 1, int(time.time() * 1000))
            url = f"http://{self.ip}/snap?n={self.nonce}&m={self.mac(f'snap {self.nonce}')}"
            t0 = time.time()
            try:
                with urllib.request.urlopen(url, timeout=3) as r:
                    body, hdr = r.read(), r.headers
                if not HUB.cam_net_ok:
                    HUB.cam_net_ok = True
                    HUB.publish({"t": "port", "camnet": True})
                if body:
                    HUB.set_frame(body)
                st = hdr.get("X-Stat")
                if st:
                    try:
                        HUB.publish({"src": "cam", "net": True, **json.loads(st)})
                    except ValueError:
                        pass
                det = hdr.get("X-Det")
                if det:
                    try:
                        d = json.loads(det)
                        if d.get("frame") != self.last_frame:
                            self.last_frame = d.get("frame")
                            PAY.on_det(d)
                            HUB.publish({"src": "cam", "net": True, **d})
                    except ValueError:
                        pass
            except (OSError, ValueError):
                if HUB.cam_net_ok:
                    HUB.cam_net_ok = False
                    HUB.publish({"t": "port", "camnet": False})
                time.sleep(1)
            time.sleep(max(0.0, 0.16 - (time.time() - t0)))

    def start(self):
        threading.Thread(target=self.listen, daemon=True).start()
        threading.Thread(target=self.poll, daemon=True).start()


ENROLLED = {"at": 0, "data": None}


def enrolled(force=False):
    if force or time.time() - ENROLLED["at"] > 20:
        d = remote(REMOTE_ENROLLED)
        if d is not None:
            ENROLLED.update(at=time.time(), data=d)
    return {"at": ENROLLED["at"], "devices": ENROLLED["data"], "ssh": bool(MPC_SSH)}


S3_STAGES = [
    (re.compile(r"IRIS_PRODUCT trigger operation=(\w+) source=qr_espnow"), "s3_trigger"),
    (re.compile(r"IRIS_PRODUCT v10cam extract op=(\w+) ok=(\d+)/(\d+)"), "s3_extract"),
    (re.compile(r"IRIS_PRODUCT v10 op=(\w+) decision=(\w+) error=(\S+)"), "s3_decision"),
    (re.compile(r"IRIS_PRODUCT qr_link dropped reason=(\w+)"), "s3_dropped"),
    (re.compile(r"IRIS_PRODUCT request status=(\d+)"), "s3_request"),
    (re.compile(r"IRIS_PRODUCT (ready|trigger_wait)"), "s3_ready"),
]


class S3Log(threading.Thread):
    """Read-only: never writes to the glasses."""

    def __init__(self, port):
        super().__init__(daemon=True)
        self.port = port

    def run(self):
        while True:
            try:
                ser = open_serial(self.port, 115200)
                HUB.s3_port_ok = True
                HUB.publish({"t": "port", "s3": True})
                self.told_down = False
                buf = b""
                while True:
                    buf += ser.read(4096)
                    *lines, buf = buf.split(b"\n")
                    for raw in lines:
                        line = MAC_RE.sub("xx:xx", raw.decode("utf-8", "replace").strip())
                        if "IRIS_PRODUCT" not in line:
                            continue
                        line = line[line.index("IRIS_PRODUCT"):][:300]
                        ev = {"t": "s3log", "line": line}
                        for rx, name in S3_STAGES:
                            m = rx.search(line)
                            if m:
                                ev = {"t": name, "line": line, "g": list(m.groups())}
                                break
                        HUB.publish(ev)
                        if ev["t"] != "s3log":
                            PAY.on_s3(ev["t"], ev["g"], line)
            except (serial.SerialException, OSError) as e:
                if HUB.s3_port_ok or not getattr(self, "told_down", False):   # log a lost port once, not every retry
                    HUB.publish({"t": "port", "s3": False, "why": "USB 없음 (무선이면 정상)" if "No such file" in str(e) else str(e)[:120]})
                    self.told_down = True
                HUB.s3_port_ok = False
                time.sleep(2)


CAM = None


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "IrisPayDemo/1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 4096:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    def do_GET(self):
        path = self.path.split("?")[0]
        page = {"/": "index.html", "/index.html": "index.html", "/admin": "admin.html", "/admin.html": "admin.html"}.get(path)
        if page:
            with open(os.path.join(HERE, "web", page), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if path == "/api/enrolled":
            return self._send(200, enrolled(force="force=1" in (self.path.split("?", 1) + [""])[1]))
        if path == "/api/history":
            with PAY.lock:
                return self._send(200, [PAY.view(o) for o in PAY.history])
        if path == "/stream.mjpg":
            return self.stream()
        if path == "/events":
            return self.events()
        if path == "/api/state":
            return self._send(200, {"cam": HUB.cam_port_ok, "camnet": HUB.cam_net_ok, "s3": HUB.s3_port_ok, "cfg": HUB.cam_cfg,
                                    "power_only": HUB.power_only,
                                    "order": PAY.cur and PAY.view(PAY.cur)})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?")[0]
        body = self._json_body()
        if path == "/api/order":
            ecl = body.get("ecl") if body.get("ecl") in ("L", "M", "Q", "H") else "M"
            mode = "test" if body.get("mode") == "test" else "pay"
            amount = int(body.get("amount") or 0) if str(body.get("amount") or "0").isdigit() else 0
            o = PAY.new(mode, amount, ecl)
            return self._send(200, {**PAY.view(o), "svg": o["svg"]})
        if path == "/api/order/close":
            PAY.close()
            return self._send(200, {"ok": True})
        if path == "/api/cam":
            cmd = str(body.get("cmd", "")).strip()
            if not CMD_RE.match(cmd):
                return self._send(400, {"error": "command not allowed"})
            ok = bool(CAM and CAM.send(cmd))
            return self._send(200 if ok else 503, {"ok": ok})
        return self._send(404, {"error": "not found"})

    def stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=irisframe")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        last = -1
        try:
            while True:
                with HUB.frame_cv:
                    HUB.frame_cv.wait_for(lambda: HUB.frame_no != last, timeout=5)
                    jpg, last = HUB.frame, HUB.frame_no
                if not jpg:
                    continue
                self.wfile.write(b"--irisframe\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpg))
                self.wfile.write(jpg + b"\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        q = HUB.subscribe()
        try:
            self.wfile.write(("data: " + json.dumps({"t": "hello", "cam": HUB.cam_port_ok, "camnet": HUB.cam_net_ok, "s3": HUB.s3_port_ok, "power_only": HUB.power_only,
                                                      "cfg": HUB.cam_cfg, "order": PAY.cur and PAY.view(PAY.cur)},
                                                     ensure_ascii=False) + "\n\n").encode())
            self.wfile.flush()
            while True:
                try:
                    data = q.get(timeout=15)
                    self.wfile.write(("data: " + data + "\n\n").encode())
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            HUB.unsubscribe(q)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    global CAM
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cam", help="ESP32-CAM serial port")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--s3", help="glasses ESP32-S3 serial port (read-only log)")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--mpc-ssh", help="user@host of MPC party A (read-only: score and enrolled list)")
    ap.add_argument("--cam-view-key", help="view key file from cam_scanner/cam_wifi.py (camera over the hotspot)")
    ap.add_argument("--power-only", action="store_true",
                    help="USB cables only power the boards: never open a serial port. The CAM runs in auto mode and "
                         "sends the QR to the glasses over ESP-NOW by itself; progress and result come from party A.")
    a = ap.parse_args()
    if not a.power_only and not a.cam:
        ap.error("--cam is required unless --power-only")
    global MPC_SSH
    MPC_SSH = a.mpc_ssh
    HUB.power_only = a.power_only
    if not a.power_only:
        CAM = CamLink(a.cam, a.baud)
        CAM.start()
        threading.Thread(target=CAM.heartbeat, daemon=True).start()
    if a.cam_view_key and os.path.exists(os.path.expanduser(a.cam_view_key)):
        CamNet(a.cam_view_key).start()
    if a.s3 and not a.power_only:
        S3Log(a.s3).start()
    srv = Server(("127.0.0.1", a.port), Handler)
    how = "USB power only (no serial)" if a.power_only else f"cam {a.cam}{', s3 ' + a.s3 if a.s3 else ''}"
    print(f"IRIS pay demo: http://127.0.0.1:{a.port}  ({how})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
