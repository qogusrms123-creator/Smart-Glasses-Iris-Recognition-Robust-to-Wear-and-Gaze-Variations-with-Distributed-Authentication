"""Glasses C2 embeddings -> keyed rotation (cancelable) -> Q10 -> V10 MPC cluster, 2026-12-07.

Plays the glasses' security step on the Mac with embeddings the glasses produced in the 12-04 exposure
test, then runs the teammate's V10 client (glass_client.py) against the live A/B/C cluster with every
HTTP call timed. One device; each person is enrolled as a new template version (authorize-version on
A, B and C over SSH), then every shot of every person is used as a probe.

Recorded per run (statistics only, no vectors): expected decision from the plain Q10 dot product,
the MPC decision, wall time, per-call time and bytes, and the session id (for the MP-SPDZ party logs).

  python live_mpc_eval.py --client <FINAL_MPC_SERVER_V10/iris-secure> --lab ~/IrisMPCLab/maclab-20261207 \
      --shots <reports/exposure_tests/c2_20261204> --out live_mpc_eval_20261207.json
"""
import argparse
import contextlib
import hashlib
import hmac
import io
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

HERE = Path(__file__).resolve().parent


def rotation(key, n=128):
    """Same keyed Haar rotation as cancelable_eval.rotation (kept here: no onnxruntime needed)."""
    seed = hmac.new(key, b"rot", hashlib.sha256).digest()
    rng = np.random.default_rng(int.from_bytes(seed[:16], "big"))
    q, r = np.linalg.qr(rng.standard_normal((n, n)))
    return q * np.sign(np.diag(r))

SERVERS = {"A": "qogusrms123@100.68.99.44", "B": "ubuntu@100.73.247.20", "C": "azureuser@100.116.230.106"}
DEMO_THRESHOLD, C2_FAR_0001, C2_FAR_001 = 838861, 719557, 559759   # circuit units (dot of Q10 ints)
SCOPE = b"iris-mpc-v10|model=C2|maclab"


def rot_key(root, version):
    return hmac.new(root, b"iris-rot|" + SCOPE + b"|v%d" % version, hashlib.sha256).digest()


def device_step(z, key):
    """What the glasses would do after C2: normalise, rotate with the device key, Q10."""
    t0 = time.perf_counter()
    z = np.asarray(z, dtype=np.float64)
    z = z / np.linalg.norm(z)
    p = rotation(key) @ z
    q = np.clip(np.rint(p * 1024), -1024, 1024).astype(int)
    return [int(v) for v in q], time.perf_counter() - t0


def authorize(device, version):
    for role, host in SERVERS.items():
        cmd = (f"cd ~/MP-SPDZ/iris-secure-v10 && python3 party_node.py authorize-version "
               f"--role {role} --device {device} --version {version}")
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", host, cmd], capture_output=True, text=True, timeout=60)
        if "AUTHORIZED" not in r.stdout:
            raise SystemExit(f"authorize-version {role}: {r.stdout}{r.stderr}")


class Meter:
    def __init__(self, gc):
        self.gc, self.calls = gc, []
        self.post, self.get = gc.post, gc.get
        gc.post, gc.get = self._post, self._get

    def _post(self, base, path, obj, timeout=12):
        t0 = time.perf_counter()
        try:
            out = self.post(base, path, obj, timeout=timeout)
            return out
        finally:
            self.calls.append({"m": "POST", "host": base.split("//")[1].split(":")[0], "path": path.split("/status/")[0],
                               "s": time.perf_counter() - t0, "req_bytes": len(self.gc.canonical(obj))})

    def _get(self, base, path, timeout=12, headers=None):
        t0 = time.perf_counter()
        try:
            return self.get(base, path, timeout=timeout, headers=headers)
        finally:
            self.calls.append({"m": "GET", "host": base.split("//")[1].split(":")[0],
                               "path": "/status" if path.startswith("/status/") else path,
                               "s": time.perf_counter() - t0, "req_bytes": 0})


