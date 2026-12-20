"""Board steps for the hardened lab. Run with the ESP-IDF Python (esptool, pyserial).

  python board.py PORT boot      record the current boot log (no write)
  python board.py PORT backup    read all 8 MiB to glasses_s3/.board_backup/<date>/flash.bin and hash it
  python board.py PORT flash     write the hardened image and the encrypted key partition
  python board.py PORT run       reset and record the hardened lab log
  python board.py PORT flash_product / run_product   product image (expects a refusal
                                 on a board without Secure Boot and Flash Encryption)
  python board.py PORT flash_demo / run_demo   team B4 demo image (build_hardened.sh demo): its boot
                                 self-test checks the FP32 output against ONNX Runtime (OUTPUT PASS)
                                 and logs the inference time; it opens the demo Wi-Fi AP
  python board.py PORT restore   write the backup back and verify the full-flash hash
IRIS_MODEL=A|C|C2 picks the B4 model builds (default C; C2 = C trained further).
IRIS_EDGE_SLACK=0.20 picks the detector edge-slack test builds.

Backups may contain NVS data from the device: keep them local.
"""
import datetime
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import serial

CODEX = Path(__file__).resolve().parents[2]
# IRIS_MODEL=A|C, default C (build_hardened.sh adds "-c" to the C build folders).
MODEL_SUFFIX = {"A": "", "C": "-c", "C2": "-c2", "V10CAM": "-v10cam"}[os.environ.get("IRIS_MODEL", "C").upper()]
# IRIS_EDGE_SLACK=0.20 picks the detector edge-slack test builds (build_hardened.sh adds "-edge0.20").
if os.environ.get("IRIS_EDGE_SLACK", "0") != "0":
    MODEL_SUFFIX += "-edge" + os.environ["IRIS_EDGE_SLACK"]
if os.environ.get("IRIS_CAMERA_TUNING") == "1":      # demo exposure-tuning test build
    MODEL_SUFFIX += "-camtune"
BUILD = CODEX / f".build-hardened{MODEL_SUFFIX}"
PRODUCT = CODEX / f".build-product{MODEL_SUFFIX}"
DEMO = CODEX / f".build-demo{MODEL_SUFFIX}"
SECRETS = CODEX / ".full_lab_secrets"
BACKUPS = CODEX / ".board_backup"
LOGS = Path(__file__).resolve().parent / "logs"
FLASH_BYTES = 0x800000
KEY_OFFSET = 0x7F0000
TAGS = ("IRIS_", "Guru", "abort()", "Brownout", "rst:", "Project name", "FIRMWARE=", "OUTPUT PASS",
        "WIFI_READY", "E (", "W (", "ESP-ROM", "OUTPUT ", "inference_ms", "CROP SELF TEST", "FIXTURE TESTS")


def esptool(port, *args):
    cmd = [sys.executable, "-m", "esptool", "--chip", "esp32s3", "--port", port, "-b", "921600", *args]
    subprocess.run(cmd, check=True)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def latest_backup():
    found = sorted(BACKUPS.glob("*/flash.bin"))
    if not found:
        sys.exit("no backup")
    return found[-1]


def record(port, name, seconds, until=None):
    LOGS.mkdir(exist_ok=True)
    lines, partial = [], b""
    with serial.Serial(port, 115200, timeout=0.3) as link:
        link.dtr = False
        link.rts = True      # hold EN low
        time.sleep(0.2)
        link.rts = False     # release: normal boot
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            partial += link.read(1024)
            while b"\n" in partial:
                raw, partial = partial.split(b"\n", 1)
                text = raw.decode("utf-8", errors="replace").strip()
                if any(tag in text for tag in TAGS):
                    lines.append(text)
                    print(text, flush=True)
                if until and until in text:
                    end = 0
    out = LOGS / f"{name}_{datetime.datetime.now():%Y%m%d_%H%M%S}.txt"
    out.write_text("\n".join(lines) + "\n")
    print(f"log: {out}")


def flash_build(port, build):
    """Write an unsigned build at the offsets of its own flasher_args.json."""
    files = json.loads((build / "flasher_args.json").read_text())["flash_files"]
    args = [x for offset, name in sorted(files.items(), key=lambda kv: int(kv[0], 16))
            for x in (offset, str(build / name))]
    esptool(port, "write_flash", "--flash_mode", "dio", "--flash_size", "8MB", "--flash_freq", "80m", *args)


def main(port, step):
    if step == "boot":
        record(port, "boot", 25, until="WIFI_READY")
    elif step == "backup":
        folder = BACKUPS / f"{datetime.datetime.now():%Y%m%d_%H%M%S}"
        folder.mkdir(parents=True, mode=0o700)
        path = folder / "flash.bin"
        esptool(port, "read_flash", "0", hex(FLASH_BYTES), str(path))
        first = sha256(path)
        again = folder / "verify.bin"
        esptool(port, "read_flash", "0", hex(FLASH_BYTES), str(again))
        second = sha256(again)
        again.unlink()
        (folder / "flash.json").write_text(json.dumps({"bytes": path.stat().st_size, "sha256": first}, indent=2))
        print(f"backup sha256={first} reread_match={first == second}")
        if first != second:
            sys.exit("backup reads differ")
    elif step == "flash":
        esptool(port, "write_flash", "--flash_mode", "dio", "--flash_size", "8MB", "--flash_freq", "80m",
                "0x0", str(BUILD / "bootloader/bootloader.bin"),
                "0x8000", str(BUILD / "partition_table/partition-table.bin"),
                "0x10000", str(BUILD / "iris_s3_b4_a_hardened_lab.bin"),
                hex(KEY_OFFSET), str(SECRETS / "iris_secrets.bin"))
    elif step == "run":
        record(port, "hardened", 150, until="IRIS_HARDENED_DONE")
    elif step == "flash_demo":
        flash_build(port, DEMO)
    elif step == "run_demo":
        record(port, "demo", 60, until="FIXTURE TESTS COMPLETE")
    elif step == "flash_product":
        # Plain product build (.build-product) only, at the offsets of its own build: the product
        # partition table sits at 0xC000, the app at 0x20000. Secure/virtual rehearsal builds are never flashed from here.
        flash_build(port, PRODUCT)
    elif step == "run_product":
        record(port, "product", 40, until="IRIS_PRODUCT")
    elif step == "restore":
        backup = latest_backup()
        expected = json.loads((backup.parent / "flash.json").read_text())["sha256"]
        esptool(port, "write_flash", "--flash_mode", "keep", "--flash_size", "keep", "--flash_freq", "keep",
                "0x0", str(backup))
        check = backup.parent / "restored.bin"
        esptool(port, "read_flash", "0", hex(FLASH_BYTES), str(check))
        actual = sha256(check)
        check.unlink()
        print(f"restore sha256={actual} matches_backup={actual == expected}")
        if actual != expected:
            sys.exit("restore mismatch")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
