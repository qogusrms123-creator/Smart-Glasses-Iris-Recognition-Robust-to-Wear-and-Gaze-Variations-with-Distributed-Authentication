#!/usr/bin/env bash
# Run the B4 demo firmware on a QEMU virtual ESP32-S3 (no real board needed).
#
#   bash glasses_s3/b4_a_esp32s3_firmware/virtual_board/run_virtual_board.sh            console in this terminal
#   bash glasses_s3/b4_a_esp32s3_firmware/virtual_board/run_virtual_board.sh --background   headless, log file only
#   bash glasses_s3/b4_a_esp32s3_firmware/virtual_board/run_virtual_board.sh --stop         stop a background board
#
# Build the image first (from the handoff root):   IRIS_MODEL=C bash glasses_s3/iris_security/full_lab/build_hardened.sh virtual
# Then the board answers on http://127.0.0.1:18080 (control: /status /capture /infer /virtual/frame) and
# http://127.0.0.1:18081/stream, the same API as the real board on 192.168.4.1:80/81:
#   python tools/live_app.py --model C --host 127.0.0.1:18080
#   python virtual_board/vboard_check.py            board shots replayed, compared with the real board
# Quit the foreground console with Ctrl-A then X.
#
# Environment: IRIS_V10=1 (the V10 client image, .build-virtual-<model>-v10), IRIS_MODEL=A|C|C2 (default C), IRIS_EDGE_SLACK (default 0; e.g. 0.20 runs the build made with the
# same variable, .build-virtual-c-edge0.20), VBOARD_PORT (default 18080; the stream uses the next port),
# IRIS_IDF_CACHE (default ../../.b4_a_build next to the handoff folder).
# Each start writes a fresh 8 MB flash image (empty NVS, as after flashing) into glasses_s3/.virtual_board_run/.
# What is and is not like the real board: virtual_board/README.md.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
codex="$(cd -- "$here/../.." && pwd)"
run="$codex/.virtual_board_run"
mode="${1:-foreground}"
if [[ $mode == --stop ]]; then
    if [[ -f $run/qemu.pid ]] && kill "$(cat "$run/qemu.pid")" 2>/dev/null; then echo "virtual board stopped"; else echo "no virtual board running"; fi
    rm -f "$run/qemu.pid"; exit 0
fi
model="${IRIS_MODEL:-C}"
case "$model" in A) suffix="" ;; C) suffix="-c" ;; C2) suffix="-c2" ;; *) echo "IRIS_MODEL must be A, C or C2" >&2; exit 2 ;; esac
slack="${IRIS_EDGE_SLACK:-0}"
build="$codex/.build-virtual$suffix"
[[ $slack != 0 ]] && build="$build-edge$slack"
[[ ${IRIS_V10:-0} == 1 ]] && build="$build-v10"     # V10 client image (build_hardened.sh virtual with IRIS_V10=1)
cache="${IRIS_IDF_CACHE:-$codex/../../.b4_a_build}"
qemu="$cache/idf-tools/tools/qemu-xtensa/esp_develop_9.2.2_20260417/qemu/bin/qemu-system-xtensa"
python="$cache/idf-tools/python_env/idf5.5_py3.12_env/bin/python"
port="${VBOARD_PORT:-18080}"
[[ -x $qemu ]] || { echo "QEMU not found: $qemu (see virtual_board/README.md, setup)" >&2; exit 2; }
for f in bootloader/bootloader.bin partition_table/partition-table.bin iris_s3_b4_a.bin; do
    [[ -f $build/$f ]] || { echo "missing $build/$f: run IRIS_MODEL=$model IRIS_EDGE_SLACK=$slack bash glasses_s3/iris_security/full_lab/build_hardened.sh virtual" >&2; exit 2; }
done
grep -q '^CONFIG_ETH_USE_OPENETH=y$' "$build/sdkconfig" || { echo "$build is not a virtual-board build" >&2; exit 2; }
if [[ -f $run/qemu.pid ]] && kill -0 "$(cat "$run/qemu.pid")" 2>/dev/null; then
    echo "a virtual board is already running (pid $(cat "$run/qemu.pid")); stop it with --stop" >&2; exit 2
fi
mkdir -p "$run"
images=(0x0 "$build/bootloader/bootloader.bin" 0x8000 "$build/partition_table/partition-table.bin"
        0x10000 "$build/iris_s3_b4_a.bin")
if [[ ${IRIS_V10:-0} == 1 ]]; then
    # V10 credentials: nvs_keys + encrypted iris_secrets from iris_security/provision/v10_kit.py (QEMU only).
    kit="${IRIS_V10_KIT:-$codex/.provision/v10-virtual}"
    [[ -f $kit/manifest.json && -f $kit/nvs_keys.bin && -f $kit/iris_secrets.bin ]] || {
        echo "missing V10 key partitions in $kit: run iris_security/provision/v10_kit.py" >&2; exit 2; }
    while read -r off file; do images+=("$off" "$kit/$file"); done < <("$python" -c '
import json, sys
m = json.load(open(sys.argv[1]))["partitions"]
want = {"nvs_keys": "0x7e0000", "iris_secrets": "0x7f0000"}   # partitions_virtual_v10.csv
for name, off in want.items():
    got = m[name]["offset"]
    if got != off: sys.exit(f"{name} at {got}, the V10 table has {off}")
    print(off, m[name]["file"])' "$kit/manifest.json")
    [[ ${#images[@]} == 10 ]] || { echo "V10 kit manifest does not match partitions_virtual_v10.csv" >&2; exit 2; }
fi
"$python" -m esptool --chip esp32s3 merge_bin --fill-flash-size 8MB -o "$run/flash.bin" \
    --flash_mode dio --flash_freq 80m --flash_size 8MB "${images[@]}" >/dev/null
# QEMU's default ESP32-S3 eFuses (chip revision 0.3, nothing burned), as idf.py qemu writes them.
PYTHONPATH="$cache/esp-idf-v5.5.5/tools" "$python" -c '
import sys
from idf_py_actions import qemu_ext
open(sys.argv[1], "wb").write(qemu_ext.QEMU_TARGETS["esp32s3"].default_efuse)' "$run/efuse.bin"
log="$run/serial_$(date +%Y%m%d_%H%M%S).log"
args=(-M esp32s3 -m 8M -display none
      -drive "file=$run/flash.bin,if=mtd,format=raw"
      -drive "file=$run/efuse.bin,if=none,format=raw,id=efuse"
      -global driver=nvram.esp32s3.efuse,property=drive,value=efuse
      -global driver=timer.esp32s3.timg,property=wdt_disable,value=true
      -global driver=ssi_psram,property=is_octal,value=true
      -nic "user,model=open_eth,hostfwd=tcp:127.0.0.1:$port-:80,hostfwd=tcp:127.0.0.1:$((port + 1))-:81")
[[ ${VBOARD_GDB:-0} == 1 ]] && args+=(-gdb tcp:127.0.0.1:1234)   # debugging: xtensa-esp32s3-elf-gdb, target remote :1234
echo "virtual board: model $model, edge slack $slack, $build"
echo "control http://127.0.0.1:$port  stream http://127.0.0.1:$((port + 1))/stream  log $log"
if [[ $mode == --background ]]; then
    "$qemu" "${args[@]}" -serial "file:$log" -monitor none -daemonize -pidfile "$run/qemu.pid"
    echo "running in the background (pid $(cat "$run/qemu.pid")); stop with --stop"
else
    exec "$qemu" "${args[@]}" -chardev "stdio,id=console,mux=on,signal=off,logfile=$log" \
        -serial chardev:console -mon chardev=console,mode=readline
fi
