"""Phase-2 board steps: virtual-eFuse rehearsal and burn day. Run with the ESP-IDF Python
from the handoff root. Every step that writes the board asks for an approval variable and
re-checks the images first; nothing here runs on its own.

Offline (no board):
  python phase2_board.py check_virtual PROVISION_DIR   .build-product-virtual + provision images
  python phase2_board.py check_secure  PROVISION_DIR   .build-product_secure-$FE_MODE (development by
                                                       default) + provision images; refuses the test key
Read-only on the board:
  python phase2_board.py PORT efuse_check              eFuses must be in the factory state (saved locally)
Virtual-eFuse rehearsal (nothing is burned; needs IRIS_APPROVED_VIRTUAL_RUN=1):
  python phase2_board.py PORT flash_virtual PROVISION_DIR
  python phase2_board.py PORT run_virtual              first boot: full log and efuse_em dump (local only)
  python phase2_board.py PORT lockout_check            3 failed requests (no eye in front) lock; the
                                                       lock survives a reset and expires after 30 s
  python phase2_board.py PORT request [verify|enroll]  one request (eye in front; receivers running)
  python phase2_board.py PORT erase_virtual            erase efuse_em: back to "factory" virtual eFuses
  then board.py PORT restore                           put the backup back (hash checked)
Burn day (IRREVERSIBLE; needs IRIS_APPROVED_BURN=<the board's MAC>):
  python phase2_board.py PORT flash_burn PROVISION_DIR  checks, then writes; the NEXT boot burns
  python phase2_board.py PORT run_burn                 first boot (do not cut power), full log
  python phase2_board.py PORT efuse_verify             eFuses after the first boot

Full serial logs and eFuse dumps hold the MAC (and, in the virtual run, the emulated key
blocks): they stay in glasses_s3/.efuse, never in git. Filtered logs go to full_lab/logs.
"""
import datetime
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import serial

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import board  # noqa: E402  (esptool, sha256, BACKUPS, LOGS)

CODEX = board.CODEX
LOCAL = CODEX / ".efuse"
TEST_KEY = CODEX / ".secure_boot_test" / "test_signing_key.pem"
# IRIS_V10=1: the rehearsal image that sends requests over V10 (build_hardened.sh product_virtual, IRIS_V10=1)
V10 = os.environ.get("IRIS_V10", "0") == "1"
VIRTUAL_BUILD = CODEX / (f".build-product-virtual{board.MODEL_SUFFIX}{'-v10' if V10 else ''}"
                         f"{'-qrdemo' if os.environ.get('IRIS_QR_DEMO') == '1' else ''}")
EFUSE_EM = (0x7D0000, 0x2000)
APP_NAME = "iris_s3_b4_a_product.bin"
STATUS = ["OK", "ARGUMENT", "RANDOM", "REQUEST", "CAPTURE", "POLICY", "INFERENCE", "KEY", "TEMPLATE", "TRANSPORT"]
LOCKOUT_S = 30
# Lines kept in the tracked (filtered) log. Lines with long hex runs are dropped there.
KEEP = board.TAGS + ("efuse", "secure_boot", "flash_encrypt", "boot:", "Virtual", "Checking", "Verifying")
HEX_RUN = re.compile(r"(?:[0-9a-fA-F]{2}[ :]?){16,}")


class Refused(SystemExit):
    pass


def refuse(reason):
    raise Refused(f"REFUSED: {reason}")


def stamp():
    return f"{datetime.datetime.now():%Y%m%d_%H%M%S}"


def private_dir(path):
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def secure_build():
    return CODEX / f".build-product_secure-{os.environ.get('FE_MODE', 'development')}{board.MODEL_SUFFIX}"


# ---------- images ----------
def sdk_defines(header):
    return set(re.findall(r"^#define (CONFIG_\w+) 1$", header.read_text(), re.M))


def partition_table(path):
    """Entries of a binary partition table: {label: (type, subtype, offset, size, encrypted)}."""
    raw = path.read_bytes()
    table = {}
    for i in range(0, len(raw), 32):
        magic, ptype, subtype, offset, size, label, flags = struct.unpack("<2sBBII16sI", raw[i:i + 32])
        if magic != b"\xaa\x50":
            break
        table[label.rstrip(b"\0").decode()] = (ptype, subtype, offset, size, bool(flags & 1))
    return table


