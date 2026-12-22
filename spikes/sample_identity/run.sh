#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
license="${CONNEXT_SHARED_DIR:-/home/dgreenberg/rti_connext_dds-7.7.0}"
test -r "$license/rti_license.dat"
docker image inspect connext:7.7.0 >/dev/null
docker run --rm --network none --ipc private --hostname localhost \
    -v "$root:/workspace:ro" -v "$license:/shared:ro" -w /workspace \
    -e RTI_LICENSE_FILE=/shared/rti_license.dat -e PYTHONDONTWRITEBYTECODE=1 \
    connext:7.7.0 bash -ec '
        cmake -S spikes/sample_identity -B /tmp/build
        cmake --build /tmp/build -j2
        python3 spikes/sample_identity/run.py /tmp/build/probe
    '
