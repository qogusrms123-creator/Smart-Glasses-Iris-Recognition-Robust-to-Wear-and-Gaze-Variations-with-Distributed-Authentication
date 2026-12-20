#!/usr/bin/env python3
"""Public mTLS ingress for the glasses (2026-12-07; PROXY/ClientHello race fixed 2026-12-08). Python >= 3.11, stdlib only.

Internet --(Tailscale Funnel, raw TCP passthrough, TLS untouched)--> 127.0.0.1:<listen> (this proxy)
         --(plain HTTP over the node's own Tailscale address)--> party_node 18811 / coordinator 18810

* TLS 1.2+ with a REQUIRED client certificate from the device CA (glasses only; no cert, no HTTP at all).
* The certificate CN is the device id: /session/start, */prepare and register requests must name that device.
* Only device endpoints are forwarded (admin, monitor and unknown paths never reach the node).
* Keep-alive towards the glasses (one TLS handshake per authentication), one short upstream request each.
* A party listener may also carry the coordinator's /session/start ("coordinator_upstream"), so glasses whose
  coordinator runs on the same node need one TLS connection there instead of two (12-08: a handshake is ~0.9 s CPU).
* PROXY v1 header from Funnel (real client IP), per-IP handshake limit, per-certificate token bucket, header/body limits, idle timeouts, revoked-serial list reloaded on change.
Logs one line per request (device, serial, path, status, ms); never bodies.

    iris_ingress.py --config /etc/iris-ingress/ingress.json
"""
import argparse
import asyncio
import json
import logging
import os
import re
import socket
import ssl
import time

ROUTES = {
    "party": {
        "POST": {"/nonce", "/auth/prepare", "/auth/reserve", "/auth/run", "/auth/cancel", "/auth/release",
                 "/enroll/prepare", "/enroll/stage", "/enroll/activate",
                 "/device/register/prepare", "/device/register/activate"},
        "GET": {"/health"},
    },
    "coordinator": {"POST": {"/session/start"}, "GET": {"/health"}},
}
STATUS_RE = re.compile(r"^/status/[0-9a-f]{32}$")
DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
MAX_HEADER, MAX_BODY, MAX_REPLY = 8192, 14000, 256 * 1024
IDLE_S, UPSTREAM_S, MAX_REQ_PER_CONN = 30, 15, 400
RATE, BURST = 20.0, 80.0                  # requests / s per certificate (status polling included)
REASONS = {200: "OK", 202: "Accepted", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
           409: "Conflict", 413: "Payload Too Large", 429: "Too Many Requests", 502: "Bad Gateway", 503: "Service Unavailable"}

log = logging.getLogger("iris-ingress")


class Revoked:
    def __init__(self, path):
        self.path, self.mtime, self.serials = path, None, set()

    def __contains__(self, serial):
        if self.path:
            try:
                m = os.stat(self.path).st_mtime
                if m != self.mtime:
                    with open(self.path) as f:
                        self.serials = {l.split("#")[0].strip().lower() for l in f if l.split("#")[0].strip()}
                    self.mtime = m
            except FileNotFoundError:
                self.serials, self.mtime = set(), None
        return serial in self.serials


class Bucket:
    def __init__(self):
        self.state = {}

    def take(self, key, rate=RATE, burst=BURST):
        now = time.monotonic()
        tokens, last = self.state.get(key, (burst, now))
        tokens = min(burst, tokens + (now - last) * rate)
        if tokens < 1:
            self.state[key] = (tokens, now)
            return False
        self.state[key] = (tokens - 1, now)
        if len(self.state) > 10000:
            self.state.clear()
        return True


def peer_identity(writer):
    obj = writer.get_extra_info("ssl_object")
    cert = obj.getpeercert() if obj else None
    if not cert:
        return None, None
    cn = next((v for rdn in cert.get("subject", ()) for k, v in rdn if k == "commonName"), None)
    return cn, cert.get("serialNumber", "").lower()


def reply(status, obj, keep=True):
    body = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
    return head(status, len(body), keep) + body


def head(status, n, keep):
    return (f"HTTP/1.1 {status} {REASONS.get(status, 'Status')}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {n}\r\nCache-Control: no-store\r\n"
            f"Connection: {'keep-alive' if keep else 'close'}\r\n\r\n").encode()


def device_named(path, body):
    """The device id a request speaks for (None if the endpoint carries none)."""
    try:
        obj = json.loads(body)
    except ValueError:
        return False
    if not isinstance(obj, dict):
        return False
    if path == "/session/start":
        return obj.get("device")
    if path.endswith("/prepare") and path != "/device/register/prepare":
        m = obj.get("message")
        return m.get("device") if isinstance(m, dict) else False
    if path == "/device/register/prepare":
        r = obj.get("request")
        return r.get("device") if isinstance(r, dict) else False
    return None


