"""Mac tests for provision.py. TEST-ONLY keys and certificates, in a temporary folder.

Run with the ESP-IDF Python:  python glasses_s3/iris_security/provision/test_provision.py
"""
import contextlib
import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

sys.path.insert(0, str(Path(__file__).resolve().parent))
import provision as P  # noqa: E402

NOW = datetime.datetime.now(datetime.timezone.utc)
DAY = datetime.timedelta(days=1)
PASSWORD = "test-only-pass"
RECEIVERS = ["10.0.0.5 8441 mpc0.iris.test", "10.0.0.5 8442 mpc1.iris.test", "mpc2.iris.test 443"]
results = []


def case(name):
    def wrap(fn):
        results.append((name, fn))
        return fn
    return wrap


def pem(obj):
    if isinstance(obj, x509.Certificate):
        return obj.public_bytes(serialization.Encoding.PEM)
    return obj.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def make_ca(cn, ca=True, before=NOW - DAY, after=NOW + 365 * DAY):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(before).not_valid_after(after)
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    return key, cert


def issue(ca_key, ca_cert, public_key, cn="glasses-test", usage=ExtendedKeyUsageOID.CLIENT_AUTH,
          before=NOW - DAY, after=NOW + 90 * DAY):
    builder = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
               .issuer_name(ca_cert.subject).public_key(public_key).serial_number(x509.random_serial_number())
               .not_valid_before(before).not_valid_after(after)
               .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True))
    if usage:
        builder = builder.add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
    return builder.sign(ca_key, hashes.SHA256())


class Fixture:
    """A device folder made the documented way: csr, CA signs, config."""

    def __init__(self, root):
        self.root = root
        self.device = root / "glasses-test"
        with contextlib.redirect_stdout(io.StringIO()):
            P.cmd_csr("glasses-test", self.device)
        self.client_ca_key, self.client_ca = make_ca("Test Client CA")
        self.server_ca_key, self.server_ca = make_ca("Test Receiver CA")
        csr = x509.load_pem_x509_csr((self.device / "device.csr").read_bytes())
        self.cert = issue(self.client_ca_key, self.client_ca, csr.public_key())
        (self.device / "device.pem").write_bytes(pem(self.cert))
        (self.device / "receiver_ca.pem").write_bytes(pem(self.server_ca))
        (root / "wifi_pass.txt").write_text(PASSWORD + "\n")
        self.config = {"device_id": "glasses-test", "device_cert": "device.pem", "device_key": "device.key",
                       "receiver_ca": "receiver_ca.pem", "receivers": list(RECEIVERS), "wifi_ssid": "Team14 Lab",
                       "key_version": 1}
        self.write_config()

    def write_config(self, **changes):
        config = {**self.config, **changes}
        (self.device / "device.json").write_text(json.dumps(config))
        return self.device / "device.json"

    def loaded(self, **changes):
        return P.load_config(self.write_config(**changes))


def refused(fn, *args, expect=""):
    try:
        fn(*args)
    except P.ProvisionError as error:
        assert expect in str(error), f"refused for another reason: {error}"
        return
    raise AssertionError(f"accepted, expected a refusal ({expect})")


@case("partition_table")
def partition_table(tmp):
    layout = P.partition_layout()
    assert layout["nvs_keys"]["offset"] == 0x7E0000 and layout["nvs_keys"]["encrypted"]
    assert layout["iris_secrets"]["offset"] == 0x7F0000 and layout["iris_secrets"]["size"] == 0x10000
    text = P.PARTITIONS.read_text().replace(", encrypted", ",")
    (tmp / "p.csv").write_text(text)
    refused(P.partition_layout, tmp / "p.csv", expect="flagged encrypted")


