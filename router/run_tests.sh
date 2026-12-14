#!/usr/bin/env bash
# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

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
