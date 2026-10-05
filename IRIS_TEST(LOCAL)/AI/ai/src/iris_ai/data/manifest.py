import csv
import hashlib
import random
from collections import Counter, defaultdict
from pathlib import Path

from PIL import Image

from ..utils import file_hash, write_json

FIELDS = ["image_path", "subject_id", "eye_side", "eye_id", "session_id", "split",
          "role", "gaze", "wear_pose", "dataset_id", "quality", "calibration"]
UNKNOWN = {"", "unknown"}


def prepare_manifest(data_root, output_dir, seed=42, calibration_size=512, check_images=True):
    data_root, output_dir = Path(data_root).resolve(), Path(output_dir).resolve()
    if not data_root.is_dir():
        raise FileNotFoundError(f"Dataset directory not found: {data_root}")
    if (output_dir / "manifest.csv").exists():
        raise FileExistsError("Manifest already exists. Choose another output directory to preserve the split.")
    rows, excluded, hashes, conflicts = [], [], {}, []
    extensions = {".jpg", ".jpeg", ".png", ".bmp"}
    files = sorted(p for p in data_root.rglob("*") if p.is_file() and p.suffix.lower() in extensions)
    for index, path in enumerate(files):
        relative = path.relative_to(data_root).as_posix()
        subject, side = path.parent.parent.name, path.parent.name
        if not subject.isdigit() or side not in {"L", "R"}:
            raise ValueError(f"Unrecognized subject/eye directory: {relative}")
        eye = f"{subject}_{side}"
        if check_images:
            try:
                with Image.open(path) as image:
                    image.load()
                    if min(image.size) < 2:
                        raise ValueError("Empty or too small image")
                    # Hash decoded pixels as well as dimensions: metadata-only copies count as duplicates.
                    gray = image.convert("L")
                    digest = hashlib.sha256(str(gray.size).encode() + gray.tobytes()).hexdigest()
            except (OSError, ValueError) as error:
                excluded.append({"image_path": relative, "reason": str(error)})
                continue
            if digest in hashes:
                previous, previous_eye = hashes[digest]
                item = {"image_path": relative, "duplicate_of": previous}
                if previous_eye != eye:
                    conflicts.append(item)
                else:
                    excluded.append({**item, "reason": "duplicate_pixels_same_eye"})
                continue
            hashes[digest] = (relative, eye)
        rows.append(dict(image_path=relative, subject_id=subject,
                         eye_side={"L": "left", "R": "right"}[side], eye_id=eye,
                         session_id="unknown", split="", role="", gaze="unknown", wear_pose="unknown",
                         dataset_id="CASIA-Iris-Thousand", quality="unknown", calibration="0"))
        if (index + 1) % 2000 == 0:
            print(f"Indexed {index + 1}/{len(files)} images", flush=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    if conflicts:
        write_json(output_dir / "audit.json", {"status": "conflicting_labels", "conflicts": conflicts, "excluded": excluded})
        raise ValueError("Identical images have different eye labels; see audit.json before splitting")
    eye_counts = Counter(r["eye_id"] for r in rows)
    if not rows or min(eye_counts.values()) < 2:
        raise ValueError("Every eye needs at least two distinct images")
    subjects = sorted({r["subject_id"] for r in rows})
    if len(subjects) < 10:
        raise ValueError("Preparation requires at least 10 subjects for an 80/10/10 split")
    random.Random(seed).shuffle(subjects)
    n_train, n_val = int(len(subjects) * .8), int(len(subjects) * .1)
    split_map = {subject: ("train" if i < n_train else "val" if i < n_train+n_val else "test")
                 for i, subject in enumerate(subjects)}
    by_eye = defaultdict(list)
    for row in rows:
        row["split"] = split_map[row["subject_id"]]
        by_eye[row["eye_id"]].append(row)
    for eye, group in sorted(by_eye.items()):
        if group[0]["split"] == "train":
            for row in group:
                row["role"] = "train"
        else:
            chosen = random.Random(f"{seed}:{eye}").randrange(len(group))
            for index, row in enumerate(group):
                row["role"] = "enroll" if index == chosen else "query"
    train_rows = [row for row in rows if row["split"] == "train"]
    for row in random.Random(seed + 1).sample(train_rows, min(calibration_size, len(train_rows))):
        row["calibration"] = "1"
    # Cross-check the provided Kaggle index without using its remote absolute paths.
    csv_path = data_root / "iris_thousands.csv"
    csv_mismatches, csv_count = [], 0
    if csv_path.is_file():
        with csv_path.open(encoding="utf-8-sig", newline="") as stream:
            for entry in csv.DictReader(stream):
                csv_count += 1
                suffix = entry["ImagePath"].replace("\\", "/").split("/")[-3:]
                expected_label = f"{suffix[0]}-{suffix[1]}"
                local = data_root / "CASIA-Iris-Thousand" / "CASIA-Iris-Thousand" / Path(*suffix)
                if entry["Label"] != expected_label or not local.is_file():
                    csv_mismatches.append({"row": csv_count, "label": entry["Label"], "suffix": suffix})
    if csv_mismatches:
        write_json(output_dir / "audit.json", {"status": "csv_mismatch", "mismatches": csv_mismatches})
        raise ValueError("CSV labels/paths do not match local files; see audit.json")
    manifest = output_dir / "manifest.csv"
    with manifest.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    write_json(output_dir / "label_mapping.json", {eye: i for i, eye in enumerate(sorted(eye_counts))})
    report = {"status": "ok", "source_images": len(files), "images": len(rows),
              "subjects": len(subjects), "eyes": len(eye_counts), "images_per_eye": dict(Counter(eye_counts.values())),
              "split_images": dict(Counter(r["split"] for r in rows)),
              "seed": seed, "calibration_images": sum(r["calibration"] == "1" for r in rows),
              "decode_and_duplicate_check": check_images, "excluded": excluded,
              "original_csv_rows": csv_count, "manifest_sha256": file_hash(manifest),
              "session_protocol": "unverified_session", "condition_labels_available": False}
    write_json(output_dir / "audit.json", report)
    return report


def read_manifest(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not set(FIELDS).issubset(reader.fieldnames or []):
            raise ValueError(f"Manifest must contain {FIELDS}")
        rows = list(reader)
    if not rows:
        raise ValueError("Empty manifest")
    subjects, paths = {}, set()
    for row in rows:
        subject, split = row["subject_id"], row["split"]
        if split not in {"train", "val", "test"} or row["eye_side"] not in {"left", "right"}:
            raise ValueError("Invalid split or eye side")
        expected_eye = f"{subject}_{'L' if row['eye_side'] == 'left' else 'R'}"
        if row["eye_id"] != expected_eye:
            raise ValueError("eye_id does not match subject_id and eye_side")
        if subject in subjects and subjects[subject] != split:
            raise ValueError(f"Subject leakage across splits: {subject}")
        subjects[subject] = split
        if row["image_path"] in paths:
            raise ValueError("Repeated image path in manifest")
        paths.add(row["image_path"])
        if row["calibration"] == "1" and split != "train":
            raise ValueError("Calibration must use training data only")
        if row["role"] not in ({"train"} if split == "train" else {"enroll", "query"}):
            raise ValueError("Role does not match split")
    return rows


def different_condition(a, b):
    return any(a[field] not in UNKNOWN and b[field] not in UNKNOWN and a[field] != b[field]
               for field in ("gaze", "wear_pose"))
