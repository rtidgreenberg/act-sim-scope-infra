#!/bin/bash
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LICENSE_DIR="${CONNEXT_SHARED_DIR:-/home/dgreenberg/rti_connext_dds-7.7.0}"
REPORT_OUT="${1:-/workspace/debug/test_reports/binary_wan_auto_keys_20261208.json}"

sg docker -c "docker run --rm --network none --ipc private \
  -v \"$REPO_ROOT\":/workspace \
  -v \"$LICENSE_DIR\":/shared:ro \
  -w /workspace \
  -e NDDSHOME=/opt/rti.com/rti_connext_dds-7.7.0 \
  -e RTI_LICENSE_FILE=/shared/rti_license.dat \
  -e RTI_MONITORING2_ENABLE=false \
  -e PYTHONPYCACHEPREFIX=/tmp/pycache \
  -e SPIKE_REPORT_PATH=\"$REPORT_OUT\" \
  connext:7.7.0 python3 /workspace/spikes/binary_wan_auto_keys/spike.py"
