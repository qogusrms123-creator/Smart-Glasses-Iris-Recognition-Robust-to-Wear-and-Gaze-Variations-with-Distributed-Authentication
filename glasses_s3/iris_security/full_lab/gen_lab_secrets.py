"""Create TEST-ONLY device secrets for the hardened local-security lab.

Outputs in glasses_s3/.full_lab_secrets (local only, never commit or share):
  nvs_xts_keys.bin   64-byte XTS key (eky||tky) that the lab firmware embeds.
                     Production protects this key with flash encryption or an
                     eFuse HMAC key instead of the application image.
  iris_secrets.bin   Encrypted NVS image, namespace iris_keys:
                       v00000001  fresh random 32-byte template root key
                       tls_cert   device client certificate (PEM, NUL-terminated)
                       tls_key    device private key (PEM, NUL-terminated)
                       tls_ca     lab CA of the three receivers (PEM, NUL-terminated)
                       mpc0..2    receiver "host port name" (lab: the Mac on the board's
                                  access point, ports 8441-8443, mpc<i>.iris.test)
  root_v1.sha256     SHA-256 of the root key, for plaintext scans of images.
  tls/               lab CA and the three mock MPC server certificates/keys
                     (mpc0/1/2.iris.test). The CA certificate is public; the device
                     reads it from iris_secrets like the product. Server keys stay on the Mac.
Run with the ESP-IDF Python environment (cryptography and the NVS generator).
"""
import datetime
import hashlib
import os
import subprocess
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

OUT = Path(__file__).resolve().parents[2] / ".full_lab_secrets"
TLS = OUT / "tls"
PARTITION_BYTES = 0x10000
SERVERS = 3
LAB_HOST = "192.168.4.2"   # the Mac on the board's lab access point (the TLS lab may override it)
LAB_PORT = 8441


def name(cn):
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Iris Lab TEST ONLY"),
                      x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def pem_key(key):
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def make_tls():
    TLS.mkdir(mode=0o700, exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc)
    valid = dict(not_valid_before=now - datetime.timedelta(days=1), not_valid_after=now + datetime.timedelta(days=180))
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = (x509.CertificateBuilder().subject_name(name("Iris Lab CA")).issuer_name(name("Iris Lab CA"))
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(valid["not_valid_before"]).not_valid_after(valid["not_valid_after"])
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                                       data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                       crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
          .sign(ca_key, hashes.SHA256()))
    (TLS / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (TLS / "ca.key").write_bytes(pem_key(ca_key))

    def issue(cn, usage, dns=None):
        key = ec.generate_private_key(ec.SECP256R1())
        builder = (x509.CertificateBuilder().subject_name(name(cn)).issuer_name(ca.subject)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(valid["not_valid_before"]).not_valid_after(valid["not_valid_after"])
                   .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                   .add_extension(x509.ExtendedKeyUsage([usage]), critical=False))
        if dns:
            builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False)
        return key, builder.sign(ca_key, hashes.SHA256())

    for i in range(SERVERS):
        key, cert = issue(f"mpc{i}.iris.test", ExtendedKeyUsageOID.SERVER_AUTH, f"mpc{i}.iris.test")
        (TLS / f"mpc{i}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (TLS / f"mpc{i}.key").write_bytes(pem_key(key))
    key, cert = issue("iris-device-lab", ExtendedKeyUsageOID.CLIENT_AUTH)
    return cert.public_bytes(serialization.Encoding.PEM), pem_key(key), ca.public_bytes(serialization.Encoding.PEM)


def main():
    OUT.mkdir(mode=0o700, exist_ok=True)
    device_cert, device_key, ca_pem = make_tls()
    root = os.urandom(32)
    xts = os.urandom(64)
    staged = {"root_v1.bin": root, "tls_cert.bin": device_cert + b"\0", "tls_key.bin": device_key + b"\0",
              "tls_ca.bin": ca_pem + b"\0"}
    for i in range(SERVERS):
        staged[f"mpc{i}.bin"] = f"{LAB_HOST} {LAB_PORT + i} mpc{i}.iris.test".encode() + b"\0"
    csv_path = OUT / "iris_secrets.csv"
    (OUT / "nvs_xts_keys.bin").write_bytes(xts)
    for file, data in staged.items():
        (OUT / file).write_bytes(data)
    csv_path.write_text("key,type,encoding,value\n"
                        "iris_keys,namespace,,\n"
                        f"v00000001,file,binary,{OUT / 'root_v1.bin'}\n"
                        f"tls_cert,file,binary,{OUT / 'tls_cert.bin'}\n"
                        f"tls_key,file,binary,{OUT / 'tls_key.bin'}\n"
                        f"tls_ca,file,binary,{OUT / 'tls_ca.bin'}\n"
                        + "".join(f"mpc{i},file,binary,{OUT / f'mpc{i}.bin'}\n" for i in range(SERVERS)))
    try:
        subprocess.run([sys.executable, "-m", "esp_idf_nvs_partition_gen", "encrypt", str(csv_path),
                        str(OUT / "iris_secrets.bin"), hex(PARTITION_BYTES),
                        "--inputkey", str(OUT / "nvs_xts_keys.bin"), "--outdir", str(OUT)],
                       check=True, stdout=subprocess.DEVNULL)
    finally:
        for file, data in staged.items():
            (OUT / file).write_bytes(bytes(len(data)))
            (OUT / file).unlink()
        csv_path.unlink()
    image = (OUT / "iris_secrets.bin").read_bytes()
    for label, secret in (("root key", root), ("device key", device_key)):
        if secret in image:
            sys.exit(f"encrypted image contains the plaintext {label}")
    (OUT / "root_v1.sha256").write_text(hashlib.sha256(root).hexdigest() + "\n")
    (OUT / "device_key.sha256").write_text(hashlib.sha256(device_key).hexdigest() + "\n")
    for path in [*OUT.iterdir(), *TLS.iterdir()]:
        if path.is_file():
            os.chmod(path, 0o600)
    print(f"TEST-ONLY secrets in {OUT}; root and device keys absent from the encrypted image")


if __name__ == "__main__":
    main()
