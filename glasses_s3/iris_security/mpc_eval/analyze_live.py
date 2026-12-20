"""Summarise live_mpc_eval output: decision agreement, latency breakdown, client bytes, MP-SPDZ cost.

  python analyze_live.py live_mpc_eval_20261207.json summary.json
Fetches the per-session MP-SPDZ party logs (Time, Global data sent, rounds) from A, B, C over SSH.
The summary has no vectors and no per-person scores, only aggregates.
"""
import json
import re
import statistics as st
import subprocess
import sys
from collections import defaultdict

SERVERS = {"A": "qogusrms123@100.68.99.44", "B": "ubuntu@100.73.247.20", "C": "azureuser@100.116.230.106"}


def pct(v, q):
    v = sorted(v)
    return v[min(len(v) - 1, int(round(q * (len(v) - 1))))]


def stats(v):
    return {"n": len(v), "median": st.median(v), "p95": pct(v, .95), "min": min(v), "max": max(v)} if v else None


def mpc_logs(sids):
    out = {}
    for role, host in SERVERS.items():
        script = "for s in " + " ".join(sids) + "; do f=~/iris-secure-data/%s/logs/$s-%s.log; [ -f $f ] && " \
                 "echo \"$s $(grep -m1 '^Time =' $f | awk '{print $3}') $(grep -m1 'Global data sent' $f | awk '{print $5}')" \
                 " $(grep -m1 'Data sent =' $f | sed 's/.*in ~\\([0-9]*\\) rounds.*/\\1/')\"; done" % (role, role)
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", host, "bash -s"], input=script, capture_output=True, text=True, timeout=120)
        for line in r.stdout.splitlines():
            p = line.split()
            if len(p) >= 3:
                out.setdefault(p[0], {})[role] = {"time_s": float(p[1]), "global_mb": float(p[2]),
                                                  "rounds": int(p[3]) if len(p) > 3 and p[3].isdigit() else None}
    return out


def main():
    src, dst = sys.argv[1], sys.argv[2]
    d = json.load(open(src))
    auths = d["auths"]
    agree = sum(a["code"] == a["expected_demo"] for a in auths)
    by_kind = defaultdict(lambda: defaultdict(int))
    for a in auths:
        kind = "wrong_key" if a["probe"].endswith("wrongkey") else ("genuine" if a["probe"] == a["enrolled"] else "impostor")
        by_kind[kind][{0: "ACCEPT", 1: "DENY", 2: "ABORT"}[a["code"]]] += 1
        by_kind[kind]["would_accept_at_far0.001"] += a["expected_far0001"] == 0
        by_kind[kind]["n"] += 1
    phases = defaultdict(list)
    calls_n, polls, req_bytes, totals = [], [], [], []
    for a in auths:
        if a["code"] == 2:
            continue
        totals.append(a["s"])
        c = a["calls"]
        calls_n.append(len(c))
        polls.append(sum(1 for x in c if x["path"] == "/status"))
        req_bytes.append(sum(x["req_bytes"] for x in c))
        for name in ("/session/start", "/nonce", "/auth/prepare", "/auth/reserve", "/auth/run"):
            phases[name].append(sum(x["s"] for x in c if x["path"] == name))
        phases["/status (all polls)"].append(sum(x["s"] for x in c if x["path"] == "/status"))
        phases["client total minus HTTP"].append(a["s"] - sum(x["s"] for x in c))
        phases["device_step (Mac)"].append(a["device_step_s"])
    sids = [a["session"] for a in auths if a.get("session")] + [e["session"] for e in d["enrollments"] if e.get("session")]
    logs = mpc_logs(sids)
    mpc_t = [v["A"]["time_s"] for v in logs.values() if "A" in v]
    mpc_mb = [v["A"]["global_mb"] for v in logs.values() if "A" in v]
    rounds = [v["A"]["rounds"] for v in logs.values() if "A" in v and v["A"]["rounds"]]
    enroll_s = [e["s"] for e in d["enrollments"]]
    summary = {
        "source": src.split("/")[-1], "started": d["started"], "finished": d.get("finished"),
        "auth_runs": len(auths), "mpc_decision_equals_plain_q10_decision": f"{agree}/{len(auths)}",
        "decisions_by_kind_demo_threshold_0.8": {k: dict(v) for k, v in by_kind.items()},
        "auth_total_s": stats(totals), "enroll_total_s": stats(enroll_s),
        "http_calls_per_auth": stats(calls_n), "status_polls_per_auth": stats(polls),
        "client_request_bytes_per_auth": stats(req_bytes),
        "phase_s": {k: stats(v) for k, v in phases.items()},
        "mpc_party_A": {"time_s": stats(mpc_t), "global_data_mb": stats(mpc_mb), "rounds_party0": stats(rounds),
                        "sessions_with_logs": len(mpc_t)},
    }
    json.dump(summary, open(dst, "w"), indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
