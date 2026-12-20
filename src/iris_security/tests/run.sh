#!/usr/bin/env bash
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
temp="$(mktemp -d)"
trap 'rm -f -- "$temp/iris_security_test"; rmdir -- "$temp"' EXIT
libs=(-lm)
if [[ "$(uname -s)" != Darwin ]]; then libs+=(-lcrypto); fi
"${CC:-cc}" -std=c11 -Wall -Wextra -Werror -Wno-deprecated-declarations -O2 \
    -I"$here/include" -I"$here/../cancelable_fp32_bridge" -I"$here/../sparse_projection_c" \
    "$here"/core/*.c "$here"/tests/test_security.c \
    "$here/../cancelable_fp32_bridge/fp32_to_int8.c" "$here/../sparse_projection_c/sparse_projection.c" \
    "${libs[@]}" -o "$temp/iris_security_test"
"$temp/iris_security_test" "${1:-all}"
