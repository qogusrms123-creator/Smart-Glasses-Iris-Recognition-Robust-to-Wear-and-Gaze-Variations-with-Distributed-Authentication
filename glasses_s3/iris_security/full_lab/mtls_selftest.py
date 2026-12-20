"""Check mtls_servers.py on the Mac before a board run (no board needed).

Starts the three servers, then acts like the device: verifies each server as
mpc{i}.iris.test while connecting to 127.0.0.1, presents a temporary client
certificate signed by the lab CA (held only in memory and a temp dir), and sends
wire-v1 frames. Expected server summary:
  complete=3 (two sequential requests and one concurrent request with one template),
  template_match=3, replay=1, rejected=2 (wrong recipient, untrusted client),
  expired_partial=1 (only two of three shares).
Then the receiver-1 fault stand-ins (--faults): each fault request first delivers
share 0 to the real receiver 0, then fails on receiver 1, so expired_partial
grows by one per fault (8 in all), and no fault adds a complete request.
"""
import concurrent.futures
import datetime
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import http.client
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

HERE = Path(__file__).resolve().parent
TLS = HERE.parents[1] / ".full_lab_secrets" / "tls"
BASE = 18441


def client_files(tmp, signer_cert, signer_key, cn, tag):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
            .issuer_name(signer_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(signer_key, hashes.SHA256()))
    c, k = Path(tmp) / f"{tag}.pem", Path(tmp) / f"{tag}.key"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    return c, k


def post(index, frame, cert, key, port=None, timeout=10):
    ctx = ssl.create_default_context(cafile=str(TLS / "ca.pem"))
    ctx.load_cert_chain(cert, key)
    port = port or BASE + index
    conn = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=timeout)
    try:
        conn.sock = ctx.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout),
                                    server_hostname=f"mpc{index}.iris.test")
        conn.request("POST", "/share", body=frame, headers={"Content-Type": "application/octet-stream"})
        return conn.getresponse().status
    except (ssl.SSLError, ConnectionError, OSError, http.client.HTTPException) as error:
        if os.environ.get("MTLS_DEBUG"):
            print("post error", index, port, type(error).__name__, error, file=sys.stderr)
        return "tls_refused" if isinstance(error, ssl.SSLError) else type(error).__name__
    finally:
        conn.close()


def shares(template):
    a, b = os.urandom(16), os.urandom(16)
    return [a, b, bytes(x ^ y ^ z for x, y, z in zip(template, a, b))]


def frame(index, nonce, scope, share, op=2, version=1):
    return bytes([1, op, index]) + version.to_bytes(4, "big") + nonce + scope + share


def main():
    out = Path(tempfile.mkdtemp()) / "selftest"
    server = subprocess.Popen([sys.executable, str(HERE / "mtls_servers.py"), "--base", str(BASE),
                               "--expire", "2", "--faults", "--stall", "4", "--out", str(out)],
                              stdout=subprocess.PIPE, text=True)
    assert "ready" in server.stdout.readline()
    ca_cert = x509.load_pem_x509_certificate((TLS / "ca.pem").read_bytes())
    ca_key = serialization.load_pem_private_key((TLS / "ca.key").read_bytes(), None)
    rogue_key = ec.generate_private_key(ec.SECP256R1())
    rogue_ca = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "rogue")]))
                .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "rogue")]))
                .public_key(rogue_key.public_key()).serial_number(1)
                .not_valid_before(datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=5))
                .not_valid_after(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1))
                .sign(rogue_key, hashes.SHA256()))
    template, scope = os.urandom(16), b"iris/b4a/lab".ljust(32, b"\0")
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        cert, key = client_files(tmp, ca_cert, ca_key, "iris-device-lab", "device")
        rogue = client_files(tmp, rogue_ca, rogue_key, "iris-device-lab", "rogue")
        for run in range(2):                                     # two sequential complete requests
            nonce = os.urandom(16)
            results[f"seq{run}"] = [post(i, frame(i, nonce, scope, s), cert, key) for i, s in enumerate(shares(template))]
        nonce = os.urandom(16)                                   # one concurrent complete request
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            results["concurrent"] = list(pool.map(lambda a: post(a[0], frame(a[0], nonce, scope, a[1]), cert, key),
                                                  enumerate(shares(template))))
        results["replay"] = post(0, frame(0, nonce, scope, os.urandom(16)), cert, key)
        results["wrong_recipient"] = post(1, frame(0, os.urandom(16), scope, os.urandom(16)), cert, key)
        results["rogue_client"] = post(0, frame(0, os.urandom(16), scope, os.urandom(16)), *rogue)
        partial = os.urandom(16)
        results["partial"] = [post(i, frame(i, partial, scope, s), cert, key) for i, s in list(enumerate(shares(template)))[:2]]
        # Receiver-1 faults, as the device meets them: share 0 arrives, share 1 fails.
        faults = {"untrusted": BASE + 10, "wrong_name": BASE + 2, "reset": BASE + 11, "stall": BASE + 12,
                  "refused": BASE + 13, "http_error": BASE + 14, "no_response": BASE + 15}
        results["faults"] = {}
        for name, port in faults.items():
            nonce, parts = os.urandom(16), shares(template)
            first = post(0, frame(0, nonce, scope, parts[0]), cert, key)
            t0 = time.monotonic()
            outcome = post(1, frame(1, nonce, scope, parts[1]), cert, key, port=port, timeout=2)
            results["faults"][name] = [first, outcome, round(time.monotonic() - t0, 1)]
        time.sleep(3)
    server.terminate()
    server.wait(10)
    summary = json.loads(Path(f"{out}.json").read_text())
    print("client", json.dumps(results))
    print("server", json.dumps(summary))
    expected = {"complete": 3, "template_match": 3, "template_mismatch": 0, "replay": 1, "expired_partial": 8,
                "fault_untrusted": 1, "fault_reset": 1, "fault_stall": 1, "fault_http_error": 1,
                "fault_no_response": 1}
    f = results["faults"]
    faults_ok = all(v[0] == 200 and v[1] != 200 for v in f.values()) and f["http_error"][1] == 503 \
        and f["untrusted"][1] == "tls_refused" and f["wrong_name"][1] == "tls_refused" and f["stall"][2] < 3.5
    ok = all(summary[k] == v for k, v in expected.items()) and results["rogue_client"] == "tls_refused" \
        and results["wrong_recipient"] == 400 and results["replay"] == 409 and faults_ok
    print("MTLS_SELFTEST", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
