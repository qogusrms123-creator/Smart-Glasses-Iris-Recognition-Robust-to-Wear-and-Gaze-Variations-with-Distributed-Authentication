"""Compare the C port against the Python oracle and estimate its core RAM."""
import argparse
import ctypes as ct
import importlib.util
import json
from pathlib import Path
from random import Random
import re
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
CC_FLAGS = ["-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic"]
CORE = HERE / "sparse_projection.c"
BytePtr = ct.POINTER(ct.c_uint8)
Provider = ct.CFUNCTYPE(ct.c_int, BytePtr, BytePtr, ct.c_size_t, BytePtr)


class RequestBuffers(ct.Structure):
    _fields_ = [
        ("input", ct.c_uint8 * 128),
        ("key", ct.c_uint8 * 32),
        ("output", ct.c_uint8 * 16),
        ("workspace", ct.c_uint8 * 214),
    ]


def run(args):
    return subprocess.check_output([str(arg) for arg in args], text=True)


def load_reference(path):
    spec = importlib.util.spec_from_file_location("cancelable_reference", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_outputs(lib, reference):
    project = lib.iris_sparse_project
    project.argtypes = [BytePtr, ct.c_size_t, BytePtr, ct.c_size_t, BytePtr, BytePtr, Provider]
    project.restype = ct.c_int
    lib.host_workspace_bytes.restype = ct.c_size_t
    assert lib.host_workspace_bytes() == ct.sizeof(RequestBuffers().workspace)
    backend = Provider(("host_hmac", lib))

    rng = Random(20261120)
    inputs = [
        bytes(range(128)), bytes(range(128, 256)),
        bytes([127]) * 128, bytes([128]) * 128, bytes([255]) * 128,
        bytes([127, 128]) * 64, bytes(127) + bytes([128]),
        bytes([1]) + bytes(127),
        *(rng.randbytes(128) for _ in range(8)),
    ]
    keys = [bytes(32), bytes([255]) * 32, bytes(range(32)), rng.randbytes(32)]

    # The C caller owns every buffer in the fixed request region.
    region = (ct.c_uint8 * (ct.sizeof(RequestBuffers) + 2))()
    region[0] = region[-1] = 0xA5
    req = RequestBuffers.from_buffer(region, 1)

    def call(provider=backend, input_len=128, key_len=32):
        ct.memset(req.workspace, 0xB7, len(req.workspace))
        ct.memset(req.output, 0xCC, len(req.output))
        result = project(req.input, input_len, req.key, key_len, req.output, req.workspace, provider)
        assert bytes(req.workspace) == bytes(len(req.workspace)), "Workspace retained data"
        assert (region[0], region[-1]) == (0xA5, 0xA5), "Fixed buffer boundary overwritten"
        return result, bytes(req.output)

    checked = 0
    for key in keys:
        req.key[:] = key
        derived = reference.derive_key(key, "sparse_projection")
        for input_bytes in inputs:
            req.input[:] = input_bytes
            expected = reference.sparse_projection(reference.parse_embedding(input_bytes), derived)
            assert call() == (0, expected), f"Reference mismatch at case {checked + 1}"
            checked += 1

    assert call(input_len=127) == (-1, bytes(16))
    assert call(key_len=31) == (-1, bytes(16))
    req.input[:] = bytes(128)
    assert call() == (-1, bytes(16))
    req.input[:] = inputs[0]
    failure_count = 0

    @Provider
    def fail_mid_stream(key, message, length, digest):
        nonlocal failure_count
        failure_count += 1
        if failure_count == 20:
            return -1
        return backend(key, message, length, digest)

    assert call(fail_mid_stream) == (-2, bytes(16))
    assert failure_count == 20
    print(f"Reference comparison: {checked} / {checked} synthetic vector and key cases")
    print("Additional checks: invalid input length, invalid key length, all-zero input, HMAC failure")
    print("Workspace wipe and outer buffer canaries checked on every call")
    print(f"Workspace: {lib.host_workspace_bytes()} bytes")
    print(f"Fixed caller buffer region (workspace + input + master key + output): {ct.sizeof(RequestBuffers)} bytes")
    return ct.sizeof(RequestBuffers)


def estimate_from_archive(path, core_bytes):
    with ZipFile(path) as archive:
        config = dict(
            line.split("=", 1) for line in archive.read("firmware_live/sdkconfig").decode().splitlines()
            if line.startswith("CONFIG_") and "=" in line
        )
        assert config["CONFIG_IDF_TARGET"] == '"esp32s3"', "Expected the archived S3 configuration"
        incoming = int(config["CONFIG_MBEDTLS_SSL_IN_CONTENT_LEN"])
        outgoing = int(config["CONFIG_MBEDTLS_SSL_OUT_CONTENT_LEN"])
        psram_samples = []
        for name in archive.namelist():
            if not re.fullmatch(r"reports/shots/[^/]+/result\.json", name):
                continue
            record = json.loads(archive.read(name))
            if record.get("inference_performed_on_board") is True and record.get("demo") is False:
                psram_samples.append(record["psram_free"])

    print(f"Archived S3 TLS settings: {incoming} B RX + {outgoing} B TX content per connection")
    for sessions in (1, 3):
        content = sessions * (incoming + outgoing)
        print(f"{sessions} open connection(s): {content} B TLS content + {core_bytes} B core surrogate = {content + core_bytes} B modeled subtotal")
    print("Modeled subtotal excludes TLS overhead and handshake, HMAC library, IPC/task stacks and secret sharing.")
    print(f"Archived PSRAM free snapshots ({len(psram_samples)} captures): {min(psram_samples)}–{max(psram_samples)} B")
    print("Snapshots belong to the earlier inference workflow and do not measure integrated security.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python_reference", type=Path)
    parser.add_argument("--esp-firmware-zip", type=Path, help="Estimate TLS content buffers from an archived S3 build")
    args = parser.parse_args()
    reference = load_reference(args.python_reference)
    with TemporaryDirectory(prefix="sparse-projection-") as directory:
        build = Path(directory)
        adapter = build / "host_hmac.c"
        adapter.write_text(
            '#include "sparse_projection.h"\n'
            "#include <CommonCrypto/CommonHMAC.h>\n"
            "int host_hmac(const uint8_t *key, const uint8_t *msg, size_t len, uint8_t *digest) {\n"
            "    CCHmac(kCCHmacAlgSHA256, key, IRIS_KEY_BYTES, msg, len, digest);\n"
            "    return 0;\n"
            "}\n"
            "size_t host_workspace_bytes(void) { return sizeof(iris_sparse_workspace); }\n"
        )
        lib = build / "libiris.dylib"
        run(["cc", *CC_FLAGS, "-dynamiclib", "-I", HERE, CORE, adapter, "-o", lib])
        data_bytes = check_outputs(ct.CDLL(str(lib)), reference)

        cortex_subtotal = None
        for label, target in (
            ("macOS host", []),
            ("32-bit Cortex-M4 cross-build", ["--target=armv7em-none-eabi", "-mcpu=cortex-m4", "-mthumb"]),
        ):
            obj = build / ("host.o" if not target else "arm.o")
            run(["cc", *target, *CC_FLAGS, "-ffreestanding", "-fstack-usage", "-c", CORE, "-o", obj])
            external_symbols = run(["nm", "-u", obj]).strip()
            assert not external_symbols, external_symbols
            rows = obj.with_suffix(".su").read_text().splitlines()
            assert len(rows) == 1, "Check call depth before summing multiple frames"
            symbol, stack, qualifier = rows[0].split("\t")
            assert symbol.endswith("iris_sparse_project") and qualifier == "static", rows
            frame_bytes = int(stack)
            if target:
                cortex_subtotal = data_bytes + frame_bytes
            print(f"{label}: {frame_bytes} byte compiled core frame, no external allocator symbols")
            print(f"{label}: {data_bytes + frame_bytes} byte core buffer + frame subtotal")
        print("Subtotals exclude the HMAC provider, caller/task overhead, and all other security stages.")
        if args.esp_firmware_zip:
            estimate_from_archive(args.esp_firmware_zip, cortex_subtotal)


if __name__ == "__main__":
    main()