@case("endpoint_rules")
def endpoint_rules(tmp):
    # Same cases as the C endpoint_test (iris_parse_endpoint), plus the identity rule.
    good = {"10.0.0.5 8441 mpc0.iris.test": ("10.0.0.5 8441 mpc0.iris.test", "mpc0.iris.test"),
            "  mpc.example.org   443  ": ("mpc.example.org 443", "mpc.example.org"),
            "h 1": ("h 1", "h"), "h 65535 n": ("h 65535 n", "n"), "h 0080": ("h 80", "h"),
            "x" * 91 + " 80": ("x" * 91 + " 80", "x" * 91)}             # 94 characters: the firmware limit
    for text, expected in good.items():
        assert P.parse_endpoint(text) == expected, text
    for text in ["", "h", "h 0", "h 65536", "h 80 n extra", "h_x 80", "h 80 n/x", "h 8a0", "h\t80",
                 "h -1", "h ٣", "x" * 92 + " 80"]:
        refused(P.parse_endpoint, text, expect="receiver")
    refused(P.check_receivers, ["a 1 Same.Name", "b 2 same.name", "c 3"], expect="used twice")
    refused(P.check_receivers, ["same 1", "other 2 SAME", "c 3"], expect="used twice")
    refused(P.check_receivers, RECEIVERS[:2], expect="exactly 3")


@case("wifi_rules")
def wifi_rules(tmp):
    P.check_wifi("a", "12345678")
    P.check_wifi("x" * 32, "~" * 63)
    P.check_wifi("카메라망", "12345678")           # 12 bytes of UTF-8
    for ssid, password in [("", "12345678"), ("x" * 33, "12345678"), ("가" * 11, "12345678"),
                           ("a\0b", "12345678"), ("a", "1234567"), ("a", "1" * 64), ("a", "1234567é"),
                           ("a", "1234567\n")]:
        refused(P.check_wifi, ssid, password, expect="")


@case("build_and_read_back")
def build_and_read_back(tmp):
    f = Fixture(tmp)
    with contextlib.redirect_stdout(io.StringIO()):
        P.cmd_build(str(f.write_config()), f.device, str(tmp / "wifi_pass.txt"), None)
    keys, store = (f.device / "nvs_keys.bin").read_bytes(), (f.device / "iris_secrets.bin").read_bytes()
    assert len(keys) == 0x1000 and len(store) == 0x10000
    for name in ("nvs_keys.bin", "iris_secrets.bin", "manifest.json", "device.key"):
        assert (f.device / name).stat().st_mode & 0o077 == 0, name
    assert f.device.stat().st_mode & 0o077 == 0
    content = P.read_nvs(store, P.read_keys_partition(keys))
    values = content[P.NAMESPACE]
    assert set(values) == {"v00000001", "tls_cert", "tls_key", "tls_ca", "mpc0", "mpc1", "mpc2",
                           "wifi_ssid", "wifi_pass"}, sorted(values)
    assert values["wifi_pass"] == PASSWORD.encode() + b"\0"
    # Clean lockout record beside the keys; the firmware reads a missing one as locked.
    assert content[P.STATE_NAMESPACE] == {"attempts": bytes(8)}, content.get(P.STATE_NAMESPACE)
    assert values["wifi_ssid"] == b"Team14 Lab\0"
    assert [values[f"mpc{i}"] for i in range(3)] == [r.encode() + b"\0" for r in RECEIVERS]
    assert values["tls_cert"] == pem(f.cert) + b"\0"
    assert values["tls_ca"] == pem(f.server_ca) + b"\0"
    device_key = serialization.load_pem_private_key(values["tls_key"][:-1], None)
    assert device_key.public_key().public_numbers() == f.cert.public_key().public_numbers()
    for text in ("tls_cert", "tls_key", "tls_ca", "mpc0", "wifi_ssid", "wifi_pass"):
        assert values[text].index(b"\0") == len(values[text]) - 1, text       # one NUL, at the end
    root = values["v00000001"]
    assert len(root) == 32 and root != bytes(32)
    manifest = json.loads((f.device / "manifest.json").read_text())
    import hashlib
    assert manifest["root_key_sha256"] == hashlib.sha256(root).hexdigest()
    assert manifest["partitions"]["iris_secrets"]["sha256"] == hashlib.sha256(store).hexdigest()
    assert manifest["partitions"]["nvs_keys"]["offset"] == "0x7e0000" and not manifest["test_xts_key"]
    text = json.dumps(manifest)
    assert PASSWORD not in text and "PRIVATE" not in text
    for secret in (root, values["tls_key"][:-1], PASSWORD.encode(), keys[:64]):
        assert secret not in store
    # A second build into the same folder is refused (it would replace the root key).
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            P.cmd_build(str(f.write_config()), f.device, str(tmp / "wifi_pass.txt"), None)
        except P.ProvisionError as error:
            assert "already exist" in str(error)
        else:
            raise AssertionError("rebuild accepted")
    # Damage and the wrong key are both caught by the reader.
    damaged = bytearray(store)
    damaged[0x40 + 32 * 3 + 5] ^= 1
    refused(P.read_nvs, bytes(damaged), keys[:64], expect="")
    refused(P.read_nvs, store, os.urandom(64), expect="")
    bad_keys = bytearray(keys)
    bad_keys[3] ^= 1
    refused(P.read_keys_partition, bytes(bad_keys), expect="CRC")
    # Wipe removes the key material and keeps the public record.
    with contextlib.redirect_stdout(io.StringIO()):
        P.cmd_wipe(f.device)
    assert not any((f.device / n).exists() for n in P.SECRET_FILES)
    assert (f.device / "manifest.json").exists() and (f.device / "device.pem").exists()


