#!/bin/bash
set -eu
timeout 250 python3 -Bu discovery.py 6
timeout 250 env EARLY=1 python3 -Bu discovery.py 6
