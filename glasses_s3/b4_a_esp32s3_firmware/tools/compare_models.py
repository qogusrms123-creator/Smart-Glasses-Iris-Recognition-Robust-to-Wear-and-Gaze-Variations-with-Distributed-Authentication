"""Compare two B4 ONNX models on the CASIA test split with the training code's protocol.

    python tools/compare_models.py --data DATA_ROOT --manifest MANIFEST_CSV [--out reports/compare.json]

Protocol (iris_ai.evaluation.verify / metrics of the B4 training code):
  - one enrollment sheet per eye, every query sheet scored against every enrollment by cosine;
    the query's own eye is the genuine pair, all other eyes are impostor pairs
  - preprocessing as in training evaluation: 512x64 gray, (g / 255 - 0.5) / 0.5
  - thresholds for FAR 1% and 0.1% are chosen on the validation split and applied to test
  - EER as in metrics.eer (interpolated ROC crossing)
Checks: the validation EER of each model must equal the value recorded in its training run.
Comparison: subject-level paired bootstrap (both models scored on the same resampled subjects) for
the EER / TAR differences, McNemar on paired genuine decisions, and robustness conditions on test
(horizontal roll = eye rotation, gamma, Gaussian blur, JPEG). Images are only read, never written.
"""
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
MODELS = {"C": ROOT / "models/b4_c/iris_fp32_C.onnx", "C2": ROOT / "models/b4_c2/iris_fp32_C2.onnx"}
RECORDED_VAL_EER = {"C": 0.011194029850746268, "C2": 0.010572139303482588}   # training zips
TARGETS = ("0.01", "0.001")
CONDITIONS = {
    "clean": {},
    "roll+8": {"roll": 8}, "roll-8": {"roll": -8}, "roll+16": {"roll": 16}, "roll-16": {"roll": -16},
    "gamma0.8": {"gamma": 0.8}, "gamma1.2": {"gamma": 1.2},
    "blur1.0": {"blur": 1.0}, "jpeg70": {"jpeg": 70},
}


def load(path, roll=0, gamma=None, blur=None, jpeg=None):
    with Image.open(path) as image:
        image = image.convert("L")
        if image.size != (512, 64):
            raise ValueError(f"{path}: expected 512x64, got {image.size}")
        pixels = np.array(image, dtype=np.uint8)
    if roll:
        pixels = np.roll(pixels, roll, axis=1)
    image = Image.fromarray(pixels)
    if gamma:
        lut = np.rint(255 * (np.arange(256, dtype=np.float32) / 255) ** gamma).astype(np.uint8)
        image = image.point(lut.tolist())
    if blur:
        image = image.filter(ImageFilter.GaussianBlur(blur))
    if jpeg:
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=jpeg)
        buffer.seek(0)
        with Image.open(buffer) as decoded:
            image = decoded.convert("L").copy()
    gray = np.asarray(image, dtype=np.uint8).astype(np.float32)
    return ((gray / np.float32(255) - np.float32(.5)) / np.float32(.5))[None]


def embed(session, rows, data, **condition):
    name = session.get_inputs()[0].name
    out = np.empty((len(rows), 128), dtype=np.float64)
    for start in range(0, len(rows), 64):
        batch = np.stack([load(data / r["image_path"], **condition) for r in rows[start:start + 64]])
        for i, x in enumerate(batch):   # the export is batch-1
            out[start + i] = session.run(None, {name: x[None]})[0][0]
    return out


def pairs(emb, rows):
    """Score matrix (query x enrollment) and the genuine column of each query."""
    enroll = [i for i, r in enumerate(rows) if r["role"] == "enroll"]
    query = [i for i, r in enumerate(rows) if r["role"] == "query"]
    eyes = [rows[i]["eye_id"] for i in enroll]
    assert len(set(eyes)) == len(eyes)
    column = {eye: j for j, eye in enumerate(eyes)}
    scores = np.clip(emb[query] @ emb[enroll].T, -1, 1)
    target = np.array([column[rows[i]["eye_id"]] for i in query])
    return scores, target, [rows[i]["subject_id"] for i in query], [rows[i]["subject_id"] for i in enroll]


