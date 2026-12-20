"""Product provisioning for one iris glasses device (ESP32-S3, product image).

Builds the two key partitions that the product firmware reads at boot:

  nvs_keys.bin      partition nvs_keys (4 KiB): NVS XTS key (eky||tky), CRC-32, rest 0xFF.
                    PLAINTEXT KEY. The partition is flagged "encrypted", so the bootloader
                    encrypts it with the flash-encryption key on the first boot that enables
                    flash encryption. Flash it only before that first boot, then run `wipe`.
  iris_secrets.bin  partition iris_secrets (64 KiB): NVS encrypted with that XTS key,
                    namespace iris_keys:
                      v<version:08x>  fresh random 32-byte template root key
                      tls_cert        device client certificate (PEM, NUL-terminated)
                      tls_key         device private key, P-256 (PEM, NUL-terminated)
                      tls_ca          CA certificate(s) of the three receivers (PEM, NUL-terminated)
                      mpc0..mpc2      receiver "host port name" (text, NUL-terminated)
                      wifi_ssid       network name, 1-32 bytes (text, NUL-terminated)
                      wifi_pass       WPA2 passphrase, 8-63 printable ASCII (text, NUL-terminated)
                    V10 glasses client (CONFIG "v10" section, iris_security/v10_device iris_v10_creds.h):
                      v10_device, v10_version (uint32 LE), v10_root (HD3 rotation root, fresh unless
                      given), v10_seed (device Ed25519 seed, fresh unless given), v10_gcp_pub,
                      v10_party_pub (A||B||C), v10_mpc_sha (pinned iris_final.mpc hash),
                      v10_url_g/a/b/c (https), v10_ca (ingress server CA), v10_cert, v10_key
                      (ingress client identity, CN = device id)
                    and namespace iris_state:
                      attempts        clean lockout record (failures 0, not locked; 2 x uint32 LE).
                                      The firmware updates it and treats a missing record as locked.
  manifest.json     public record: partition offsets and image hashes, certificate
                    fingerprints, receivers, key version, SHA-256 of the root and device keys
                    (for plaintext scans of dumps), and for V10 the device Ed25519 public key that
                    the three servers register. No secret values, no password hash.

CONFIG.json: device_id; the legacy share receivers (device_cert, device_key, receiver_ca, receivers,
optional key_version) and/or "v10"; optional wifi_ssid (the password is then asked for).

Commands (run with the ESP-IDF Python: cryptography and esp_idf_nvs_partition_gen):
  provision.py csr DEVICE_ID [--out DIR]
        New P-256 device key (device.key, mode 0600) and a CSR (device.csr) for the team CA.
  provision.py build CONFIG.json [--out DIR] [--wifi-pass-file FILE]
        Check every input against the firmware's own rules, build both images in memory,
        decrypt and read them back, then write them (mode 0600) with the manifest.
  provision.py wipe DIR
        Overwrite and delete nvs_keys.bin, iris_secrets.bin and device.key after flashing.

The default DIR is glasses_s3/.provision/<device_id> (ignored by git). The root key and the XTS
key are generated in memory and only ever written inside the two images. The Wi-Fi
password is typed twice (no echo) or read from --wifi-pass-file, never from the command
line. Python cannot guarantee that freed memory is wiped: run this on a trusted machine
with an encrypted disk.
"""
import argparse
import datetime
import getpass
import hashlib
import io
import json
import os
import re
import secrets
import struct
import sys
import zlib
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CODEX = Path(__file__).resolve().parents[2]
PARTITIONS = CODEX / "b4_a_esp32s3_firmware/firmware_live/partitions_product.csv"
DEFAULT_ROOT = CODEX / ".provision"

