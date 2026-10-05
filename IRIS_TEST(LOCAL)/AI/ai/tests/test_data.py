import csv

import pytest
import torch
from PIL import Image

from iris_ai.data.dataset import build_transform
from iris_ai.data.manifest import FIELDS, prepare_manifest, read_manifest
from iris_ai.data.sampler import EyeBatchSampler


def row(subject="001", side="left", path="a.jpg", split="train", role="train", gaze="unknown"):
    return dict(image_path=path, subject_id=subject, eye_side=side,
                eye_id=f"{subject}_{'L' if side == 'left' else 'R'}", session_id="unknown", split=split,
                role=role, gaze=gaze, wear_pose="unknown", dataset_id="fixture", quality="unknown", calibration="0")


def test_prepare_keeps_both_eyes_with_subject_and_no_fake_sessions(tmp_path):
    data = tmp_path / "data"
    for subject in range(10):
        for eye_index, eye in enumerate(("L", "R")):
            folder = data / f"{subject:03d}" / eye
            folder.mkdir(parents=True)
            for sample in range(2):
                Image.new("L", (8, 8), color=subject*4+eye_index*2+sample).save(folder / f"{sample}.png")
    original = data / "001" / "L" / "0.png"
    duplicate = original.with_name("duplicate.png")
    duplicate.write_bytes(original.read_bytes())
    report = prepare_manifest(data, tmp_path / "split", calibration_size=8)
    rows = read_manifest(tmp_path / "split" / "manifest.csv")
    assert report["split_images"] == {"train": 32, "val": 4, "test": 4}
    assert report["source_images"] == 41
    assert len(report["excluded"]) == 1 and report["excluded"][0]["reason"] == "duplicate_pixels_same_eye"
    assert original.is_file() and duplicate.is_file()
    for subject in {r["subject_id"] for r in rows}:
        assert len({r["split"] for r in rows if r["subject_id"] == subject}) == 1
    assert all(r["session_id"] == "unknown" for r in rows)
    assert all(r["split"] == "train" for r in rows if r["calibration"] == "1")


def test_conflicting_duplicate_labels_stop_before_splitting(tmp_path):
    for side in ("L", "R"):
        folder = tmp_path / "data" / "001" / side
        folder.mkdir(parents=True)
        Image.new("L", (8, 8), color=100).save(folder / "0.png")
    with pytest.raises(ValueError, match="different eye labels"):
        prepare_manifest(tmp_path / "data", tmp_path / "split")
    assert not (tmp_path / "split" / "manifest.csv").exists()


def test_augmented_input_stays_finite_grayscale_and_in_range():
    transform = build_transform(160, augment=True)
    for _ in range(8):
        tensor = transform(Image.new("RGB", (64, 48), color=(80, 150, 200)))
        assert tensor.shape == (1, 160, 160)
        assert torch.isfinite(tensor).all() and tensor.min() >= -1 and tensor.max() <= 1


def test_manifest_rejects_subject_leakage(tmp_path):
    rows = [row(), row(side="right", path="b.jpg", split="test", role="enroll")]
    path = tmp_path / "bad.csv"
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError, match="Subject leakage"):
        read_manifest(path)


def test_sampler_epoch_reproducibility_and_condition_guard():
    rows = [row(subject=str(subject), path=f"{subject}_{sample}.jpg") for subject in range(5) for sample in range(6)]
    sampler = EyeBatchSampler(rows, 2, 3, max_steps=3)
    first = list(sampler)
    assert first == list(sampler)
    sampler.set_epoch(1)
    assert first != list(sampler)
    for batch in first:
        eyes = [rows[i]["eye_id"] for i in batch]
        assert len(set(eyes)) == 2
        assert all(eyes.count(eye) == 3 for eye in set(eyes))
    with pytest.raises(ValueError, match="real gaze"):
        EyeBatchSampler(rows, cross_conditions=True)
