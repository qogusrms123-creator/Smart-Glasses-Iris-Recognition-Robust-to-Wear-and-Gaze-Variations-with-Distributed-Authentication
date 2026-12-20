"""Export a B4 training checkpoint (best.pt) to the batch-1 FP32 ONNX the board converter reads.

    python tools/export_b4_onnx.py C        # B4 C from TRAINING/results/B4-BC-seed42-Kaggle-results.zip
    python tools/export_b4_onnx.py C2       # B4 C(2): C trained further (B4_C_best283_to500_lr0003_results.zip)
    python tools/export_b4_onnx.py A --check-against models/iris_fp32_A.onnx

It follows iris_ai.deployment.export.export_onnx from the B4 training code (same model class,
BatchNorm folding, opset 17, operator whitelist, fixed shapes) but needs no CASIA data: the
verification inputs are the board self-test Rubber Sheet and three seeded random sheets, with
the board's normalisation (gray / 255 - 0.5) / 0.5. The training code and the checkpoint are
read straight from the TRAINING zips into a temporary folder.

Writes models/b4_<v>/ (A: models/b4_a_reexport/): iris_fp32_<V>.onnx, onnx_metadata.json,
onnx_test_vectors.npz. Needs torch, torchvision, onnx, onnxruntime (glasses_s3/.b4_a_build/model_env).
"""
import argparse
import hashlib
import json
import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
HANDOFF = ROOT.parents[1]
CODE_ZIP = HANDOFF / "TRAINING/B4_rubber_sheet_8x16_code.zip"
RESULTS = {"A": (HANDOFF / "TRAINING/results/B4-A-seed42-results.zip", "runs/b4-A-seed42/best.pt"),
           "B": (HANDOFF / "TRAINING/results/B4-BC-seed42-Kaggle-results.zip", "runs/b4-B-seed42/best.pt"),
           "C": (HANDOFF / "TRAINING/results/B4-BC-seed42-Kaggle-results.zip", "runs/b4-C-seed42/best.pt"),
           # C(2): C architecture, resumed from C's best (epoch 283) to 500 epochs at lr 3e-4; best epoch 305.
           "C2": (HANDOFF / "TRAINING/results/B4_C_best283_to500_lr0003_results.zip",
                  "runs/b4-C-seed42-best283-lr3e4-to500/best.pt")}
ARCHITECTURE = {"C2": "C"}   # weight sets that reuse another variant's architecture
SHEET = ROOT / "test_data_v1/selftest/expected_sheet_gray8.bin"
ALLOWED = {"Conv", "Gemm", "Relu", "HardSwish", "HardSigmoid", "Mul", "Add", "GlobalAveragePool", "Flatten",
           "ReduceL2", "ReduceMean", "Reshape", "Div", "Clip", "Constant", "Identity"}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def extract_training_code(dst):
    """The zip's top folder has a Korean name; take glasses_s3/iris_ai only."""
    with zipfile.ZipFile(CODE_ZIP) as z:
        for info in z.infolist():
            parts = info.filename.split("/", 1)
            if info.is_dir() or len(parts) < 2 or not parts[1].startswith("glasses_s3/iris_ai/"):
                continue
            out = dst / parts[1]
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(z.read(info))
    return dst / "src"


