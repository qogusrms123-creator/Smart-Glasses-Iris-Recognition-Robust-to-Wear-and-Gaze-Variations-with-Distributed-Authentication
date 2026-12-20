"""Byte-exact checks of the C library against Python (stdlib + cryptography) and RFC 8032.

    python tests/test_vectors.py <path to built vectors binary> [--shots <dir with P*.jsonl>]
Prints only pass/fail counts (no embeddings, no templates).
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import random
import struct
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hd3_spec  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402

RFC8032 = [  # (secret, public, message, signature) - RFC 8032 section 7.1, tests 1, 2, 3 and SHA(abc)
    ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
     "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
     "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
    ("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
     "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
     "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
]


class Driver:
    def __init__(self, exe):
        self.p = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def __call__(self, *parts):
        self.p.stdin.write(" ".join(parts) + "\n")
        self.p.stdin.flush()
        return self.p.stdout.readline().rstrip("\n")


def canonical(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("exe")
    ap.add_argument("--shots", type=Path)
    ap.add_argument("--random", type=int, default=3000)
    a = ap.parse_args()
    d, rnd = Driver(a.exe), random.Random(20261207)
    res = {}

    def check(name, ok):
        r = res.setdefault(name, [0, 0])
        r[0 if ok else 1] += 1

    # SHA-256 / HMAC: edge lengths around the 55/56/64-byte padding boundaries + random
    for n in list(range(0, 130)) + [rnd.randrange(130, 5000) for _ in range(40)]:
        m = os.urandom(n)
        check("sha256", d("sha", m.hex()) == hashlib.sha256(m).hexdigest())
        k = os.urandom(rnd.choice([1, 16, 32, 63, 64, 65, 100]))
        check("hmac_sha256", d("hmac", k.hex(), m.hex()) == hmac.new(k, m, hashlib.sha256).hexdigest())
    # base64 round trip and equality with Python
    for n in range(0, 70):
        m = os.urandom(n)
        enc, rt = d("b64", m.hex()).split(" ") if n else (d("b64").split(" ") + [""])[:2]
        check("base64", enc == base64.b64encode(m).decode() and rt == "RT")
    # Ed25519: RFC 8032 vectors, then random keys/messages against `cryptography`
    for sk, pk, msg, sig in RFC8032:
        check("ed25519_rfc8032_pub", d("pub", sk) == pk)
        check("ed25519_rfc8032_sig", d("sign", sk, msg) == sig)
    for _ in range(200):
        seed, m = os.urandom(32), os.urandom(rnd.randrange(0, 900))
        k = Ed25519PrivateKey.from_private_bytes(seed)
        pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        check("ed25519_pub_vs_cryptography", d("pub", seed.hex()) == pub.hex())
        check("ed25519_sig_vs_cryptography", d("sign", seed.hex(), m.hex()) == k.sign(m).hex())
    # Envelope: genuine canonical replies verify; any change to body or sig, or extra keys, fails
    for i in range(100):
        k = Ed25519PrivateKey.from_private_bytes(os.urandom(32))
        pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
        body = {"v": 4, "purpose": "iris-party-receipt", "role": "ABC"[i % 3], "session": os.urandom(16).hex(),
                "status": "COMPLETE", "metrics": {"t": rnd.random() * 10, "n": [1, 2.5, None]}, "decision": None,
                "note": "q\"\\/é☃"}
        env = {"body": body, "sig": base64.b64encode(k.sign(canonical(body))).decode()}
        raw = canonical(env).decode()
        r = d("env", pub, raw)
        check("envelope_valid", r == "OK " + canonical(body).decode())
        bad = raw.replace('"COMPLETE"', '"COMPLETF"')
        check("envelope_tampered_body", d("env", pub, bad) == "BAD")
        sig = base64.b64decode(env["sig"]); sig = sig[:5] + bytes([sig[5] ^ 1]) + sig[6:]
        check("envelope_tampered_sig", d("env", pub, canonical({"body": body, "sig": base64.b64encode(sig).decode()}).decode()) == "BAD")
        check("envelope_extra_key", d("env", pub, canonical({**env, "x": 1}).decode()) == "BAD")
        other = Ed25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
        check("envelope_wrong_key", d("env", other, raw) == "BAD")
    # HD3 + Q10: key derivation and the template, random float32 vectors and (optionally) real C2 shots
    vecs = []
    for _ in range(a.random):
        v = [struct.unpack("<f", struct.pack("<f", rnd.gauss(0, 1) * rnd.choice([1e-3, 1, 50])))[0] for _ in range(128)]
        vecs.append(v)
    if a.shots:
        for f in sorted(a.shots.glob("P*.jsonl")):
            for line in open(f):
                e = json.loads(line)["embedding"]
                vecs.append([struct.unpack("<f", struct.pack("<f", x))[0] for x in e])
    norm_ok = 0
    for i, v in enumerate(vecs):
        root, dev, ver = os.urandom(32), "glass-%04d" % rnd.randrange(10000), rnd.randrange(1, 50)
        key = hd3_spec.derive_key(root, dev, ver)
        check("hd3_key", d("key", root.hex(), dev, str(ver)) == key.hex())
        want = hd3_spec.hd3_q10(v, key)
        got = d("hd3", key.hex(), struct.pack("<128f", *v).hex())
        check("hd3_q10_exact", got == ",".join(map(str, want)))
        ss = sum(x * x for x in want)
        norm_ok += 1038090 <= ss <= 1059062
    res["hd3_norm_in_circuit_band"] = [norm_ok, len(vecs) - norm_ok]
    # orthogonality sanity: dot products preserved (cosine vs Q10 dot / 2^20)
    worst = 0.0
    for _ in range(200):
        key = os.urandom(32)
        x, y = rnd.choice(vecs), rnd.choice(vecs)
        nx, ny = sum(t * t for t in x) ** .5, sum(t * t for t in y) ** .5
        cos = sum(p * q for p, q in zip(x, y)) / nx / ny
        qx, qy = hd3_spec.hd3_q10(x, key), hd3_spec.hd3_q10(y, key)
        worst = max(worst, abs(sum(p * q for p, q in zip(qx, qy)) / 2 ** 20 - cos))
    res["hd3_dot_preserved_max_abs_err"] = round(worst, 5)
    d.p.stdin.close()
    d.p.wait()
    print(json.dumps({"vectors": len(vecs), "results": res}, indent=1))
    bad = sum(v[1] for k, v in res.items() if isinstance(v, list) and k != "hd3_norm_in_circuit_band")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
