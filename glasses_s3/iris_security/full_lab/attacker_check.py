"""Attacker checks on the virtual-eFuse rehearsal board (TEST ONLY; nothing is burned).
Run with the ESP-IDF Python from the handoff root, after phase2_board.py flash_virtual + run_virtual.

  python attacker_check.py PORT dump PROVISION_DIR
      Read all 8 MiB over USB, as someone holding the board would, and report:
        A. whether each written image is still plaintext in flash (virtual eFuses: ESP-IDF says
           nothing is really encrypted, whatever the log says; on a burned chip these differ)
        B. what that person gets without Flash Encryption: nvs_keys -> XTS key -> iris_secrets
        C. where every secret sits, and whether all of those places are covered by Flash
           Encryption (bootloader, partition table, app, nvs_keys) once it is really on
        D. the plain `nvs` partition (not encrypted on any chip): which keys it holds
      The dump holds test keys: it stays in glasses_s3/.efuse (0600); remove it with the cleanup.
  python attacker_check.py PORT tamper
      Write altered apps and boot each; the bootloader must refuse every one:
        unsigned        the app without its signature block
        weights_byte    one model-weight byte changed, image checksum and SHA-256 fixed up,
                        original signature kept (only the signature check can catch it)
        other_key       the app signed with a fresh key that is not the board's
        signed          the original signed app (control: must boot)
      The ROM check of the bootloader itself needs burned eFuses and cannot be tried here.
  python attacker_check.py PORT lockout_erase PROVISION_DIR
      The lockout record must survive the attacks on its storage (HARDENING_20261203.md). Needs the
      STA network (failures count only with a network) and no eye in front of the camera:
        1. three failed requests lock the device
        2. erase the plain nvs partition (where the record used to be): still locked after boot
        3. after the lockout expires, write iris_secrets back without the record (keys intact):
           a missing record must boot as locked
"""
import hashlib
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "provision"))
import board  # noqa: E402
import phase2_board as p2  # noqa: E402
import provision  # noqa: E402

BUILD = p2.VIRTUAL_BUILD
SIGNED = BUILD / p2.APP_NAME
UNSIGNED = BUILD / p2.APP_NAME.replace(".bin", "-unsigned.bin")
WEIGHTS = p2.CODEX / "b4_a_esp32s3_firmware/models" / ("b4_c" if board.MODEL_SUFFIX else "") / "iris_fp32_weights.bin"
IDF = p2.CODEX.parent.parent / ".b4_a_build/esp-idf-v5.5.5"
FE_COVERED = {"bootloader", "partition table", "factory", "nvs_keys"}   # encrypted partitions on a burned chip


def regions(table):
    out = [("bootloader", 0x0, 0xC000), ("partition table", 0xC000, 0x1000)]
    out += [(name, off, size) for name, (_, _, off, size, _) in table.items()]
    return sorted(out, key=lambda r: r[1])


def where(offset, table):
    for name, off, size in regions(table):
        if off <= offset < off + size:
            return name
    return "unallocated"


def find_all(data, needle):
    hits, start = [], 0
    while (i := data.find(needle, start)) >= 0:
        hits.append(i)
        start = i + 1
    return hits


