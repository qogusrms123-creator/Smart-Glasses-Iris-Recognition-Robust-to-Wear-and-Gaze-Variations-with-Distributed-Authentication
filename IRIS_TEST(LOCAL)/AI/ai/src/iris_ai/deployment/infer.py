import json
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from ..data.dataset import build_transform
from ..training.train import load_model
from ..utils import file_hash, select_device, write_json
from .export import preprocessing
from .int8 import Int8Adapter


def load_adapter(path, checkpoint, config):
    metadata = json.loads(Path(path).read_text(encoding="utf-8"))
    expected = {"checkpoint_sha256": file_hash(checkpoint),
                "manifest_sha256": file_hash(config["data"]["manifest"]),
                "preprocessing": preprocessing(config), "dtype": "int8", "dimension": 128,
                "rounding": "floor(x + 0.5)", "range": [-128, 127], "scope": "output_only"}
    if any(metadata.get(key) != value for key, value in expected.items()):
        raise ValueError("INT8 adapter does not match this checkpoint, manifest, preprocessing, or numeric policy")
    return Int8Adapter(metadata["scale"], metadata["zero_point"])


@torch.inference_mode()
def infer_image(checkpoint, config, image_path, adapter_path, output_dir):
    adapter = load_adapter(adapter_path, checkpoint, config)
    device = select_device(config["runtime"]["device"])
    model, _ = load_model(checkpoint, device)
    with Image.open(image_path) as image:
        sample = build_transform(config["model"]["input_size"])(image)[None].to(device)
    embedding = model(sample).float().cpu().numpy()[0]
    if not np.isfinite(embedding).all() or np.linalg.norm(embedding) < 1e-8:
        raise ValueError("Non-finite or zero inference embedding")
    quantized, stats = adapter.encode_with_stats(embedding)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = output_dir / "embedding.int8.bin"
    payload.write_bytes(quantized.tobytes())
    np.savez_compressed(output_dir / "embedding.npz", fp32=embedding, int8=quantized)
    result = {"pipeline": "fp32_output_only_int8", "checkpoint_sha256": file_hash(checkpoint),
              "adapter_sha256": file_hash(adapter_path), "input_image_sha256": file_hash(image_path),
              "payload_sha256": file_hash(payload), "payload_bytes": len(quantized.tobytes()),
              "shape": [128], "dtype": "int8", "encoding": "signed two's complement bytes, dimension order 0..127",
              "scale": adapter.scale, "zero_point": 0, "rounding": "floor(x + 0.5)",
              "range": [-128, 127], "preprocessing": preprocessing(config),
              "saturation_fraction": stats["saturation_fraction"],
              "full_network_quantized": False, "board_verified": False}
    write_json(output_dir / "metadata.json", result)
    return result
