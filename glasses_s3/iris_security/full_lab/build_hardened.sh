#!/usr/bin/env bash
# Build the hardened lab image or the product image in its own build directory.
# Usage (from the handoff root):
#   bash glasses_s3/iris_security/full_lab/build_hardened.sh            hardened lab
#   bash glasses_s3/iris_security/full_lab/build_hardened.sh product    product image (mbedTLS in the PSRAM secure pool)
#   bash glasses_s3/iris_security/full_lab/build_hardened.sh product_secure   product image with Secure Boot V2 (RSA-3072) and
#        Flash Encryption: phase-2 rehearsal, BUILD ONLY. Its bootloader burns eFuses on its first boot: never
#        flash it before the team agrees. FE_MODE=development|release (default development), SB_SIGNING_KEY
#        (default glasses_s3/.secure_boot_test/test_signing_key.pem, TEST ONLY). Development mode always keeps
#        ROM-download encryption (IDF selects SECURE_FLASH_UART_BOOTLOADER_ALLOW_ENC); release removes it.
#   bash glasses_s3/iris_security/full_lab/build_hardened.sh product_virtual  same in development mode with virtual eFuses kept in
#        flash (partition efuse_em): eFuse writes go to flash, nothing is burned and nothing is really encrypted.
#   bash glasses_s3/iris_security/full_lab/build_hardened.sh demo       team B4 demo image (stock sdkconfig, INFO logs):
#        its boot self-test prints the FP32 output check (OUTPUT PASS) and the inference time
#   bash glasses_s3/iris_security/full_lab/build_hardened.sh virtual    the demo image for the QEMU virtual board
#        (b4_a_esp32s3_firmware/virtual_board/run_virtual_board.sh): no camera (the PC uploads frames to POST /virtual/frame),
#        Ethernet (QEMU openeth) instead of the Wi-Fi AP, console on UART0. Never flash it to the real board.
#   bash glasses_s3/iris_security/full_lab/build_hardened.sh tls ALLOC  TLS RAM lab, ALLOC = internal | psram | pool | pool_psram
#        environment: TLS_RUNS (default 50), TLS_POOL_KB (64; 128 for pool_psram), TLS_STA=ON (join wifi_sta_lab.h network),
#                     TLS_FAULTS=ON (error-path phase instead of seq/conc), TLS_FAULT_RUNS (default 5)
#   IRIS_MODEL=A|C|C2 (any mode, default C)  B4 model; C / C2 build folders get a "-c" / "-c2" suffix
#   IRIS_MODEL=V10CAM (product_virtual, IRIS_V10=1)  team V10 camera pipeline, ESP-DL INT8; folder suffix "-v10cam"
#   IRIS_EDGE_SLACK=0.20 (any mode, default 0)  let the detector accept an iris up to 20% outside the
#                         frame; build folders get "-edge0.20". Test builds only.
#   IRIS_V10=1 (product_virtual): the rehearsal product image sends each serial-triggered request over V10
#        instead of the legacy XOR shares; credentials and Wi-Fi from v10_kit.py --board (phase2_board.py
#        flash_virtual with IRIS_V10=1). TLS pool 256 KiB in PSRAM; folder gets "-v10".
#   IRIS_V10=1 (virtual)  adds the V10 glasses client (iris_security/v10_device): POST /v10/auth|enroll sends the
#        board's embedding over the public Funnel mTLS ingress to the 3-server MPC; folder gets "-v10". Partition
#        table partitions_virtual_v10.csv; the credentials are not in the image but in the encrypted iris_secrets
#        partition from iris_security/provision/v10_kit.py (run_virtual_board.sh flashes it). Never flash it to the real board.
#   IRIS_CAMERA_TUNING=1 (demo only)  GET /camera changes exposure/gain at run time; folders get "-camtune"
#        (e.g. .build-product-c). board.py, run_tls_lab.py and phase2_board.py follow the same variable.
# Needs ESP-IDF v5.5.5; IDF_PATH/IDF_TOOLS_PATH default to the original workspace cache.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
codex="$(cd -- "$here/../.." && pwd)"
fw="$codex/b4_a_esp32s3_firmware/firmware_live"
mode="${1:-hardened}"
case "$mode" in
    hardened) build="$codex/.build-hardened"; partitions=partitions_hardened.csv
              flags=(-D IRIS_SECURITY_LAB=ON -D IRIS_SECURITY_RADIO_LAB=OFF -D IRIS_SECURITY_HARDENED=ON -D IRIS_SECURITY_PRODUCT=OFF
                     -D IRIS_SECURITY_TLS_LAB=OFF) ;;
    product)  build="$codex/.build-product"; partitions=partitions_product.csv; alloc=pool_psram   # secure TLS pool
              flags=(-D IRIS_SECURITY_LAB=OFF -D IRIS_SECURITY_RADIO_LAB=OFF -D IRIS_SECURITY_HARDENED=OFF -D IRIS_SECURITY_PRODUCT=ON
                     -D IRIS_PRODUCT_TEST_TRIGGER=OFF) ;;
    product_secure|product_virtual)
              alloc=pool_psram; fe_mode="${FE_MODE:-development}"
              [[ $mode == product_virtual ]] && fe_mode=development
              case "$fe_mode" in development|release) ;; *) echo "FE_MODE must be development or release" >&2; exit 2 ;; esac
              build="$codex/.build-$mode-$fe_mode"; partitions=partitions_product.csv
              [[ $mode == product_virtual ]] && { build="$codex/.build-product-virtual"; partitions=partitions_product_virtual.csv; }
              signing_key="${SB_SIGNING_KEY:-$codex/.secure_boot_test/test_signing_key.pem}"
              [[ -f $signing_key ]] || { echo "missing signing key $signing_key" >&2; exit 2; }
              flags=(-D IRIS_SECURITY_LAB=OFF -D IRIS_SECURITY_RADIO_LAB=OFF -D IRIS_SECURITY_HARDENED=OFF -D IRIS_SECURITY_PRODUCT=ON
                     -D IRIS_PRODUCT_TEST_TRIGGER=OFF)
              # Rehearsal only: requests start from the USB serial line (main/iris_product_test_trigger.cpp).
              [[ $mode == product_virtual ]] && flags+=(-D IRIS_PRODUCT_TEST_TRIGGER=ON) ;;
    demo|virtual)
              build="$codex/.build-$mode"; partitions=partitions.csv
              flags=(-D IRIS_SECURITY_LAB=OFF -D IRIS_SECURITY_RADIO_LAB=OFF -D IRIS_SECURITY_HARDENED=OFF -D IRIS_SECURITY_PRODUCT=OFF
                     -D IRIS_SECURITY_TLS_LAB=OFF -D IRIS_PRODUCT_TEST_TRIGGER=OFF) ;;
    tls)      alloc="${2:?usage: build_hardened.sh tls internal|psram|pool|pool_psram}"
              case "$alloc" in internal|psram|pool|pool_psram) ;; *) echo "unknown allocator $alloc" >&2; exit 2 ;; esac
              build="$codex/.build-tls-$alloc"; partitions=partitions_hardened.csv
              flags=(-D IRIS_SECURITY_LAB=ON -D IRIS_SECURITY_RADIO_LAB=OFF -D IRIS_SECURITY_HARDENED=ON -D IRIS_SECURITY_PRODUCT=OFF
                     -D IRIS_SECURITY_TLS_LAB=ON -D IRIS_TLS_LAB_ALLOC="$alloc" -D IRIS_TLS_LAB_RUNS="${TLS_RUNS:-50}"
                     -D IRIS_TLS_POOL_KB="${TLS_POOL_KB:-$([[ $alloc == pool_psram ]] && echo 128 || echo 64)}" -D IRIS_TLS_LAB_STA="${TLS_STA:-OFF}"
                     -D IRIS_TLS_LAB_FAULTS="${TLS_FAULTS:-OFF}" -D IRIS_TLS_LAB_FAULT_RUNS="${TLS_FAULT_RUNS:-5}") ;;
    *) echo "unknown mode $mode" >&2; exit 2 ;;
