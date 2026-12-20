"""Key partitions for the V10 images (TEST ONLY, lab device): provision.py with a "v10" section.

  python glasses_s3/iris_security/provision/v10_kit.py --lab ~/IrisMPCLab/maclab-20261207 --pki ~/IrisMPCLab/ingress_pki \
      --client <iris-secure> --device mac-lab-20261207-0001 --version 7 [--out DIR]
  ... --board --wifi-ssid <2.4 GHz WPA2 network>     kit for the real board's virtual-eFuse product rehearsal
      (build_hardened.sh product_virtual with IRIS_V10=1): partitions_product_virtual.csv layout plus the
      Wi-Fi station settings; the password is typed twice without echo. Output glasses_s3/.provision/v10-board.
      Flash with IRIS_V10=1 phase2_board.py PORT flash_virtual glasses_s3/.provision/v10-board.

Uses the lab device's registered Ed25519 key and HD3 rotation root, the pinned coordinator/party keys and
iris_final.mpc of the server package, and the ingress PKI (server CA, device certificate and key). The
result is the product layout: nvs_keys.bin (fresh XTS key) + iris_secrets.bin (encrypted NVS), at the
offsets of firmware_live/partitions_virtual_v10.csv. run_virtual_board.sh (IRIS_V10=1) flashes them.
Output: glasses_s3/.provision/v10-virtual (git-ignored, 0700). Remove with provision.py wipe.
On QEMU nvs_keys is plaintext (no flash encryption); never use these images on the real board.
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import provision as P  # noqa: E402

TAILNET = "tailb79647.ts.net"
# The coordinator (first URL) is reached through A's party ingress: it routes POST /session/start to the
# coordinator. A's separate :8443 coordinator entrance was closed on 2026-12-19.
URLS = [f"https://mpc-server-a.{TAILNET}", f"https://mpc-server-a.{TAILNET}",
        f"https://mpc-server-b.{TAILNET}", f"https://mpc-server-c.{TAILNET}"]
LAYOUT = P.CODEX / "b4_a_esp32s3_firmware/firmware_live/partitions_virtual_v10.csv"
BOARD_LAYOUT = P.CODEX / "b4_a_esp32s3_firmware/firmware_live/partitions_product_virtual.csv"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--lab", type=Path, required=True, help="folder with batch/keys/<device>.pem and rotation_root.key")
    parser.add_argument("--pki", type=Path, required=True, help="ingress PKI (make_ingress_pki.py)")
    parser.add_argument("--client", type=Path, required=True, help="server package iris-secure (trust/, Programs/)")
    parser.add_argument("--device", required=True)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--board", action="store_true", help="real board (product_virtual) kit with Wi-Fi")
    parser.add_argument("--wifi-ssid", help="with --board: 2.4 GHz WPA2-PSK network with internet access")
    args = parser.parse_args()
    if args.board != bool(args.wifi_ssid):
        parser.error("--board and --wifi-ssid go together")
    lab, pki, trust = args.lab.expanduser(), args.pki.expanduser(), args.client.expanduser() / "trust"
    config = {
        "device_id": args.device,
        "v10": {
            "version": args.version,
            "device_seed": str(lab / "batch/keys" / f"{args.device}.pem"),
            "rotation_root": str(lab / "rotation_root.key"),
            "gcp_pub": str(trust / "gcp_session.pub.pem"),
            "party_pub": [str(trust / f"party_{r}.pub.pem") for r in "ABC"],
            "mpc_source": str(args.client.expanduser() / "Programs/Source/iris_final.mpc"),
            "urls": URLS,
            "server_ca": str(pki / "server-ca.crt"),
            "device_cert": str(pki / "devices" / f"{args.device}.crt"),
            "device_key": str(pki / "devices" / f"{args.device}.key"),
        },
    }
    if args.board:
        config["wifi_ssid"] = args.wifi_ssid
    out = args.out or P.DEFAULT_ROOT / ("v10-board" if args.board else "v10-virtual")
    try:
        if out.exists():
            P.cmd_wipe(out)
        P.private_dir(out)
        path = out / "v10_kit.json"          # file paths only, no secret values
        path.write_text(json.dumps(config, indent=1) + "\n")
        os.chmod(path, 0o600)
        P.cmd_build(str(path), out, None, None, layout=P.partition_layout(BOARD_LAYOUT if args.board else LAYOUT))
    except (P.ProvisionError, OSError, json.JSONDecodeError) as error:
        sys.exit(f"v10_kit: {error}")
    if args.board:
        print("  Board kit: virtual eFuses do not really encrypt flash; a flash dump reveals these test secrets.")
    else:
        print("  QEMU only: nvs_keys is not protected by flash encryption there. Never flash to the real board.")


if __name__ == "__main__":
    main()
