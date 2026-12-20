"""Compare the board's C preprocessing and inference to the trained B4 ONNX.

    python tools/verify_engine.py [--variant A|C]
"""

from pathlib import Path
import argparse
import json
import os
import subprocess
import tempfile

import numpy as np
import onnxruntime as ort

from model_preprocess import INPUT_HEIGHT, INPUT_WIDTH, normalize_gray8

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "firmware_live/main"
MODELS = ROOT / "models"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=["A", "C", "C2"], default="C")
    variant = parser.parse_args().variant
    models = MODELS if variant == "A" else MODELS / f"b4_{variant.lower()}"
    fixture = ROOT / "test_data_v1/selftest/expected_sheet_gray8.bin"
    training = np.load(models / "onnx_test_vectors.npz")
    training_gray = np.rint((training["input"].reshape(-1) * 0.5 + 0.5) * 255).astype(np.uint8)
    np.testing.assert_allclose(normalize_gray8(training_gray), training["input"].reshape(-1), rtol=0, atol=2e-7)

    rng = np.random.default_rng(42)
    shape = (INPUT_HEIGHT, INPUT_WIDTH)
    samples = {
        "training_export": training_gray.reshape(shape),
        "camera_selftest_sheet": np.frombuffer(fixture.read_bytes(), dtype=np.uint8).reshape(shape),
        "black": np.zeros(shape, dtype=np.uint8),
        "white": np.full(shape, 255, dtype=np.uint8),
        "angular_ramp": np.tile(np.arange(INPUT_WIDTH, dtype=np.uint16) % 256, (INPUT_HEIGHT, 1)).astype(np.uint8),
    }
    for i in range(8):
        samples[f"random_{i}"] = rng.integers(0, 256, shape, dtype=np.uint8)

    with tempfile.TemporaryDirectory(prefix="b4-a-host-") as temporary:
        temp = Path(temporary)
        runner = temp / "runner"
        subprocess.run([
            os.environ.get("CC", "cc"), "-std=c11", "-O3", "-ffp-contract=off", "-I", str(SOURCES),
            *([f"-DIRIS_MODEL_{variant}"] if variant != "A" else []),
            str(ROOT / "tools/fp32_host/fp32_host_main.c"), str(SOURCES / "fp32_engine.c"),
            str(SOURCES / "iris_preprocess.c"), "-lm", "-o", str(runner),
        ], check=True)
        inputs = temp / "sheets.bin"
        outputs = temp / "embeddings.bin"
        inputs.write_bytes(np.stack(list(samples.values())).tobytes())
        subprocess.run([str(runner), str(models / "iris_fp32_weights.bin"), str(inputs), str(outputs)], check=True)
        actual = np.fromfile(outputs, dtype="<f4").reshape(len(samples), 128).astype(np.float64)

    session = ort.InferenceSession(str(models / f"iris_fp32_{variant}.onnx"), providers=["CPUExecutionProvider"])
    input_name = session.get_inputs()[0].name
    desired = np.stack([
        session.run(None, {input_name: normalize_gray8(gray.tobytes()).reshape(1, 1, *shape)})[0][0]
        for gray in samples.values()
    ]).astype(np.float64)
    np.testing.assert_allclose(desired[0], training["onnx_output"][0], rtol=0, atol=1e-5)
    # The all-white and all-black sheets saturate every activation; there the FP32 engine is
    # ~1.1e-5 from a float64 reference (ONNX Runtime ~3e-6), for B4 A and C alike (measured
    # 2026-12-02 on arm64). Every other sample stays within 1e-5 (typically 3e-7).
    names = list(samples)
    for i, name in enumerate(names):
        tolerance = 3e-5 if name in ("black", "white") else 1e-5
        np.testing.assert_allclose(actual[i], desired[i], rtol=0, atol=tolerance, err_msg=name)
    norm = np.linalg.norm(actual, axis=1)
    np.testing.assert_allclose(norm, 1, rtol=0, atol=1e-5)
    cosine = np.sum(actual * desired, axis=1) / (norm * np.linalg.norm(desired, axis=1))
    print(json.dumps({
        "status": "pass",
        "variant": variant,
        "vectors": len(samples),
        "max_abs_difference": float(np.max(np.abs(actual - desired))),
        "min_cosine": float(np.min(cosine)),
        "samples": list(samples),
    }, indent=2))


if __name__ == "__main__":
    main()
