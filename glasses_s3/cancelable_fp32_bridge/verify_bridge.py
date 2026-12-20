"""Check the C quantizer, then compare synthetic FP32 and protected decisions."""
import argparse
import ctypes as ct
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np

HERE = Path(__file__).resolve().parent
DIMENSION = 128
PAIRS = 512
BOUNDARY = 0.88
FloatPtr = ct.POINTER(ct.c_float)
BytePtr = ct.POINTER(ct.c_uint8)


def generate_pairs(seed, low=0.5, high=0.98):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(PAIRS, DIMENSION))
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    orthogonal = rng.normal(size=x.shape)
    orthogonal -= (orthogonal * x).sum(axis=1, keepdims=True) * x
    orthogonal /= np.linalg.norm(orthogonal, axis=1, keepdims=True)
    target = np.concatenate((
        rng.uniform(low, BOUNDARY, size=PAIRS // 2),
        rng.uniform(BOUNDARY, high, size=PAIRS // 2),
    ))
    rng.shuffle(target)
    target = target[:, None]
    y = target * x + np.sqrt(1 - target ** 2) * orthogonal
    return np.stack((x, y), axis=1).astype(np.float32)


def cosine(pairs):
    left, right = pairs.astype(np.float64).transpose(1, 0, 2)
    return (left * right).sum(axis=1) / (
        np.linalg.norm(left, axis=1) * np.linalg.norm(right, axis=1)
    )


def load_library(build_dir):
    library = Path(build_dir) / "bridge.dylib"
    subprocess.run([
        "cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic", "-dynamiclib",
        "-I", str(HERE.parent / "sparse_projection_c"), str(HERE / "fp32_to_int8.c"),
        "-o", str(library),
    ], check=True)
    loaded = ct.CDLL(str(library))
    routine = loaded.iris_fp32_to_int8
    routine.argtypes = (FloatPtr, ct.c_size_t, BytePtr)
    routine.restype = ct.c_int
    return routine


def quantize_all(routine, inputs):
    output = np.empty(inputs.shape, dtype=np.uint8)
    for row, result in zip(inputs.reshape(-1, DIMENSION), output.reshape(-1, DIMENSION)):
        assert routine(row.ctypes.data_as(FloatPtr), DIMENSION, result.ctypes.data_as(BytePtr)) == 0

    peak = np.max(np.abs(inputs), axis=-1, keepdims=True)
    scaled = (inputs / peak) * np.float32(127)
    oracle = np.trunc(np.where(scaled >= 0, scaled + np.float32(0.5), scaled - np.float32(0.5))).astype(np.int8)
    assert np.array_equal(output.view(np.int8), oracle)
    return output.view(np.int8)


def verify_invalid_inputs(routine):
    invalid = ((0.0, DIMENSION), (np.nan, DIMENSION), (np.inf, DIMENSION), (1.0, DIMENSION - 1))
    for bad, length in invalid:
        vector = np.full(DIMENSION, bad, dtype=np.float32)
        output = np.full(DIMENSION, 255, dtype=np.uint8)
        assert routine(vector.ctypes.data_as(FloatPtr), length, output.ctypes.data_as(BytePtr)) == -1
        assert not np.any(output)
    return len(invalid)


def scores(pairs, weights):
    projected = (pairs.reshape(-1, DIMENSION).astype(np.int32) @ weights.T >= 0)
    values = projected.reshape(-1, 2, projected.shape[-1])
    return np.count_nonzero(values[:, 0, :] == values[:, 1, :], axis=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference_dir", type=Path, help="Path containing synthetic_improvement_experiment.py")
    args = parser.parse_args()
    sys.path.insert(0, str(args.reference_dir.resolve()))
    from synthetic_improvement_experiment import choose_threshold, matrices

    calibration = generate_pairs(202611221)
    evaluation = generate_pairs(202611222)
    boundary_stress = generate_pairs(202611223, low=0.879, high=0.881)
    calibration_label = cosine(calibration) >= BOUNDARY
    raw_cosine = cosine(evaluation)
    reference = raw_cosine >= BOUNDARY
    with TemporaryDirectory(prefix="fp32-bridge-") as directory:
        routine = load_library(directory)
        quantized_calibration = quantize_all(routine, calibration)
        quantized_evaluation = quantize_all(routine, evaluation)
        quantized_stress = quantize_all(routine, boundary_stress)
        bad_inputs = verify_invalid_inputs(routine)

    quant_cosine = cosine(quantized_evaluation)
    quant_label = quant_cosine >= BOUNDARY
    near = np.abs(raw_cosine - BOUNDARY) <= 0.025
    key_stats = []
    for i in range(5):
        key = hashlib.sha256(f"public synthetic improvement experiment v1 key {i}".encode()).digest()
        weights = matrices(key)[1]
        threshold = choose_threshold(scores(quantized_calibration, weights), calibration_label)
        protected = scores(quantized_evaluation, weights) >= threshold
        key_stats.append({
            "key_index": i,
            "match_count_threshold": int(threshold),
            "protected_changed_from_fp32": int(np.count_nonzero(protected != reference)),
            "changed_near_boundary": int(np.count_nonzero((protected != reference) & near)),
        })
    print(json.dumps({
        "scope": "Synthetic pairs only. Decision agreement with FP32 cosine, not biometric error rates.",
        "checked_fp32_vectors": 6 * PAIRS,
        "checked_invalid_inputs": bad_inputs,
        "calibration_pairs": PAIRS,
        "evaluation_pairs": PAIRS,
        "cosine_boundary": BOUNDARY,
        "quantization_only_changes": int(np.count_nonzero(quant_label != reference)),
        "boundary_stress": {
            "target_cosine_interval": [0.879, 0.881],
            "pairs": PAIRS,
            "quantization_only_changes": int(np.count_nonzero(
                (cosine(quantized_stress) >= BOUNDARY) != (cosine(boundary_stress) >= BOUNDARY)
            )),
        },
        "mean_absolute_cosine_change": float(np.mean(np.abs(quant_cosine - raw_cosine))),
        "maximum_absolute_cosine_change": float(np.max(np.abs(quant_cosine - raw_cosine))),
        "near_boundary_pairs": int(near.sum()),
        "per_key": key_stats,
    }, indent=2))


if __name__ == "__main__":
    main()
