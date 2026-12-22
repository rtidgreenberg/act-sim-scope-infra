#!/bin/bash
set -eu
timeout 250 python3 -Bu bench.py 13
timeout 250 env KEEP=1 python3 -Bu bench.py 13
timeout 250 env OVERLAY=1 python3 -Bu bench.py 13
