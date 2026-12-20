"""Black-box attacks on the live V10 cluster with the Mac test device only, 2026-12-07.

Each test plays a malicious client (or a network attacker on the tailnet) and records whether the
cluster rejected it, aborted it, or - the only failure - ACCEPTED it / leaked something. Run it when no
other client is using the cluster (one MPC slot per server).

  python security_eval.py --client <iris-secure> --lab ~/IrisMPCLab/maclab-20261207 --version 4 --out sec.json
"""
import argparse
import base64
import contextlib
import io
import json
import os
import secrets
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

RESULTS = []


def record(name, expected, observed, ok, detail=""):
    RESULTS.append({"test": name, "expected": expected, "observed": observed, "pass": bool(ok), "detail": detail[:300]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {observed} {detail[:120]}", flush=True)


def http_raw(method, url, body=None, headers=None, timeout=12):
    data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
    req = Request(url, data, {"Content-Type": "application/json", **(headers or {})}, method=method)
    try:
        with urlopen(req, timeout=timeout) as r:
            return r.status, r.read(4096)
    except HTTPError as e:
        return e.code, e.read(4096)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--client", type=Path, required=True)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--device", default="mac-lab-20261207-0001")
    p.add_argument("--version", type=int, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--skip-slow", action="store_true")
    a = p.parse_args()
    sys.path.insert(0, str(a.client))
    os.chdir(a.client)
    import glass_client as gc
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization

    trusted = gc.pins("trust")
    base = dict(device=a.device, private=str(a.lab / "batch/keys" / f"{a.device}.pem"), trust="trust",
                state_dir=str(a.lab / "batch/pending"), session=None, provision=None, gcp="100.68.99.44",
                coordinator_port=18810, node_ips={"A": "100.68.99.44", "B": "100.73.247.20", "C": "100.116.230.106"},
                node_ports={r: 18811 for r in "ABC"}, timeout=660, reserve_wait=25, retries=1, retry_wait=3.0,
                version=a.version, operation="auth", kind="accept", vector=None)
    args = SimpleNamespace(**base)
    nodes = gc.node_urls(args)
    coord = f"http://{args.gcp}:{args.coordinator_port}"
    ok_vec = gc.expected_demo("deny")          # well-formed unit vector (norm 2^20), any decision is fine

    def quiet(fn, *x):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                return fn(*x), out.getvalue()
            except Exception as e:
                return e, out.getvalue()

    def full_auth_with(vectors_or_shares, custom_pairs=None, private=None, device=None):
        """start -> nonces -> signed prepare (optionally custom pairs / key / device) -> reserve -> run -> judge."""
        dev = device or args.device
        ticket = gc.call("GCP", coord, "/session/start", {"device": dev, "version": args.version, "operation": "auth"})["ticket"]
        sid = gc.parse_ticket(ticket, trusted["GCP"], dev=dev, operation="auth")["session"]
        nonces = {r: gc.call(r, nodes[r], "/nonce", {"ticket": ticket})["nonce"] for r in "ABC"}
        pairs = custom_pairs or {r: gc.encode_pair(s) for r, s in gc.share_vector(vectors_or_shares).items()}
        msg = {"v": 4, "purpose": "iris-device-request-v4", "session": sid, "device": dev, "version": args.version,
               "operation": "auth", "ticket_hash": gc.sha(ticket), "nonces": nonces,
               "pair_hashes": {r: gc.digest_pair(pairs[r]) for r in "ABC"}}
        key = private or gc.private_key(args.private)
        sig = gc.b64(key.sign(gc.canonical(msg)))
        receipts = {}
        for r in "ABC":
            ans = gc.call(r, nodes[r], "/auth/prepare", {"ticket": ticket, "message": msg, "device_signature": sig, "pair": pairs[r]})
            receipts[r] = ans["receipt"]
        return sid, msg, receipts, ticket, sig, pairs

    def finish(sid, msg, receipts):
        gc.reserve_nodes(args, trusted, sid, gc.sha(msg), receipts)
        args.private = base["private"]
        return gc.collect_results(args, trusted, sid, msg, receipts)

    # T0 baseline: a normal request completes (decision either way)
    r, _ = quiet(lambda: finish(*full_auth_with(ok_vec)[:3]))
    record("T0 baseline well-formed request", "ACCEPT or DENY", r, r in (0, 1))

    # T1 replay of a signed prepare to the same server
    try:
        sid, msg, receipts, ticket, sig, pairs = full_auth_with(ok_vec)
        st, body = http_raw("POST", nodes["A"] + "/auth/prepare", {"ticket": ticket, "message": msg, "device_signature": sig, "pair": pairs["A"]})
        record("T1 replayed prepare (same session)", "rejected or idempotent same receipt, no 2nd run", f"HTTP {st}",
               st >= 400 or json.loads(body).get("receipt") == receipts["A"], body.decode(errors="replace"))
        quiet(gc.cancel_all, args, sid, receipts)
    except Exception as e:
        record("T1 replayed prepare (same session)", "rejected", f"setup error {e}", False)

    # T3 share swapped after signing (network attacker / bug)
    try:
        ticket = gc.call("GCP", coord, "/session/start", {"device": args.device, "version": args.version, "operation": "auth"})["ticket"]
        sid = gc.parse_ticket(ticket, trusted["GCP"], dev=args.device, operation="auth")["session"]
        nonces = {r: gc.call(r, nodes[r], "/nonce", {"ticket": ticket})["nonce"] for r in "ABC"}
        pairs = {r: gc.encode_pair(s) for r, s in gc.share_vector(ok_vec).items()}
        msg = {"v": 4, "purpose": "iris-device-request-v4", "session": sid, "device": args.device, "version": args.version,
               "operation": "auth", "ticket_hash": gc.sha(ticket), "nonces": nonces,
               "pair_hashes": {r: gc.digest_pair(pairs[r]) for r in "ABC"}}
        sig = gc.b64(gc.private_key(args.private).sign(gc.canonical(msg)))
        other = gc.encode_pair(gc.share_vector(ok_vec)["B"])
        st, body = http_raw("POST", nodes["B"] + "/auth/prepare", {"ticket": ticket, "message": msg, "device_signature": sig, "pair": other})
        record("T3 share replaced after signing", "rejected", f"HTTP {st}", st >= 400, body.decode(errors="replace"))
        # T7 receipts of another session
        st2, body2 = http_raw("POST", nodes["A"] + "/auth/reserve", {"session": sid, "receipts": {}})
        record("T7a reserve without receipts", "rejected", f"HTTP {st2}", st2 >= 400, body2.decode(errors="replace"))
    except Exception as e:
        record("T3 share replaced after signing", "rejected", f"setup error {e}", False)

    # T4 signature by an unregistered key
    try:
        rogue = Ed25519PrivateKey.generate()
        e, _ = quiet(full_auth_with, ok_vec, None, rogue)
        record("T4 request signed by an unregistered key", "rejected at prepare", type(e).__name__ if isinstance(e, Exception) else "accepted prepare",
               isinstance(e, Exception), str(e))
    except Exception as e:
        record("T4 request signed by an unregistered key", "rejected", f"error {e}", True, str(e))

    # T11 unknown device id
    e, _ = quiet(full_auth_with, ok_vec, None, None, "mac-lab-unknown-0099")
    record("T11 unknown device id", "rejected", type(e).__name__ if isinstance(e, Exception) else "not rejected",
           isinstance(e, Exception), str(e))

    # T5 norm amplification: every coordinate +1024 (in range, norm 128 x 2^20) -> circuit must not ACCEPT
    r, out = quiet(lambda: finish(*full_auth_with([1024] * 128)[:3]))
    record("T5 amplified vector (norm x128)", "ABORT (never ACCEPT)", r, r == 2, out.strip().splitlines()[-1] if out.strip() else "")

    # T12 out-of-range coordinate, built by hand (the client library refuses it)
    ring = 1 << 64
    bad = list(ok_vec); bad[0] = 5000
    sa = [secrets.randbits(64) for _ in range(128)]; sb = [secrets.randbits(64) for _ in range(128)]
    sc = [(x - sa[i] - sb[i]) % ring for i, x in enumerate(bad)]
    custom = {"A": gc.encode_pair([sa, sb]), "B": gc.encode_pair([sb, sc]), "C": gc.encode_pair([sc, sa])}
    r, out = quiet(lambda: finish(*full_auth_with(None, custom)[:3]))
    record("T12 coordinate 5000 (range check)", "ABORT (never ACCEPT)", r, r == 2, out.strip().splitlines()[-1] if out.strip() else "")

    # T6 inconsistent replicated shares from a malicious device (C gets a different copy of share a)
    shares = gc.share_vector(ok_vec)
    a_bad = list(shares["C"][1]); a_bad[3] = (a_bad[3] + 1) % ring
    custom = {"A": gc.encode_pair(shares["A"]), "B": gc.encode_pair(shares["B"]), "C": gc.encode_pair([shares["C"][0], a_bad])}
    r, out = quiet(lambda: finish(*full_auth_with(None, custom)[:3]))
    record("T6 inconsistent replicated shares", "ABORT (never ACCEPT)", r, r == 2, out.strip().splitlines()[-1] if out.strip() else "")

    # T8 status without / with a wrong token
    sid_probe = secrets.token_hex(16)
    st, body = http_raw("GET", nodes["A"] + "/status/" + sid_probe)
    record("T8a /status without token", "403", f"HTTP {st}", st in (401, 403, 404), body.decode(errors="replace"))
    st, body = http_raw("GET", nodes["A"] + "/status/" + sid_probe, headers={"Authorization": "Bearer " + "0" * 64})
    record("T8b /status with a wrong token", "403", f"HTTP {st}", st in (401, 403, 404), body.decode(errors="replace"))

    # T9 admin list without the monitor signature
    st, body = http_raw("POST", nodes["A"] + "/admin/devices", {"request": "x"})
    record("T9 /admin/devices unsigned", "rejected", f"HTTP {st}", st >= 400, body.decode(errors="replace"))

    # T13 oversized body
    st, body = http_raw("POST", nodes["A"] + "/nonce", b"{" + b" " * 20000 + b"}")
    record("T13 oversized body (20 kB)", "rejected", f"HTTP {st}", st >= 400, body.decode(errors="replace"))

    if not a.skip_slow:
        # T2 expired ticket (tickets live 120 s)
        ticket = gc.call("GCP", coord, "/session/start", {"device": args.device, "version": args.version, "operation": "auth"})["ticket"]
        time.sleep(125)
        st, body = http_raw("POST", nodes["A"] + "/nonce", {"ticket": ticket})
        record("T2 ticket used after 125 s", "rejected", f"HTTP {st}", st >= 400, body.decode(errors="replace"))

        # T10 coordinator rate limit (20 per minute per source IP), last because it blocks this Mac for 60 s
        codes = [http_raw("POST", coord + "/session/start", {"device": args.device, "version": args.version, "operation": "auth"})[0]
                 for _ in range(25)]
        record("T10 coordinator rate limit", "429/4xx after 20", f"{codes.count(201)} x 201, then {sorted(set(c for c in codes if c != 201))}",
               codes.count(201) <= 20, "")

    a.out.write_text(json.dumps({"when": time.strftime("%Y-%m-%d %H:%M:%S"), "results": RESULTS}, indent=1))
    print(f"{sum(r['pass'] for r in RESULTS)}/{len(RESULTS)} passed -> {a.out}")


if __name__ == "__main__":
    main()
