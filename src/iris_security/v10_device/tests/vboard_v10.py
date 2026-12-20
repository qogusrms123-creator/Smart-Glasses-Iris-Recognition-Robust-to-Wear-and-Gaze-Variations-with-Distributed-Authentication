"""QEMU V10 image end to end: board frame -> on-device C2 -> HD3/Q10 -> shares -> Funnel mTLS -> MPC -> 3 receipts.

  python tests/vboard_v10.py --host 127.0.0.1:18080 --shots-root <reports/shots> --c2 <exposure_tests/c2_20261204> \
      --lab ~/IrisMPCLab/maclab-20261207 --version 7 [--genuine 2] [--impostor 1]

Real-board C2 frames of 2026-12-04 are matched to P1/P2 by their board embedding (output_fp32.bin == jsonl).
The expected decision is the plaintext dot product of the QEMU embedding's Q10 against the v7 template
(P1 preset 2, same HD3 key). Prints aggregates only (no embeddings).
"""
import argparse
import json
import struct
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hd3_spec  # noqa: E402

THRESHOLD = 719557


def request(base, path, data=None, headers=None, timeout=900):
    req = urllib.request.Request(base + path, data=data, headers=headers or {}, method="GET" if data is None else "POST")
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
        return r.read(), r.headers


def f32(v):
    return [struct.unpack("<f", struct.pack("<f", x))[0] for x in v]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1:18080")
    p.add_argument("--shots-root", type=Path, required=True)
    p.add_argument("--c2", type=Path, required=True)
    p.add_argument("--lab", type=Path, required=True)
    p.add_argument("--device", default="mac-lab-20261207-0001")
    p.add_argument("--version", type=int, default=7)
    p.add_argument("--genuine", type=int, default=10, help="max P1 frames")
    p.add_argument("--impostor", type=int, default=10, help="max P2 frames")
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    base = "http://" + a.host

    people = {n: [json.loads(l) for l in open(a.c2 / f"{n}.jsonl")] for n in ("P1", "P2")}
    key = hd3_spec.derive_key((a.lab / "rotation_root.key").read_bytes(), a.device, a.version)
    enroll = next(s for s in people["P1"] if s["preset"] == "2")
    q_e = hd3_spec.hd3_q10(f32(enroll["embedding"]), key)
    by_vec = {}
    for name, rows in people.items():
        for s in rows:
            by_vec[struct.pack("<128f", *f32(s["embedding"]))] = (name, s)
    frames = {"P1": [], "P2": []}
    for d in sorted(a.shots_root.glob("20261204_*")):
        f = d / "output_fp32.bin"
        if f.exists() and f.read_bytes() in by_vec:
            name, s = by_vec[f.read_bytes()]
            if s is not enroll:
                frames[name].append(d)
    dot = lambda q: sum(x * y for x, y in zip(q_e, q))
    picks = [("P1", d) for d in frames["P1"][:a.genuine]] + [("P2", d) for d in frames["P2"][:a.impostor]]
    print("frames matched", {k: len(v) for k, v in frames.items()}, "running", [k for k, _ in picks], flush=True)

    rows = []
    for kind, d in picks:
        record = json.loads((d / "result.json").read_text())
        request(base, "/virtual/frame", data=(d / "capture_sensor_original.jpg").read_bytes(), headers={"Content-Type": "image/jpeg"})
        session = json.loads(request(base, "/status")[0])["session"]
        _, h = request(base, "/capture", data=b"", headers={"X-Session": str(session)})
        t = time.perf_counter()
        body, _ = request(base, "/infer", data=b"", headers={"X-Session": str(session), "X-Frame": h["X-Frame"],
                                                              "X-Search-Roi": ",".join(map(str, record["search_roi"]))})
        infer_s = time.perf_counter() - t
        res = json.loads(body)
        if not res.get("detected"):
            rows.append({"kind": kind, "detected": False, "reason": res.get("reason")})
            print(kind, "not detected in QEMU", res.get("reason"), flush=True)
            continue
        vec = [float(v) for v in res["embedding"]]
        board = struct.unpack("<128f", (d / "output_fp32.bin").read_bytes())
        bit_exact = struct.pack("<128f", *vec) == struct.pack("<128f", *board)
        want = "ACCEPT" if dot(hd3_spec.hd3_q10(f32(vec), key)) >= THRESHOLD else "DENY"
        t = time.perf_counter()
        v10 = json.loads(request(base, "/v10/auth", data=b"")[0])
        rows.append({"kind": kind, "embedding_bit_exact_with_board": bit_exact, "plaintext": want, "decision": v10["decision"],
                     "error": v10["error"], "v10_wall_s": round(time.perf_counter() - t, 2), "infer_wall_s": round(infer_s, 1),
                     "device_us": v10["device_us"], "ms": v10["ms"], "requests": v10["requests"],
                     "internal_min_free": v10["internal_min_free"], "psram_free": v10["psram_free"]})
        print(kind, v10["decision"], "plaintext", want, v10["error"], rows[-1]["v10_wall_s"], v10["ms"], flush=True)
    # replay guard: a second /v10/auth without a new /infer must not reuse the embedding
    again = json.loads(request(base, "/v10/auth", data=b"")[0])
    ran = [r for r in rows if "decision" in r]
    summary = {"frames": len(rows), "detected": len(ran),
               "agree_with_plaintext": f'{sum(r["decision"] == r["plaintext"] for r in ran)}/{len(ran)}',
               "decisions": [f'{r["kind"]}:{r["decision"]}' for r in ran],
               "embedding_bit_exact": f'{sum(bool(r.get("embedding_bit_exact_with_board")) for r in ran)}/{len(ran)}',
               "second_call_without_infer": again["decision"] + " " + again["error"],
               "v10_wall_s": [r["v10_wall_s"] for r in ran]}
    print(json.dumps(summary, indent=1))
    if a.out:
        a.out.write_text(json.dumps({"rows": rows, "summary": summary}, indent=1))


if __name__ == "__main__":
    main()
