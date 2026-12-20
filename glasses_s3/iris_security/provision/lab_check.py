"""Board check of provision.py with the TLS lab firmware (TEST ONLY).

The product image refuses to run on a board without Secure Boot and Flash Encryption,
so this check runs the provisioning tool's iris_secrets image on the TLS lab firmware,
which reads it with the same iris_esp_keys_open / iris_esp_delivery_open as the product.
The lab firmware embeds the lab XTS key, so the image is built with that key
(--test-xts-key) instead of a fresh one; the nvs_keys image is not used here.

  1. provision.py csr iris-device-lab             (the lab receivers expect this CN)
  2. the lab CA (glasses_s3/.full_lab_secrets/tls) signs the CSR
  3. provision.py build with the lab receivers and a placeholder Wi-Fi network
Output: glasses_s3/.provision/lab-check. Then, with the board on USB:
  python glasses_s3/iris_security/full_lab/run_tls_lab.py PORT --allocs pool_psram --runs 3 \\
      --secrets glasses_s3/.provision/lab-check/iris_secrets.bin
Run with the ESP-IDF Python from the handoff root.
"""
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
OUT = P.DEFAULT_ROOT / "lab-check"


def main():
    if not (LAB / "tls/ca.key").exists():
        sys.exit("run iris_security/full_lab/gen_lab_secrets.py first")
    if OUT.exists():
        P.cmd_wipe(OUT)
        shutil.rmtree(OUT)
    P.cmd_csr("iris-device-lab", OUT)
    ca_key = serialization.load_pem_private_key((LAB / "tls/ca.key").read_bytes(), None)
    ca = x509.load_pem_x509_certificate((LAB / "tls/ca.pem").read_bytes())
    csr = x509.load_pem_x509_csr((OUT / "device.csr").read_bytes())
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(ca.subject)
            .public_key(csr.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    (OUT / "device.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    shutil.copy(LAB / "tls/ca.pem", OUT / "receiver_ca.pem")
    (OUT / "wifi_pass.txt").write_text("lab-placeholder\n")      # not read by the TLS lab
    (OUT / "device.json").write_text(json.dumps({
        "device_id": "iris-device-lab", "device_cert": "device.pem", "device_key": "device.key",
        "receiver_ca": "receiver_ca.pem", "wifi_ssid": "lab-placeholder",
        "receivers": [f"192.168.4.2 {8441 + i} mpc{i}.iris.test" for i in range(3)]}, indent=2))
    P.cmd_build(str(OUT / "device.json"), OUT, str(OUT / "wifi_pass.txt"), str(LAB / "nvs_xts_keys.bin"))
    (OUT / "wifi_pass.txt").unlink()


if __name__ == "__main__":
    try:
        main()
    except P.ProvisionError as error:
        sys.exit(f"lab_check: {error}")