esac
model="${IRIS_MODEL:-C}"
case "$model" in A) ;; C) build="$build-c" ;; C2) build="$build-c2" ;;
    V10CAM) [[ $mode == product_virtual && ${IRIS_V10:-0} == 1 ]] || { echo "IRIS_MODEL=V10CAM is for product_virtual with IRIS_V10=1 only" >&2; exit 2; }
            build="$build-v10cam" ;;          # team V10 camera pipeline (ESP-DL INT8), 2026-12-20
    *) echo "IRIS_MODEL must be A, C, C2 or V10CAM" >&2; exit 2 ;; esac
flags+=(-D IRIS_MODEL="$model")
if [[ $mode == virtual ]]; then flags+=(-D IRIS_VIRTUAL_BOARD=ON); else flags+=(-D IRIS_VIRTUAL_BOARD=OFF); fi
slack="${IRIS_EDGE_SLACK:-0}"     # detector edge slack (test builds): folders get "-edge<value>"
if [[ $slack != 0 ]]; then build="$build-edge$slack"; fi
flags+=(-D IRIS_EDGE_SLACK="$slack")
if [[ ${IRIS_V10:-0} == 1 ]]; then               # V10 client (credentials in encrypted NVS)
    [[ $mode == virtual || $mode == product_virtual ]] || { echo "IRIS_V10=1 is for the virtual and product_virtual images only" >&2; exit 2; }
    build="$build-v10"; flags+=(-D IRIS_V10=ON)
    [[ $mode == virtual ]] && partitions=partitions_virtual_v10.csv   # product_virtual keeps its own table
