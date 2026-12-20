"""How much of the V10 auth time is client protocol overhead? Client-only variants, no server change, 2026-12-07.

  baseline   glass_client.run_auth as shipped: 19 sequential HTTP calls, /status re-polled every 1.5 s
  parallel   same messages, same checks (every receipt verified), but the 3 per-server calls of each
             phase run at the same time and /status is re-polled every 0.1 s

The vector is the public demo vector (no biometric data); against the v4 template the decision is DENY,
which costs the same circuit time as ACCEPT. Run alone on the cluster (one MPC slot).

  python latency_opt_eval.py --client <iris-secure> --lab ~/IrisMPCLab/maclab-20261207 --version 4 -n 15 --out x.json
"""
import argparse
import json
import os
import statistics as st
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--client", type=Path, required=True)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--device", default="mac-lab-20261207-0001")
    p.add_argument("--version", type=int, required=True)
    p.add_argument("-n", type=int, default=15)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    sys.path.insert(0, str(a.client))
    os.chdir(a.client)
    import glass_client as gc
    import io, contextlib

    trusted = gc.pins("trust")
    args = SimpleNamespace(device=a.device, private=str(a.lab / "batch/keys" / f"{a.device}.pem"), trust="trust",
                           state_dir=str(a.lab / "batch/pending"), session=None, provision=None, gcp="100.68.99.44",
                           coordinator_port=18810, node_ips={"A": "100.68.99.44", "B": "100.73.247.20", "C": "100.116.230.106"},
                           node_ports={r: 18811 for r in "ABC"}, timeout=660, reserve_wait=25, retries=1, retry_wait=3.0,
                           version=a.version, operation="auth", kind="accept", vector=None)
    nodes = gc.node_urls(args)
    coord = f"http://{args.gcp}:{args.coordinator_port}"
    key = gc.private_key(args.private)
    vec = gc.expected_demo("accept")
    pool = ThreadPoolExecutor(3)

    def each(fn):
        return dict(zip("ABC", pool.map(fn, "ABC")))

    def parallel_auth():
        marks = {}
        t0 = time.perf_counter()
        ticket = gc.call("GCP", coord, "/session/start", {"device": a.device, "version": a.version, "operation": "auth"})["ticket"]
        sid = gc.parse_ticket(ticket, trusted["GCP"], dev=a.device, operation="auth")["session"]
        marks["ticket"] = time.perf_counter() - t0
        nn = each(lambda r: gc.call(r, nodes[r], "/nonce", {"ticket": ticket}))
        for r, x in nn.items():
            if x.get("role") != r or x.get("session") != sid or not gc.HEX64.fullmatch(x.get("nonce", "")):
                raise gc.Abort("invalid_challenge")
        marks["nonce"] = time.perf_counter() - t0
        shares = gc.share_vector(vec)
        pairs = {r: gc.encode_pair(shares[r]) for r in "ABC"}
        msg = {"v": 4, "purpose": "iris-device-request-v4", "session": sid, "device": a.device, "version": a.version,
               "operation": "auth", "ticket_hash": gc.sha(ticket), "nonces": {r: nn[r]["nonce"] for r in "ABC"},
               "pair_hashes": {r: gc.digest_pair(pairs[r]) for r in "ABC"}}
        sig = gc.b64(key.sign(gc.canonical(msg)))
        mh = gc.sha(msg)
        prep = each(lambda r: gc.call(r, nodes[r], "/auth/prepare",
                                      {"ticket": ticket, "message": msg, "device_signature": sig, "pair": pairs[r]}))
        receipts = {}
        for r in "ABC":
            gc.verify_party_receipt(prep[r]["receipt"], r, trusted[r], sid, "auth", "PREPARED", mh)
            receipts[r] = prep[r]["receipt"]
        marks["prepare"] = time.perf_counter() - t0
        res = each(lambda r: gc.call(r, nodes[r], "/auth/reserve", {"session": sid, "receipts": receipts}, timeout=5))
        for r in "ABC":
            gc.verify_party_receipt(res[r]["receipt"], r, trusted[r], sid, "auth", "RESERVED", mh)
        marks["reserve"] = time.perf_counter() - t0
        run = each(lambda r: gc.call(r, nodes[r], "/auth/run", {"session": sid, "receipts": receipts}))
        if any(v.get("status") != "RUNNING" for v in run.values()):
            gc.cancel_all(args, sid, receipts)
            raise gc.Abort("run_rejected")
        marks["run"] = time.perf_counter() - t0
        tokens = {r: gc.status_token(sig, r, sid) for r in "ABC"}
        results, polls = {}, 0
        while len(results) < 3:
            todo = [r for r in "ABC" if r not in results]
            def one(r):
                try:
                    return r, gc.get(nodes[r], "/status/" + sid, timeout=6, headers={"Authorization": "Bearer " + tokens[r]})
                except Exception:
                    return r, None
            for r, s in pool.map(one, todo):
                polls += 1
                if s and s.get("status") in ("COMPLETE", "ERROR", "ABORT"):
                    body = gc.verified(s["receipt"], trusted[r])
                    if body.get("role") != r or body.get("session") != sid or body.get("message_hash") != mh:
                        raise gc.Abort("invalid_signed_result")
                    results[r] = body
            if any(v["status"] != "COMPLETE" for v in results.values()):
                break
            if len(results) < 3:
                time.sleep(0.1)
            if time.perf_counter() - t0 > 60:
                raise gc.Abort("timeout")
        marks["result"] = time.perf_counter() - t0
        with contextlib.redirect_stdout(io.StringIO()):
            code = gc.judge_3of3(results)
        return code, marks, polls

    def baseline_auth():
        t0 = time.perf_counter()
        with contextlib.redirect_stdout(io.StringIO()):
            code = gc.run_auth(args, trusted)
        return code, {"result": time.perf_counter() - t0}, None

    out = {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "n": a.n, "runs": {"baseline": [], "parallel": []}}
    for i in range(a.n):
        for name, fn in (("baseline", baseline_auth), ("parallel", parallel_auth)):
            code, marks, polls = fn()
            out["runs"][name].append({"code": code, "marks": marks, "status_polls": polls})
            print(f"{name:9s} #{i} code={code} {marks['result']:.2f}s", flush=True)
            time.sleep(0.5)
    summ = {}
    for name, runs in out["runs"].items():
        tot = [r["marks"]["result"] for r in runs if r["code"] in (0, 1)]
        summ[name] = {"completed": len(tot), "median_s": st.median(tot) if tot else None,
                      "min_s": min(tot) if tot else None, "max_s": max(tot) if tot else None}
        if name == "parallel" and tot:
            for k in ("ticket", "nonce", "prepare", "reserve", "run", "result"):
                summ[name]["cum_" + k + "_s"] = st.median(r["marks"][k] for r in runs if r["code"] in (0, 1))
            summ[name]["status_polls_median"] = st.median(r["status_polls"] for r in runs)
    out["summary"] = summ
    a.out.write_text(json.dumps(out, indent=1))
    print(json.dumps(summ, indent=1))


if __name__ == "__main__":
    main()