# Firmware limits (iris_security_esp.h, iris_tls_transport.c, iris_product_main.cpp).
PEM_CAPACITY = 1536          # IRIS_ESP_PEM_CAPACITY: read_text keeps one byte for its own NUL
ENDPOINT_CAPACITY = 96       # IRIS_ESP_ENDPOINT_TEXT
ROOT_KEY_BYTES = 32          # IRIS_KEY_BYTES
XTS_KEY_BYTES = 64
NAMESPACE = "iris_keys"
STATE_NAMESPACE = "iris_state"                       # iris_esp_attempts_load / _store
ATTEMPT_RECORD = {"attempts": struct.pack("<II", 0, 0)}  # iris_attempt_saved {failures, locked}
RECEIVERS = 3
SECRET_FILES = ("nvs_keys.bin", "iris_secrets.bin", "device.key")
DEVICE_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
V10_DEVICE_ID = re.compile(r"[A-Za-z0-9_-]{1,48}")    # iris_v10_creds.c device_ok, server device rule
V10_URL_CAPACITY = 128                                # IRIS_V10_URL_CAP
V10_KEY_PEM_CAPACITY = 512                            # IRIS_V10_KEY_PEM_CAP
LEGACY = ("device_cert", "device_key", "receiver_ca", "receivers")
V10_KEYS = ("version", "device_seed", "rotation_root", "gcp_pub", "party_pub", "mpc_source", "urls",
            "server_ca", "device_cert", "device_key")
HOST = re.compile(r"[A-Za-z0-9.-]+")

# NVS page layout (components/nvs_flash, nvs_partition_gen.py).
PAGE = 4096
ENTRY = 32
FIRST_ENTRY = 64
ENTRIES_PER_PAGE = 126
TYPE_U8, TYPE_BLOB_DATA, TYPE_BLOB_INDEX = 0x01, 0x42, 0x48


class ProvisionError(Exception):
    pass


def fail(message):
    raise ProvisionError(message)


# ---------- inputs, checked with the firmware's rules ----------

def partition_layout(path=PARTITIONS):
    """Offsets and sizes of nvs_keys and iris_secrets in the product partition table."""
    found = {}
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        cells = [c.strip() for c in line.split(",")]
        cells += [""] * (6 - len(cells))
        name, kind, subtype, offset, size, flags = cells[:6]
        if name in ("nvs_keys", "iris_secrets"):
            found[name] = {"subtype": subtype, "offset": int(offset, 0), "size": int(size, 0),
                           "encrypted": "encrypted" in flags.split(":")}
    keys, store = found.get("nvs_keys"), found.get("iris_secrets")
    if not keys or keys["subtype"] != "nvs_keys" or not keys["encrypted"] or keys["size"] != PAGE:
        fail(f"{path.name}: nvs_keys must be a 4 KiB nvs_keys partition flagged encrypted")
    if not store or store["subtype"] != "nvs" or store["encrypted"] or store["size"] % PAGE or store["size"] < 3 * PAGE:
        fail(f"{path.name}: iris_secrets must be an unencrypted nvs partition (NVS encryption protects it)")
    return found


def parse_endpoint(text):
    """Mirror of iris_parse_endpoint() plus the identity rule of configured()."""
    fields = [f for f in text.split(" ") if f]
    if len(fields) not in (2, 3) or any(not HOST.fullmatch(f) for f in fields[::2]):
        fail(f"receiver {text!r}: expected 'host port [name]', host and name from [A-Za-z0-9.-]")
    port = fields[1]
    if not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
        fail(f"receiver {text!r}: port must be 1-65535")
    host, name = fields[0], fields[2] if len(fields) == 3 else fields[0]
    canonical = f"{host} {int(port)} {name}" if len(fields) == 3 else f"{host} {int(port)}"
    if len(canonical) + 1 > ENDPOINT_CAPACITY - 1:
        fail(f"receiver {text!r}: longer than {ENDPOINT_CAPACITY - 2} characters")
    return canonical, name


def check_receivers(texts):
    if not isinstance(texts, list) or len(texts) != RECEIVERS:
        fail(f"receivers: exactly {RECEIVERS} entries")
    canonical, identities = [], []
    for text in texts:
        if not isinstance(text, str):
            fail("receivers: each entry is a string")
        value, identity = parse_endpoint(text)
        if identity.lower() in identities:
            fail(f"receiver {text!r}: certificate name {identity} is used twice (the firmware refuses this)")
        canonical.append(value)
        identities.append(identity.lower())
    return canonical


def check_wifi(ssid, password):
    if not isinstance(ssid, str) or "\0" in ssid or not 1 <= len(ssid.encode()) <= 32:
        fail("wifi_ssid: 1-32 bytes, no NUL")
    if not 8 <= len(password) <= 63 or any(not 0x20 <= ord(c) <= 0x7E for c in password):
        fail("Wi-Fi password: 8-63 printable ASCII characters (WPA2 passphrase)")