@case("same_as_generator_cli")
def same_as_generator_cli(tmp):
    # The in-memory image must equal the image the generator CLI makes from staged files,
    # the path the lab used (gen_lab_secrets.py) and the firmware already read on the board.
    xts = os.urandom(64)
    entries = {"v00000001": os.urandom(32), "tls_cert": b"-----BEGIN CERTIFICATE-----\n" + b"A" * 1400 + b"\0",
               "mpc0": b"h 1 n\0", "wifi_pass": b"12345678\0"}
    memory = P.nvs_image(entries, xts, 0x10000)
    (tmp / "key.bin").write_bytes(xts)
    rows = ["key,type,encoding,value", f"{P.NAMESPACE},namespace,,"]
    for name, value in entries.items():
        (tmp / f"{name}.bin").write_bytes(value)
        rows.append(f"{name},file,binary,{tmp / (name + '.bin')}")
    (tmp / "in.csv").write_text("\n".join(rows) + "\n")
    subprocess.run([sys.executable, "-m", "esp_idf_nvs_partition_gen", "encrypt", str(tmp / "in.csv"),
                    str(tmp / "out.bin"), "0x10000", "--inputkey", str(tmp / "key.bin"), "--outdir", str(tmp)],
                   check=True, stdout=subprocess.DEVNULL)
    assert (tmp / "out.bin").read_bytes() == memory
    assert P.read_nvs(memory, xts) == {P.NAMESPACE: entries}


@case("lab_image_read_back")
def lab_image_read_back(tmp):
    # The lab image the TLS lab firmware read on the board (skipped if absent). Values are not printed.
    lab = P.CODEX / ".full_lab_secrets"
    if not (lab / "iris_secrets.bin").exists():
        return "skipped (no lab secrets)"
    content = P.read_nvs((lab / "iris_secrets.bin").read_bytes(), (lab / "nvs_xts_keys.bin").read_bytes())
    assert set(content[P.NAMESPACE]) == {"v00000001", "tls_cert", "tls_key", "tls_ca", "mpc0", "mpc1", "mpc2"}