else
    flags+=(-D IRIS_V10=OFF)
fi
if [[ ${IRIS_QR_DEMO:-0} == 1 ]]; then            # glasses demo: camera QR verify only, no USB commands, no test eye
    [[ $mode == product_virtual ]] || { echo "IRIS_QR_DEMO=1 is for the product_virtual image only" >&2; exit 2; }
    build="$build-qrdemo"; flags+=(-D IRIS_QR_DEMO=ON)
else
    flags+=(-D IRIS_QR_DEMO=OFF)
fi
if [[ ${IRIS_CAMERA_TUNING:-0} == 1 ]]; then      # demo test build: GET /camera exposure control
    [[ $mode == demo ]] || { echo "IRIS_CAMERA_TUNING=1 is for the demo image only" >&2; exit 2; }
    build="$build-camtune"; flags+=(-D IRIS_CAMERA_TUNING=ON)
else
    flags+=(-D IRIS_CAMERA_TUNING=OFF)
fi
cache="${IRIS_IDF_CACHE:-$codex/../../.b4_a_build}"
export IDF_PATH="${IDF_PATH:-$cache/esp-idf-v5.5.5}"
export IDF_TOOLS_PATH="${IDF_TOOLS_PATH:-$cache/idf-tools}"
export IDF_PYTHON_ENV_PATH="${IDF_PYTHON_ENV_PATH:-$IDF_TOOLS_PATH/python_env/idf5.5_py3.12_env}"
export PATH="$IDF_PYTHON_ENV_PATH/bin:$PATH"
# shellcheck disable=SC1091
source "$IDF_PATH/export.sh" >/dev/null

if [[ $mode != product && $mode != demo && $mode != virtual && ! -f "$codex/.full_lab_secrets/tls/ca.pem" ]]; then
    python "$here/gen_lab_secrets.py"
fi

mkdir -p "$build"
cp "$fw/sdkconfig" "$build/sdkconfig"
python - "$build/sdkconfig" "$partitions" "${alloc:-}" "$mode" "${fe_mode:-}" "${signing_key:-}" "${IRIS_V10:-0}" <<'EOF'
import re, sys
path, partitions, alloc, build_mode, fe_mode, signing_key, v10 = sys.argv[1:8]
text = open(path).read()
if build_mode == "demo":     # the team image as shipped: stock sdkconfig, nothing changed
    sys.exit(0)
