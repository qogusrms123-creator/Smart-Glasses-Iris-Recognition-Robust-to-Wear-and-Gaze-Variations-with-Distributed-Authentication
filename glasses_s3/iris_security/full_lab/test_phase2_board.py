"""Offline checks of phase2_board.check_build: each tampered build or provision folder must be
refused before anything is written. Needs the product_virtual build and a virtual-run provision
folder (any Wi-Fi placeholder). Run with the ESP-IDF Python:
  python glasses_s3/iris_security/full_lab/test_phase2_board.py PROVISION_DIR
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import phase2_board as B  # noqa: E402


def copy_build(dst):
    src = B.VIRTUAL_BUILD
    for rel in ("config/sdkconfig.h", "bootloader/config/sdkconfig.h", "bootloader/bootloader.bin", "sdkconfig",
                "flasher_args.json", "partition_table/partition-table.bin", B.APP_NAME):
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src / rel, dst / rel)
    return dst


def refused(build, mode, provision, expect):
    try:
        B.check_build(build, mode, provision)
    except B.Refused as r:
        assert expect in str(r), f"refused for another reason: {r}"
        return
    raise AssertionError(f"not refused: expected {expect!r}")


def main(provision):
    provision = Path(provision)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        B.check_build(copy_build(tmp / "ok"), "virtual", provision)            # baseline passes
        cases = 0

        b = copy_build(tmp / "no_virtual")
        h = b / "bootloader/config/sdkconfig.h"
        h.write_text(h.read_text().replace("#define CONFIG_EFUSE_VIRTUAL 1\n", ""))
        refused(b, "virtual", provision, "would burn the chip"); cases += 1

        b = copy_build(tmp / "no_fe")
        h = b / "config/sdkconfig.h"
        h.write_text(h.read_text().replace("#define CONFIG_SECURE_FLASH_ENC_ENABLED 1\n", ""))
        refused(b, "virtual", provision, "CONFIG_SECURE_FLASH_ENC_ENABLED"); cases += 1

        refused(copy_build(tmp / "as_burn"), "burn", provision, "virtual eFuses"); cases += 1

        b = copy_build(tmp / "no_bootloader")
        (b / "bootloader/bootloader.bin").unlink()
        refused(b, "virtual", provision, "bootloader.bin missing"); cases += 1

        b = copy_build(tmp / "bad_signature")
        app = bytearray((b / B.APP_NAME).read_bytes())
        app[0x100] ^= 1
        (b / B.APP_NAME).write_bytes(app)
        refused(b, "virtual", provision, "signature does not verify"); cases += 1

        b = copy_build(tmp / "no_trigger")
        (b / B.APP_NAME).write_bytes((b / B.APP_NAME).read_bytes().replace(b"trigger_wait", b"trigger_xxxx"))
        refused(b, "virtual", provision, "trigger absent"); cases += 1

        b = copy_build(tmp / "no_efuse_em")
        t = bytearray((b / "partition_table/partition-table.bin").read_bytes())
        i = t.find(b"efuse_em")
        t[i:i + 8] = b"efuse_xx"
        (b / "partition_table/partition-table.bin").write_bytes(t)
        refused(b, "virtual", provision, "no efuse_em"); cases += 1

        p = tmp / "prov_hash"
        shutil.copytree(provision, p)
        img = bytearray((p / "iris_secrets.bin").read_bytes())
        img[100] ^= 1
        (p / "iris_secrets.bin").write_bytes(img)
        refused(copy_build(tmp / "b_hash"), "virtual", p, "differs from manifest"); cases += 1

        p = tmp / "prov_offset"
        shutil.copytree(provision, p)
        m = json.loads((p / "manifest.json").read_text())
        m["partitions"]["nvs_keys"]["offset"] = "0x7d0000"
        (p / "manifest.json").write_text(json.dumps(m))
        refused(copy_build(tmp / "b_offset"), "virtual", p, "differ from the build's table"); cases += 1

        p = tmp / "prov_testkey"
        shutil.copytree(provision, p)
        m = json.loads((p / "manifest.json").read_text())
        m["test_xts_key"] = True
        (p / "manifest.json").write_text(json.dumps(m))
        refused(copy_build(tmp / "b_testkey"), "virtual", p, "lab XTS key"); cases += 1

        s = B.CODEX / ".build-product_secure-development"
        if (s / "flasher_args.json").exists():
            refused(s, "burn", provision, "TEST key"); cases += 1
    print(f"PHASE2_BOARD_TEST PASS baseline + {cases} refusals")


if __name__ == "__main__":
    main(sys.argv[1])