def dump(port, provision_dir):
    provision_dir = Path(provision_dir)
    out = p2.private_dir(p2.LOCAL) / f"dump_{p2.stamp()}.bin"
    board.esptool(port, "read_flash", "0", hex(board.FLASH_BYTES), str(out))
    os.chmod(out, 0o600)
    flash = out.read_bytes()
    table = p2.partition_table(BUILD / "partition_table/partition-table.bin")
    print(f"\ndump: {out} ({len(flash)} bytes, local only)")

    print("\nA. images in flash after the virtual first boot")
    images = [("bootloader", 0x0, BUILD / "bootloader/bootloader.bin"),
              ("partition table", 0xC000, BUILD / "partition_table/partition-table.bin"),
              ("factory (app)", 0x20000, SIGNED),
              ("nvs_keys", table["nvs_keys"][2], provision_dir / "nvs_keys.bin"),
              ("iris_secrets", table["iris_secrets"][2], provision_dir / "iris_secrets.bin")]
    plaintext = {}
    for name, off, path in images:
        image = path.read_bytes()
        same = flash[off:off + len(image)] == image
        plaintext[name] = same
        print(f"  {name:16s} 0x{off:06x} {len(image):8d} B  {'same bytes as the image written (plaintext)' if same else 'differs from the image written'}")

    print("\nB. without Flash Encryption: dump -> nvs_keys -> XTS key -> iris_secrets")
    manifest = __import__("json").loads((provision_dir / "manifest.json").read_text())
    keys_off, sec_off, sec_size = table["nvs_keys"][2], table["iris_secrets"][2], table["iris_secrets"][3]
    secrets = {}
    try:
        xts = provision.read_keys_partition(flash[keys_off:keys_off + provision.PAGE])
        secrets = provision.read_nvs(flash[sec_off:sec_off + sec_size], xts)[provision.NAMESPACE]
        root = secrets.get(f"v{manifest['key_version']:08x}", b"")
        dev = secrets.get("tls_key", b"\0")[:-1]
        print(f"  XTS key read from nvs_keys (CRC valid); iris_secrets decrypted: {len(secrets)} entries")
        print(f"  root key   sha256 matches manifest: {hashlib.sha256(root).hexdigest() == manifest['root_key_sha256']}")
        print(f"  device key sha256 matches manifest: {hashlib.sha256(dev).hexdigest() == manifest['device_key_sha256']}")
        print(f"  wifi_pass recovered: {len(secrets.get('wifi_pass', b'')) - 1} characters; "
              f"entries: {', '.join(sorted(secrets))}")
        attack = bool(root) and bool(dev)
    except provision.ProvisionError as error:
        print(f"  could not decrypt: {error}")
        xts, attack = None, False
    print(f"  ATTACK_WITHOUT_FE {'SUCCEEDS' if attack else 'FAILS'}")

    print("\nC. every secret in the dump, and whether Flash Encryption covers its place")
    named = {}
    if xts:
        named["XTS key (nvs_keys)"] = xts
    for key, value in secrets.items():
        if key.startswith("v") or key in ("tls_key", "wifi_pass"):
            named[f"{key} (iris_secrets)"] = value.rstrip(b"\0")
    if "tls_key" in secrets:
        from cryptography.hazmat.primitives import serialization
        k = serialization.load_pem_private_key(secrets["tls_key"].rstrip(b"\0"), None)
        named["device key scalar"] = k.private_numbers().private_value.to_bytes(32, "big")
        named["device key DER"] = k.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                                 serialization.NoEncryption())
    ok = True
    for label, value in named.items():
        places = sorted({where(i, table) for i in find_all(flash, value)})
        uncovered = [p for p in places if p not in FE_COVERED]
        ok &= not uncovered
        print(f"  {label:28s} plaintext in: {', '.join(places) or 'nowhere'}"
              f"{'' if not uncovered else '  <- NOT covered by Flash Encryption'}")
    w = WEIGHTS.read_bytes()
    print(f"  {'model weights (not secret)':28s} plaintext in: {', '.join(sorted({where(i, table) for i in find_all(flash, w[:4096])})) or 'nowhere'}")
    efuse_off = table["efuse_em"][2] if "efuse_em" in table else None
    if efuse_off is not None:
        blank = all(b == 0xFF for b in flash[efuse_off:efuse_off + p2.EFUSE_EM[1]])
        print(f"  efuse_em (virtual eFuses, incl. emulated key blocks): {'empty' if blank else 'written'} "
              f"- this partition does not exist on the product image")
    print(f"  INVENTORY {'PASS' if ok else 'FAIL'}: every secret lies in a partition Flash Encryption covers")

    print("\nD. plain nvs partition (never encrypted)")
    off, size = table["nvs"][2], table["nvs"][3]
    with tempfile.TemporaryDirectory() as tmp:
        part = Path(tmp) / "nvs.bin"
        part.write_bytes(flash[off:off + size])
        tool = IDF / "components/nvs_flash/nvs_partition_tool/nvs_tool.py"
        result = subprocess.run([sys.executable, str(tool), "-d", "minimal", "-f", "text", str(part)],
                                capture_output=True, text=True)
    for line in (result.stdout + result.stderr).splitlines():
        if line.strip():
            print("  " + p2.HEX_RUN.sub("<bytes>", line))
    for label, value in named.items():
        if value in flash[off:off + size]:
            print(f"  !! {label} found in plain nvs")
    return attack, ok


# ---------- tamper ----------
def image_end(data):
    """Offset of the appended SHA-256 in an ESP app image (after the checksum byte)."""
    pos = 24
    for _ in range(data[1]):
        _, length = struct.unpack_from("<II", data, pos)
        pos += 8 + length
    pos += 15 - pos % 16
    return pos + 1