def roc(genuine, impostor):   # metrics.roc_points
    scores = np.concatenate([genuine, impostor])
    labels = np.concatenate([np.ones(len(genuine), np.int64), np.zeros(len(impostor), np.int64)])
    order = np.argsort(-scores, kind="stable")
    scores, labels = scores[order], labels[order]
    ends = np.r_[np.where(np.diff(scores) != 0)[0], len(scores) - 1]
    ta = np.cumsum(labels)[ends]
    fa = ends + 1 - ta
    thresholds = np.r_[np.nextafter(scores[0], np.inf), scores[ends]]
    return thresholds, np.r_[0., fa / len(impostor)], np.r_[0., ta / len(genuine)]


def eer(genuine, impostor):   # metrics.eer
    _, far, tar = roc(genuine, impostor)
    delta = far + tar - 1
    right = int(np.searchsorted(delta, 0))
    if right == 0:
        return float(far[0])
    left = right - 1
    w = -delta[left] / (delta[right] - delta[left])
    return float(far[left] + w * (far[right] - far[left]))


def thresholds_for(genuine, impostor):   # metrics.fit_thresholds
    t, far, tar = roc(genuine, impostor)
    return {target: float(t[int(np.flatnonzero(far <= float(target))[-1])]) for target in TARGETS}


def split_scores(scores, target, mask_query=None, mask_enroll=None):
    s = scores if mask_query is None else scores[mask_query][:, mask_enroll]
    tg = target if mask_query is None else target[mask_query]
    g = s[np.arange(len(tg)), tg]
    m = np.ones_like(s, dtype=bool)
    m[np.arange(len(tg)), tg] = False
    return g, s[m]


def metrics(scores, target, points):
    g, imp = split_scores(scores, target)
    return {"eer": eer(g, imp), "genuine_pairs": len(g), "impostor_pairs": len(imp),
            **{f"tar@{t}": float(np.mean(g >= points[t])) for t in TARGETS},
            **{f"far@{t}": float(np.mean(imp >= points[t])) for t in TARGETS},
            "genuine_mean": float(g.mean()), "impostor_mean": float(imp.mean()),
            "impostor_max": float(imp.max())}


def bootstrap(results, subjects_q, subjects_e, points, rounds, seed=0):
    """Resample test subjects with replacement; recompute both models on the same draw."""
    rng = np.random.default_rng(seed)
    unique = sorted(set(subjects_e))
    q_by = {s: np.flatnonzero(np.array(subjects_q) == s) for s in unique}
    e_by = {s: np.flatnonzero(np.array(subjects_e) == s) for s in unique}
    diffs = {"eer": [], **{f"tar@{t}": [] for t in TARGETS}}
    for _ in range(rounds):
        draw = rng.choice(unique, size=len(unique), replace=True)
        # duplicate subjects become distinct "copies": rebuild the enrollment index per copy
        qi = np.concatenate([q_by[s] for s in draw])
        ei = np.concatenate([e_by[s] for s in draw])
        copy_e = np.concatenate([np.full(len(e_by[s]), k) for k, s in enumerate(draw)])
        copy_q = np.concatenate([np.full(len(q_by[s]), k) for k, s in enumerate(draw)])
        values = {}
        for name, (scores, target) in results.items():
            s = scores[qi][:, ei]
            # genuine column: the enrollment of the same eye within the same copy
            pos = {(c, e): j for j, (c, e) in enumerate(zip(copy_e, ei))}
            tg = np.array([pos[(c, target_e)] for c, target_e in zip(copy_q, target[qi])])
            g = s[np.arange(len(tg)), tg]
            m = np.ones_like(s, dtype=bool)
            m[np.arange(len(tg)), tg] = False
            # pairs between two copies of the same subject are the same eye or person: drop them.
            # Within one copy the other eye stays an impostor, as in the training protocol.
            same_subject = np.array(draw)[copy_q][:, None] == np.array(draw)[copy_e][None, :]
            other_copy = copy_q[:, None] != copy_e[None, :]
            imp = s[m & ~(same_subject & other_copy)]
            values[name] = {"eer": eer(g, imp), **{f"tar@{t}": float(np.mean(g >= points[name][t])) for t in TARGETS}}
        for key in diffs:
            diffs[key].append(values["C2"][key] - values["C"][key])
    return {key: {"mean": float(np.mean(v)), "ci95": [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))],
                  "share_c2_better": float(np.mean(np.array(v) < 0) if key == "eer" else np.mean(np.array(v) > 0))}
            for key, v in diffs.items()}


