"""Three mock MPC receivers over mutual TLS for the TLS RAM lab (TEST ONLY).

Each server i listens on port BASE+i with certificate mpc{i}.iris.test, requires
a client certificate from the lab CA, and accepts POST /share with the 71-byte
wire-v1 frame: version, operation, recipient, key version (BE), nonce[16],
scope[32], share[16].

Checks per request (all three servers share state):
  - frame size, version, operation, recipient == server index, client CN
  - one share per (nonce, server); a repeat is rejected (409), including any
    share for a nonce whose request already completed or expired
  - a request is complete when all three shares arrive; partial requests
    expire after --expire seconds
  - lab only: XOR of the three shares is compared across complete requests of
    the same scope, which must match while the device reuses one template.
Share values and templates are never written to disk or printed.

With --faults, faulty stand-ins also listen (error-path lab, TLS_LAB_GUIDE.md).
None of them ever stores a share; fault_* counts show that the device reached each one.
The TCP-level ones (reset, stall, refused) serve any receiver index; the TLS ones
carry receiver 1's certificate, except drip, which has one port per receiver.
  base+10 untrusted    TLS with an mpc1.iris.test certificate from a throwaway CA
  base+11 reset        accepts TCP and closes at once
  base+12 stall        accepts TCP and sends nothing for --stall seconds
  base+13 refused      (nothing listens)
  base+14 http_error   valid mutual TLS, answers 503
  base+15 no_response  valid mutual TLS, reads the request, closes without answering
  base+16..18 drip0..2 valid mutual TLS as receiver 0..2, reads the request, then sends a
                       200 response one byte every --drip seconds (about 60 bytes), so
                       every single wait is short but the whole answer takes minutes.
                       drip_cut counts connections the device closed before the end;
                       drip_hold_max_s is the longest a connection stayed open.
(wrong_name needs no server: the device sends receiver 1's share to base+2.)

Usage: python mtls_servers.py [--base 8441] [--expire 15] [--faults] [--stall 20] [--drip 1] [--out logs/tls_server_<ts>]
Stop with Ctrl-C or SIGTERM; a JSON summary is written on exit.
"""
import argparse
import datetime
import hashlib
import json
import signal
import socket
import ssl
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
TLS = HERE.parents[1] / ".full_lab_secrets" / "tls"
FRAME = 7 + 16 + 32 + 16
SERVERS = 3
DEVICE_CN = "iris-device-lab"
FAULTS = {"untrusted": 10, "reset": 11, "stall": 12, "refused": 13, "http_error": 14, "no_response": 15,
          "drip0": 16, "drip1": 17, "drip2": 18}
DRIP_RESPONSE = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"


class State:
    def __init__(self, expire):
        self.lock = threading.Lock()
        self.expire = expire
        self.pending = {}          # nonce -> {index: share, "t": first arrival, "scope": scope}
        self.closed = set()        # nonces of completed or expired requests (one-time use)
        self.reference = {}        # scope digest -> template digest (memory only)
        self.counts = {k: 0 for k in ("accepted", "rejected", "replay", "complete", "template_match",
                                      "template_mismatch", "expired_partial")}
        self.counts.update({f"fault_{name}": 0 for name in FAULTS if name != "refused"})
        self.counts.update({"drip_cut": 0, "drip_finished": 0, "drip_hold_max_s": 0.0})
        self.rows = []

    def sweep(self, now):
        for nonce in [n for n, p in self.pending.items() if now - p["t"] > self.expire]:
            del self.pending[nonce]
            self.closed.add(nonce)
            self.counts["expired_partial"] += 1

    def accept(self, index, op, key_version, nonce, scope, share):
        now = time.monotonic()
        with self.lock:
            self.sweep(now)
            if nonce in self.closed:
                self.counts["replay"] += 1
                return 409
            entry = self.pending.setdefault(nonce, {"t": now, "scope": scope})
            if index in entry or entry["scope"] != scope:
                self.counts["replay"] += 1
                return 409
            entry[index] = share
            self.counts["accepted"] += 1
            if all(i in entry for i in range(SERVERS)):
                template = bytes(a ^ b ^ c for a, b, c in zip(entry[0], entry[1], entry[2]))
                digest = hashlib.sha256(template).digest()
                key = hashlib.sha256(scope + key_version.to_bytes(4, "big")).hexdigest()
                ref = self.reference.setdefault(key, digest)
                self.counts["template_match" if ref == digest else "template_mismatch"] += 1
                self.counts["complete"] += 1
                del self.pending[nonce]
                self.closed.add(nonce)
            return 200


