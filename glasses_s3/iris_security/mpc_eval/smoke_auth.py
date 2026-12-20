"""One or more genuine + optional impostor auths on the live cluster (after a server change). Aggregates only.

  python smoke_auth.py --client <iris-secure> --lab ~/IrisMPCLab/maclab-20261207 --shots <c2_20261204> --version 5 [--impostor 1]
Genuine = P1 shots that clearly pass (dot >= threshold + 50000) against the v5 (P1) template.
"""
import argparse
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from live_mpc_eval import Meter, device_step, rot_key, run  # noqa: E402

THRESHOLD = 719557


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--client", type=Path, required=True)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--shots", type=Path, required=True)
    p.add_argument("--device", default="mac-lab-20261207-0001")
    p.add_argument("--version", type=int, required=True)
    p.add_argument("--genuine", type=int, default=1)
    p.add_argument("--impostor", type=int, default=0)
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
        node_ports={r: 18811 for r in "ABC"}, timeout=660, reserve_wait=25, retries=2, retry_wait=3.0)
    people = {n: [json.loads(l) for l in open(shots_dir / f"{n}.jsonl")] for n in ("P1", "P2")}
    key = rot_key((a.lab / "rotation_root.key").read_bytes(), a.version)
    enroll = next(s for s in people["P1"] if s["preset"] == "2")
    q_e, _ = device_step(enroll["embedding"], key)
    gen = [q for q in (device_step(s["embedding"], key)[0] for s in people["P1"] if s is not enroll)
           if sum(x * y for x, y in zip(q_e, q)) >= THRESHOLD + 50000]
    imp = [device_step(s["embedding"], key)[0] for s in people["P2"]]
    out = []
    for kind, qs, n in (("genuine", gen, a.genuine), ("impostor", imp, a.impostor)):
        for q in qs[:n]:
            r = run(gc, meter, a, "auth", q, a.version, a.lab)
            out.append({"kind": kind, "code": r["code"], "s": round(r["s"], 2), "last_line": r["last_line"][:110]})
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