def sheets():
    rng = np.random.default_rng(42)
    gray = [np.frombuffer(SHEET.read_bytes(), np.uint8).reshape(64, 512)]
    gray += [rng.integers(0, 256, (64, 512), dtype=np.uint8) for _ in range(3)]
    return [((g.astype(np.float32) / 255.0 - 0.5) / 0.5).reshape(1, 1, 64, 512) for g in gray]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("variant", choices=sorted(RESULTS))
    parser.add_argument("--check-against", type=Path, help="existing ONNX that must give the same outputs")
    args = parser.parse_args()
    import onnx
    import onnxruntime as ort
    import torch

    out = ROOT / "models" / (f"b4_{args.variant.lower()}" if args.variant != "A" else "b4_a_reexport")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="b4-export-") as tmp:
        tmp = Path(tmp)
        sys.path.insert(0, str(extract_training_code(tmp)))
        from iris_ai.models.embedding import IrisEmbedding, fold_batch_norm
        from iris_ai.models.profile import describe_model
        zip_path, member = RESULTS[args.variant]
        with zipfile.ZipFile(zip_path) as z:
            checkpoint_bytes = z.read(member)
        (tmp / "best.pt").write_bytes(checkpoint_bytes)
        checkpoint = torch.load(tmp / "best.pt", map_location="cpu", weights_only=True)
    config = checkpoint["config"]
    if config["model"]["variant"] != ARCHITECTURE.get(args.variant, args.variant):
        sys.exit(f"checkpoint variant {config['model']['variant']} != {args.variant}")
    model = IrisEmbedding(**{**config["model"], "pretrained": False})
    model.load_state_dict(checkpoint["model"])
    model.eval()
    profile = describe_model(model)
    folded = fold_batch_norm(model)
    samples = [torch.from_numpy(x) for x in sheets()]
    path = out / f"iris_fp32_{args.variant}.onnx"
    with torch.inference_mode():
        references = [model(x).numpy() for x in samples]
        fused = [folded(x).numpy() for x in samples]
        for expected, actual in zip(references, fused):
            np.testing.assert_allclose(actual, expected, atol=1e-5, rtol=1e-4)
        torch.onnx.export(folded, samples[0], str(path), input_names=["eye"], output_names=["embedding"],
                          opset_version=17, dynamo=False, do_constant_folding=True)
    graph = onnx.load(str(path))
    onnx.checker.check_model(graph)
    ops = sorted({node.op_type for node in graph.graph.node})
    if set(ops) - ALLOWED or "BatchNormalization" in ops:
        sys.exit(f"unsupported board operators: {set(ops) - ALLOWED}")
    dims = lambda v: [d.dim_value for d in v.type.tensor_type.shape.dim]
    if dims(graph.graph.input[0]) != [1, 1, 64, 512] or dims(graph.graph.output[0]) != [1, 128]:
        sys.exit("expected fixed shapes 1x1x64x512 -> 1x128")
    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    actuals = [session.run(None, {"eye": x.numpy()})[0] for x in samples]
    for actual, expected in zip(actuals, references):
        np.testing.assert_allclose(actual, expected, atol=1e-5, rtol=1e-4)
    check = None
    if args.check_against:
        other = ort.InferenceSession(str(args.check_against), providers=["CPUExecutionProvider"])
        name = other.get_inputs()[0].name
        theirs = [other.run(None, {name: x.numpy()})[0] for x in samples]
        check = float(max(np.abs(a - b).max() for a, b in zip(actuals, theirs)))
        if check > 1e-5:
            sys.exit(f"re-export differs from {args.check_against.name}: max abs {check}")
    initializer_bytes = sum(onnx.numpy_helper.to_array(t).nbytes for t in graph.graph.initializer)
    metadata = {
        "stage": "batchnorm_folded_fp32_onnx", "variant": args.variant,
        "exporter": "tools/export_b4_onnx.py (export_onnx of the B4 training code, board self-test inputs)",
        "checkpoint": f"{zip_path.name}:{member}", "checkpoint_sha256": sha256(checkpoint_bytes),
        "model_sha256": sha256(path.read_bytes()), "onnx_file": path.name,
        "input": {"name": "eye", "shape": [1, 1, 64, 512], "dtype": "float32"},
        "output": {"name": "embedding", "shape": [1, 128], "dtype": "float32"},
        "opset": 17, "dynamic_axes": False, "batchnorm_folded": True, "operators": ops,
        "initializer_bytes": initializer_bytes, "profile": profile,
        "preprocessing": {"source": "Rubber Sheet 512x64", "normalization": "(gray / 255 - 0.5) / 0.5"},
        "versions": {"torch": torch.__version__, "onnx": onnx.__version__, "onnxruntime": ort.__version__},
        "verification_inputs": ["board self-test sheet", "random sheets seed 42 x3"],
        "max_abs_pytorch_onnx_error": float(max(np.abs(a - b).max() for a, b in zip(actuals, references))),
        "max_abs_batchnorm_fold_error": float(max(np.abs(a - b).max() for a, b in zip(fused, references))),
        "max_abs_vs_check_onnx": check, "board_verified": False,
    }
    (out / "onnx_metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
    np.savez_compressed(out / "onnx_test_vectors.npz", input=samples[0].numpy(),
                        pytorch_output=references[0], onnx_output=actuals[0])
    print(f"{path.relative_to(ROOT)}: {initializer_bytes:,} weight bytes, ops {ops}, "
          f"pytorch/onnx {metadata['max_abs_pytorch_onnx_error']:.2e}, fold {metadata['max_abs_batchnorm_fold_error']:.2e}"
          + (f", vs {args.check_against.name} {check:.2e}" if check is not None else ""))


if __name__ == "__main__":
    main()