HANDSHAKE_TIMEOUT = 10.0


class TLSHandshake:
    """Run the TLS handshake in the connection's own thread, with a time limit.

    Wrapping the listening socket with the default do_handshake_on_connect=True runs
    every handshake inside accept(), in the single accept loop, with no timeout: one
    client that stops mid-handshake (the board's radio dropping, 12월 3일) blocks that
    receiver for every later client. The listener is wrapped with
    do_handshake_on_connect=False and each handler finishes the handshake here.
    """
    timeout = HANDSHAKE_TIMEOUT   # StreamRequestHandler applies it to every read and write

    def setup(self):
        self.request.settimeout(self.timeout)
        self.request.do_handshake()
        super().setup()


class TLSServer(ThreadingHTTPServer):
    def __init__(self, address, handler, context):
        super().__init__(address, handler)
        self.socket = context.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)

    def handle_error(self, request, client_address):
        pass   # failed handshakes and dropped peers are expected in the error-path lab


def handler_for(index, state, writer):
    class Handler(TLSHandshake, BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def reply(self, code):
            body = b"ok" if code == 200 else b"no"
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            t0 = time.time()
            peer = self.connection.getpeercert() or {}
            cn = dict(x[0] for x in peer.get("subject", ())).get("commonName")
            length = int(self.headers.get("Content-Length", "0"))
            data = self.rfile.read(length) if 0 < length <= 4096 else b""
            code = 400
            if cn != DEVICE_CN:
                code = 403
            elif self.path == "/share" and len(data) == FRAME and data[0] == 1 and data[1] in (1, 2) \
                    and data[2] == index:
                key_version = int.from_bytes(data[3:7], "big")
                nonce, scope, share = data[7:23], data[23:55], data[55:71]
                code = state.accept(index, data[1], key_version, nonce, scope, share)
            if code not in (200, 409):
                with state.lock:
                    state.counts["rejected"] += 1
            self.reply(code)
            writer(index, t0, code, data[7:11].hex() if len(data) == FRAME else "-", self.connection)

    return Handler


def count(state, key):
    with state.lock:
        state.counts[key] += 1


def server_context(cert, key):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    ctx.load_verify_locations(TLS / "ca.pem")
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def rogue_mpc1(folder):
    """mpc1.iris.test certificate and key signed by a CA the device does not trust."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Rogue CA")])
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mpc1.iris.test")]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("mpc1.iris.test")]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    c, k = Path(folder) / "rogue_mpc1.pem", Path(folder) / "rogue_mpc1.key"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    return c, k


def drip(handler, state, interval):
    """Send the response one byte at a time until done or the device closes the connection."""
    start = time.monotonic()
    try:
        for i in range(len(DRIP_RESPONSE)):
            handler.wfile.write(DRIP_RESPONSE[i:i + 1])
            handler.wfile.flush()
            time.sleep(interval)
        outcome = "drip_finished"
    except OSError:                # the device shut the connection down
        outcome = "drip_cut"
    held = time.monotonic() - start
    with state.lock:
        state.counts[outcome] += 1
        state.counts["drip_hold_max_s"] = round(max(state.counts["drip_hold_max_s"], held), 3)


def fault_handler(name, state, interval):
    class Handler(TLSHandshake, BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            count(state, f"fault_{name}")
            length = int(self.headers.get("Content-Length", "0"))
            if 0 < length <= 4096:
                self.rfile.read(length)   # discarded: a fault receiver never stores a share
            self.close_connection = True
            if name.startswith("drip"):
                drip(self, state, interval)
            elif name == "http_error":
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
            # no_response: return without a status line; the server closes the socket

    return Handler


def raw_fault(port, name, state, hold):
    listener = socket.create_server(("0.0.0.0", port))

    def serve():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                if listener.fileno() == -1:
                    return            # closed at shutdown
                continue
            count(state, f"fault_{name}")
            if name == "reset":
                conn.close()
            else:
                threading.Thread(target=lambda c=conn: (time.sleep(hold), c.close()), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return listener


def start_faults(base, state, hold, interval, folder):
    servers, listeners = [], []
    rogue = rogue_mpc1(folder)
    for name, offset in FAULTS.items():
        port = base + offset
        if name in ("reset", "stall"):
            listeners.append(raw_fault(port, name, state, hold))
        elif name != "refused":
            index = name[-1] if name.startswith("drip") else "1"
            cert = rogue if name == "untrusted" else (TLS / f"mpc{index}.pem", TLS / f"mpc{index}.key")
            httpd = TLSServer(("0.0.0.0", port), fault_handler(name, state, interval), server_context(*cert))
            if name == "untrusted":   # the device aborts the handshake before any request; count the accept
                accept = httpd.socket.accept

                def counted_accept(accept=accept):
                    try:
                        return accept()
                    finally:
                        count(state, "fault_untrusted")
                httpd.get_request = counted_accept
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            servers.append(httpd)
    return servers, listeners


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=int, default=8441)
    parser.add_argument("--expire", type=float, default=15.0)
    parser.add_argument("--faults", action="store_true", help="also start the fault stand-ins")
    parser.add_argument("--stall", type=float, default=20.0, help="seconds the stall fault holds a connection")
    parser.add_argument("--drip", type=float, default=1.0, help="seconds between the drip fault's bytes")
    parser.add_argument("--out", type=Path, default=HERE / "logs" / f"tls_server_{datetime.datetime.now():%Y%m%d_%H%M%S}")
    args = parser.parse_args()
    args.out.parent.mkdir(exist_ok=True)
    state = State(args.expire)
    csv = open(f"{args.out}.csv", "w", buffering=1)
    csv.write("time,server,status,nonce_prefix,tls,cipher\n")
    csv_lock = threading.Lock()

    def writer(index, t0, code, nonce, conn):
        cipher = conn.cipher() or ("-", "-", 0)
        with csv_lock:
            csv.write(f"{t0:.3f},{index},{code},{nonce},{conn.version()},{cipher[0]}\n")

    servers, listeners = [], []
    for i in range(SERVERS):
        httpd = TLSServer(("0.0.0.0", args.base + i), handler_for(i, state, writer),
                          server_context(TLS / f"mpc{i}.pem", TLS / f"mpc{i}.key"))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        servers.append(httpd)
    scratch = tempfile.TemporaryDirectory()
    if args.faults:
        fault_servers, listeners = start_faults(args.base, state, args.stall, args.drip, scratch.name)
        servers += fault_servers
    print(f"IRIS_TLS_SERVERS ready ports={args.base}-{args.base + SERVERS - 1} faults={int(args.faults)}", flush=True)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        while not stop.wait(1.0):
            with state.lock:
                state.sweep(time.monotonic())
    except KeyboardInterrupt:
        pass
    for httpd in servers:
        httpd.shutdown()
    for listener in listeners:
        listener.close()
    scratch.cleanup()
    with state.lock:
        state.sweep(time.monotonic() + args.expire + 1)
        summary = dict(state.counts)
    Path(f"{args.out}.json").write_text(json.dumps(summary, indent=2))
    print("IRIS_TLS_SERVERS summary " + json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
