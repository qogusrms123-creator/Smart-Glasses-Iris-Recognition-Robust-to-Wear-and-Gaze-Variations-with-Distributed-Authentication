import json
import math
import shutil
import time
from pathlib import Path

import torch
import yaml
from torch.utils.data import DataLoader

from ..config import resume_signature, validate_config
from ..data.dataset import IrisDataset
from ..data.manifest import read_manifest
from ..data.sampler import EyeBatchSampler
from ..evaluation.verify import evaluate_model
from ..models import IrisEmbedding
from ..utils import (environment, file_hash, restore_rng, rng_state, save_checkpoint,
                     seed_everything, seed_worker, select_device, write_json)
from .loss import metric_loss


def load_model(checkpoint_path, device):
    checkpoint = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
    model = IrisEmbedding(**{**checkpoint["config"]["model"], "pretrained": False})
    model.load_state_dict(checkpoint["model"])
    return model.to(device).eval(), checkpoint


def threshold_document(points, checkpoint_path, manifest_path, pipeline="fp32", adapter_hash=None,
                       partial_evaluation=False):
    return {"source_split": "val", "score": "cosine", "pipeline": pipeline,
            "checkpoint_sha256": file_hash(checkpoint_path), "manifest_sha256": file_hash(manifest_path),
            "adapter_sha256": adapter_hash, "partial_evaluation": partial_evaluation,
            "operating_points": points}