if build_mode == "virtual":  # demo image for QEMU: console on UART0 (QEMU has no USB-Serial-JTAG), openeth Ethernet
    for name, value in {"ESP_CONSOLE_USB_SERIAL_JTAG": None, "ESP_CONSOLE_UART_DEFAULT": "y",
                        "ESP_CONSOLE_SECONDARY_NONE": "y", "ESP_CONSOLE_SECONDARY_USB_SERIAL_JTAG": None,
                        "ETH_ENABLED": "y", "ETH_USE_OPENETH": "y",
                        # V10 client: four keep-alive mTLS connections (mbedTLS buffers and the protocol
                        # workspace in PSRAM) next to the two HTTP servers.
                        **({"MBEDTLS_INTERNAL_MEM_ALLOC": None, "MBEDTLS_EXTERNAL_MEM_ALLOC": "y",
                            "SPIRAM_ALLOW_BSS_SEG_EXTERNAL_MEMORY": "y", "LWIP_MAX_SOCKETS": "16",
                            # QEMU only (2026-12-08, found with on-device split checks and gdb):
                            #  - the emulated SHA accelerator returns a wrong SHA-256 for the 430-byte server
                            #    certificate TBS, so mbedTLS rejects the valid ECDSA P-256 chain (flags 0x8; the
                            #    same signature verifies with a software digest);
                            #  - the emulated AES-DMA never reports done for GCM on PSRAM buffers, so the
                            #    handshake spins in aes_hal_wait_done() while encrypting Finished.
                            # The real board keeps both accelerators (board TLS lab 2026-12-01); MPI is fine here.
                            "MBEDTLS_HARDWARE_SHA": None, "MBEDTLS_HARDWARE_AES": None,
                            "MBEDTLS_HARDWARE_MPI": "y",
                            "PARTITION_TABLE_CUSTOM": "y", "PARTITION_TABLE_SINGLE_APP": None,
                            "PARTITION_TABLE_CUSTOM_FILENAME": f'"{partitions}"',
                            "PARTITION_TABLE_FILENAME": f'"{partitions}"'} if v10 == "1" else {})}.items():
        pattern = re.compile(rf"^(# CONFIG_{name} is not set|CONFIG_{name}=.*)$", re.M)
        line = f"CONFIG_{name}={value}" if value else f"# CONFIG_{name} is not set"
        text = pattern.sub(line, text, count=1) if pattern.search(text) else text + line + "\n"
    open(path, "w").write(text)
    sys.exit(0)
settings = {
    # Dedicated encrypted key partition.
    "PARTITION_TABLE_CUSTOM_FILENAME": f'"{partitions}"',
    "PARTITION_TABLE_FILENAME": f'"{partitions}"',
    # No register or stack dump on a crash; reboot silently.
    "ESP_SYSTEM_PANIC_PRINT_REBOOT": None, "ESP_SYSTEM_PANIC_SILENT_REBOOT": "y",
    # Warnings and errors only, in the app and the bootloader.
    "LOG_DEFAULT_LEVEL_INFO": None, "LOG_DEFAULT_LEVEL_WARN": "y", "LOG_DEFAULT_LEVEL": "2",
    "LOG_MAXIMUM_LEVEL": "2",
    "BOOTLOADER_LOG_LEVEL_INFO": None, "BOOTLOADER_LOG_LEVEL_WARN": "y", "BOOTLOADER_LOG_LEVEL": "2",
}
# Product images: the partition table moves to 0xC000 so that the signed Secure Boot V2 + Flash
# Encryption bootloader (0xA000 bytes with its signature, 0xB000 with INFO logs) fits; every
# product mode uses the same layout.
if partitions.startswith("partitions_product"):
    settings["PARTITION_TABLE_OFFSET"] = "0xC000"
# TLS lab: where mbedTLS allocates (internal heap, PSRAM, or the secure pool in iris_tls_pool.c,
# whose arena is in internal RAM for pool and in PSRAM for pool_psram).
if alloc:
    for mode in ("INTERNAL", "EXTERNAL", "DEFAULT", "CUSTOM", "IRAM_8BIT"):
        settings[f"MBEDTLS_{mode}_MEM_ALLOC"] = None
    settings[{"internal": "MBEDTLS_INTERNAL_MEM_ALLOC", "psram": "MBEDTLS_EXTERNAL_MEM_ALLOC",
              "pool": "MBEDTLS_CUSTOM_MEM_ALLOC", "pool_psram": "MBEDTLS_CUSTOM_MEM_ALLOC"}[alloc]] = "y"
