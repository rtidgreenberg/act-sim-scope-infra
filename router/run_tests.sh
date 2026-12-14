#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="${1:-$SCRIPT_DIR/build}"

if [[ ! -d "$BUILD_DIR" ]]; then
    echo "[run_tests] build dir not found: $BUILD_DIR" >&2
    exit 1
fi

cd "$BUILD_DIR"
COUNT="$(ctest -N | awk '/Total Tests:/ {print $3}')"
if [[ -z "$COUNT" || "$COUNT" -eq 0 ]]; then
    echo "[run_tests] FAIL: 0 tests discovered in $BUILD_DIR" >&2
    exit 1
fi
echo "[run_tests] $BUILD_DIR: $COUNT test(s)"
exec ctest --output-on-failure
