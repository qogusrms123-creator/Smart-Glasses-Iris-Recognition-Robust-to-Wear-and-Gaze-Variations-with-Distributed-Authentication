from collections import defaultdict

import numpy as np
import torch
from torch.utils.data import DataLoader

from ..data.dataset import IrisDataset
from ..data.manifest import UNKNOWN
from ..utils import seed_worker
from .metrics import fit_thresholds, summarize


def evaluation_rows(rows, split, max_subjects=0):
    selected = [row for row in rows if row["split"] == split]
    if max_subjects:
        subjects = set(sorted({r["subject_id"] for r in selected})[:max_subjects])
        selected = [r for r in selected if r["subject_id"] in subjects]
    if not selected:
        raise ValueError(f"No {split} rows")
    return selected


@torch.inference_mode()
def extract_embeddings(model, rows, config, device):
    dataset = IrisDataset(rows, config["data"]["root"], config["model"]["input_size"])
    loader = DataLoader(dataset, batch_size=config["evaluation"]["batch_size"],
                        num_workers=config["runtime"]["num_workers"], shuffle=False,
                        worker_init_fn=seed_worker, generator=torch.Generator().manual_seed(config["seed"]))
    model.eval()
    result = []
    for images, _, _ in loader:
        embedding = model(images.to(device)).float()
        if not torch.isfinite(embedding).all() or (embedding.norm(dim=1) < 1e-8).any():
            raise ValueError("Non-finite or zero embedding during evaluation")
        result.append(embedding.cpu().numpy())
    return np.concatenate(result)


def verification_scores(embeddings, rows, block_size=256):
    embeddings = np.asarray(embeddings, dtype=np.float64)
    if embeddings.shape != (len(rows), 128) or not np.isfinite(embeddings).all():
        raise ValueError("Expected finite [N,128] embeddings")
    norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
    if np.any(norms < 1e-8):
        raise ValueError("Cosine similarity is undefined for zero vectors")
    embeddings = embeddings / norms
    enroll = [i for i, r in enumerate(rows) if r["role"] == "enroll"]
    query = [i for i, r in enumerate(rows) if r["role"] == "query"]
    enroll_eyes = [rows[i]["eye_id"] for i in enroll]
    if len(set(enroll_eyes)) != len(enroll_eyes) or len(enroll_eyes) < 2 or not query:
        raise ValueError("Need exactly one enrollment per eye and at least two eyes")
    eye_to_index = {eye: index for index, eye in enumerate(enroll_eyes)}
    genuine, impostor, query_indices = [], [], []
    unverified = False
    for offset in range(0, len(query), block_size):
        indices = query[offset:offset+block_size]
        scores = np.clip(embeddings[indices] @ embeddings[enroll].T, -1, 1)
        targets = []
        for index in indices:
            row = rows[index]
            if row["eye_id"] not in eye_to_index:
                raise ValueError("Query eye lacks enrollment")
            target = eye_to_index[row["eye_id"]]
            registered = rows[enroll[target]]
            if row["session_id"] in UNKNOWN or registered["session_id"] in UNKNOWN:
                unverified = True
            elif row["session_id"] == registered["session_id"]:
                raise ValueError("Known enrollment/query session overlap")
            targets.append(target)
        mask = np.zeros_like(scores, dtype=bool)
        mask[np.arange(len(indices)), targets] = True
        genuine.extend(scores[mask].tolist())
        impostor.extend(scores[~mask].tolist())
        query_indices.extend(indices)
    # Condition groups use query labels and the same globally chosen thresholds.
    groups = defaultdict(list)
    for index, score in zip(query_indices, genuine):
        row = rows[index]
        name = f"gaze={row['gaze']};wear_pose={row['wear_pose']}"
        groups[name].append(score)
    return np.asarray(genuine), np.asarray(impostor), groups, unverified


def evaluate_model(model, all_rows, config, device, split="val", operating_points=None, adapter=None):
    if split == "test" and operating_points is None:
        raise ValueError("Test evaluation requires thresholds selected on validation data")
    rows = evaluation_rows(all_rows, split, config["evaluation"]["max_subjects"])
    embeddings = extract_embeddings(model, rows, config, device)
    quantization_stats = None
    if adapter is not None:
        quantized, quantization_stats = adapter.encode_with_stats(embeddings)
        embeddings = adapter.decode(quantized)
    genuine, impostor, groups, unverified = verification_scores(embeddings, rows)
    if operating_points is None:
        operating_points = fit_thresholds(genuine, impostor, config["evaluation"]["target_fars"])
    metrics = summarize(genuine, impostor, operating_points)
    metrics.update(split=split, images=len(rows), subjects=len({r["subject_id"] for r in rows}),
                   score="cosine", session_protocol="unverified_session" if unverified else "cross_session",
                   partial_evaluation=bool(config["evaluation"]["max_subjects"]),
                   quantization=quantization_stats,
                   pipeline="fp32_output_only_int8" if adapter is not None else "fp32")
    metrics["condition_tar"] = {name: {"genuine_pairs": len(values),
        "tar": {target: float(np.mean(np.asarray(values) >= point["threshold"]))
                for target, point in operating_points.items()}} for name, values in groups.items()}
    return metrics, operating_points
