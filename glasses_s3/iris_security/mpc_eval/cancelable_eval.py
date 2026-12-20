"""Accuracy and linkability of cancelable-template options on B4 C2 (CASIA test split), 2026-12-07.

Options, all scored with the protocol of tools/compare_models.py (one enrollment sheet per eye,
thresholds fitted on val and applied to test, EER interpolated):
  raw        FP32 cosine (what the model gives)
  q10        Q10 integers, score = dot / 2^20  (what the V10 MPC circuit sees)
  rot_q10    keyed random orthogonal rotation R_K, then Q10 (proposed: circuit unchanged)
  hd3_q10    keyed structured rotation (3 x sign-flip + Walsh-Hadamard, then permutation), then Q10
  simhash_b  keyed Gaussian projection to b bits, sign; score = 1 - 2*hamming/b  (b = 128..1024)
Also: V10 circuit input checks (|coord| <= 1024, ||q||^2 within 2^20 +-1%) per option, the circuit
THRESHOLD for FAR 1% / 0.1%, and linkability across keys (same eye vs different eye, two keys).

Embeddings are cached outside the repository (biometric-derived). Output JSON has statistics only.

  python cancelable_eval.py --data CASIA_RubberSheet_512x64 --manifest manifest.csv \
      --cache ~/IrisMPCLab/c2_casia_embeddings.npz --out reports/cancelable_eval_20261207.json
"""
import argparse
import csv
import hashlib
import hmac
import json
import os
import sys
from pathlib import Path

import numpy as np

FW = Path(__file__).resolve().parents[2] / "b4_a_esp32s3_firmware"
sys.path.insert(0, str(FW / "tools"))
import compare_models as cm  # noqa: E402  (load, embed, pairs, metrics, thresholds_for, eer, TARGETS)

C2_ONNX = FW / "models/b4_c2/iris_fp32_C2.onnx"
SCALE, NORM = 1024, 1 << 20


def keyed_rng(key, label):
    seed = hmac.new(key, label.encode(), hashlib.sha256).digest()
    return np.random.default_rng(int.from_bytes(seed[:16], "big"))


def rotation(key, n=128):
    q, r = np.linalg.qr(keyed_rng(key, "rot").standard_normal((n, n)))
    return q * np.sign(np.diag(r))          # Haar-uniform orthogonal


def hadamard(n=128):
    h = np.array([[1.0]])
    while h.shape[0] < n:
        h = np.block([[h, h], [h, -h]])
    return h / np.sqrt(n)


def hd3(key, n=128):
    rng, h = keyed_rng(key, "hd3"), hadamard(n)
    m = np.eye(n)
    for _ in range(3):
        m = h @ np.diag(rng.choice([-1.0, 1.0], n)) @ m
    return m[rng.permutation(n)]


def q10(x):
    return np.clip(np.rint(x * SCALE), -SCALE, SCALE).astype(np.int64)


def circuit_ok(q):
    sq = (q * q).sum(1)
    return (np.abs(q).max(1) <= SCALE) & (sq >= np.floor(NORM * .99)) & (sq <= np.ceil(NORM * 1.01))


def scores_for(option, emb, key):
    if option == "raw":
        return emb, None
    if option.startswith("simhash_"):
        bits = int(option.split("_")[1])
        w = keyed_rng(key, f"sim{bits}").standard_normal((bits, emb.shape[1]))
        return np.where(emb @ w.T >= 0, 1.0, -1.0) / np.sqrt(bits), None   # dot = 1 - 2*ham/b
    x = emb if option == "q10" else emb @ (rotation(key) if option == "rot_q10" else hd3(key)).T
    q = q10(x)
    return q.astype(np.float64) / SCALE, q


def evaluate(option, emb, split, key):
    out = {}
    for name, rows in split.items():
        idx = np.array([r["_i"] for r in rows])
        x, q = scores_for(option, emb[idx], key)
        s, t, _, _ = cm.pairs(x, rows)
        out[name] = (s, t, q)
    g, imp = cm.split_scores(out["val"][0], out["val"][1])
    points = cm.thresholds_for(g, imp)
    test = cm.metrics(out["test"][0], out["test"][1], points)
    res = {"thresholds_from_val": points, "test": test}
    q = out["test"][2]
    if q is not None:
        res["circuit_input_ok"] = float(circuit_ok(q).mean())
        res["circuit_threshold"] = {k: int(np.ceil(v * NORM)) for k, v in points.items()}
    return res


