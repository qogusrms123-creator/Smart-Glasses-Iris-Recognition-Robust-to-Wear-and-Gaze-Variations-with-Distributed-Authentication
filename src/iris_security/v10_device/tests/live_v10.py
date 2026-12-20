"""Live run of the device C library (host build) against the V10 cluster. Prints aggregates only.

  python tests/live_v10.py --exe .build/v10_host --client <iris-secure> --lab ~/IrisMPCLab/maclab-20261207 \
      --shots <c2_20261204> --version 7 [--authorize] [--enroll] [--genuine 3] [--impostor 3] [--tamper]

Device step in C (HD3 + Q10 from the raw C2 embedding), shares, signature and every receipt check in C.
Biometric inputs go to a 0700 temp dir inside the lab folder and are deleted after each run.
"""
import argparse
import json
import os
import shlex
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "mpc_eval"))
import hd3_spec  # noqa: E402

THRESHOLD = 719557
SPACING_S = 7.0          # server rate limit: 10 signed auth requests / minute / device


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--exe", type=Path, required=True)
    p.add_argument("--client", type=Path, required=True)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--shots", type=Path, required=True)
    p.add_argument("--device", default="mac-lab-20261207-0001")
    p.add_argument("--version", type=int, required=True)
    p.add_argument("--authorize", action="store_true")
    p.add_argument("--enroll", action="store_true")
    p.add_argument("--genuine", type=int, default=3)
    p.add_argument("--impostor", type=int, default=3)
    p.add_argument("--tamper", action="store_true")
    p.add_argument("--extra", default="", help='extra v10_host options in one string, e.g. --extra="--a https://..."')
    p.add_argument("--out", type=Path)
    a = p.parse_args()

    if a.authorize:
        from live_mpc_eval import authorize
        authorize(a.device, a.version)

    root = (a.lab / "rotation_root.key").read_bytes()
    assert len(root) == 32
    people = {n: [json.loads(l) for l in open(a.shots / f"{n}.jsonl")] for n in ("P1", "P2")}
    key = hd3_spec.derive_key(root, a.device, a.version)
    f32 = lambda e: [struct.unpack("<f", struct.pack("<f", x))[0] for x in e]
    enroll = next(s for s in people["P1"] if s["preset"] == "2")
    q_e = hd3_spec.hd3_q10(f32(enroll["embedding"]), key)
    dot = lambda s: sum(x * y for x, y in zip(q_e, hd3_spec.hd3_q10(f32(s["embedding"]), key)))
    genuine = [s for s in people["P1"] if s is not enroll and dot(s) >= THRESHOLD + 50000][:a.genuine]
    impostor = people["P2"][:a.impostor]

    tmp = Path(tempfile.mkdtemp(prefix="v10run-", dir=str(a.lab)))
    os.chmod(tmp, 0o700)
    base = ["--device", a.device, "--version", str(a.version), "--trust", str(a.client / "trust"),
            "--key", str(a.lab / "batch/keys" / f"{a.device}.pem"),
            "--mpc-source", str(a.client / "Programs/Source/iris_final.mpc"), "--root", str(tmp / "root.bin"),
            "--emb", str(tmp / "emb.f32")] + shlex.split(a.extra)
    (tmp / "root.bin").write_bytes(root)
    last = [0.0]

    def run(op, shot, extra=()):
        wait = last[0] + SPACING_S - time.monotonic()
        if wait > 0 and op == "auth":
            time.sleep(wait)
        last[0] = time.monotonic()
        (tmp / "emb.f32").write_bytes(struct.pack("<128f", *f32(shot["embedding"])))
        t = time.monotonic()
        r = subprocess.run([str(a.exe), op] + base + list(extra), capture_output=True, text=True, timeout=200)
        (tmp / "emb.f32").unlink()
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {"decision": "NO_OUTPUT", "stderr": r.stderr[-200:]}
        out["wall_s"] = round(time.monotonic() - t, 3)
        out["exit"] = r.returncode
        return out

    res = {"version": a.version, "runs": []}
    try:
        if a.enroll:
            r = run("enroll", enroll)
            res["runs"].append({"kind": "enroll", **r})
            print("enroll", r["decision"], r["error"], r["wall_s"], flush=True)
            if r["decision"] != "ACCEPT":
                raise SystemExit("enroll failed")
        # interleave so a DENY streak never reaches the 5-strike lock
        order = []
        for i in range(max(len(genuine), len(impostor))):
            if i < len(impostor): order.append(("impostor", impostor[i]))
            if i < len(genuine): order.append(("genuine", genuine[i]))
        for kind, s in order:
            r = run("auth", s)
            want = "ACCEPT" if kind == "genuine" else ("ACCEPT" if dot(s) >= THRESHOLD else "DENY")
            res["runs"].append({"kind": kind, "plaintext": want, **r})
            print(kind, r["decision"], "plaintext", want, r["error"], r["wall_s"], r["ms"], flush=True)
        if a.tamper and genuine:
            for spec in ("G:/session/start", "A:/auth/prepare", "B:/auth/reserve", "C:/status/"):
                r = run("auth", genuine[0], ["--tamper", spec])
                res["runs"].append({"kind": "tamper " + spec, **r})
                print("tamper", spec, r["decision"], r["error"], "tampered", r["tampered"], flush=True)
            r = run("auth", genuine[0])                        # clean run after the tamper set
            res["runs"].append({"kind": "genuine_after_tamper", "plaintext": "ACCEPT", **r})
            print("genuine_after_tamper", r["decision"], r["error"], flush=True)
    finally:
        (tmp / "root.bin").unlink()
        tmp.rmdir()

    auth = [r for r in res["runs"] if r["kind"] in ("genuine", "impostor", "genuine_after_tamper")]
    res["summary"] = {
        "agree_with_plaintext": f'{sum(r["decision"] == r["plaintext"] for r in auth)}/{len(auth)}',
        "tamper_all_abort": all(r["decision"] == "ABORT" and r["tampered"] > 0
                                for r in res["runs"] if r["kind"].startswith("tamper")),
        "auth_wall_s": sorted(r["wall_s"] for r in auth),
        "auth_ms_result": sorted(r["ms"]["result"] for r in auth if r["decision"] != "ABORT"),
    }
    print(json.dumps(res["summary"], indent=1))
    if a.out:
        a.out.write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
