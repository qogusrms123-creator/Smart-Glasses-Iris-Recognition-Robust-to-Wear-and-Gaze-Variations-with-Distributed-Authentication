"""Device images for the virtual-eFuse rehearsal (TEST ONLY, lab CA).

Like lab_check.py, but with a fresh NVS XTS key in nvs_keys.bin (the product reads it
from nvs_keys) and the Wi-Fi network the board joins as a station. The lab receivers
(full_lab/mtls_servers.py) run on the PC at RECEIVER_HOST on that network.

  python glasses_s3/iris_security/provision/virtual_kit.py SSID RECEIVER_HOST [--wifi-pass-file F] [--out DIR]

The Wi-Fi password is asked twice (not shown) unless --wifi-pass-file is given.
Output: glasses_s3/.provision/virtual-run (git-ignored). Remove with provision.py wipe.
"""
import argparse
import datetime
import json
import shutil
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import ExtendedKeyUsageOID

sys.path.insert(0, str(Path(__file__).resolve().parent))
import provision as P  # noqa: E402

LAB = P.CODEX / ".full_lab_secrets"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ssid")
    parser.add_argument("receiver_host", help="IPv4 address of the PC running mtls_servers.py")
    parser.add_argument("--wifi-pass-file")
    parser.add_argument("--out", type=Path, default=P.DEFAULT_ROOT / "virtual-run")
    args = parser.parse_args()
    if not (LAB / "tls/ca.key").exists():
        sys.exit("run iris_security/full_lab/gen_lab_secrets.py first")
    out = args.out
    if out.exists():
        P.cmd_wipe(out)
        shutil.rmtree(out)
    P.cmd_csr("iris-device-lab", out)        # the lab receivers expect this client CN
    ca_key = serialization.load_pem_private_key((LAB / "tls/ca.key").read_bytes(), None)
    ca = x509.load_pem_x509_certificate((LAB / "tls/ca.pem").read_bytes())
    csr = x509.load_pem_x509_csr((out / "device.csr").read_bytes())
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(ca.subject)
            .public_key(csr.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    (out / "device.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    shutil.copy(LAB / "tls/ca.pem", out / "receiver_ca.pem")
    (out / "device.json").write_text(json.dumps({
        "device_id": "iris-device-lab", "device_cert": "device.pem", "device_key": "device.key",
        "receiver_ca": "receiver_ca.pem", "wifi_ssid": args.ssid,
        "receivers": [f"{args.receiver_host} {8441 + i} mpc{i}.iris.test" for i in range(3)]}, indent=2))
    P.cmd_build(str(out / "device.json"), out, args.wifi_pass_file, None)


if __name__ == "__main__":
    try:
        main()
    except P.ProvisionError as error:
        sys.exit(f"virtual_kit: {error}")