def auc(pos, neg):
    allv = np.concatenate([pos, neg])
    ranks = allv.argsort().argsort() + 1.0
    return float((ranks[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def cross_key(emb, split_rows, key_a, key_b):
    idx = np.array([r["_i"] for r in split_rows])
    e = [i for i, r in enumerate(split_rows) if r["role"] == "enroll"]
    qy = [i for i, r in enumerate(split_rows) if r["role"] == "query"]
    eye_e = np.array([split_rows[i]["eye_id"] for i in e])
    eye_q = np.array([split_rows[i]["eye_id"] for i in qy])
    a = emb[idx][e] @ rotation(key_a).T          # enrollment templates of service A
    b = emb[idx][qy] @ rotation(key_b).T         # query templates of service B
    s = b @ a.T
    same = eye_q[:, None] == eye_e[None, :]
    same_key = (emb[idx][qy] @ rotation(key_a).T) @ a.T
    return {"cross_key_auc_same_vs_diff_eye": auc(s[same], s[~same]),
            "cross_key_same_eye_mean": float(s[same].mean()), "cross_key_diff_eye_mean": float(s[~same].mean()),
            "cross_key_same_eye_std": float(s[same].std()),
            "same_key_auc_same_vs_diff_eye": auc(same_key[same], same_key[~same])}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data", type=Path, required=True)
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--cache", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    rows = list(csv.DictReader(open(a.manifest)))
    split = {s: [r for r in rows if r["split"] == s] for s in ("val", "test")}
    allrows = split["val"] + split["test"]
    for i, r in enumerate(allrows):
        r["_i"] = i
    if a.cache.exists():
        z = np.load(a.cache)
        emb = z["emb"]
        assert z["manifest_sha256"].item() == hashlib.sha256(a.manifest.read_bytes()).hexdigest()
    else:
        import onnxruntime as ort
        for r in allrows:
            if hashlib.sha256((a.data / r["image_path"]).read_bytes()).hexdigest() != r["image_sha256"]:
                raise SystemExit(f"{r['image_path']}: sha256 differs from the manifest")
        o = ort.SessionOptions()
        o.intra_op_num_threads = 8
        sess = ort.InferenceSession(str(C2_ONNX), o, providers=["CPUExecutionProvider"])
        emb = cm.embed(sess, allrows, a.data)
        old = os.umask(0o077)
        a.cache.parent.mkdir(parents=True, exist_ok=True)
        np.savez(a.cache, emb=emb, manifest_sha256=np.array(hashlib.sha256(a.manifest.read_bytes()).hexdigest()))
        os.umask(old)
    norms = np.linalg.norm(emb, axis=1)
    report = {"model_sha256": hashlib.sha256(C2_ONNX.read_bytes()).hexdigest(),
              "manifest_sha256": hashlib.sha256(a.manifest.read_bytes()).hexdigest(),
              "sheets": {k: len(v) for k, v in split.items()},
              "embedding_norm": {"min": float(norms.min()), "max": float(norms.max())},
              "options": {}}
    keys = [hashlib.sha256(f"eval-key-{i}".encode()).digest() for i in range(5)]   # public test keys
    options = ["raw", "q10", "rot_q10", "hd3_q10"] + [f"simhash_{b}" for b in (128, 256, 512, 1024)]
    for opt in options:
        runs = [evaluate(opt, emb, split, k) for k in (keys if opt not in ("raw", "q10") else keys[:1])]
        t = [r["test"] for r in runs]
        summary = {"runs": runs, "keys": len(runs),
                   "test_eer_mean": float(np.mean([x["eer"] for x in t])),
                   "test_eer_range": [float(min(x["eer"] for x in t)), float(max(x["eer"] for x in t))]}
        report["options"][opt] = summary
        print(f"{opt:14s} EER {summary['test_eer_mean']:.4%} range {summary['test_eer_range']}  "
              f"{ {k: v for k, v in t[0].items() if k != 'eer'} }", flush=True)
    report["linkability_rotation"] = cross_key(emb, split["test"], keys[0], keys[1])
    print("linkability", report["linkability_rotation"], flush=True)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(report, indent=1))
    print("wrote", a.out)


if __name__ == "__main__":
    main()