def flip_weight_byte(unsigned):
    data = bytearray(unsigned)
    end = image_end(data)
    if data[23] != 1 or hashlib.sha256(data[:end]).digest() != bytes(data[end:end + 32]):
        p2.refuse("unexpected app image layout")
    w = WEIGHTS.read_bytes()
    at = data.find(w[:64])
    if at < 0 or data.find(w[:64], at + 1) >= 0:
        p2.refuse("weights not found exactly once in the app image")
    at += len(w) // 2
    old = data[at]
    data[at] ^= 0x01
    data[end - 1] ^= old ^ data[at]                      # image checksum byte (XOR of segment data)
    data[end:end + 32] = hashlib.sha256(data[:end]).digest()
    return bytes(data), at


def espsecure(*args):
    subprocess.run([sys.executable, "-m", "espsecure", *args], check=True, capture_output=True)


def verifies(path):
    return p2.espsecure("verify_signature", "--version", "2", "--keyfile", str(p2.TEST_KEY), str(path)).returncode == 0


def boot(port, name):
    console = p2.Console(port, f"tamper_{name}")
    try:
        p2.reset(console.link)
        # The app's first own line; trigger_wait would need the STA network, which this run has not.
        line = console.read_until(["IRIS_PRODUCT attempts", "IRIS_PRODUCT refused"], 30)
    finally:
        console.close()
    booted = bool(line) and "IRIS_PRODUCT attempts" in line
    pattern = re.compile(r"secure boot|signature|verify|image hash|no bootable|failed|E \(", re.I)
    reasons = [l for l in console.lines if pattern.search(l) and not p2.HEX_RUN.search(l)]
    return booted, list(dict.fromkeys(reasons))[:4]


def tamper(port):
    signed, unsigned = SIGNED.read_bytes(), UNSIGNED.read_bytes()
    if not signed.startswith(unsigned) or len(signed) - len(unsigned) != 0x1000 or len(unsigned) % 0x1000:
        p2.refuse("signed app is not unsigned app + one signature sector")
    if not verifies(SIGNED):
        p2.refuse("the original app does not verify with the test key")
    args = {"write_flash_args": ["--flash_mode", "dio", "--flash_size", "keep", "--flash_freq", "80m"],
            "extra_esptool_args": {"before": "default_reset", "stub": False}}
    app_off, sig_off = 0x20000, 0x20000 + len(unsigned)
    rows, ok = [], True
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        changed, at = flip_weight_byte(unsigned)
        (tmp / "weights_byte.bin").write_bytes(changed + signed[len(unsigned):])
        key = tmp / "other_key.pem"
        espsecure("generate_signing_key", "--version", "2", "--scheme", "rsa3072", str(key))
        espsecure("sign_data", "--version", "2", "--keyfile", str(key), "--output", str(tmp / "other_key.bin"), str(UNSIGNED))
        cases = [("unsigned", UNSIGNED, False), ("weights_byte", tmp / "weights_byte.bin", False),
                 ("other_key", tmp / "other_key.bin", False), ("signed", SIGNED, True)]
        print(f"weights_byte: flipped file offset 0x{at:x}; checksum and SHA-256 recomputed; "
              f"signature verifies with the board key: {verifies(tmp / 'weights_byte.bin')}")
        print(f"other_key: verifies with the board key: {verifies(tmp / 'other_key.bin')}")
        for name, path, expect in cases:
            print(f"\n--- {name}: write and boot")
            p2.write_images(port, [(app_off, path)], args, after="no_reset")
            if path == UNSIGNED:
                board.esptool(port, "erase_region", hex(sig_off), "0x1000")   # old signature sector (stub: ROM lacks erase_region)
            booted, reasons = boot(port, name)
            good = booted == expect
            ok &= good
            rows.append(f"{name:13s} {'booted' if booted else 'refused':8s} (expect {'boot' if expect else 'refuse'}) "
                        f"{'PASS' if good else 'FAIL'}")
            for r in reasons:
                print("   reason:", r)
    print("\n" + "\n".join(rows))
    print(f"TAMPER_CHECK {'PASS' if ok else 'FAIL'} (the board is left on the original signed app)")
    return ok


