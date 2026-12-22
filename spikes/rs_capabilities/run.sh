#!/bin/bash
# Host entry point. No host network, host IPC, checkout write mount or service reuse.
set -eu
cd "$(dirname "$0")"
work=$(mktemp -d)
echo "Run directory $work"
cp ../rs_event_wakeup/base.xml *.py *.xml *.cxx CMakeLists.txt s05*/{Watch.hpp,listener.py} s09*/{Pulse.cxx,adapter.py} "$work/"
for folder in s[0-9][0-9]_*; do
    cp "$folder/run.sh" "$work/${folder:0:3}.sh"
done
docker run --rm --network none --ipc private --user "$(id -u):$(id -g)" \
  -v "$work:/workspace" -w /workspace \
  -v /home/dgreenberg/rti_connext_dds-7.7.0/rti_license.dat:/shared/rti_license.dat:ro \
  -e RTI_LICENSE_FILE=/shared/rti_license.dat -e HOME=/tmp connext:7.7.0 \
  bash -ec 'cmake -S . -B build && cmake --build build -j2
    if [ "$#" -eq 0 ]; then set -- s{01..15}; fi
    for name in "$@"; do
      [[ "$name" =~ ^s[0-9]{2}$ ]] || exit 2
      echo "$name"
      bash "$name.sh" >"$name.jsonl"
      python3 check.py "$name.jsonl"
    done' bash "$@"
