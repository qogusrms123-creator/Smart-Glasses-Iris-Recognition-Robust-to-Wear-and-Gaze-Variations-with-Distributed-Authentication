#!/usr/bin/env python3
"""Offline PKI for the glasses ingress (2026-12-07). Needs `cryptography`. Keys never leave --dir unless copied.

Two separate CAs so a device certificate can never act as a server certificate (and vice versa):
  server CA  -> pinned in the glasses firmware; signs the three ingress certs (ts.net names)
  device CA  -> trusted by the ingress proxies; signs one client cert per glasses (CN = device id)

  make_ingress_pki.py --dir ~/IrisMPCLab/ingress_pki init
  make_ingress_pki.py --dir ... server mpc-server-a.tailb79647.ts.net
  make_ingress_pki.py --dir ... device glass-0001 [--days 400]
Revoke: append the serial (lower-case hex, as printed) to the proxies' revoked_serials file.
"""
import argparse
import datetime as dt
import os
import re
import secrets
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")


def now():
    return dt.datetime.now(dt.timezone.utc)


def write_key(path, key):
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))


def write_cert(path, cert):
    Path(path).write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def load(d, name):
    key = serialization.load_pem_private_key((d / f"{name}.key").read_bytes(), None)
    return key, x509.load_pem_x509_certificate((d / f"{name}.crt").read_bytes())


def make_ca(d, name, cn):
    key = ec.generate_private_key(ec.SECP256R1())
    subj = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "IRIS MPC Team14"),
                      x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (x509.CertificateBuilder().subject_name(subj).issuer_name(subj).public_key(key.public_key())
            .serial_number(secrets.randbits(127) | 1).not_valid_before(now() - dt.timedelta(minutes=5))
            .not_valid_after(now() + dt.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    write_key(d / f"{name}.key", key)
    write_cert(d / f"{name}.crt", cert)
    return cert


def issue(d, ca_name, cn, days, server_dns=None):
    ca_key, ca_cert = load(d, ca_name)
    key = ec.generate_private_key(ec.SECP256R1())
    b = (x509.CertificateBuilder()
         .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
         .issuer_name(ca_cert.subject).public_key(key.public_key())
         .serial_number(secrets.randbits(127) | 1).not_valid_before(now() - dt.timedelta(minutes=5))
         .not_valid_after(now() + dt.timedelta(days=days))
         .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
         .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
         .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False))
    if server_dns:
        b = (b.add_extension(x509.SubjectAlternativeName([x509.DNSName(server_dns)]), critical=False)
             .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False))
    else:
        b = b.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
    cert = b.sign(ca_key, hashes.SHA256())
    sub = d / ("servers" if server_dns else "devices")
    sub.mkdir(mode=0o700, exist_ok=True)
    write_key(sub / f"{cn}.key", key)
    write_cert(sub / f"{cn}.crt", cert)
    if not server_dns:      # PKCS#12 for hosts whose TLS stack wants one (macOS SecureTransport curl)
        from cryptography.hazmat.primitives.serialization import pkcs12
        pw = secrets.token_hex(16).encode()
        enc = (serialization.PrivateFormat.PKCS12.encryption_builder().kdf_rounds(50000)
               .key_cert_algorithm(pkcs12.PBES.PBESv1SHA1And3KeyTripleDESCBC).hmac_hash(hashes.SHA1()).build(pw))
        fd = os.open(str(sub / f"{cn}.p12"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pkcs12.serialize_key_and_certificates(cn.encode(), key, cert, None, enc))
        fd = os.open(str(sub / f"{cn}.p12.pass"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pw)
    print(f"{'server' if server_dns else 'device'} {cn} serial {cert.serial_number:x} until {cert.not_valid_after_utc:%Y-%m-%d}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dir", type=Path, required=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    s = sub.add_parser("server"); s.add_argument("dns")
    s.add_argument("--days", type=int, default=398)
    dv = sub.add_parser("device"); dv.add_argument("device")
    dv.add_argument("--days", type=int, default=400)
    a = p.parse_args()
    d = a.dir.expanduser()
    if a.cmd == "init":
        d.mkdir(mode=0o700, parents=True, exist_ok=False)
        make_ca(d, "server-ca", "IRIS ingress server CA")
        make_ca(d, "device-ca", "IRIS glasses device CA")
        print("created", d)
    elif a.cmd == "server":
        if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", a.dns):
            raise SystemExit("bad dns name")
        issue(d, "server-ca", a.dns, a.days, server_dns=a.dns)
    else:
        if not DEVICE_RE.fullmatch(a.device):
            raise SystemExit("bad device id")
        issue(d, "device-ca", a.device, a.days)


if __name__ == "__main__":
    main()