@case("identity_rules")
def identity_rules(tmp):
    f = Fixture(tmp)
    build = lambda config: P.build(config, PASSWORD)  # noqa: E731
    build(f.loaded())                                                         # baseline accepted
    other = ec.generate_private_key(ec.SECP256R1())
    (f.device / "other.key").write_bytes(pem(other))
    refused(build, f.loaded(device_key="other.key"), expect="does not match")
    p384 = ec.generate_private_key(ec.SECP384R1())
    (f.device / "p384.key").write_bytes(pem(p384))
    (f.device / "p384.pem").write_bytes(pem(issue(f.client_ca_key, f.client_ca, p384.public_key())))
    refused(build, f.loaded(device_key="p384.key", device_cert="p384.pem"), expect="P-256")
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (f.device / "rsa.key").write_bytes(pem(rsa_key))
    refused(build, f.loaded(device_key="rsa.key"), expect="P-256")
    key = serialization.load_pem_private_key((f.device / "device.key").read_bytes(), None)
    for name, cert, expect in [
            ("expired.pem", issue(f.client_ca_key, f.client_ca, key.public_key(), before=NOW - 9 * DAY,
                                  after=NOW - DAY), "not valid now"),
            ("server.pem", issue(f.client_ca_key, f.client_ca, key.public_key(), usage=ExtendedKeyUsageOID.SERVER_AUTH),
             "clientAuth")]:
        (f.device / name).write_bytes(pem(cert))
        refused(build, f.loaded(device_cert=name), expect=expect)
    (f.device / "two.pem").write_bytes(pem(f.cert) * 2)
    refused(build, f.loaded(device_cert="two.pem"), expect="exactly one")
    (f.device / "leaf_ca.pem").write_bytes(pem(f.cert))
    refused(build, f.loaded(receiver_ca="leaf_ca.pem"), expect="not a CA")
    (f.device / "big_ca.pem").write_bytes(b"".join(pem(make_ca(f"CA {i}")[1]) for i in range(4)))
    refused(build, f.loaded(receiver_ca="big_ca.pem"), expect="at most 1534")
    (f.device / "two_ca.pem").write_bytes(pem(f.server_ca) + pem(make_ca("Second CA")[1]))
    build(f.loaded(receiver_ca="two_ca.pem"))                                  # a short chain fits
    refused(build, f.loaded(receivers=["a 1 x", "b 2 X", "c 3"]), expect="used twice")
    refused(P.build, f.loaded(), "short", expect="Wi-Fi password")
    refused(P.load_config, f.write_config(extra=1), expect="unknown setting")
    refused(P.load_config, f.write_config(key_version=0), expect="key_version")
    refused(P.load_config, f.write_config(device_id="bad id"), expect="device_id")
    _, manifest = build(f.loaded(key_version=7))
    assert manifest["key_version"] == 7


def v10_fixture(f):
    """V10 material next to the legacy fixture: pins, MPC source, ingress PKI, device seed. TEST-ONLY."""
    d = f.device
    for name in ("gcp", "A", "B", "C"):
        pub = ed25519.Ed25519PrivateKey.generate().public_key()
        (d / f"{name}.pub.pem").write_bytes(pub.public_bytes(serialization.Encoding.PEM,
                                                              serialization.PublicFormat.SubjectPublicKeyInfo))
    (d / "iris_final.mpc").write_text("# test program\n")
    ing_ca_key, ing_ca = make_ca("Test Ingress Server CA")
    dev_ca_key, dev_ca = make_ca("Test Ingress Device CA")
    key = ec.generate_private_key(ec.SECP256R1())
    (d / "ingress.key").write_bytes(pem(key))
    (d / "ingress.pem").write_bytes(pem(issue(dev_ca_key, dev_ca, key.public_key(), cn="glasses-test")))
    (d / "ingress_ca.pem").write_bytes(pem(ing_ca))
    seed = ed25519.Ed25519PrivateKey.generate()
    (d / "seed.pem").write_bytes(seed.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                    serialization.NoEncryption()))
    (d / "root.bin").write_bytes(os.urandom(32))
    v10 = {"version": 3, "gcp_pub": "gcp.pub.pem", "party_pub": ["A.pub.pem", "B.pub.pem", "C.pub.pem"],
           "mpc_source": "iris_final.mpc",
           "urls": ["https://g.example:8443", "https://a.example", "https://b.example", "https://c.example"],
           "server_ca": "ingress_ca.pem", "device_cert": "ingress.pem", "device_key": "ingress.key"}
    return v10, seed, dev_ca_key, dev_ca


