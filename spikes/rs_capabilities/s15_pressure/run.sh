#!/bin/bash
set -eu
timeout 250 python3 -Bu bench.py 15
timeout 250 env KEEP=1 python3 -Bu bench.py 15
