from copy import deepcopy
from pathlib import Path

import yaml


def merge(base, updates):
    result = deepcopy(base)
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge(result[key], value)
        else:
            result[key] = value
    return result


def _read(path, seen):
    path = path.resolve()
    if path in seen:
        raise ValueError("Circular configuration inheritance")
    with path.open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream)
    if not isinstance(config, dict):
        raise ValueError(f"Expected a YAML mapping: {path}")
    parent = config.pop("extends", None)
    if parent:
        config = merge(_read(path.parent / parent, seen | {path}), config)
    return config


def load_config(path):
    path = Path(path).resolve()
    config = _read(path, set())
    expected = {"seed", "data", "model", "augmentation", "cross_conditions",
                "train", "runtime", "evaluation", "output"}
    if set(config) != expected:
        raise ValueError(f"Configuration keys differ: {set(config) ^ expected}")
    for key in ("root", "manifest"):
        config["data"][key] = str((path.parent / config["data"][key]).resolve())
    config["output"] = str((path.parent / config["output"]).resolve())
    validate_config(config)
    return config


def validate_config(config):
    if config["model"]["embedding_dim"] != 128:
        raise ValueError("The agreed embedding dimension is fixed at 128")
    if config["model"]["input_size"] < 32 or config["model"]["l2_eps"] <= 0:
        raise ValueError("Invalid input size or normalization epsilon")
    train = config["train"]
    if min(train["eyes_per_batch"], train["images_per_eye"]) < 2:
        raise ValueError("Triplets require at least two eyes and two images per eye")
    if train["epochs"] < 1 or train["learning_rate"] <= 0 or train["margin"] <= 0:
        raise ValueError("Invalid training hyperparameters")
    if train["max_steps"] < 0 or train["log_every"] < 1:
        raise ValueError("Invalid step limits")
    if config["evaluation"]["batch_size"] < 1:
        raise ValueError("Evaluation batch size must be positive")
    if any(not 0 < far < 1 for far in config["evaluation"]["target_fars"]):
        raise ValueError("Target FAR must be between zero and one")


def resume_signature(config):
    """Paths/device/epoch budget may change when moving a run to a server."""
    return {"seed": config["seed"], "model": config["model"],
            "augmentation": config["augmentation"], "cross_conditions": config["cross_conditions"],
            "train": {k: v for k, v in config["train"].items() if k not in {"epochs", "log_every"}},
            "evaluation": config["evaluation"]}