def provision_images(folder, table):
    """Check manifest.json against the files and the build's partition table."""
    folder = Path(folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    if manifest.get("format") != "iris-provision-1":
        refuse(f"{folder}: not a provision.py manifest")
    if manifest["test_xts_key"]:
        refuse(f"{folder}: built with the lab XTS key (--test-xts-key); build a device image")
    files = []
    for name in ("nvs_keys", "iris_secrets"):
        entry = manifest["partitions"][name]
        path = folder / entry["file"]
        if not path.exists() or board.sha256(path) != entry["sha256"]:
            refuse(f"{path}: missing or differs from manifest.json")
        if name not in table or int(entry["offset"], 16) != table[name][2] or int(entry["size"], 16) != table[name][3]:
            refuse(f"{name}: manifest offset/size {entry['offset']}/{entry['size']} differ from the build's table")
        if path.stat().st_size != table[name][3]:
            refuse(f"{path}: {path.stat().st_size} bytes, partition is {table[name][3]}")
        files.append((table[name][2], path))
    if not table["nvs_keys"][4]:
        refuse("nvs_keys is not flagged encrypted in the partition table")
    if V10 != ("v10" in manifest):
        refuse(f"{folder}: kit {'has' if 'v10' in manifest else 'lacks'} V10 credentials, IRIS_V10={int(V10)}")
    days = manifest.get("device_cert_days_left", manifest.get("v10", {}).get("device_cert_days_left", "?"))
    print(f"provision {manifest['device_id']}: images match manifest and table "
          f"(created {manifest['created_utc']}, certificate {days} days left)")
    return files


def carry_qr_counter(port, folder, images, scratch):
    """Keep the ESP-NOW QR replay counter across a kit reflash.

    The kit's iris_secrets image starts the S3's QR counter at 0. Flashing it again under the same
    link key would let frames recorded earlier be accepted once more. So read the board's current
    iris_secrets, decrypt it with the kit's key and, when it holds the same link key, put its counter
    into the image that is written. The kit file itself is not changed.
    Returns the images list with iris_secrets replaced where needed."""
    folder = Path(folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    if "qr_link" not in manifest:
        return images
    sys.path.insert(0, str(HERE.parent / "provision"))
    import provision as P  # noqa: E402
    part = manifest["partitions"]["iris_secrets"]
    offset, size = int(part["offset"], 16), int(part["size"], 16)
    xts = P.read_keys_partition(bytearray((folder / manifest["partitions"]["nvs_keys"]["file"]).read_bytes()))
    current = Path(scratch) / "board_iris_secrets.bin"
    board.esptool(port, "read_flash", hex(offset), hex(size), str(current))
    try:
        try:
            board_state = P.read_nvs(current.read_bytes(), xts)
        except BaseException:                      # other key or blank: a fresh board, counter 0 is right
            print("qr counter: board secrets do not decrypt with this kit; counter starts at 0")
            return images
    finally:
        current.unlink(missing_ok=True)
    same_link = hashlib.sha256(board_state.get(P.NAMESPACE, {}).get("qr_link", b"")).hexdigest() == \
        manifest["qr_link"]["link_sha256"]
    counter = board_state.get(P.STATE_NAMESPACE, {}).get("qr_ctr")
    if not same_link or not counter:
        print(f"qr counter: {'other link key' if not same_link else 'none on the board'}; counter starts at 0")
        return images
    kit_content = P.read_nvs((folder / part["file"]).read_bytes(), xts)
    state = dict(kit_content.get(P.STATE_NAMESPACE, {}))
    state["qr_ctr"] = bytearray(counter)
    image = P.nvs_image(kit_content[P.NAMESPACE], xts, size, state=state)
    if P.read_nvs(image, xts)[P.STATE_NAMESPACE]["qr_ctr"] != bytes(counter):
        refuse("qr counter: re-read of the carried image does not match")
    carried = Path(scratch) / "iris_secrets_carried.bin"
    carried.write_bytes(image)
    os.chmod(carried, 0o600)
    print(f"qr counter: carried {struct.unpack('<I', bytes(counter))[0]} from the board (same link key)")
    return [(o, carried if o == offset else p) for o, p in images]


def espsecure(*args):
    return subprocess.run([sys.executable, "-m", "espsecure", *args], capture_output=True, text=True)


def verify_signed(key, *images):
    for image in images:
        result = espsecure("verify_signature", "--version", "2", "--keyfile", str(key), str(image))
        if result.returncode != 0:
            refuse(f"{image.name}: signature does not verify with {key.name}\n{result.stdout}{result.stderr}")
    print(f"signatures verify with {key.name}: {', '.join(i.name for i in images)}")


def key_digest(key):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "digest.bin"
        result = espsecure("digest_sbv2_public_key", "--keyfile", str(key), "--output", str(out))
        if result.returncode != 0:
            refuse(f"cannot digest {key}: {result.stderr}")
        return out.read_bytes()


def check_build(build, mode, provision_dir):
    """Common image checks. Returns (flash list [(offset, path)], write_flash args, signing key, defines)."""
    app_h, boot_h = build / "config/sdkconfig.h", build / "bootloader/config/sdkconfig.h"
    if not app_h.exists() or not boot_h.exists():
        refuse(f"{build}: no build (run build_hardened.sh)")
    required = {"CONFIG_SECURE_BOOT", "CONFIG_SECURE_BOOT_V2_ENABLED", "CONFIG_SECURE_FLASH_ENC_ENABLED"}
    virtual = {"CONFIG_EFUSE_VIRTUAL", "CONFIG_EFUSE_VIRTUAL_KEEP_IN_FLASH"}
    app, boot = sdk_defines(app_h), sdk_defines(boot_h)
    for name, defines in (("app", app), ("bootloader", boot)):
        if not required <= defines:
            refuse(f"{name} sdkconfig.h lacks {sorted(required - defines)}")
        if mode == "virtual" and not virtual <= defines:
            refuse(f"{name} sdkconfig.h lacks {sorted(virtual - defines)}: its first boot would burn the chip")
        if mode == "burn" and defines & virtual:
            refuse(f"{name} sdkconfig.h has virtual eFuses: it would not protect anything")
    bootloader = build / "bootloader/bootloader.bin"
    if not bootloader.exists():
        refuse(f"{bootloader} missing (removed by a failed security option check?)")
    args = json.loads((build / "flasher_args.json").read_text())
    files = [(int(offset, 16), build / name) for offset, name in args["flash_files"].items()]
    table_path = next((p for o, p in files if p.name == "partition-table.bin"), None)
    if table_path is None or not any(p.name == APP_NAME for o, p in files):
        refuse("flasher_args.json lacks the partition table or the product app")
    table = partition_table(table_path)
    if mode == "virtual" and table.get("efuse_em", (0, 0, 0, 0))[2:4] != EFUSE_EM:
        refuse("partition table has no efuse_em at 0x7D0000/0x2000")
    if mode == "burn" and "efuse_em" in table:
        refuse("burn image carries an efuse_em partition")
    app_bin = build / APP_NAME
    trigger = b"trigger_wait" in app_bin.read_bytes()
    if trigger != (mode == "virtual"):
        refuse(f"rehearsal serial trigger {'present' if trigger else 'absent'} in {app_bin.name}")
    key = Path(re.search(r'^CONFIG_SECURE_BOOT_SIGNING_KEY="(.*)"$', (build / "sdkconfig").read_text(), re.M).group(1))
    if not key.is_absolute():
        key = (CODEX / "b4_a_esp32s3_firmware/firmware_live" / key).resolve()
    if mode == "burn" and TEST_KEY.exists() and key_digest(key) == key_digest(TEST_KEY):
        refuse(f"signed with the TEST key {TEST_KEY.name}; burn day needs the team's product key")
    verify_signed(key, bootloader, app_bin)
    images = [(0x0, bootloader), *files, *provision_images(provision_dir, table)]
    print(f"{mode} build {build.name}: options, table, trigger={trigger}, signatures OK; "
          f"release={'CONFIG_SECURE_FLASH_ENCRYPTION_MODE_RELEASE' in app}")
    return sorted(images), args, key, app


# ---------- board ----------
def efuse_summary(port, name):
    private_dir(LOCAL)
    out = LOCAL / f"{name}_{stamp()}.json"
    subprocess.run([sys.executable, "-m", "espefuse", "--chip", "esp32s3", "--port", port,
                    "summary", "--format", "json", "--file", str(out)], check=True, capture_output=True)
    os.chmod(out, 0o600)
    return json.loads(out.read_text()), out


def value(summary, name):
    return summary[name]["value"]


def require_factory(port):
    summary, out = efuse_summary(port, "summary")
    problems = [f"{n}={value(summary, n)}" for n in ("SECURE_BOOT_EN", "DIS_DOWNLOAD_MODE",
                                                      "ENABLE_SECURITY_DOWNLOAD", "DIS_DIRECT_BOOT")
                if value(summary, n)]
    if value(summary, "SPI_BOOT_CRYPT_CNT") != "Disable":
        problems.append(f"SPI_BOOT_CRYPT_CNT={value(summary, 'SPI_BOOT_CRYPT_CNT')}")
    problems += [f"KEY_PURPOSE_{i}={value(summary, f'KEY_PURPOSE_{i}')}" for i in range(6)
                 if value(summary, f"KEY_PURPOSE_{i}") != "USER"]
    if problems:
        refuse(f"eFuses are not in the factory state: {', '.join(problems)} (saved {out})")
    print(f"eFuses in factory state (saved {out})")
    return summary


def board_mac(summary):
    return str(value(summary, "MAC")).split()[0].lower()


def require_backup():
    found = sorted(board.BACKUPS.glob("*/flash.json"))
    today = f"{datetime.date.today():%Y%m%d}"
    if not found or not found[-1].parent.name.startswith(today):
        refuse("no backup from today: run board.py PORT backup first")
    print(f"backup {found[-1].parent.name} present")


def write_images(port, images, args, after):
    extra = args.get("extra_esptool_args", {})
    cmd = [sys.executable, "-m", "esptool", "--chip", "esp32s3", "--port", port, "-b", "921600",
           "--before", extra.get("before", "default_reset"), "--after", after]
    if extra.get("stub") is False:
        cmd.append("--no-stub")
    # Signed images: flash_size "keep" so that esptool does not rewrite a signed header.
    cmd += ["write_flash", *args["write_flash_args"]]
    for offset, path in images:
        cmd += [hex(offset), str(path)]
    print("writing:", ", ".join(f"{hex(o)} {p.name}" for o, p in images))
    subprocess.run(cmd, check=True)


def open_quiet(port):
    """Open the console without resetting the chip."""
    link = serial.Serial()
    link.port, link.baudrate, link.timeout = port, 115200, 0.3
    link.dtr = link.rts = False
    link.open()
    return link


def reset(link):
    link.dtr = False
    link.rts = True
    time.sleep(0.2)
    link.rts = False


class Console:
    """Serial console with a full local log and a filtered tracked log."""

    def __init__(self, port, name):
        self.link = open_quiet(port)
        self.name, self.lines, self.partial = name, [], b""

    def read_until(self, patterns, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.partial += self.link.read(1024)
            while b"\n" in self.partial:
                raw, self.partial = self.partial.split(b"\n", 1)
                text = raw.decode("utf-8", errors="replace").rstrip("\r")
                self.lines.append(text)
                if any(tag in text for tag in KEEP):
                    print(text, flush=True)
                for p in patterns:
                    if p in text:
                        return text
        return None

    def send(self, text):
        self.link.write(text.encode() + b"\n")
        self.link.flush()

    def close(self):
        self.link.close()
        when = stamp()
        full = private_dir(LOCAL) / f"{self.name}_{when}_full.txt"
        full.write_text("\n".join(self.lines) + "\n")
        os.chmod(full, 0o600)
        kept = [l for l in self.lines if any(t in l for t in KEEP) and not HEX_RUN.search(l)]
        board.LOGS.mkdir(exist_ok=True)
        filtered = board.LOGS / f"{self.name}_{when}.txt"
        filtered.write_text("\n".join(kept) + "\n")
        print(f"log: {filtered} (full log: {full})")


STOP = ("IRIS_PRODUCT refused", "Guru", "abort()")
READY = ("IRIS_PRODUCT trigger_wait", *STOP)            # rehearsal image (serial trigger)
BURN_READY = ("IRIS_PRODUCT ready", *STOP)              # product image


def request_status(console, operation="verify", seconds=60):
    console.send(operation)
    line = console.read_until(["IRIS_PRODUCT request status=", "IRIS_PRODUCT refused"], seconds)
    match = line and re.search(r"status=(\d+) network=(\d)", line)
    if not match:
        refuse(f"no request result ({line})")
    status, network = int(match.group(1)), match.group(2) == "1"
    print(f"-> {operation}: {STATUS[status] if status < len(STATUS) else status} network={int(network)}")
    console.read_until(["IRIS_PRODUCT trigger_wait"], 10)
    return status, network


def lockout_check(port):
    console = Console(port, "virtual_lockout")
    rows = []
    try:
        reset(console.link)
        if "trigger_wait" not in (console.read_until(READY, 90) or ""):
            refuse("product did not reach trigger_wait")
        for i in range(3):
            status, network = request_status(console)
            if not network:
                refuse("network=0: failures are only counted with a network (join the STA network)")
            if status in (0, 5):
                refuse(f"request {i + 1} returned {STATUS[status]}; run with no eye in front of the camera")
            rows.append(f"failure {i + 1}: {STATUS[status]}")
        status, _ = request_status(console)
        rows.append(f"4th request: {STATUS[status]} (expect POLICY)")
        locked_before = status == 5
        reset(console.link)
        line = console.read_until(["IRIS_PRODUCT attempts"], 90) or ""
        rows.append(f"after reset: {line.split('IRIS_PRODUCT ', 1)[-1]} (expect locked=1)")
        persisted = "locked=1" in line
        console.read_until(["IRIS_PRODUCT trigger_wait"], 30)
        status, _ = request_status(console)
        rows.append(f"right after reset: {STATUS[status]} (expect POLICY)")
        still = status == 5
        time.sleep(LOCKOUT_S + 2)
        status, _ = request_status(console)
        rows.append(f"after {LOCKOUT_S + 2} s: {STATUS[status]} (expect not POLICY)")
        expired = status != 5
    finally:
        console.close()
    ok = locked_before and persisted and still and expired
    print("\n".join(["", *rows, f"LOCKOUT_CHECK {'PASS' if ok else 'FAIL'}"]))
    if not ok:
        sys.exit(1)


def run_first_boot(port, name, seconds, patterns):
    console = Console(port, name)
    try:
        reset(console.link)
        line = console.read_until(patterns, seconds)
    finally:
        console.close()
    ready = bool(line) and line.find(patterns[0]) >= 0
    print(f"FIRST_BOOT {'READY' if ready else 'NOT_READY'}: {line}")


def dump_efuse_em(port):
    out = private_dir(LOCAL) / f"efuse_em_{stamp()}.bin"
    board.esptool(port, "read_flash", hex(EFUSE_EM[0]), hex(EFUSE_EM[1]), str(out))
    os.chmod(out, 0o600)
    print(f"efuse_em dump (local only): {out}")


def efuse_verify(port):
    build = secure_build()
    app = sdk_defines(build / "config/sdkconfig.h")
    key = Path(re.search(r'^CONFIG_SECURE_BOOT_SIGNING_KEY="(.*)"$', (build / "sdkconfig").read_text(), re.M).group(1))
    summary, out = efuse_summary(port, "after_burn")
    purposes = {i: value(summary, f"KEY_PURPOSE_{i}") for i in range(6)}
    xts = [i for i, p in purposes.items() if str(p).startswith("XTS_AES")]
    sb = [i for i, p in purposes.items() if p == "SECURE_BOOT_DIGEST0"]
    digest = key_digest(key).hex()
    sb_value = sb and str(value(summary, f"BLOCK_KEY{sb[0]}")).replace(" ", "").lower()
    checks = [
        ("SECURE_BOOT_EN", value(summary, "SECURE_BOOT_EN") is True),
        ("SPI_BOOT_CRYPT_CNT enabled", value(summary, "SPI_BOOT_CRYPT_CNT") != "Disable"),
        ("one XTS key block, not readable", len(xts) == 1 and summary[f"BLOCK_KEY{xts[0]}"]["readable"] is False),
        ("secure boot digest = signing key", bool(sb) and sb_value in (digest, bytes.fromhex(digest)[::-1].hex())),
        ("unused digest slots revoked", all(value(summary, f"SECURE_BOOT_KEY_REVOKE{i}") for i in (1, 2))),
        ("DIS_DIRECT_BOOT", value(summary, "DIS_DIRECT_BOOT") is True),
    ]
    if "CONFIG_SECURE_BOOT_ALLOW_JTAG" not in app:
        checks.append(("JTAG disabled", value(summary, "DIS_PAD_JTAG") is True))
    if "CONFIG_SECURE_FLASH_ENCRYPTION_MODE_RELEASE" in app:
        checks.append(("secure download mode", value(summary, "ENABLE_SECURITY_DOWNLOAD") is True))
    for name, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'} {name}")
    print(f"EFUSE_VERIFY {'PASS' if all(ok for _, ok in checks) else 'FAIL'} (saved {out})")


def main(argv):
    offline = {"check_virtual", "check_secure"}
    if len(argv) >= 2 and argv[0] in offline:
        if argv[0] == "check_virtual":
            check_build(VIRTUAL_BUILD, "virtual", argv[1])
        else:
            check_build(secure_build(), "burn", argv[1])
        return
    if len(argv) < 2:
        sys.exit(__doc__)
    port, step, rest = argv[0], argv[1], argv[2:]
    if step == "efuse_check":
        summary = require_factory(port)
        print(f"MAC {board_mac(summary)}")
    elif step == "flash_virtual":
        if os.environ.get("IRIS_APPROVED_VIRTUAL_RUN") != "1":
            refuse("set IRIS_APPROVED_VIRTUAL_RUN=1 once the virtual run is approved")
        images, args, _, _ = check_build(VIRTUAL_BUILD, "virtual", rest[0])
        require_factory(port)
        require_backup()
        with tempfile.TemporaryDirectory() as scratch:
            os.chmod(scratch, 0o700)
            images = carry_qr_counter(port, rest[0], images, scratch)
            board.esptool(port, "erase_region", hex(EFUSE_EM[0]), hex(EFUSE_EM[1]))
            write_images(port, images, args, after="no_reset")
        print("written; next: run_virtual")
    elif step == "run_virtual":
        run_first_boot(port, "virtual_first_boot", 120, READY)
        dump_efuse_em(port)
        require_factory(port)          # the real eFuses must be untouched after the virtual run
    elif step == "lockout_check":
        lockout_check(port)
    elif step == "request":
        console = Console(port, "virtual_request")
        try:
            request_status(console, rest[0] if rest else "verify", 90)
        finally:
            console.close()
    elif step == "erase_virtual":
        board.esptool(port, "erase_region", hex(EFUSE_EM[0]), hex(EFUSE_EM[1]))
        print("efuse_em erased; restore the backup with board.py PORT restore")
    elif step == "flash_burn":
        approved = os.environ.get("IRIS_APPROVED_BURN", "").lower()
        build = secure_build()
        images, args, _, _ = check_build(build, "burn", rest[0])
        summary = require_factory(port)
        if not approved or approved != board_mac(summary):
            refuse(f"IRIS_APPROVED_BURN must name this board's MAC ({board_mac(summary)}) after the team agrees")
        require_backup()
        write_images(port, images, args, after="no_reset")
        print("written; the NEXT boot burns eFuses and encrypts flash: run_burn and do not cut power")
    elif step == "run_burn":
        run_first_boot(port, "burn_first_boot", 300, BURN_READY)
    elif step == "efuse_verify":
        efuse_verify(port)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
