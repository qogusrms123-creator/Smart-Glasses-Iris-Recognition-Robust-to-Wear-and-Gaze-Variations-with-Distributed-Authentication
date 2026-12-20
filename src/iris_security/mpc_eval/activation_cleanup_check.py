"""Live check of the 2026-12-07 activation patch: enrolling version N+1 must delete version N everywhere.

  1. authorize-version N+1 on A, B, C; enroll P1 (new rotation key for N+1)
  2. on every server: only N+1 is stored, no enrollment session keeps a share, audit row written
  3. auth P1 genuine (3) and P2 impostor (3) on N+1: MPC == plain decision at the circuit threshold
  4. auth with version N: must be refused (template gone, version no longer allowed)
Prints aggregates only.

  python activation_cleanup_check.py --client <iris-secure> --lab ~/IrisMPCLab/maclab-20261207 \
      --shots <reports/exposure_tests/c2_20261204> --new-version 5
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_mpc_eval import SERVERS, Meter, authorize, device_step, rot_key, run  # noqa: E402

THRESHOLD = 719557
DB_QUERY = r'''
import sqlite3, sys, json
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
d = sys.argv[2]
print(json.dumps({
 "templates": [list(r) for r in db.execute("select version, active from templates where device=? order by version", (d,))],
 "enroll_sessions_with_share": db.execute("select count(*) from sessions where operation='enroll' and share_pair<>''").fetchone()[0],
 "last_audit": list(db.execute("select action, detail from device_audit where device=? order by id desc limit 1", (d,)).fetchone() or [])}))
'''


def db_state(device):
    out = {}
    for role, host in SERVERS.items():
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", host, f"python3 - ~/iris-secure-data/{role}/party_state.sqlite3 {device}"],
                           input=DB_QUERY, capture_output=True, text=True, timeout=60)
        out[role] = json.loads(r.stdout)
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--client", type=Path, required=True)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--shots", type=Path, required=True)
    p.add_argument("--device", default="mac-lab-20261207-0001")
    p.add_argument("--new-version", type=int, required=True)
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
        node_ports={r: 18811 for r in "ABC"}, timeout=660, reserve_wait=25, retries=4, retry_wait=3.0)
    people = {n: [json.loads(l) for l in open(shots_dir / f"{n}.jsonl")] for n in ("P1", "P2")}
    v = a.new_version
    report = {"before": db_state(a.device)}
    authorize(a.device, v)
    key = rot_key((a.lab / "rotation_root.key").read_bytes(), v)
    enroll = next(s for s in people["P1"] if s["preset"] == "2")
    q_e, _ = device_step(enroll["embedding"], key)
    r = run(gc, meter, a, "enroll", q_e, v, a.lab)
    report["enroll"] = {"version": v, "code": r["code"], "s": round(r["s"], 2), "last_line": r["last_line"]}
    report["after_enroll"] = db_state(a.device)
    auths = []
    probes = [("P1", s) for s in people["P1"] if s is not enroll][:3] + [("P2", s) for s in people["P2"][:3]]
    for who, s in probes:
        q, _ = device_step(s["embedding"], key)
        dot = int(sum(x * y for x, y in zip(q_e, q)))
        r = run(gc, meter, a, "auth", q, v, a.lab)
        auths.append({"genuine": who == "P1", "code": r["code"], "expected": 0 if dot >= THRESHOLD else 1})
    report["auth_new_version"] = {"agree": f"{sum(x['code'] == x['expected'] for x in auths)}/{len(auths)}",
                                  "genuine_accept": sum(x["code"] == 0 for x in auths if x["genuine"]),
                                  "impostor_accept": sum(x["code"] == 0 for x in auths if not x["genuine"])}
    q_old, _ = device_step(people["P1"][1]["embedding"], rot_key((a.lab / "rotation_root.key").read_bytes(), v - 1))
    r = run(gc, meter, a, "auth", q_old, v - 1, a.lab)
    report["auth_old_version"] = {"version": v - 1, "code": r["code"], "last_line": r["last_line"][:160]}
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