async def forward(upstream, method, path, body, bearer):
    host, port = upstream
    r, w = await asyncio.wait_for(asyncio.open_connection(host, port), 5)
    try:
        req = [f"{method} {path} HTTP/1.1", f"Host: {host}:{port}", "Connection: close"]
        if body is not None:
            req += ["Content-Type: application/json", f"Content-Length: {len(body)}"]
        if bearer:
            req.append(f"Authorization: {bearer}")
        w.write(("\r\n".join(req) + "\r\n\r\n").encode() + (body or b""))
        await w.drain()
        async def read_all():
            buf = bytearray()
            while len(buf) <= MAX_REPLY:
                chunk = await r.read(65536)
                if not chunk:
                    return bytes(buf)
                buf += chunk
            raise ValueError("upstream_reply_too_large")
        data = await asyncio.wait_for(read_all(), UPSTREAM_S)
    finally:
        w.close()
    hdr, _, rest = data.partition(b"\r\n\r\n")
    lines = hdr.decode("latin-1").split("\r\n")
    status = int(lines[0].split()[1])
    n = next((int(l.split(":", 1)[1]) for l in lines[1:] if l.lower().startswith("content-length:")), len(rest))
    if n != len(rest):
        raise ValueError("upstream_short_reply")
    return status, rest


PROXY_RE = re.compile(r"^PROXY (?:TCP4|TCP6) (\S+) \S+ \d+ \d+\r\n$|^PROXY UNKNOWN[^\r]*\r\n$")
PROXY_MAX = 107                           # longest PROXY v1 line, CRLF included


async def take_proxy_line(loop, sock):
    """Consume exactly the PROXY v1 line: peek, then recv only its length, so the TLS ClientHello behind it stays
    in the kernel for the TLS layer. (Reading the line through a StreamReader and then start_tls loses a
    ClientHello that arrived in the same read: the handshake then hangs until the client times out.)"""
    seen = -1
    while True:
        ready = loop.create_future()
        loop.add_reader(sock.fileno(), lambda: ready.done() or ready.set_result(None))
        try:
            await ready
        finally:
            loop.remove_reader(sock.fileno())
        data = sock.recv(PROXY_MAX, socket.MSG_PEEK)
        if not data:
            raise ConnectionError("closed_before_proxy_header")
        i = data.find(b"\r\n")
        if i >= 0:
            return sock.recv(i + 2)
        if len(data) >= PROXY_MAX:
            raise ValueError("proxy_header_too_long")
        if len(data) == seen:             # partial line still waiting for its rest: do not spin
            await asyncio.sleep(0.01)
        seen = len(data)