# TLS client hardening (every image that talks to the receivers; the demo keeps stock settings).
# The receivers present P-256 ECDSA certificates (gen_lab_secrets.py, team CA), so the device
# offers ECDHE-ECDSA only: no static-RSA, ECDHE-RSA or static-ECDH key exchange (no forward
# secrecy or an unused certificate type). Client only, no renegotiation, no session tickets
# (a ticket would keep a session secret between requests), and no curves below 256 bits or
# outside NIST P-256/P-384 and X25519. Stack protector on functions with arrays or address-taken
# locals (STRONG). 2026-12-03, HARDENING_20261203.md.
settings.update({
    "MBEDTLS_TLS_SERVER_AND_CLIENT": None, "MBEDTLS_TLS_SERVER_ONLY": None, "MBEDTLS_TLS_CLIENT_ONLY": "y",
    "MBEDTLS_TLS_SERVER": None,
    "MBEDTLS_KEY_EXCHANGE_RSA": None, "MBEDTLS_KEY_EXCHANGE_DHE_RSA": None, "MBEDTLS_KEY_EXCHANGE_ECDHE_RSA": None,
    "MBEDTLS_KEY_EXCHANGE_ECDH_ECDSA": None, "MBEDTLS_KEY_EXCHANGE_ECDH_RSA": None,
    "MBEDTLS_KEY_EXCHANGE_ELLIPTIC_CURVE": "y", "MBEDTLS_KEY_EXCHANGE_ECDHE_ECDSA": "y",
    "MBEDTLS_SSL_RENEGOTIATION": None, "MBEDTLS_CLIENT_SSL_SESSION_TICKETS": None,
    **{f"MBEDTLS_ECP_DP_{c}_ENABLED": None for c in ("SECP192R1", "SECP224R1", "SECP521R1", "SECP192K1",
                                                       "SECP224K1", "SECP256K1", "BP256R1", "BP384R1", "BP512R1")},
    "MBEDTLS_ECP_DP_SECP256R1_ENABLED": "y", "MBEDTLS_ECP_DP_SECP384R1_ENABLED": "y",
    "MBEDTLS_ECP_DP_CURVE25519_ENABLED": "y",
    "COMPILER_STACK_CHECK_MODE_NONE": None, "COMPILER_STACK_CHECK_MODE_STRONG": "y",
})
# Phase-2 rehearsal: Secure Boot V2 (RSA-3072) and Flash Encryption. product_virtual keeps every eFuse
# write in the efuse_em flash partition instead of the chip, and logs each write.
if build_mode in ("product_secure", "product_virtual"):
    settings.update({
        "SECURE_BOOT": "y", "SECURE_BOOT_V2_ENABLED": "y", "SECURE_SIGNED_APPS_RSA_SCHEME": "y",
        "SECURE_BOOT_BUILD_SIGNED_BINARIES": "y", "SECURE_BOOT_SIGNING_KEY": f'"{signing_key}"',
        "SECURE_FLASH_ENC_ENABLED": "y",
        "SECURE_FLASH_ENCRYPTION_MODE_DEVELOPMENT": "y" if fe_mode == "development" else None,
        "SECURE_FLASH_ENCRYPTION_MODE_RELEASE": "y" if fe_mode == "release" else None,
    })
    # Stated explicitly rather than left to defaults (PHASE2_REHEARSAL_20261202.md): NVS encryption
    # of the default nvs partition stays off. Wi-Fi uses RAM storage, so that partition holds PHY
    # calibration only; the keys live in iris_secrets with their own XTS key.
    settings["NVS_ENCRYPTION"] = None
    if fe_mode == "release":
        settings["SECURE_ENABLE_SECURE_ROM_DL_MODE"] = "y"
    if build_mode == "product_virtual":
        settings.update({"EFUSE_VIRTUAL": "y", "EFUSE_VIRTUAL_KEEP_IN_FLASH": "y", "EFUSE_VIRTUAL_LOG_ALL_WRITES": "y",
                         "BOOTLOADER_LOG_LEVEL_WARN": None, "BOOTLOADER_LOG_LEVEL_INFO": "y", "BOOTLOADER_LOG_LEVEL": "3"})
for name, value in settings.items():
    pattern = re.compile(rf"^(# CONFIG_{name} is not set|CONFIG_{name}=.*)$", re.M)
    line = f"CONFIG_{name}={value}" if value else f"# CONFIG_{name} is not set"
    if not pattern.search(text):
        text += line + "\n"   # append, "not set" too (an absent option may take another default)
        continue
    text = pattern.sub(line, text, count=1)