def pem_text(label, data):
    stored = data + b"\0"
    if len(stored) > PEM_CAPACITY - 1:
        fail(f"{label}: {len(data)} bytes of PEM, the firmware holds at most {PEM_CAPACITY - 2}")
    return stored


def in_validity(cert, label, now):
    if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
        fail(f"{label}: not valid now ({cert.not_valid_before_utc:%Y-%m-%d} to {cert.not_valid_after_utc:%Y-%m-%d})")


def fingerprint(cert):
    return cert.fingerprint(hashes.SHA256()).hex()


def describe(cert):
    return {"subject": cert.subject.rfc4514_string(), "issuer": cert.issuer.rfc4514_string(),
            "serial": format(cert.serial_number, "x"), "not_after": cert.not_valid_after_utc.isoformat(),
            "sha256": fingerprint(cert)}


def check_identity(cert_bytes, key_bytes, ca_bytes, now, labels=("device_cert", "device_key", "receiver_ca")):
    """Device certificate and key, receiver CA. Returns canonical PEM texts and descriptions."""
    cert_l, key_l, ca_l = labels
    try:
        certs = x509.load_pem_x509_certificates(cert_bytes)
    except ValueError as error:
        fail(f"{cert_l}: {error}")
    if len(certs) != 1:
        fail(f"{cert_l}: exactly one certificate")
    cert = certs[0]
    try:
        key = serialization.load_pem_private_key(key_bytes, password=None)
    except TypeError:
        fail(f"{key_l}: encrypted keys are not supported; give the unencrypted PEM")
    except ValueError as error:
        fail(f"{key_l}: {error}")
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        fail(f"{key_l}: must be EC P-256 (the firmware uses ECDHE-ECDSA)")
    if cert.public_key().public_numbers() != key.public_key().public_numbers():
        fail(f"{cert_l} does not match {key_l}")
    in_validity(cert, cert_l, now)
    try:
        if cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
            fail(f"{cert_l}: is a CA certificate")
    except x509.ExtensionNotFound:
        pass
    try:
        if ExtendedKeyUsageOID.CLIENT_AUTH not in cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value:
            fail(f"{cert_l}: extended key usage lacks clientAuth")
    except x509.ExtensionNotFound:
        pass
    try:
        cas = x509.load_pem_x509_certificates(ca_bytes)
    except ValueError as error:
        fail(f"{ca_l}: {error}")
    for ca in cas:
        try:
            is_ca = ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        except x509.ExtensionNotFound:
            is_ca = False
        if not is_ca:
            fail(f"{ca_l}: {ca.subject.rfc4514_string()} is not a CA certificate")
        in_validity(ca, ca_l, now)
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    ca_pem = b"".join(ca.public_bytes(serialization.Encoding.PEM) for ca in cas)
    texts = {"tls_cert": pem_text(cert_l, cert_pem), "tls_key": pem_text(key_l, key_pem),
             "tls_ca": pem_text(ca_l, ca_pem)}
    days_left = (cert.not_valid_after_utc - now).days
    return texts, describe(cert), [describe(ca) for ca in cas], days_left


# ---------- images ----------

def keys_partition(xts):
    """nvs_keys partition: eky||tky, CRC-32 as nvs_flash_read_security_cfg() checks it, rest 0xFF."""
    image = bytearray(b"\xff") * PAGE
    image[0:XTS_KEY_BYTES] = xts
    struct.pack_into("<I", image, XTS_KEY_BYTES, zlib.crc32(bytes(xts), 0xFFFFFFFF) & 0xFFFFFFFF)
    return image


def read_keys_partition(image):
    if len(image) != PAGE or any(b != 0xFF for b in image[XTS_KEY_BYTES + 4:]):
        fail("nvs_keys image: wrong size or padding")
    xts = bytes(image[:XTS_KEY_BYTES])
    if struct.unpack_from("<I", image, XTS_KEY_BYTES)[0] != zlib.crc32(xts, 0xFFFFFFFF) & 0xFFFFFFFF:
        fail("nvs_keys image: CRC mismatch")
    if xts == b"\xff" * XTS_KEY_BYTES:
        fail("nvs_keys image: uninitialized key")
    return xts