def mcnemar(a, b):
    """Exact two-sided McNemar on paired booleans (a: C, b: C2)."""
    from math import comb
    only_a, only_b = int(np.sum(a & ~b)), int(np.sum(~a & b))
    n = only_a + only_b
    p = 1.0 if n == 0 else min(1.0, 2 * sum(comb(n, k) for k in range(0, min(only_a, only_b) + 1)) / 2 ** n)
    return {"only_C_accepts": only_a, "only_C2_accepts": only_b, "p_value": p}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, required=True, help="CASIA_RubberSheet_512x64 folder")
    parser.add_argument("--manifest", type=Path, required=True, help="manifest.csv of the training run")
    parser.add_argument("--rounds", type=int, default=1000)
    parser.add_argument("--out", type=Path, default=ROOT / "reports/compare_c_c2.json")
    args = parser.parse_args()
    rows = list(csv.DictReader(open(args.manifest)))
    split = {s: [r for r in rows if r["split"] == s] for s in ("val", "test")}
    for r in split["val"] + split["test"]:
        if hashlib.sha256((args.data / r["image_path"]).read_bytes()).hexdigest() != r["image_sha256"]:
            raise SystemExit(f"{r['image_path']}: sha256 differs from the manifest")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 8
    sessions = {m: ort.InferenceSession(str(p), opts, providers=["CPUExecutionProvider"]) for m, p in MODELS.items()}
    report = {"models": {m: hashlib.sha256(p.read_bytes()).hexdigest() for m, p in MODELS.items()},
              "manifest_sha256": hashlib.sha256(args.manifest.read_bytes()).hexdigest()}

    points, val = {}, {}
    for m, session in sessions.items():
        scores, target, _, _ = pairs(embed(session, split["val"], args.data), split["val"])
        g, imp = split_scores(scores, target)
        points[m] = thresholds_for(g, imp)
        val[m] = metrics(scores, target, points[m])
        val[m]["recorded_eer"] = RECORDED_VAL_EER[m]
        val[m]["reproduced"] = abs(val[m]["eer"] - RECORDED_VAL_EER[m]) < 1e-9
        print(f"val {m}: EER {val[m]['eer']:.6%} (recorded {RECORDED_VAL_EER[m]:.6%}) "
              f"thresholds {points[m]}", flush=True)
    report.update(val=val, thresholds=points)

    test, clean = {}, {}
    for cname, condition in CONDITIONS.items():
        test[cname] = {}
        for m, session in sessions.items():
            scores, target, sq, se = pairs(embed(session, split["test"], args.data, **condition), split["test"])
            test[cname][m] = metrics(scores, target, points[m])
            if cname == "clean":
                clean[m] = (scores, target)
                subjects = (sq, se)
        c, c2 = test[cname]["C"], test[cname]["C2"]
        print(f"test {cname:9s} EER C {c['eer']:.4%} C2 {c2['eer']:.4%} | TAR@1% {c['tar@0.01']:.4%} "
              f"{c2['tar@0.01']:.4%} | TAR@0.1% {c['tar@0.001']:.4%} {c2['tar@0.001']:.4%}", flush=True)
    report["test"] = test

    decisions = {}
    for t in TARGETS:
        acc = {m: split_scores(*clean[m])[0] >= points[m][t] for m in clean}
        decisions[t] = mcnemar(acc["C"], acc["C2"])
    report["mcnemar_genuine"] = decisions
    report["bootstrap_subjects"] = bootstrap(clean, *subjects, points, args.rounds)
    report["bootstrap_rounds"] = args.rounds
    print(json.dumps({"mcnemar": decisions, "bootstrap": report["bootstrap_subjects"]}, indent=2))
    args.out.write_text(json.dumps(report, indent=2))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