open(path, "w").write(text)
EOF
IDF_COMPONENT_MANAGER=0 idf.py -C "$fw" -B "$build" -D SDKCONFIG="$build/sdkconfig" "${flags[@]}" build

# Every non-demo image must carry the TLS hardening above (Kconfig may silently drop a value).
if [[ $mode != demo && $mode != virtual ]]; then
    header="$build/config/sdkconfig.h"
    for option in CONFIG_MBEDTLS_TLS_CLIENT_ONLY CONFIG_MBEDTLS_KEY_EXCHANGE_ECDHE_ECDSA CONFIG_COMPILER_STACK_CHECK_MODE_STRONG; do
        grep -q "^#define $option 1$" "$header" || { echo "REFUSED: $option missing in $header" >&2; exit 3; }
    done
    for option in CONFIG_MBEDTLS_TLS_SERVER CONFIG_MBEDTLS_KEY_EXCHANGE_RSA CONFIG_MBEDTLS_KEY_EXCHANGE_ECDHE_RSA \
                  CONFIG_MBEDTLS_KEY_EXCHANGE_ECDH_ECDSA CONFIG_MBEDTLS_SSL_RENEGOTIATION \
                  CONFIG_MBEDTLS_CLIENT_SSL_SESSION_TICKETS CONFIG_MBEDTLS_ECP_DP_SECP192R1_ENABLED \
                  CONFIG_MBEDTLS_ECP_DP_SECP256K1_ENABLED CONFIG_MBEDTLS_ECP_DP_BP256R1_ENABLED; do
        grep -q "^#define $option " "$header" && { echo "REFUSED: $option still set in $header" >&2; exit 3; }
    done
    echo "TLS_HARDENING_CHECK PASS mode=$mode: client only, ECDHE-ECDSA only, no renegotiation or tickets, curves P-256/P-384/X25519, stack protector strong"
fi

# The rehearsal images must carry the options they were asked for, in the app and in the
# bootloader. A virtual-eFuse image that is not really virtual would burn the chip on its first
# boot: refuse to leave such a build behind.
if [[ $mode == product_secure || $mode == product_virtual ]]; then
    required=(CONFIG_SECURE_BOOT CONFIG_SECURE_BOOT_V2_ENABLED CONFIG_SECURE_FLASH_ENC_ENABLED)
    [[ $mode == product_virtual ]] && required+=(CONFIG_EFUSE_VIRTUAL CONFIG_EFUSE_VIRTUAL_KEEP_IN_FLASH)
    for header in "$build/config/sdkconfig.h" "$build/bootloader/config/sdkconfig.h"; do
        for option in "${required[@]}"; do
            if ! grep -q "^#define $option 1$" "$header"; then
                rm -f "$build/bootloader/bootloader.bin"
                echo "REFUSED: $option missing in $header; bootloader.bin removed" >&2; exit 3
            fi
        done
    done
    # The serial request trigger is a rehearsal stand-in; a protected image must never carry it.
    # Checked in the linked app: an object that is compiled but not linked proves nothing.
    trigger=0
    grep -q "trigger_wait" "$build/iris_s3_b4_a_product.bin" && trigger=1
    if [[ ($mode == product_secure && $trigger == 1) || ($mode == product_virtual && $trigger == 0) ]]; then
        rm -f "$build/bootloader/bootloader.bin"
        echo "REFUSED: rehearsal serial trigger linked=$trigger in $mode; bootloader.bin removed" >&2; exit 3
    fi
    if [[ ${IRIS_QR_DEMO:-0} == 1 ]]; then
        for s in "simeye" "usb_sim" "source=usb" "pingr"; do
            if grep -q "$s" "$build/iris_s3_b4_a_product.bin"; then
                rm -f "$build/bootloader/bootloader.bin"
                echo "REFUSED: QR demo image still carries the rehearsal command '$s'; bootloader.bin removed" >&2; exit 3
            fi
        done
        echo "QR_DEMO_CHECK PASS: no USB commands, no test eye"
    fi
    echo "SECURITY_OPTION_CHECK PASS mode=$mode fe_mode=$fe_mode (app and bootloader): ${required[*]} test_trigger=$trigger"
fi
