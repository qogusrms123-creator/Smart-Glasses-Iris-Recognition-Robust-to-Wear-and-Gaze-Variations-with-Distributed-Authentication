"""Native 512x64 B4 A model input."""
import numpy as np

INPUT_WIDTH, INPUT_HEIGHT = 512, 64
INPUT_BYTES = INPUT_WIDTH * INPUT_HEIGHT
PIPELINE = 'esp32s3_fp32_b4_a_512x64'


def normalize_gray8(pixels):
    """Use the board's float32 arithmetic for the native grayscale sheet."""
    if len(pixels) != INPUT_BYTES:
        raise ValueError(f'Expected {INPUT_BYTES} grayscale bytes')
    g = np.frombuffer(pixels, dtype=np.uint8).astype(np.float32)
    return (g / np.float32(255) - np.float32(0.5)) / np.float32(0.5)
