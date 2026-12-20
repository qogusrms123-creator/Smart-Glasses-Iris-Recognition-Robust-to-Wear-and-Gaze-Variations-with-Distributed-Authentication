#!/usr/bin/env bash
# One-time setup of Espressif QEMU on an Apple-silicon Mac without arm64 Homebrew (set up on 2026-12-03).
#
#   bash glasses_s3/b4_a_esp32s3_firmware/virtual_board/setup_qemu_macos.sh
#
# Downloads (each checked against a SHA-256):
#   - Espressif QEMU 9.2.2 (esp_develop_9.2.2_20260417), github.com/espressif/qemu, 3.9 MB. The file ESP-IDF v5.5.5
#     lists as "macos" (x86_64-apple-darwin) actually contains an arm64 binary; that is the one checked here.
#   - libgpg-error 1.61 and libgcrypt 1.12.4 sources, gnupg.org (about 1.1 MB and 4.5 MB).
# QEMU links three Homebrew libraries under /opt/homebrew. This script puts arm64 replacements next to it:
#   - libgcrypt (built from source, libgpg-error linked in statically): QEMU's AES/SHA/RSA/HMAC models use it.
#   - libpixman: mini_pixman.c, the 15 functions QEMU calls; the screen is never shown (-display none).
#   - libSDL2: stubs that stop QEMU with a message if ever called (no window is opened).
# and rewrites QEMU's load paths to them (then re-signs it ad hoc). Nothing outside IRIS_IDF_CACHE changes.
#
# Linux or Windows: use the regular route instead,
#   python $IDF_PATH/tools/idf_tools.py install qemu-xtensa   (plus the libraries in ESP-IDF's QEMU guide)
# and point run_virtual_board.sh at that qemu-system-xtensa.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
codex="$(cd -- "$here/../.." && pwd)"
cache="${IRIS_IDF_CACHE:-$codex/../../.b4_a_build}"
tools="$cache/idf-tools/tools/qemu-xtensa"
version=esp_develop_9.2.2_20260417
qemu="$tools/$version/qemu/bin/qemu-system-xtensa"
lib="$tools/lib-arm64"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
[[ $(uname -sm) == "Darwin arm64" ]] || { echo "this script is for Apple-silicon macOS" >&2; exit 2; }

fetch() {   # url sha256 output
    curl -fsSL -o "$3" "$1"
    echo "$2  $3" | shasum -a 256 -c - >/dev/null || { echo "SHA-256 mismatch: $1" >&2; exit 3; }
}

if [[ ! -x $qemu.orig ]]; then
    mkdir -p "$tools/$version" "$cache/idf-tools/dist"
    archive="$cache/idf-tools/dist/qemu-xtensa-softmmu-${version}-x86_64-apple-darwin.tar.xz"
    [[ -f $archive ]] || fetch "https://github.com/espressif/qemu/releases/download/esp-develop-9.2.2-20260417/$(basename "$archive")" \
        ae8170fe46bcdfa54a7c0d7afcdb7a066711991be680f72ff7bbc6c4ae3ad88f "$archive"
    tar -xJf "$archive" -C "$tools/$version"
    file "$qemu" | grep -q arm64 || { echo "unexpected QEMU architecture: $(file "$qemu")" >&2; exit 3; }
    cp "$qemu" "$qemu.orig"
fi

mkdir -p "$lib"
if [[ ! -f $lib/libgcrypt.20.dylib ]]; then
    fetch https://gnupg.org/ftp/gcrypt/libgpg-error/libgpg-error-1.61.tar.bz2 \
        7a85413f2bc354f4f8aa832b718af122e48965e9e0eb9012ee659c13c6385c93 "$work/gpg-error.tar.bz2"
    fetch https://gnupg.org/ftp/gcrypt/libgcrypt/libgcrypt-1.12.4.tar.bz2 \
        d77f68f48879510e79a2f65977ccc68981781ea0923e5bdffac2a193ea3d660e "$work/gcrypt.tar.bz2"
    mkdir -p "$work/src" "$work/prefix"
    tar -xjf "$work/gpg-error.tar.bz2" -C "$work/src"; tar -xjf "$work/gcrypt.tar.bz2" -C "$work/src"
    (cd "$work/src/libgpg-error-1.61" && ./configure --prefix="$work/prefix" --enable-static --disable-shared \
        --disable-doc --disable-tests --disable-nls --with-pic >/dev/null && make -j8 >/dev/null && make install >/dev/null)
    # --disable-asm: the arm64 assembler files do not build with Apple clang 21 ("Unfinished frame").
    (cd "$work/src/libgcrypt-1.12.4" && ./configure --prefix="$work/prefix" --with-libgpg-error-prefix="$work/prefix" \
        --disable-doc --disable-static --disable-asm >/dev/null && make -j8 >/dev/null && make install >/dev/null)
    cp "$work/prefix/lib/libgcrypt.20.dylib" "$lib/"
fi

clang -O2 -Wall -dynamiclib -install_name /opt/homebrew/opt/pixman/lib/libpixman-1.0.dylib \
    -compatibility_version 1.0.0 -current_version 1.0.0 -o "$lib/libpixman-1.0.dylib" "$here/mini_pixman.c"
nm -u "$qemu.orig" | python3 -c '
import sys
names = [s.strip()[1:] for s in sys.stdin if s.strip().startswith("_SDL_")]
print("#include <stdio.h>\n#include <stdlib.h>")
print("static void stub(const char *n){fprintf(stderr, \"QEMU called SDL stub %s (no display in this setup)\\n\", n); abort();}")
for n in names: print(f"void {n}(void){{stub(\"{n}\");}}")' > "$work/sdl_stub.c"
clang -dynamiclib -install_name /opt/homebrew/opt/sdl2/lib/libSDL2-2.0.0.dylib -compatibility_version 3201.0.0 \
    -current_version 3201.10.0 -o "$lib/libSDL2-2.0.0.dylib" "$work/sdl_stub.c"

cp "$qemu.orig" "$qemu"
for pair in pixman/lib/libpixman-1.0.dylib libgcrypt/lib/libgcrypt.20.dylib sdl2/lib/libSDL2-2.0.0.dylib; do
    install_name_tool -change "/opt/homebrew/opt/$pair" "@executable_path/../../../lib-arm64/$(basename "$pair")" "$qemu" 2>/dev/null
done
codesign -f -s - "$qemu" 2>/dev/null
"$qemu" --version | head -1
"$qemu" -M help | grep -q esp32s3 && echo "QEMU ready: $qemu"