async def serve_conn(sock, kind, upstream, revoked, bucket, ctx, proxy_protocol, coordinator=None):
    loop = asyncio.get_running_loop()
    try:
        peer = sock.getpeername()[0]
    except OSError:
        peer = "?"
    try:
        if proxy_protocol:            # Funnel --proxy-protocol 1: real client address before the TLS bytes
            line = await asyncio.wait_for(take_proxy_line(loop, sock), 5)
            m = PROXY_RE.match(line.decode("latin-1"))
            if not m:
                sock.close()
                return
            peer = m.group(1) or peer
        if not bucket.take("ip:" + peer, rate=2.0, burst=20.0):      # handshake flood guard per source address
            sock.close()
            return
        reader = asyncio.StreamReader(limit=MAX_HEADER)
        protocol = asyncio.StreamReaderProtocol(reader)
        transport, _ = await loop.connect_accepted_socket(lambda: protocol, sock, ssl=ctx, ssl_handshake_timeout=10)
        writer = asyncio.StreamWriter(transport, protocol, reader, loop)
    except (asyncio.TimeoutError, ValueError, ConnectionError, ssl.SSLError, OSError):
        log.info("handshake failed peer=%s", peer)
        sock.close()
        return
    cn, serial = peer_identity(writer)
    if not cn or not DEVICE_RE.fullmatch(cn) or serial in revoked:
        log.warning("reject cert cn=%s serial=%s peer=%s", cn, serial, peer)
        writer.close()
        return
    try:
        for _ in range(MAX_REQ_PER_CONN):
            try:
                raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), IDLE_S)
            except (asyncio.IncompleteReadError, asyncio.TimeoutError, asyncio.LimitOverrunError, ConnectionError):
                return
            t0 = time.monotonic()
            lines = raw.decode("latin-1").split("\r\n")
            parts = lines[0].split(" ")
            if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
                writer.write(reply(400, {"error": "bad_request_line"}, False)); return
            method, path, version = parts
            headers = {}
            for l in lines[1:]:
                if ":" in l:
                    k, v = l.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            keep = version == "HTTP/1.1" and headers.get("connection", "").lower() != "close"
            if "transfer-encoding" in headers:
                writer.write(reply(400, {"error": "chunked_not_supported"}, False)); return
            try:
                n = int(headers.get("content-length", "0"))
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                writer.write(reply(413, {"error": "bad_payload_length"}, False)); return
            body = await asyncio.wait_for(reader.readexactly(n), IDLE_S) if n else None
            to_coordinator = coordinator is not None and method == "POST" and path == "/session/start"
            allowed = (to_coordinator or path in ROUTES[kind].get(method, ())
                       or (kind == "party" and method == "GET" and STATUS_RE.fullmatch(path)))
            if not allowed:
                status, out = 404, reply(404, {"error": "not_found"}, keep)
            elif not bucket.take(serial):
                status, out = 429, reply(429, {"error": "ingress_rate_limited"}, keep)
            elif method == "POST" and (body is None or device_named(path, body) not in (None, cn)):
                status, out = 403, reply(403, {"error": "certificate_device_mismatch"}, keep)
            else:
                try:
                    status, data = await forward(coordinator if to_coordinator else upstream, method, path,
                                                 body if method == "POST" else None,
                                                 headers.get("authorization"))
                    out = head(status, len(data), keep) + data
                except Exception as e:  # noqa: BLE001 - upstream down / timeout -> 502, connection stays usable
                    status, out = 502, reply(502, {"error": "upstream_unavailable"}, keep)
                    log.warning("upstream %s: %s", path, type(e).__name__)
            writer.write(out)
            await writer.drain()
            log.info("%s %s %s %s %s %d %dms", peer, cn, serial[-8:], method,
                     path if not path.startswith("/status/") else "/status/*", status, (time.monotonic() - t0) * 1000)
            if not keep:
                return
    except (ConnectionError, asyncio.IncompleteReadError, asyncio.TimeoutError, ssl.SSLError):
        return
    finally:
        try:
            writer.close()
        except Exception:  # noqa: BLE001
            pass


def tls_context(cfg):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")
    ctx.options |= ssl.OP_NO_COMPRESSION | ssl.OP_CIPHER_SERVER_PREFERENCE
    ctx.load_cert_chain(cfg["server_cert"], cfg["server_key"])
    ctx.load_verify_locations(cfg["device_ca"])
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.verify_flags |= ssl.VERIFY_X509_STRICT
    return ctx


async def main_async(cfg):
    ctx, revoked, bucket = tls_context(cfg), Revoked(cfg.get("revoked_serials")), Bucket()
    pp = bool(cfg.get("proxy_protocol", False))
    loop, tasks, loops = asyncio.get_running_loop(), set(), []

    async def accept_forever(lsock, kind, upstream, coordinator):
        while True:                   # own accept loop: the connection is not read until serve_conn says so
            try:
                sock, _ = await loop.sock_accept(lsock)
            except OSError as e:      # EMFILE and the like: back off, keep listening
                log.warning("accept: %s", type(e).__name__)
                await asyncio.sleep(0.5)
                continue
            sock.setblocking(False)
            t = asyncio.create_task(serve_conn(sock, kind, upstream, revoked, bucket, ctx, pp, coordinator))
            tasks.add(t)
            t.add_done_callback(tasks.discard)

    for l in cfg["listeners"]:
        host, port = l["listen"].rsplit(":", 1)
        uh, up = l["upstream"].rsplit(":", 1)
        kind, upstream = l["kind"], (uh, int(up))
        if kind not in ROUTES:
            raise SystemExit("unknown listener kind " + kind)
        coordinator = None
        if l.get("coordinator_upstream"):
            if kind != "party":
                raise SystemExit("coordinator_upstream only on a party listener")
            ch, cp = l["coordinator_upstream"].rsplit(":", 1)
            coordinator = (ch, int(cp))
        lsock = socket.create_server((host, int(port)), backlog=128)
        lsock.setblocking(False)
        loops.append(accept_forever(lsock, kind, upstream, coordinator))
        log.info("listening %s -> %s (%s, proxy_protocol=%s%s)", l["listen"], l["upstream"], kind, pp,
                 ", /session/start -> " + l["coordinator_upstream"] if coordinator else "")
    await asyncio.gather(*loops)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--config", required=True)
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = json.load(open(a.config))
    cred = os.environ.get("CREDENTIALS_DIRECTORY")          # systemd LoadCredential= (key never on a readable path)
    if cred:
        for k in ("server_cert", "server_key", "device_ca"):
            if not os.path.isabs(cfg[k]):
                cfg[k] = os.path.join(cred, cfg[k])
    asyncio.run(main_async(cfg))


if __name__ == "__main__":
    main()