def nvs_image(entries, xts, size, state=None):
    """Encrypted NVS image with the ESP-IDF generator, in memory (no staging files)."""
    from esp_idf_nvs_partition_gen import nvs_partition_gen as gen
    out = io.BytesIO()
    usable, read_only = gen.check_size(hex(size))       # reserves the last page, like the CLI
    nvs = gen.nvs_open(out, usable, gen.Page.VERSION2, is_encrypt=True, key=bytes(xts), read_only=read_only)
    gen.write_entry(nvs, NAMESPACE, "namespace", "", "")
    for name, value in entries.items():
        gen.write_entry(nvs, name, "data", "binary", bytes(value))
    if state:
        gen.write_entry(nvs, STATE_NAMESPACE, "namespace", "", "")
        for name, value in state.items():
            gen.write_entry(nvs, name, "data", "binary", bytes(value))
    gen.nvs_close(nvs)
    image = out.getvalue()
    if len(image) != size:
        fail("NVS generator returned an image of the wrong size")
    return image


def xts_entry(image, xts, offset):
    cipher = Cipher(algorithms.AES(bytes(xts)), modes.XTS(offset.to_bytes(16, "little")))
    return cipher.decryptor().update(image[offset:offset + ENTRY])


def read_nvs(image, xts):
    """Independent reader: decrypt every written entry and rebuild the blobs.

    Returns {namespace: {key: bytes}}. Checks entry and data CRCs and that each blob
    index matches its chunks. Only the item types this tool writes are accepted.
    """
    if len(image) % PAGE:
        fail("NVS image is not page aligned")
    names, chunks, indexes = {}, {}, {}
    for base in range(0, len(image), PAGE):
        if struct.unpack_from("<I", image, base)[0] == 0xFFFFFFFF:
            continue                                   # empty page
        bitmap = image[base + 32:base + FIRST_ENTRY]
        written = [(bitmap[i // 4] >> (2 * (i % 4))) & 3 == 2 for i in range(ENTRIES_PER_PAGE)]
        i = 0
        while i < ENTRIES_PER_PAGE:
            if not written[i]:
                i += 1
                continue
            at = base + FIRST_ENTRY + ENTRY * i
            raw = xts_entry(image, xts, at)
            ns, kind, span, chunk = raw[0], raw[1], raw[2], raw[3]
            if struct.unpack_from("<I", raw, 4)[0] != zlib.crc32(raw[0:4] + raw[8:32], 0xFFFFFFFF) & 0xFFFFFFFF:
                fail(f"NVS entry CRC mismatch at 0x{at:x}")
            if not 1 <= span <= ENTRIES_PER_PAGE - i or not all(written[i:i + span]):
                fail(f"NVS entry span broken at 0x{at:x}")
            key = raw[8:24].split(b"\0", 1)[0].decode("ascii")
            data = b"".join(xts_entry(image, xts, at + ENTRY * k) for k in range(1, span))
            if ns == 0 and kind == TYPE_U8:
                names[raw[24]] = key
            elif kind == TYPE_BLOB_DATA:
                size, crc = struct.unpack_from("<H", raw, 24)[0], struct.unpack_from("<I", raw, 28)[0]
                payload = data[:size]
                if len(payload) != size or zlib.crc32(payload, 0xFFFFFFFF) & 0xFFFFFFFF != crc:
                    fail(f"NVS blob chunk {key} damaged")
                if chunk in chunks.setdefault((ns, key), {}):
                    fail(f"NVS blob chunk {key}#{chunk} appears twice")
                chunks[(ns, key)][chunk] = payload
            elif kind == TYPE_BLOB_INDEX:
                if (ns, key) in indexes:
                    fail(f"NVS blob {key} indexed twice")
                indexes[(ns, key)] = (struct.unpack_from("<I", raw, 24)[0], raw[28], raw[29])
            else:
                fail(f"NVS item type 0x{kind:02x} ({key}) is not one this tool writes")
            i += span
    result = {}
    for (ns, key), (size, count, start) in indexes.items():
        parts = chunks.pop((ns, key), {})
        if sorted(parts) != list(range(start, start + count)):
            fail(f"NVS blob {key}: chunks {sorted(parts)} do not match its index")
        value = b"".join(parts[c] for c in sorted(parts))
        if len(value) != size or ns not in names:
            fail(f"NVS blob {key}: size or namespace mismatch")
        result.setdefault(names[ns], {})[key] = value
    if chunks:
        fail(f"NVS blob chunks without an index: {sorted(k for _, k in chunks)}")
    return result


# ---------- commands ----------

def private_dir(path):
    path = path.resolve()
    if DEFAULT_ROOT in path.parents:
        DEFAULT_ROOT.mkdir(exist_ok=True, mode=0o700)
        os.chmod(DEFAULT_ROOT, 0o700)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def write_private(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def cmd_csr(device_id, out):
    if not DEVICE_ID.fullmatch(device_id):
        fail("DEVICE_ID: 1-64 characters from [A-Za-z0-9._-]")
    out = out or DEFAULT_ROOT / device_id
    private_dir(out)
    if (out / "device.key").exists() or (out / "device.csr").exists():
        fail(f"{out}: device.key or device.csr already exists")
    key = ec.generate_private_key(ec.SECP256R1())
    csr = (x509.CertificateSigningRequestBuilder()
           .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, device_id)]))
           .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
           .sign(key, hashes.SHA256()))
    write_private(out / "device.key", key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                        serialization.NoEncryption()))
    write_private(out / "device.csr", csr.public_bytes(serialization.Encoding.PEM))
    print(f"device key and CSR in {out}\n"
          f"  send device.csr to the CA that the three receivers trust for clients;\n"
          f"  save the signed certificate as {out / 'device.pem'}")


