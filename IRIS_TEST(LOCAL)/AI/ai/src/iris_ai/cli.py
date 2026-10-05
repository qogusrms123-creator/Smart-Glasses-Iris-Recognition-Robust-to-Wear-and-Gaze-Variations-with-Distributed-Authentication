import argparse
import json
from pathlib import Path

import torch

from .config import load_config
from .data.manifest import prepare_manifest, read_manifest
from .deployment.export import calibrate_reference, export_espdl, export_onnx
from .deployment.infer import infer_image, load_adapter
from .evaluation.verify import evaluate_model
from .training.train import load_model, threshold_document, train
from .utils import file_hash, seed_everything, select_device, write_json


def _overrides(config, args):
    for argument, field in (("data_root", "root"), ("manifest", "manifest")):
        value = getattr(args, argument, None)
        if value:
            config["data"][field] = str(Path(value).resolve())
    if getattr(args, "device", None):
        config["runtime"]["device"] = args.device
    if getattr(args, "workers", None) is not None:
        config["runtime"]["num_workers"] = args.workers
    return config


def _checkpoint_config(args):
    checkpoint = torch.load(args.checkpoint, map_location="cpu", weights_only=True)
    config = _overrides(checkpoint["config"], args)
    if file_hash(config["data"]["manifest"]) != checkpoint["manifest_sha256"]:
        raise ValueError("Manifest differs from checkpoint; use the saved run manifest")
    seed_everything(config["seed"], config["runtime"]["threads"])
    return config


def make_parser():
    parser = argparse.ArgumentParser(description="128-D iris metric learning and export")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="Audit images and create immutable subject splits")
    prepare.add_argument("--data-root", required=True)
    prepare.add_argument("--output", default="manifests")
    prepare.add_argument("--seed", type=int, default=42)
    prepare.add_argument("--calibration-size", type=int, default=512)
    prepare.add_argument("--skip-image-check", action="store_true", help="Index only; report decode/duplicate audit as incomplete")
    training = commands.add_parser("train", help="Train B0/B1 (B2/B3 require condition labels)")
    training.add_argument("--config", required=True)
    training.add_argument("--resume")
    training.add_argument("--epochs", type=int)
    training.add_argument("--max-steps", type=int)
    training.add_argument("--output")
    evaluation = commands.add_parser("evaluate", help="Select thresholds on val; apply frozen thresholds to test")
    evaluation.add_argument("--split", choices=["val", "test"], default="val")
    evaluation.add_argument("--thresholds", help="Validation threshold JSON (required for test)")
    evaluation.add_argument("--adapter", help="Output-only INT8 reference calibration JSON")
    evaluation.add_argument("--full-evaluation", action="store_true", help="Remove smoke configuration's evaluation subject cap")
    evaluation.add_argument("--output", required=True)
    calibration = commands.add_parser("calibrate-output", help="Calibrate output-only INT8 reference; CNN remains FP32")
    calibration.add_argument("--output", required=True)
    calibration.add_argument("--limit", type=int, default=0)
    onnx = commands.add_parser("export-onnx", help="Export batch-1 FP32 ONNX and verify against PyTorch")
    onnx.add_argument("--output", required=True)
    espdl = commands.add_parser("export-espdl", help="Optional ESP-PPQ full-network conversion; board checks remain separate")
    espdl.add_argument("--onnx", required=True)
    espdl.add_argument("--output", required=True)
    inference = commands.add_parser("infer", help="Encode one eye image with the FP32 CNN and calibrated INT8 output")
    inference.add_argument("--image", required=True)
    inference.add_argument("--adapter", required=True)
    inference.add_argument("--output", required=True)
    for command in (training, evaluation, calibration, onnx, espdl, inference):
        command.add_argument("--data-root")
        command.add_argument("--manifest")
        command.add_argument("--device", help="cpu, cuda, cuda:0, or auto")
        command.add_argument("--workers", type=int)
        if command is not training:
            command.add_argument("--checkpoint", required=True)
    return parser


def run(args):
    if args.command == "prepare":
        report = prepare_manifest(args.data_root, args.output, args.seed, args.calibration_size, not args.skip_image_check)
        return {**{k: v for k, v in report.items() if k != "excluded"},
                "excluded_count": len(report["excluded"]), "audit_path": str(Path(args.output).resolve() / "audit.json")}
    if args.command == "train":
        config = _overrides(load_config(args.config), args)
        if args.epochs is not None:
            config["train"]["epochs"] = args.epochs
        if args.max_steps is not None:
            config["train"]["max_steps"] = args.max_steps
        if args.output:
            config["output"] = str(Path(args.output).resolve())
        return {"run_directory": str(train(config, args.resume))}
    config = _checkpoint_config(args)
    if args.command == "export-onnx":
        return export_onnx(args.checkpoint, config, args.output)
    if args.command == "export-espdl":
        return export_espdl(args.checkpoint, args.onnx, config, args.output)
    if args.command == "infer":
        return infer_image(args.checkpoint, config, args.image, args.adapter, args.output)
    if args.command == "calibrate-output":
        return calibrate_reference(args.checkpoint, config, args.output, args.limit)
    if args.command == "evaluate":
        if args.full_evaluation:
            config["evaluation"]["max_subjects"] = 0
        device = select_device(config["runtime"]["device"])
        model, _ = load_model(args.checkpoint, device)
        rows = read_manifest(config["data"]["manifest"])
        adapter, adapter_hash = None, None
        pipeline = "fp32"
        if args.adapter:
            adapter = load_adapter(args.adapter, args.checkpoint, config)
            adapter_hash, pipeline = file_hash(args.adapter), "fp32_output_only_int8"
        points = None
        if args.thresholds:
            document = json.loads(Path(args.thresholds).read_text(encoding="utf-8"))
            expected = {"checkpoint_sha256": file_hash(args.checkpoint), "pipeline": pipeline,
                        "manifest_sha256": file_hash(config["data"]["manifest"]),
                        "adapter_sha256": adapter_hash, "source_split": "val", "score": "cosine"}
            if any(document.get(k) != value for k, value in expected.items()):
                raise ValueError("Thresholds do not match this checkpoint/pipeline/manifest")
            points = document["operating_points"]
        metrics, points = evaluate_model(model, rows, config, device, args.split, points, adapter)
        write_json(args.output, metrics)
        if args.split == "val":
            threshold_path = Path(args.output).with_suffix(".thresholds.json")
            write_json(threshold_path, threshold_document(points, args.checkpoint, config["data"]["manifest"],
                pipeline, adapter_hash, metrics["partial_evaluation"]))
        return metrics
    raise ValueError("Unknown command")


def main():
    parser = make_parser()
    args = parser.parse_args()
    try:
        result = run(args)
    except (ValueError, FileNotFoundError, FileExistsError, RuntimeError, ImportError) as error:
        parser.exit(2, f"Error: {error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), flush=True)
