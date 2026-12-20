"""After the circuit threshold change (838861 -> 719557): re-run the live cluster on the v4 template (P3).

Same device step and client as live_mpc_eval.py. Every P1/P2/P3 shot except the enrollment shot is a probe.
Checks: MPC decision == plain Q10 decision at the NEW threshold, for every probe.
Writes the per-probe record (has scores) to --out (keep outside the repository); prints aggregates only.

  python threshold_recheck.py --client <iris-secure> --lab ~/IrisMPCLab/maclab-20261207 \
      --shots <reports/exposure_tests/c2_20261204> --out ~/IrisMPCLab/maclab-20261207/threshold_recheck.json
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_mpc_eval import Meter, device_step, rot_key, run  # noqa: E402

NEW, OLD = 719557, 838861


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--client", type=Path, required=True)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--shots", type=Path, required=True)
    p.add_argument("--device", default="mac-lab-20261207-0001")
    p.add_argument("--version", type=int, default=4)
    p.add_argument("--person", default="P3")
    p.add_argument("--out", type=Path, required=True)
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
    people = {n: [json.loads(l) for l in open(shots_dir / f"{n}.jsonl")] for n in ("P1", "P2", "P3")}
    enroll = next(s for s in people[a.person] if s["preset"] == "2")
    key = rot_key((a.lab / "rotation_root.key").read_bytes(), a.version)
    q_enroll, _ = device_step(enroll["embedding"], key)
    recs = []
    for who, shots in people.items():
        for s in shots:
            if who == a.person and s is enroll:
                continue
            q, _ = device_step(s["embedding"], key)
            dot = int(sum(x * y for x, y in zip(q_enroll, q)))
            r = run(gc, meter, a, "auth", q, a.version, a.lab)
            rec = {"probe": who, "genuine": who == a.person, "shot": s["n"], "dot": dot,
                   "expected_new": 0 if dot >= NEW else 1, "expected_old": 0 if dot >= OLD else 1,
                   "code": r["code"], "s": r["s"], "session": r["session"]}
            recs.append(rec)
            print(f"[AUTH] {'genuine ' if rec['genuine'] else 'impostor'} code={r['code']} expect={rec['expected_new']} "
                  f"{'(changed)' if rec['expected_new'] != rec['expected_old'] else ''} {r['s']:.1f}s", flush=True)
    a.out.write_text(json.dumps({"when": time.strftime("%Y-%m-%d %H:%M:%S"), "threshold": NEW, "auths": recs}, indent=1))
    g = [r for r in recs if r["genuine"]]
    i = [r for r in recs if not r["genuine"]]
    print(json.dumps({
        "agree_new_threshold": f"{sum(r['code'] == r['expected_new'] for r in recs)}/{len(recs)}",
        "genuine_accept": f"{sum(r['code'] == 0 for r in g)}/{len(g)}",
        "genuine_accept_if_old_threshold": f"{sum(r['expected_old'] == 0 for r in g)}/{len(g)}",
        "impostor_accept": f"{sum(r['code'] == 0 for r in i)}/{len(i)}",
        "decisions_changed_by_new_threshold": sum(r["expected_new"] != r["expected_old"] for r in recs),
        "abort": sum(r["code"] == 2 for r in recs)}, indent=1))


if __name__ == "__main__":
    main()