def read_password(path):
    if path:
        text = Path(path).read_text()
        return text[:-1] if text.endswith("\n") else text
    first = getpass.getpass("Wi-Fi password: ")
    if getpass.getpass("Wi-Fi password again: ") != first:
        fail("the two passwords differ")
    return first


def load_config(path):
    config = json.loads(Path(path).read_text())
    if not isinstance(config, dict) or "device_id" not in config:
        fail(f"{path}: missing device_id")
    unknown = set(config) - {"device_id", "key_version", "wifi_ssid", "v10", *LEGACY}
    if unknown:
        fail(f"{path}: unknown setting {', '.join(sorted(unknown))}")
    legacy = [k for k in LEGACY if k in config]
    if legacy and len(legacy) != len(LEGACY):
        fail(f"{path}: missing {', '.join(k for k in LEGACY if k not in config)}")
    if not legacy and "v10" not in config:
        fail(f"{path}: missing {', '.join(LEGACY)} (or a v10 section)")
    if not legacy and "key_version" in config:
        fail(f"{path}: key_version belongs to the legacy receivers")
    if not isinstance(config["device_id"], str) or not DEVICE_ID.fullmatch(config["device_id"]):
        fail("device_id: 1-64 characters from [A-Za-z0-9._-]")
    base = Path(path).resolve().parent
    config["legacy"] = bool(legacy)
    if legacy:
        version = config.get("key_version", 1)
        if not isinstance(version, int) or isinstance(version, bool) or not 1 <= version <= 0xFFFFFFFF:
            fail("key_version: integer 1-4294967295")
        for k in ("device_cert", "device_key", "receiver_ca"):
            config[k] = (base / config[k]).resolve()
        config["key_version"] = version
    if "v10" in config:
        config["v10"] = load_v10(config["v10"], config["device_id"], base)
    return config


