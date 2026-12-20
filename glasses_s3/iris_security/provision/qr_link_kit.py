"""Add the ESP-NOW QR link (ESP32-CAM -> ESP32-S3) to an existing V10 board kit (TEST ONLY, lab device).

  python qr_link_kit.py --s3-port /dev/cu.usbmodem1101 --cam-port /dev/cu.usbserial-120 [--kit DIR]

Reads both boards' station MACs (esptool read_mac, read-only; each board resets), makes a fresh 32-byte
link key and:
  - rewrites the kit's iris_secrets.bin (encrypted NVS, same XTS key) with iris_keys/qr_link (link key)
    and iris_keys/qr_peer (camera MAC); every other entry is kept as it was;
  - writes qr_link/cam_nvs.bin: the camera's plain NVS partition (0x9000, 0x6000) with iris_qr/link and
    iris_qr/peer (S3 MAC). The ESP32-CAM has no flash encryption: a dump of it reveals the link key;
  - updates manifest.json (new iris_secrets hash, qr_link section with hashes only).
The old iris_secrets.bin and manifest.json are kept in <kit>/before_qr_link/. No Wi-Fi password is asked:
it stays inside the encrypted image. Frame format: iris_security/qr_link/iris_qr_frame.h.
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import provision as P  # noqa: E402

CAM_NVS_OFFSET = 0x9000
CAM_NVS_SIZE = 0x6000


def read_mac(port):
    out = subprocess.run([sys.executable, "-m", "esptool", "--port", port, "read_mac"],
                         capture_output=True, text=True, timeout=60)
    found = re.findall(r"MAC:\s*([0-9a-f]{2}(?::[0-9a-f]{2}){5})", out.stdout, re.I)
    if out.returncode != 0 or not found:
        sys.exit(f"qr_link_kit: esptool read_mac on {port} failed (rc={out.returncode})")
    return bytes.fromhex(found[0].replace(":", ""))


def plain_nvs(namespace, entries, size):
    import io
    from esp_idf_nvs_partition_gen import nvs_partition_gen as gen
    out = io.BytesIO()
    usable, read_only = gen.check_size(hex(size))
    nvs = gen.nvs_open(out, usable, gen.Page.VERSION2, is_encrypt=False, key=None, read_only=read_only)
    gen.write_entry(nvs, namespace, "namespace", "", "")
    for name, value in entries.items():
        gen.write_entry(nvs, name, "data", "binary", bytes(value))
    gen.nvs_close(nvs)
    image = out.getvalue()
    if len(image) != size:
        sys.exit("qr_link_kit: NVS generator returned an image of the wrong size")
    return image


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kit", type=Path, default=P.DEFAULT_ROOT / "v10-board")
    ap.add_argument("--s3-port", required=True)
    ap.add_argument("--cam-port", required=True)
    args = ap.parse_args()
    kit = args.kit
    manifest_path = kit / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("format") != "iris-provision-1" or "v10" not in manifest:
        sys.exit(f"qr_link_kit: {kit} is not a V10 provision kit")
    part = manifest["partitions"]["iris_secrets"]
    secrets_path = kit / part["file"]
    keys_path = kit / manifest["partitions"]["nvs_keys"]["file"]
    for path, entry in ((secrets_path, part), (keys_path, manifest["partitions"]["nvs_keys"])):
        if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            sys.exit(f"qr_link_kit: {path} differs from manifest.json")

    xts = P.read_keys_partition(bytearray(keys_path.read_bytes()))
    image = secrets_path.read_bytes()
    content = P.read_nvs(image, xts)
    keys = dict(content.get(P.NAMESPACE, {}))
    state = dict(content.get(P.STATE_NAMESPACE, {}))
    extra = set(content) - {P.NAMESPACE, P.STATE_NAMESPACE}
    if extra or not keys:
        sys.exit(f"qr_link_kit: unexpected NVS content {sorted(extra)}")

    s3_mac = read_mac(args.s3_port)
    cam_mac = read_mac(args.cam_port)
    if s3_mac == cam_mac:
        sys.exit("qr_link_kit: both ports answered with the same MAC")
    link = bytearray(secrets.token_bytes(32))
    keys["qr_link"] = link
    keys["qr_peer"] = bytearray(cam_mac)
    state.pop("qr_ctr", None)                      # fresh link: the S3 counter starts at 0

    new_image = P.nvs_image(keys, xts, int(part["size"], 16), state=state)
    check = P.read_nvs(new_image, xts)
    if check[P.NAMESPACE].get("qr_link") != bytes(link) or any(
            check[P.NAMESPACE].get(k) != bytes(v) for k, v in keys.items()):
        sys.exit("qr_link_kit: re-read of the new iris_secrets image does not match")
    cam_image = plain_nvs("iris_qr", {"link": link, "peer": bytearray(s3_mac)}, CAM_NVS_SIZE)

    backup = kit / "before_qr_link"
    if not backup.exists():
        P.private_dir(backup)
        shutil.copy2(secrets_path, backup / secrets_path.name)
        shutil.copy2(manifest_path, backup / "manifest.json")
    P.private_dir(kit / "qr_link")
    cam_path = kit / "qr_link" / "cam_nvs.bin"
    for path, data in ((secrets_path, new_image), (cam_path, cam_image)):
        tmp = path.with_suffix(".new")
        tmp.unlink(missing_ok=True)
        P.write_private(tmp, data)                  # 0600, O_EXCL
        os.replace(tmp, path)

    part["sha256"] = hashlib.sha256(new_image).hexdigest()
    manifest["qr_link"] = {
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "link_sha256": hashlib.sha256(link).hexdigest(),
        "cam_nvs": {"file": "qr_link/cam_nvs.bin", "offset": hex(CAM_NVS_OFFSET), "size": hex(CAM_NVS_SIZE),
                    "sha256": hashlib.sha256(cam_image).hexdigest()},
    }
    manifest_path.write_text(json.dumps(manifest, indent=1) + "\n")
    os.chmod(manifest_path, 0o600)
    for i in range(len(link)):
        link[i] = 0
    print(f"qr_link_kit: {kit.name}: iris_secrets now has qr_link + qr_peer; camera NVS {cam_path.relative_to(kit)}")
    print("  Flash: S3 with phase2_board.py flash_virtual (kit images), camera with the cam_sender app + cam_nvs.bin.")


if __name__ == "__main__":
    main()
