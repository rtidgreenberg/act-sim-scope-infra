#!/bin/bash
set -eu
timeout 250 python3 -Bu bench.py 9
timeout 250 env BRIDGE=1 python3 -Bu bench.py 9
