import json
from pathlib import Path

import numpy as np
import pytest
import torch
from PIL import Image

from iris_ai.config import load_config
from iris_ai.deployment.export import preprocessing
from iris_ai.deployment.infer import infer_image, load_adapter
from iris_ai.deployment.int8 import Int8Adapter
from iris_ai.models import IrisEmbedding
from iris_ai.utils import file_hash, write_json


def test_image_to_signed_128_byte_payload_and_adapter_identity(tmp_path):
    torch.set_num_threads(2)
    config = load_config(Path(__file__).parents[1] / "configs" / "smoke.yaml")
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("fixture", encoding="utf-8")
    config["data"]["manifest"] = str(manifest)
    checkpoint = tmp_path / "model.pt"
    torch.save({"config": config, "model": IrisEmbedding(**config["model"]).state_dict()}, checkpoint)
    adapter_path = tmp_path / "adapter.json"
    metadata = {**Int8Adapter(1/128).metadata(), "checkpoint_sha256": file_hash(checkpoint),
                "manifest_sha256": file_hash(manifest), "preprocessing": preprocessing(config)}
    write_json(adapter_path, metadata)
    image_path = tmp_path / "eye.png"
    Image.new("L", (32, 24), color=100).save(image_path)
    output = tmp_path / "inference"
    result = infer_image(checkpoint, config, image_path, adapter_path, output)
    payload = (output / "embedding.int8.bin").read_bytes()
    assert len(payload) == 128 and result["payload_bytes"] == 128
    with np.load(output / "embedding.npz") as vectors:
        np.testing.assert_array_equal(np.frombuffer(payload, dtype=np.int8), vectors["int8"])
        assert vectors["fp32"].shape == vectors["int8"].shape == (128,)
    assert result["pipeline"] == "fp32_output_only_int8" and not result["board_verified"]
    saved = json.loads((output / "metadata.json").read_text())
    assert saved["payload_sha256"] == file_hash(output / "embedding.int8.bin")
    metadata["checkpoint_sha256"] = "another-model"
    write_json(adapter_path, metadata)
    with pytest.raises(ValueError, match="does not match"):
        load_adapter(adapter_path, checkpoint, config)
