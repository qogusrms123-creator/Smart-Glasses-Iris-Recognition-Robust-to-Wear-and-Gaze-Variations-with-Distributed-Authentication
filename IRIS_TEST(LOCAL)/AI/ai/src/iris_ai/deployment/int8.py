import math
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Int8Adapter:
    scale: float
    zero_point: int = 0

    def __post_init__(self):
        if not math.isfinite(self.scale) or self.scale <= 0 or self.zero_point != 0:
            raise ValueError("Need a finite positive symmetric scale with zero_point=0")
        if not math.isclose(math.log2(self.scale), round(math.log2(self.scale)), abs_tol=1e-10):
            raise ValueError("ESP32-S3 reference output scale must be a power of two")

    def encode_with_stats(self, embedding):
        embedding = np.asarray(embedding, dtype=np.float64)
        if embedding.ndim < 1 or embedding.shape[-1] != 128 or not np.isfinite(embedding).all():
            raise ValueError("Expected finite 128-D embeddings")
        # ROUND_HALF_UP here means ties toward +infinity, as in the PPQ numeric policy.
        rounded = np.floor(embedding / self.scale + .5)
        saturation = float(np.mean((rounded < -128) | (rounded > 127)))
        quantized = np.clip(rounded, -128, 127).astype(np.int8)
        return quantized, {"scope": "output_only", "saturation_fraction": saturation,
                           "scale": self.scale, "zero_point": 0, "dtype": "int8"}

    def encode(self, embedding):
        return self.encode_with_stats(embedding)[0]

    def decode(self, quantized):
        quantized = np.asarray(quantized)
        if quantized.ndim < 1 or quantized.dtype != np.int8 or quantized.shape[-1] != 128:
            raise ValueError("Expected int8[...,128]")
        return quantized.astype(np.float32) * self.scale

    def metadata(self):
        return {"scale": self.scale, "zero_point": 0, "dtype": "int8", "dimension": 128,
                "rounding": "floor(x + 0.5)", "range": [-128, 127], "scope": "output_only",
                "full_network_quantized": False, "board_verified": False}


def calibrate_output(embeddings):
    embeddings = np.asarray(embeddings)
    if embeddings.ndim != 2 or embeddings.shape[0] == 0 or embeddings.shape[1] != 128 or not np.isfinite(embeddings).all():
        raise ValueError("Calibration expects finite [N,128] embeddings")
    maximum = float(np.abs(embeddings).max())
    if maximum <= 0:
        raise ValueError("Cannot calibrate all-zero embeddings")
    return Int8Adapter(2. ** math.ceil(math.log2(maximum / 127.)))


def squared_l2_int8(a, b):
    a, b = np.asarray(a), np.asarray(b)
    if a.ndim < 1 or a.dtype != np.int8 or b.dtype != np.int8 or a.shape != b.shape or a.shape[-1] != 128:
        raise ValueError("Expected matching int8[...,128] vectors")
    difference = a.astype(np.int32) - b.astype(np.int32)
    return np.sum(difference * difference, axis=-1, dtype=np.int64)