def load_v10(v10, device_id, base):
    if not isinstance(v10, dict):
        fail("v10: must be an object")
    unknown = set(v10) - set(V10_KEYS)
    if unknown:
        fail(f"v10: unknown setting {', '.join(sorted(unknown))}")
    missing = [k for k in V10_KEYS if k not in v10 and k not in ("device_seed", "rotation_root")]
    if missing:
        fail(f"v10: missing {', '.join(missing)}")
    if not V10_DEVICE_ID.fullmatch(device_id):
        fail("device_id: V10 devices use 1-48 characters from [A-Za-z0-9_-]")
    version = v10["version"]
    if not isinstance(version, int) or isinstance(version, bool) or not 1 <= version <= 0x7FFFFFFF:
        fail("v10.version: integer 1-2147483647")
    if not isinstance(v10["party_pub"], list) or len(v10["party_pub"]) != 3:
        fail("v10.party_pub: three public key files (A, B, C)")
    if not isinstance(v10["urls"], list) or len(v10["urls"]) != 4:
        fail("v10.urls: four https base URLs (coordinator, A, B, C)")
    out = {"version": version, "urls": v10["urls"]}
    for k in ("device_seed", "rotation_root", "gcp_pub", "mpc_source", "server_ca", "device_cert", "device_key"):
        if k in v10:
            if not isinstance(v10[k], str):
                fail(f"v10.{k}: a file path")
            out[k] = (base / v10[k]).resolve()
    out["party_pub"] = [(base / x).resolve() if isinstance(x, str) else fail("v10.party_pub: file paths")
                        for x in v10["party_pub"]]
    return out


def raw_ed25519_public(path, label):
    try:
        key = serialization.load_pem_public_key(Path(path).read_bytes())
    except ValueError as error:
        fail(f"{label}: {error}")
    if not isinstance(key, ed25519.Ed25519PublicKey):
        fail(f"{label}: not an Ed25519 public key")
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def v10_text(label, value, capacity):
    data = value.encode() + b"\0"
    if len(data) > capacity - 1:
        fail(f"{label}: longer than the firmware holds ({capacity - 2} bytes)")
    return bytearray(data)


def v10_entries(v10, device_id, now):
    """V10 items for iris_keys, checked with iris_v10_creds.c rules. Returns (entries, manifest part)."""
    for i, url in enumerate(v10["urls"]):
        if not isinstance(url, str) or not url.startswith("https://") or len(url) < 9 or \
                any(not 0x21 <= ord(ch) <= 0x7E for ch in url):
            fail(f"v10.urls[{i}]: an https URL without spaces")
    if "device_seed" in v10:
        try:
            seed_key = serialization.load_pem_private_key(v10["device_seed"].read_bytes(), password=None)
        except (TypeError, ValueError) as error:
            fail(f"v10.device_seed: {error}")
        if not isinstance(seed_key, ed25519.Ed25519PrivateKey):
            fail("v10.device_seed: not an Ed25519 private key")
        seed = bytearray(seed_key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                                serialization.NoEncryption()))
    else:
        seed = bytearray(secrets.token_bytes(32))
    root = bytearray(v10["rotation_root"].read_bytes() if "rotation_root" in v10 else secrets.token_bytes(32))
    if len(root) != 32 or not any(root):
        fail("v10.rotation_root: 32 random bytes")
    if not any(seed):
        fail("v10.device_seed: all zero")
    pins = [raw_ed25519_public(v10["gcp_pub"], "v10.gcp_pub")] + \
           [raw_ed25519_public(path, f"v10.party_pub[{'ABC'[i]}]") for i, path in enumerate(v10["party_pub"])]
    if len(set(pins)) != 4:
        fail("v10: the coordinator and party public keys must all differ")
    mpc_sha = hashlib.sha256(v10["mpc_source"].read_bytes()).hexdigest()
    texts, cert_info, ca_info, days_left = check_identity(
        v10["device_cert"].read_bytes(), v10["device_key"].read_bytes(), v10["server_ca"].read_bytes(), now,
        labels=("v10.device_cert", "v10.device_key", "v10.server_ca"))
    cn = [a.value for a in x509.load_pem_x509_certificate(bytes(texts["tls_cert"][:-1])).subject
          .get_attributes_for_oid(NameOID.COMMON_NAME)]
    if cn != [device_id]:
        fail(f"v10.device_cert: CN must be the device id {device_id} (the ingress compares them)")
    if len(texts["tls_key"]) > V10_KEY_PEM_CAPACITY - 1:
        fail(f"v10.device_key: PEM longer than {V10_KEY_PEM_CAPACITY - 2} bytes")
    entries = {
        "v10_device": v10_text("device_id", device_id, 49 + 1),
        "v10_version": bytearray(struct.pack("<I", v10["version"])),
        "v10_root": root,
        "v10_seed": seed,
        "v10_gcp_pub": bytearray(pins[0]),
        "v10_party_pub": bytearray(b"".join(pins[1:])),
        "v10_mpc_sha": v10_text("v10.mpc_source", mpc_sha, 66),
        **{f"v10_url_{t}": v10_text(f"v10.urls[{i}]", url, V10_URL_CAPACITY)
           for i, (t, url) in enumerate(zip("gabc", v10["urls"]))},
        "v10_ca": bytearray(texts["tls_ca"]),
        "v10_cert": bytearray(texts["tls_cert"]),
        "v10_key": bytearray(texts["tls_key"]),
    }
    public = ed25519.Ed25519PrivateKey.from_private_bytes(bytes(seed)).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    manifest = {
        "version": v10["version"],
        "device_ed25519_public": public.hex(),        # register this on the three servers
        "seed_given": "device_seed" in v10,
        "root_given": "rotation_root" in v10,
        "rotation_root_sha256": hashlib.sha256(root).hexdigest(),
        "device_seed_sha256": hashlib.sha256(seed).hexdigest(),
        "device_key_sha256": hashlib.sha256(bytes(texts["tls_key"][:-1])).hexdigest(),
        "gcp_pub": pins[0].hex(), "party_pub": {r: k.hex() for r, k in zip("ABC", pins[1:])},
        "mpc_source_sha256": mpc_sha,
        "urls": list(v10["urls"]),
        "device_cert": cert_info, "device_cert_days_left": days_left, "server_ca": ca_info,
    }
    plain = [("V10 rotation root", root), ("V10 device seed", seed), ("V10 device key", texts["tls_key"][:-1])]
    return entries, manifest, plain