def train(config, resume=None):
    validate_config(config)
    seed_everything(config["seed"], config["runtime"]["threads"])
    device = select_device(config["runtime"]["device"])
    output = Path(config["output"])
    if resume is None and output.exists() and any(output.iterdir()):
        raise FileExistsError("Output directory is not empty. Use --resume or choose --output.")
    if resume is not None and Path(resume).resolve().parent != output.resolve():
        raise ValueError("Resume into the checkpoint's run directory (copy the whole run when moving servers)")
    rows = read_manifest(config["data"]["manifest"])
    fingerprint = file_hash(config["data"]["manifest"])
    train_rows = [r for r in rows if r["split"] == "train"]
    dataset = IrisDataset(train_rows, config["data"]["root"], config["model"]["input_size"], config["augmentation"])
    sampler = EyeBatchSampler(train_rows, config["train"]["eyes_per_batch"], config["train"]["images_per_eye"],
                              config["seed"], config["cross_conditions"], config["train"]["max_steps"])
    checkpoint = None
    if resume:
        model, checkpoint = load_model(resume, device)
        if checkpoint["manifest_sha256"] != fingerprint:
            raise ValueError("Manifest changed since checkpoint; resume would change the experiment")
        if resume_signature(checkpoint["config"]) != resume_signature(config):
            raise ValueError("Resume configuration differs from the saved experiment")
    else:
        model = IrisEmbedding(**config["model"]).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=config["train"]["learning_rate"],
                                  weight_decay=config["train"]["weight_decay"])
    amp = config["runtime"]["amp"] and device.type == "cuda"
    scaler = torch.amp.GradScaler("cuda", enabled=amp)
    start, best_eer = 0, math.inf
    if checkpoint:
        optimizer.load_state_dict(checkpoint["optimizer"])
        scaler.load_state_dict(checkpoint["scaler"])
        restore_rng(checkpoint["rng"])
        start, best_eer = checkpoint["epoch"] + 1, checkpoint["best_eer"]
    if start >= config["train"]["epochs"]:
        raise ValueError("Checkpoint already reached requested epochs; increase --epochs")
    output.mkdir(parents=True, exist_ok=True)
    (output / "config.yaml").write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    if Path(config["data"]["manifest"]).resolve() != (output / "manifest.csv").resolve():
        shutil.copyfile(config["data"]["manifest"], output / "manifest.csv")
    write_json(output / "label_mapping.json", dataset.label_mapping)
    runtime_info = {**environment(), "device": str(device), "amp_enabled": amp,
                    "gpu": torch.cuda.get_device_name(device) if device.type == "cuda" else None,
                    "parameters": sum(p.numel() for p in model.parameters()),
                    "effective_batch_size": sampler.p * sampler.k,
                    "train_images": len(dataset), "manifest_sha256": fingerprint}
    write_json(output / "environment.json", runtime_info)
    print(json.dumps(runtime_info), flush=True)
    for epoch in range(start, config["train"]["epochs"]):
        sampler.set_epoch(epoch)
        loader = DataLoader(dataset, batch_sampler=sampler, num_workers=config["runtime"]["num_workers"],
                            pin_memory=device.type == "cuda", worker_init_fn=seed_worker,
                            generator=torch.Generator().manual_seed(config["seed"] + epoch))
        model.train()
        sums = {"loss": 0., "triplets": 0, "anchors": 0, "fallback_anchors": 0, "skipped_batches": 0}
        valid_steps = 0
        if device.type == "cuda":
            torch.cuda.reset_peak_memory_stats(device)
            torch.cuda.synchronize(device)
        started = time.perf_counter()
        for step, (images, labels, indices) in enumerate(loader, 1):
            images, labels = images.to(device), labels.to(device)
            optimizer.zero_grad(set_to_none=True)
            with torch.autocast(device_type=device.type, enabled=amp):
                embeddings = model(images)
            if not torch.isfinite(embeddings).all() or (embeddings.norm(dim=1) < 1e-8).any():
                raise ValueError("Non-finite or zero training embedding")
            loss, stats = metric_loss(embeddings, labels, indices, train_rows,
                                      config["cross_conditions"], config["train"]["margin"])
            if not torch.isfinite(loss):
                raise ValueError("Non-finite loss")
            if stats["triplets"] == 0:
                sums["skipped_batches"] += 1
                continue
            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            norm = torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=5., error_if_nonfinite=True)
            scaler.step(optimizer)
            scaler.update()
            valid_steps += 1
            sums["loss"] += float(loss.detach())
            for key in stats:
                sums[key] += stats[key]
            if step % config["train"]["log_every"] == 0 or step == len(loader):
                print(f"epoch={epoch+1} step={step}/{len(loader)} loss={float(loss.detach()):.6f} "
                      f"triplets={stats['triplets']} grad_norm={float(norm):.4f}", flush=True)
        if not valid_steps:
            raise ValueError("Epoch contained no valid triplets")
        if device.type == "cuda":
            torch.cuda.synchronize(device)
        elapsed = time.perf_counter() - started
        metrics, points = evaluate_model(model, rows, config, device)
        improved = metrics["eer"] < best_eer
        best_eer = min(best_eer, metrics["eer"])
        record = {"epoch": epoch+1, **sums, "loss": sums["loss"] / valid_steps,
                  "valid_steps": valid_steps, "training_seconds": elapsed,
                  "peak_vram_bytes": torch.cuda.max_memory_allocated(device) if device.type == "cuda" else None,
                  "validation": metrics}
        checkpoint = {"model": model.state_dict(), "optimizer": optimizer.state_dict(),
                      "scaler": scaler.state_dict(), "epoch": epoch, "best_eer": best_eer,
                      "config": config, "manifest_sha256": fingerprint, "rng": rng_state(),
                      "validation": metrics, "operating_points": points}
        save_checkpoint(output / "last.pt", checkpoint)
        if improved:
            save_checkpoint(output / "best.pt", checkpoint)
            write_json(output / "val_thresholds.json", threshold_document(
                points, output / "best.pt", config["data"]["manifest"],
                partial_evaluation=metrics["partial_evaluation"]))
        with (output / "history.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, allow_nan=False) + "\n")
        write_json(output / "latest_metrics.json", record)
        print(f"epoch={epoch+1} validation_eer={metrics['eer']:.6f} best={best_eer:.6f} "
              f"train_seconds={elapsed:.2f} partial_evaluation={metrics['partial_evaluation']}", flush=True)
    return output
