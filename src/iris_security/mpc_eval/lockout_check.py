"""Live check of the 2026-12-07 per-device attempt limits on the real A/B/C cluster (test device only).

  1. 5 impostor probes (P2 against the P1 template) -> 5 x DENY
  2. a genuine P1 probe is now refused before any MPC (device_locked_retry_after_*), on every server
  3. unlock-device on A only -> still refused (B, C enforce alone); then on B and C -> genuine ACCEPT
  4. rate limit: 11 signed prepares within a minute (each cancelled, no MPC) -> the 11th is refused
Prints aggregates only.

  python lockout_check.py --client <iris-secure> --lab ~/IrisMPCLab/maclab-20261207 \
      --shots <reports/exposure_tests/c2_20261204> --version 5
"""
import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_mpc_eval import SERVERS, Meter, device_step, rot_key, run  # noqa: E402

THRESHOLD = 719557


def ssh(role, cmd):
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", SERVERS[role], cmd], capture_output=True, text=True, timeout=60)
    return r.stdout + r.stderr


def locks(device):
    out = {}
    for role in "ABC":
        txt = ssh(role, f"cd ~/MP-SPDZ/iris-secure-v10 && python3 party_node.py status --role {role}")
        out[role] = json.loads(txt)["auth_locks"].get(device)
    return out


def unlock(role, device):
    return ssh(role, f"cd ~/MP-SPDZ/iris-secure-v10 && python3 party_node.py unlock-device --role {role} "
                     f"--device {device} --reason 'security lab 2026-12-07 lockout check'").strip()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--client", type=Path, required=True)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--shots", type=Path, required=True)
    p.add_argument("--device", default="mac-lab-20261207-0001")
    p.add_argument("--version", type=int, required=True)
    a = p.parse_args()
    shots_dir = a.shots.resolve()
    sys.path.insert(0, str(a.client))
    os.chdir(a.client)
    import glass_client as gc
    meter = Meter(gc)
    a.trusted = gc.pins(a.client / "trust")
    a.base = SimpleNamespace(
        device=a.device, private=str(a.lab / "batch/keys" / f"{a.device}.pem"), trust="trust",
        state_dir=str(a.lab / "batch/pending"), session=None, provision=None, gcp="100.68.99.44",
        coordinator_port=18810, node_ips={"A": "100.68.99.44", "B": "100.73.247.20", "C": "100.116.230.106"},
        node_ports={r: 18811 for r in "ABC"}, timeout=660, reserve_wait=25, retries=1, retry_wait=3.0)
    people = {n: [json.loads(l) for l in open(shots_dir / f"{n}.jsonl")] for n in ("P1", "P2")}
    key = rot_key((a.lab / "rotation_root.key").read_bytes(), a.version)
    enroll = next(s for s in people["P1"] if s["preset"] == "2")
    q_e, _ = device_step(enroll["embedding"], key)
    genuine = None
    for s in people["P1"]:
        if s is enroll:
            continue
        q, _ = device_step(s["embedding"], key)
        if sum(x * y for x, y in zip(q_e, q)) >= THRESHOLD + 50000:     # clear genuine, not borderline
            genuine = q
            break
    rep = {"before": locks(a.device)}
    denies = []
    for s in people["P2"][:5]:
        q, _ = device_step(s["embedding"], key)
        denies.append(run(gc, meter, a, "auth", q, a.version, a.lab)["code"])
    rep["impostor_codes"] = denies
    rep["locks_after_5_denies"] = locks(a.device)
    r = run(gc, meter, a, "auth", genuine, a.version, a.lab)
    rep["genuine_while_locked"] = {"code": r["code"], "last_line": r["last_line"][:120], "mpc_started": any(
        c["path"] == "/auth/run" for c in r["calls"])}
    rep["unlock_A"] = unlock("A", a.device)
    r = run(gc, meter, a, "auth", genuine, a.version, a.lab)
    rep["genuine_after_unlock_A_only"] = {"code": r["code"], "last_line": r["last_line"][:120]}
    rep["unlock_BC"] = [unlock(x, a.device) for x in "BC"]
    r = run(gc, meter, a, "auth", genuine, a.version, a.lab)
    rep["genuine_after_unlock_all"] = {"code": r["code"], "last_line": r["last_line"][:120]}
    rep["locks_end"] = locks(a.device)
    # rate limit: signed prepares, each cancelled right away (no MPC). ACCEPT above used 1 of this minute's budget.
    time.sleep(61)
    vec = gc.expected_demo("accept")
    args = SimpleNamespace(**vars(a.base), version=a.version, operation="auth", kind="accept", vector=None)
    results = []
    for _ in range(11):
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                sid, msg, receipts = gc.start_and_prepare(args, a.trusted, vec)
                gc.cancel_all(args, sid, receipts)
            results.append("prepared")
        except Exception as e:
            results.append(str(e)[:60])
    rep["rate_limit_11_prepares"] = results
    print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