def build(config, password, test_xts=None, now=None, layout=None):
    """Check inputs, build both images, read them back. Returns (images, manifest)."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    layout = layout or partition_layout()
    legacy = config.get("legacy", True)
    wifi = "wifi_ssid" in config
    if not legacy and "v10" not in config:
        fail("nothing to provision: no legacy receivers and no v10 section")
    if wifi:
        check_wifi(config["wifi_ssid"], password)
    entries, plain, manifest_extra = {}, [], {}
    root = None
    if legacy:
        receivers = check_receivers(config["receivers"])
        texts, cert_info, ca_info, days_left = check_identity(
            config["device_cert"].read_bytes(), config["device_key"].read_bytes(), config["receiver_ca"].read_bytes(), now)
        root = bytearray(secrets.token_bytes(ROOT_KEY_BYTES))
        entries.update({f"v{config['key_version']:08x}": root, **texts})
        for i, value in enumerate(receivers):
            entries[f"mpc{i}"] = value.encode() + b"\0"
        plain += [("root key", root), ("device key", texts["tls_key"][:-1])]
        manifest_extra.update({
            "key_version": config["key_version"],
            "root_key_sha256": hashlib.sha256(root).hexdigest(),
            "device_key_sha256": hashlib.sha256(texts["tls_key"][:-1]).hexdigest(),
            "device_cert": cert_info,
            "device_cert_days_left": days_left,
            "receiver_ca": ca_info,
            "receivers": receivers,
        })
    if wifi:
        entries["wifi_ssid"] = config["wifi_ssid"].encode() + b"\0"
        entries["wifi_pass"] = password.encode() + b"\0"
        plain.append(("Wi-Fi password", password.encode()))
        manifest_extra["wifi_ssid"] = config["wifi_ssid"]
    if "v10" in config:
        v10_items, v10_manifest, v10_plain = v10_entries(config["v10"], config["device_id"], now)
        entries.update(v10_items)
        plain += v10_plain
        manifest_extra["v10"] = v10_manifest

    xts = bytearray(test_xts if test_xts is not None else secrets.token_bytes(XTS_KEY_BYTES))
    if len(xts) != XTS_KEY_BYTES:
        fail("test XTS key: 64 bytes")
    secrets_image = nvs_image(entries, xts, layout["iris_secrets"]["size"], ATTEMPT_RECORD)
    keys_image = keys_partition(xts)
    # Read back with the independent reader before anything is written.
    if read_keys_partition(keys_image) != bytes(xts):
        fail("nvs_keys read-back differs")
    if read_nvs(secrets_image, read_keys_partition(keys_image)) != {NAMESPACE: {k: bytes(v) for k, v in entries.items()},
                                                              STATE_NAMESPACE: ATTEMPT_RECORD}:
        fail("iris_secrets read-back differs from the input")
    for label, secret in plain + [("XTS key", xts)]:
        if bytes(secret) in secrets_image:
            fail(f"iris_secrets contains the plaintext {label}")

    manifest = {
        "format": "iris-provision-1",
        "device_id": config["device_id"],
        "created_utc": now.replace(microsecond=0).isoformat(),
        "test_xts_key": test_xts is not None,
        "partitions": {
            name: {"offset": hex(layout[name]["offset"]), "size": hex(layout[name]["size"]), "file": f"{name}.bin",
                   "sha256": hashlib.sha256(image).hexdigest()}
            for name, image in (("nvs_keys", keys_image), ("iris_secrets", secrets_image))},
        **manifest_extra,
    }
    images = {"nvs_keys.bin": bytes(keys_image), "iris_secrets.bin": secrets_image}
    for buffer in (xts, keys_image, *(v for v in entries.values() if isinstance(v, bytearray))):
        buffer[:] = bytes(len(buffer))
    return images, manifest


def cmd_build(config_path, out, password_file, test_xts_file, layout=None):
    config = load_config(config_path)
    out = out or DEFAULT_ROOT / config["device_id"]
    if any((out / name).exists() for name in ("nvs_keys.bin", "iris_secrets.bin")):
        fail(f"{out}: images already exist; a new build makes a new root key (enrolled templates stop "
             f"matching). Run `wipe` first if that is intended.")
    test_xts = Path(test_xts_file).read_bytes() if test_xts_file else None
    password = read_password(password_file) if "wifi_ssid" in config else None
    images, manifest = build(config, password, test_xts, layout=layout)
    private_dir(out)
    for name, data in images.items():
        write_private(out / name, data)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    os.chmod(out / "manifest.json", 0o600)
    p = manifest["partitions"]
    print(f"device {manifest['device_id']}: images in {out}, read back OK")
    if manifest["test_xts_key"]:
        print("  TEST XTS KEY: for the lab firmware only, never for a product device")
    print(f"  nvs_keys     {p['nvs_keys']['offset']}  (plaintext key: flash before the first protected boot, then wipe)\n"
          f"  iris_secrets {p['iris_secrets']['offset']}")
    if "device_cert_days_left" in manifest:
        print(f"  device certificate valid for {manifest['device_cert_days_left']} more days")
    if "v10" in manifest:
        v = manifest["v10"]
        print(f"  V10 v{v['version']}: device Ed25519 public key {v['device_ed25519_public']} (register on A/B/C"
              f"{', already registered' if v['seed_given'] else ''}); ingress certificate valid for "
              f"{v['device_cert_days_left']} more days")


def cmd_wipe(out):
    removed = []
    for name in SECRET_FILES:
        path = out / name
        if path.is_file() and not path.is_symlink():
            size = path.stat().st_size
            with open(path, "r+b") as f:
                f.write(bytes(size))
                f.flush()
                os.fsync(f.fileno())
            path.unlink()
            removed.append(name)
    print(f"{out}: overwrote and deleted {', '.join(removed) or 'nothing'}; manifest kept.\n"
          "  An SSD may keep old blocks: keep this folder on an encrypted disk.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("csr")
    p.add_argument("device_id")
    p.add_argument("--out", type=Path)
    p = sub.add_parser("build")
    p.add_argument("config")
    p.add_argument("--out", type=Path)
    p.add_argument("--wifi-pass-file")
    p.add_argument("--test-xts-key", help=argparse.SUPPRESS)   # lab firmware check only
    p = sub.add_parser("wipe")
    p.add_argument("out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "csr":
            cmd_csr(args.device_id, args.out)
        elif args.command == "build":
            cmd_build(args.config, args.out, args.wifi_pass_file, args.test_xts_key)
        else:
            cmd_wipe(args.out)
    except (ProvisionError, OSError, json.JSONDecodeError) as error:
        sys.exit(f"provision: {error}")


if __name__ == "__main__":
    main()
