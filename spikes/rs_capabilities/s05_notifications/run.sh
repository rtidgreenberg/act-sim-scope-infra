#!/bin/bash
set -eu
timeout 250 python3 -Bu bench.py 5
timeout 250 python3 -Bu listener.py
