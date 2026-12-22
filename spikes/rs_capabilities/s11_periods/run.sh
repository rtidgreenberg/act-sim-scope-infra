#!/bin/bash
set -eu
timeout 250 python3 -Bu bench.py 11
timeout 250 env KEEP=1 python3 -Bu bench.py 11
timeout 250 env HISTORY=1 python3 -Bu bench.py 11
timeout 250 env HISTORY=1 KEEP=1 python3 -Bu bench.py 11
timeout 250 env OVERLAY=1 HISTORY=1 python3 -Bu bench.py 11