def run(gc, meter, args, operation, vector, version, lab):
    vec_file = lab / f"vec_{secrets.token_hex(4)}.json"
    fd = os.open(vec_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(vector, f)
    a = SimpleNamespace(**vars(args.base), operation=operation, version=version, vector=str(vec_file), kind="accept")
    meter.calls.clear()
    out = io.StringIO()
    t0 = time.perf_counter()
    try:
        with contextlib.redirect_stdout(out):
            fn = gc.run_enroll if operation == "enroll" else gc.run_auth
            try:
                code = fn(a, args.trusted)
            except Exception as e:      # same fail-closed mapping as glass_client.main
                print(f"[ABORT] {type(e).__name__}: {e}")
                code = 2
    finally:
        vec_file.unlink()
    text = out.getvalue()
    sid = next((l.split()[1] for l in text.splitlines() if l.startswith("[SESSION]")), None)
    return {"code": code, "s": time.perf_counter() - t0, "session": sid, "calls": list(meter.calls),
            "last_line": text.strip().splitlines()[-1] if text.strip() else ""}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--client", type=Path, required=True)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--shots", type=Path, required=True)
    p.add_argument("--device", default="mac-lab-20261207-0001")
    p.add_argument("--first-version", type=int, default=2)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    sys.path.insert(0, str(args.client))
    os.chdir(args.client)
    import glass_client as gc
    meter = Meter(gc)
    args.trusted = gc.pins(args.client / "trust")
    key_file = args.lab / "rotation_root.key"
    if not key_file.exists():
        fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_bytes(32))
    root = key_file.read_bytes()
    args.base = SimpleNamespace(
        device=args.device, private=str(args.lab / "batch/keys" / f"{args.device}.pem"), trust="trust",
        state_dir=str(args.lab / "batch/pending"), session=None, provision=None, gcp="100.68.99.44",
        coordinator_port=18810, node_ips={"A": "100.68.99.44", "B": "100.73.247.20", "C": "100.116.230.106"},
        node_ports={r: 18811 for r in "ABC"}, timeout=660, reserve_wait=25, retries=4, retry_wait=3.0)

    people = {}
    for name in ("P1", "P2", "P3"):
        people[name] = [json.loads(l) for l in open(args.shots / f"{name}.jsonl")]
    report = {"device": args.device, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "thresholds": {
        "demo_circuit": DEMO_THRESHOLD, "c2_far_0.001": C2_FAR_0001, "c2_far_0.01": C2_FAR_001},
        "enrollments": [], "auths": []}
    version = args.first_version
    for enrolled, shots in people.items():
        enroll_shot = next(s for s in shots if s["preset"] == "2")
        key = rot_key(root, version)
        authorize(args.device, version)
        q_enroll, dev_s = device_step(enroll_shot["embedding"], key)
        r = run(gc, meter, args, "enroll", q_enroll, version, args.lab)
        report["enrollments"].append({"person": enrolled, "version": version, "shot": enroll_shot["n"],
                                      "device_step_s": dev_s, **r})
        print(f"[ENROLL] {enrolled} v{version} code={r['code']} {r['s']:.1f}s {r['last_line']}", flush=True)
        if r["code"] != 0:
            raise SystemExit("enroll failed")
        probes = [(who, s, key) for who, ss in people.items() for s in ss if not (who == enrolled and s is enroll_shot)]
        if enrolled == "P1":    # stolen-template / wrong-key check: genuine eye, another device's key
            other = hashlib.sha256(b"another-device").digest()
            probes += [("P1-wrongkey", s, other) for s in shots[:3] if s is not enroll_shot]
        for who, shot, k in probes:
            q, dev_s = device_step(shot["embedding"], k)
            dot = int(np.dot(q_enroll, q))
            r = run(gc, meter, args, "auth", q, version, args.lab)
            rec = {"enrolled": enrolled, "version": version, "probe": who, "shot": shot["n"],
                   "preset": shot["preset"], "dot": dot, "cos_q": dot / 2 ** 20,
                   "expected_demo": 0 if dot >= DEMO_THRESHOLD else 1,
                   "expected_far0001": 0 if dot >= C2_FAR_0001 else 1, "device_step_s": dev_s, **r}
            report["auths"].append(rec)
            print(f"[AUTH] {enrolled}<-{who}#{shot['n']} cos={dot / 2 ** 20:.3f} code={r['code']} "
                  f"(expect {rec['expected_demo']}) {r['s']:.1f}s", flush=True)
            args.out.write_text(json.dumps(report, indent=1))
        version += 1
    report["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    args.out.write_text(json.dumps(report, indent=1))
    print("wrote", args.out)


if __name__ == "__main__":
    main()
