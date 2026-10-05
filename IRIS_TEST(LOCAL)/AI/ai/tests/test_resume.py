import copy
import csv
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from iris_ai.config import load_config
from iris_ai.data.manifest import FIELDS
from iris_ai.training.train import train


def test_epoch_boundary_resume_matches_uninterrupted_training(tmp_path):
    root = Path(__file__).resolve().parents[1]
    config = load_config(root / "configs" / "smoke.yaml")
    data = tmp_path / "data"
    data.mkdir()
    rows = []
    rng = np.random.default_rng(17)
    for subject in range(6):
        split = ("train", "val", "test")[subject // 2]
        for sample in range(2):
            path = f"{subject}_{sample}.png"
            Image.fromarray(rng.integers(0, 256, (40, 40), dtype=np.uint8)).save(data / path)
            rows.append(dict(image_path=path, subject_id=str(subject), eye_side="left", eye_id=f"{subject}_L",
                session_id="unknown", split=split, role="train" if split == "train" else "enroll" if sample == 0 else "query",
                gaze="unknown", wear_pose="unknown", dataset_id="fixture", quality="unknown", calibration="0"))
    manifest = tmp_path / "manifest.csv"
    with manifest.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    config["data"] = {"root": str(data), "manifest": str(manifest)}
    config["runtime"]["threads"] = 2
    config["train"].update(epochs=2, max_steps=1)
    config["output"] = str(tmp_path / "continuous")
    train(config)
    resumed = copy.deepcopy(config)
    resumed["output"] = str(tmp_path / "resumed")
    resumed["train"]["epochs"] = 1
    train(resumed)
    resumed["train"]["epochs"] = 2
    train(resumed, Path(resumed["output"]) / "last.pt")
    a = torch.load(Path(config["output"]) / "last.pt", weights_only=True)
    b = torch.load(Path(resumed["output"]) / "last.pt", weights_only=True)
    assert a["epoch"] == b["epoch"] == 1
    for key in a["model"]:
        torch.testing.assert_close(a["model"][key], b["model"][key], atol=0, rtol=0)
    assert a["validation"] == b["validation"]