# ---------- lockout record ----------
def boot_attempts(port, name):
    """Reset, return the IRIS_PRODUCT attempts line, leave the console at trigger_wait."""
    console = p2.Console(port, name)
    p2.reset(console.link)
    line = console.read_until(["IRIS_PRODUCT attempts", *p2.STOP], 90) or ""
    if "IRIS_PRODUCT attempts" not in line:
        console.close()
        p2.refuse(f"product did not report its attempt state ({line})")
    if "trigger_wait" not in (console.read_until(p2.READY, 90) or ""):
        console.close()
        p2.refuse("product did not reach trigger_wait")
    return console, line.split("IRIS_PRODUCT ", 1)[-1]


def without_record(provision_dir):
    """The provisioned iris_secrets image rebuilt with the same keys and no iris_state namespace."""
    folder = Path(provision_dir)
    xts = provision.read_keys_partition((folder / "nvs_keys.bin").read_bytes())
    image = (folder / "iris_secrets.bin").read_bytes()
    content = provision.read_nvs(image, xts)
    if provision.STATE_NAMESPACE not in content:
        p2.refuse("provisioned image has no lockout record: build it with the current provision.py")
    return provision.nvs_image(content[provision.NAMESPACE], xts, len(image))


def lockout_erase(port, provision_dir):
    table = p2.partition_table(BUILD / "partition_table/partition-table.bin")
    nvs_off, nvs_size = table["nvs"][2], table["nvs"][3]
    sec_off = table["iris_secrets"][2]
    stripped = without_record(provision_dir)
    rows, checks = [], []
    console, state = boot_attempts(port, "lockout_erase_start")
    try:
        rows.append(f"start: {state}")
        checks.append(("provisioned record read (locked=0)", "locked=0" in state))
        for i in range(3):
            status, network = p2.request_status(console)
            if not network:
                p2.refuse("network=0: failures count only with a network (join the STA network)")
            if status in (0, 5):
                p2.refuse(f"request {i + 1} returned {p2.STATUS[status]}; no eye in front of the camera")
            rows.append(f"failure {i + 1}: {p2.STATUS[status]}")
        status, _ = p2.request_status(console)
        rows.append(f"4th request: {p2.STATUS[status]}")
        checks.append(("locked after 3 failures", status == 5))
    finally:
        console.close()

    print(f"\nattack 1: erase the plain nvs partition 0x{nvs_off:x}/0x{nvs_size:x}")
    board.esptool(port, "erase_region", hex(nvs_off), hex(nvs_size))
    console, state = boot_attempts(port, "lockout_erase_nvs")
    try:
        status, _ = p2.request_status(console)
        rows += [f"after nvs erase, boot: {state}", f"after nvs erase, request: {p2.STATUS[status]}"]
        checks.append(("still locked after nvs erase", "locked=1" in state and status == 5))
        time.sleep(p2.LOCKOUT_S + 2)
        status, _ = p2.request_status(console)
        rows.append(f"after {p2.LOCKOUT_S + 2} s: {p2.STATUS[status]}")
        checks.append(("lockout still expires", status != 5))
    finally:
        console.close()

    print(f"\nattack 2: write iris_secrets back without the record (0x{sec_off:x}, keys intact)")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "iris_secrets_without_record.bin"
        path.write_bytes(stripped)
        board.esptool(port, "write_flash", "--flash_size", "keep", hex(sec_off), str(path))
    console, state = boot_attempts(port, "lockout_erase_missing")
    try:
        status, _ = p2.request_status(console)
        rows += [f"record missing, boot: {state}", f"record missing, request: {p2.STATUS[status]}"]
        checks.append(("missing record boots locked", "locked=1" in state and status == 5))
    finally:
        console.close()
    print("\n" + "\n".join(rows))
    for name, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'} {name}")
    ok = all(ok for _, ok in checks)
    print(f"LOCKOUT_ERASE_CHECK {'PASS' if ok else 'FAIL'}")
    return ok


def main(argv):
    if len(argv) < 2:
        sys.exit(__doc__)
    port, step = argv[0], argv[1]
    if os.environ.get("IRIS_APPROVED_VIRTUAL_RUN") != "1":
        p2.refuse("set IRIS_APPROVED_VIRTUAL_RUN=1: these steps write or read the virtual-run board")
    if step == "dump" and len(argv) == 3:
        dump(port, argv[2])
    elif step == "lockout_erase" and len(argv) == 3:
        sys.exit(0 if lockout_erase(port, argv[2]) else 1)
    elif step == "tamper":
        sys.exit(0 if tamper(port) else 1)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
