"""Reference for the device-side cancelable template (iris_v10_hd3_q10). Pure stdlib, Python >= 3.8.

    K      = HMAC-SHA256(root, "iris-hd3|" + device + "|v" + version)
    stream = HMAC-SHA256(K, label + "|" + ctr as 4-byte big-endian), ctr = 0, 1, ...
    x      = emb / ||emb||                     (IEEE double, plain sequential sum, no compensation)
    for r in 1..3:  sign flip with bits of stream("iris-hd3|sign|r")[0][:16] (bit i = byte i>>3, bit i&7; 1 -> -)
                    in-place unnormalised Walsh-Hadamard (h = 1, 2, 4, ... 64)
    x     *= 1 / (128 * sqrt(128))             (three orthonormal H/sqrt(128) at once)
    perm   = Fisher-Yates i = 127..1, u32 big-endian from stream("iris-hd3|perm"),
             reject u >= 2^32 - 2^32 % (i+1), j = u % (i+1), swap(perm[i], perm[j])
    y[k]   = x[perm[k]]
    q[k]   = clamp(round_half_even(y[k] * 1024), -1024, 1024)

Orthogonal map, so dot products (and the circuit's norm check) are preserved up to Q10 rounding.
"""
import hashlib
import hmac
import math

N, SCALE = 128, 1024


def derive_key(root, device, version):
    return hmac.new(root, b"iris-hd3|%s|v%d" % (device.encode("ascii"), version), hashlib.sha256).digest()


def _block(key, label, ctr):
    return hmac.new(key, label.encode("ascii") + b"|" + ctr.to_bytes(4, "big"), hashlib.sha256).digest()


def _fwht(x):
    h = 1
    while h < N:
        for i in range(0, N, 2 * h):
            for j in range(i, i + h):
                a, b = x[j], x[j + h]
                x[j], x[j + h] = a + b, a - b
        h *= 2


def hd3_q10(emb, key):
    """emb: 128 floats (float32 values from the model). Returns 128 ints in [-1024, 1024]."""
    ss = 0.0
    for v in emb:
        ss = ss + v * v           # explicit loop: sum() is compensated on Python >= 3.12
    norm = math.sqrt(ss)
    x = [v / norm for v in emb]
    for r in (1, 2, 3):
        b = _block(key, "iris-hd3|sign|%d" % r, 0)
        for i in range(N):
            if (b[i >> 3] >> (i & 7)) & 1:
                x[i] = -x[i]
        _fwht(x)
    scale = 1.0 / (128.0 * math.sqrt(128.0))
    x = [v * scale for v in x]
    perm, ctr, buf = list(range(N)), 0, []
    for i in range(N - 1, 0, -1):
        bound = i + 1
        limit = (1 << 32) - (1 << 32) % bound
        while True:
            if not buf:
                blk = _block(key, "iris-hd3|perm", ctr)
                ctr += 1
                buf = [int.from_bytes(blk[4 * k:4 * k + 4], "big") for k in range(8)]
            u = buf.pop(0)
            if u < limit:
                break
        j = u % bound
        perm[i], perm[j] = perm[j], perm[i]
    y = [x[perm[k]] for k in range(N)]
    return [max(-SCALE, min(SCALE, int(round(v * SCALE)))) for v in y]   # round() = half-even
