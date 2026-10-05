import json
import math
from pathlib import Path

import numpy as np
import torch
from torch.utils.data import DataLoader

from ..data.dataset import IrisDataset
from ..data.manifest import read_manifest
from ..evaluation.verify import extract_embeddings
from ..training.train import load_model
from ..utils import environment, file_hash, select_device, write_json
from .int8 import calibrate_output


def preprocessing(config):
    return {"version": "eye_full_v1", "roi": "full_provided_eye_image",
            "grayscale": "PIL L", "resize": "PIL bilinear, antialias",
            "size": config["model"]["input_size"], "pixel_scale": "x / 255",
            "mean": [.5], "std": [.5], "mirror": False,
            "l2_normalized": True, "l2_eps": config["model"]["l2_eps"]}


def select_calibration(rows, limit=0):
    if any(r["calibration"] == "1" and r["split"] != "train" for r in rows):
        raise ValueError("Calibration may not use validation/test data")
    selected = [r for r in rows if r["split"] == "train" and r["calibration"] == "1"]
    if limit:
        selected = selected[:limit]
    if not selected:
        raise ValueError("No calibration images marked in manifest")
    return selected


def calibrate_reference(checkpoint_path, config, output_path, limit=0):
    device = select_device(config["runtime"]["device"])
    model, _ = load_model(checkpoint_path, device)
    rows = select_calibration(read_manifest(config["data"]["manifest"]), limit)
    embeddings = extract_embeddings(model, rows, config, device)
    adapter = calibrate_output(embeddings)
    write_json(output_path, {**adapter.metadata(), "checkpoint_sha256": file_hash(checkpoint_path),
                            "manifest_sha256": file_hash(config["data"]["manifest"]),
                            "calibration_images": [r["image_path"] for r in rows],
                            "preprocessing": preprocessing(config), "versions": environment()})
    fixture = Path(output_path).with_suffix(".npz")
    np.savez_compressed(fixture, fp32_embeddings=embeddings, int8_embeddings=adapter.encode(embeddings))
    return adapter.metadata()


def export_onnx(checkpoint_path, config, output_dir):
    import onnx
    import onnxruntime as ort
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    model, _ = load_model(checkpoint_path, torch.device("cpu"))
    row = select_calibration(read_manifest(config["data"]["manifest"]))[0]
    sample = IrisDataset([row], config["data"]["root"], config["model"]["input_size"])[0][0][None]
    path = output_dir / "model.onnx"
    model.eval()
    with torch.inference_mode():
        reference = model(sample).numpy()
        torch.onnx.export(model, sample, str(path), input_names=["eye"], output_names=["embedding"],
                          opset_version=17, dynamo=False, do_constant_folding=True)
    onnx.checker.check_model(onnx.load(str(path)))
    options = ort.SessionOptions()
    options.intra_op_num_threads = config["runtime"]["threads"]
    session = ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])
    actual = session.run(None, {"eye": sample.numpy()})[0]
    np.testing.assert_allclose(actual, reference, atol=1e-5, rtol=1e-4)
    metadata = {"stage": "fp32_onnx", "checkpoint_sha256": file_hash(checkpoint_path),
                "model_sha256": file_hash(path), "input": {"shape": list(sample.shape), "dtype": "float32", "layout": "NCHW"},
                "output": {"shape": [1, 128], "dtype": "float32"}, "opset": 17,
                "preprocessing": preprocessing(config), "versions": environment(),
                "max_abs_pytorch_onnx_error": float(np.abs(actual-reference).max()),
                "full_network_quantized": False, "board_verified": False}
    write_json(output_dir / "onnx_metadata.json", metadata)
    np.savez_compressed(output_dir / "onnx_test_vectors.npz", input=sample.numpy(), pytorch_output=reference, onnx_output=actual)
    return metadata


def export_espdl(checkpoint_path, onnx_path, config, output_dir):
    """Optional ESP-PPQ adapter. Never equate conversion with verified board deployment."""
    try:
        from esp_ppq.api import espdl_quantize_onnx
    except ImportError as error:
        raise RuntimeError("ESP-PPQ is optional. Install esp-ppq in the export environment; see README.") from error
    onnx_path, output_dir = Path(onnx_path), Path(output_dir)
    metadata_path = onnx_path.parent / "onnx_metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if (metadata["model_sha256"] != file_hash(onnx_path)
            or metadata["checkpoint_sha256"] != file_hash(checkpoint_path)
            or metadata["preprocessing"] != preprocessing(config)):
        raise ValueError("ONNX, checkpoint, or preprocessing differs from the validated export")
    rows = select_calibration(read_manifest(config["data"]["manifest"]))
    if len(rows) < 8:
        raise ValueError("ESP-PPQ conversion requires at least eight calibration images")
    device = select_device(config["runtime"]["device"])
    dataset = IrisDataset(rows, config["data"]["root"], config["model"]["input_size"])
    batch = min(16, len(rows) // 8)
    loader = DataLoader(dataset, batch_size=batch, shuffle=False, num_workers=0)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "model.espdl"
    espdl_quantize_onnx(onnx_import_file=str(onnx_path), espdl_export_file=str(path),
        calib_dataloader=loader, calib_steps=min(512, math.ceil(len(rows)/batch)),
        input_shape=[1, 1, config["model"]["input_size"], config["model"]["input_size"]],
        target="esp32s3", quant_type="w8a8", device=str(device),
        collate_fn=lambda item: item[0].to(device), error_report=True, export_test_values=True)
    if not path.is_file():
        raise RuntimeError("ESP-PPQ did not produce model.espdl")
    result = {"stage": "espdl_conversion", "target": "esp32s3", "quant_type": "w8a8",
              "checkpoint_sha256": file_hash(checkpoint_path), "manifest_sha256": file_hash(config["data"]["manifest"]),
              "model_sha256": file_hash(path), "source_onnx_sha256": file_hash(onnx_path),
              "preprocessing": preprocessing(config), "versions": environment(),
              "calibration_images": [r["image_path"] for r in rows],
              "output_scale": None, "output_dtype_verified": False, "board_verified": False,
              "remaining_checks": ["Inspect ESP-PPQ .json/.info for actual output dtype and scale",
                                   "Measure full INT8 verification performance", "Compare board buffers against exported test vectors"]}
    write_json(output_dir / "espdl_conversion.json", result)
    return result