@case("v10_items")
def v10_items(tmp):
    f = Fixture(tmp)
    v10, seed, dev_ca_key, dev_ca = v10_fixture(f)
    def only_v10(**v):                                       # V10-only config, no Wi-Fi, no legacy receivers
        cfg = {"device_id": "glasses-test", "v10": {**v10, **v}}
        (f.device / "v10.json").write_text(json.dumps(cfg))
        return P.load_config(f.device / "v10.json")
    images, manifest = P.build(only_v10(device_seed="seed.pem", rotation_root="root.bin"), None)
    xts = P.read_keys_partition(bytearray(images["nvs_keys.bin"]))
    items = P.read_nvs(images["iris_secrets.bin"], xts)[P.NAMESPACE]
    assert set(items) == {"v10_device", "v10_version", "v10_root", "v10_seed", "v10_gcp_pub", "v10_party_pub",
                          "v10_mpc_sha", "v10_url_g", "v10_url_a", "v10_url_b", "v10_url_c", "v10_ca", "v10_cert",
                          "v10_key"}, sorted(items)
    raw_seed = seed.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                  serialization.NoEncryption())
    assert items["v10_seed"] == raw_seed and items["v10_root"] == (f.device / "root.bin").read_bytes()
    assert items["v10_version"] == (3).to_bytes(4, "little") and items["v10_device"] == b"glasses-test\0"
    assert len(items["v10_party_pub"]) == 96 and items["v10_mpc_sha"][-1] == 0 and len(items["v10_mpc_sha"]) == 65
    pub = seed.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    assert manifest["v10"]["device_ed25519_public"] == pub.hex() and "wifi_ssid" not in manifest
    assert "key_version" not in manifest and raw_seed not in images["iris_secrets.bin"]
    assert raw_seed.hex() not in json.dumps(manifest)
    # fresh seed and root when not given; together with the legacy receivers and Wi-Fi
    cfg = f.loaded(v10=v10)
    images2, manifest2 = P.build(cfg, PASSWORD)
    items2 = P.read_nvs(images2["iris_secrets.bin"], P.read_keys_partition(bytearray(images2["nvs_keys.bin"])))[P.NAMESPACE]
    assert "tls_cert" in items2 and "wifi_pass" in items2 and items2["v10_seed"] != raw_seed
    assert not manifest2["v10"]["seed_given"] and manifest2["key_version"] == 1
    # refusals
    refused(lambda: only_v10(urls=v10["urls"][:3]), expect="four https")
    refused(P.build, only_v10(urls=["http://g", *v10["urls"][1:]]), None, expect="https URL")
    refused(P.build, only_v10(party_pub=["A.pub.pem", "A.pub.pem", "C.pub.pem"]), None, expect="must all differ")
    (f.device / "zero.bin").write_bytes(bytes(32))
    refused(P.build, only_v10(rotation_root="zero.bin"), None, expect="rotation_root")
    refused(P.build, only_v10(device_seed="ingress.key"), None, expect="not an Ed25519")
    key = serialization.load_pem_private_key((f.device / "ingress.key").read_bytes(), None)
    (f.device / "other_cn.pem").write_bytes(pem(issue(dev_ca_key, dev_ca, key.public_key(), cn="someone-else")))
    refused(P.build, only_v10(device_cert="other_cn.pem"), None, expect="CN must be the device id")
    refused(lambda: only_v10(extra=1), expect="unknown setting")
    refused(lambda: only_v10(version=0), expect="v10.version")
    cfg = {"device_id": "glasses.test", "v10": v10}
    (f.device / "dot.json").write_text(json.dumps(cfg))
    refused(P.load_config, f.device / "dot.json", expect="V10 devices")
    (f.device / "none.json").write_text(json.dumps({"device_id": "glasses-test"}))
    refused(P.load_config, f.device / "none.json", expect="or a v10 section")
    (f.device / "half.json").write_text(json.dumps({"device_id": "glasses-test", "device_cert": "device.pem", "v10": v10}))
    refused(P.load_config, f.device / "half.json", expect="missing")


def main():
    failed = 0
    for name, fn in results:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                note = fn(Path(tmp))
                print(f"PASS {name}" + (f" ({note})" if note else ""))
            except Exception as error:  # noqa: BLE001
                failed += 1
                print(f"FAIL {name}: {type(error).__name__}: {error}")
    print(f"PROVISION_TEST {'PASS' if not failed else 'FAIL'} {len(results) - failed}/{len(results)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
