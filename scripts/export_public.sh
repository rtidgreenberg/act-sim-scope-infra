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

# Export a clean, sanitized public deliverable tree for rticommunity/rticonnextdds-usecases-act.
# Usage: bash scripts/export_public.sh /tmp/public-export-verify

set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 <target-directory>" >&2
    exit 2
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="$1"

rm -rf "$TARGET"
mkdir -p "$TARGET/docs/slides" "$TARGET/debug"

copy_tree() {
    local rel="$1"
    mkdir -p "$TARGET/$rel"
    tar -C "$REPO_ROOT/$rel" \
        --exclude='build' \
        --exclude='__pycache__' \
        --exclude='*.pyc' \
        --exclude='.pytest_cache' \
        --exclude='rti_license.dat' \
        -cf - . | tar -C "$TARGET/$rel" -xf -
}

copy_tree "router"
copy_tree "example"
copy_tree "gui/mesh_dashboard"
copy_tree "docker/connext-7.7"
cp "$REPO_ROOT/docs/external-delivery-verification.md" "$TARGET/docs/"

# Curated public slides: v2 ACT overview deck + assets only
cp "$REPO_ROOT/docs/slides/v2/connext-act-overview.md" "$TARGET/docs/slides/"
cp "$REPO_ROOT/docs/slides/v2/connext-act-overview.pdf" "$TARGET/docs/slides/"
cp "$REPO_ROOT/docs/slides/v2/connext-act-overview.pptx" "$TARGET/docs/slides/"
cp -R "$REPO_ROOT/docs/slides/v2/assets" "$TARGET/docs/slides/assets"

# Public root files
cp "$REPO_ROOT/scripts/public_templates/README.md" "$TARGET/README.md"
cp "$REPO_ROOT/scripts/public_templates/LICENSE" "$TARGET/LICENSE"
cp "$REPO_ROOT/scripts/public_templates/.gitignore" "$TARGET/.gitignore"
cp "$REPO_ROOT/pytest.ini" "$TARGET/pytest.ini"

# Automated sanitization & license header audit
python3 - "$TARGET" <<'PY'
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
if (root / "custom_router").exists():
    print("ERROR: archived router tests must not be included in the public deliverable.",
          file=sys.stderr)
    sys.exit(1)

required_tests = (
    "router/tests/test_gateway_e2e.py",
    "gui/mesh_dashboard/tests/test_mission_workflow.py",
)
missing_tests = [name for name in required_tests if not (root / name).is_file()]
if missing_tests:
    print("ERROR: production end-to-end tests are missing:", file=sys.stderr)
    for name in missing_tests:
        print(f"  - {name}", file=sys.stderr)
    sys.exit(1)

forbidden = [
    ("dgreenberg", re.compile(r"dgreenberg", re.I)),
    ("ssm-user", re.compile(r"ssm-user", re.I)),
    ("/home/rti/", re.compile(r"/home/rti/")),
    ("RTI-Brand-Guide", re.compile(r"RTI-Brand-Guide", re.I)),
    ("harness_v2", re.compile(r"\bharness_v2\b")),
    ("debug/scripts/", re.compile(r"debug/scripts/")),
    ("act-sim-scope-infra", re.compile(r"act-sim-scope-infra")),
]

leaks = []
missing_headers = []
binary_exts = {".pdf", ".pptx", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".so", ".a", ".o"}
header_skip_exts = {".json", ".geojson", ".md", ".svg", ".csv", ".txt", ".gitignore", ".dat", ""} | binary_exts

for path in sorted(root.rglob("*")):
    if not path.is_file():
        continue
    rel = path.relative_to(root)
    if any(part in rel.parts for part in ("vendor", "gen", "__pycache__", ".git", "fixtures")):
        continue
    if path.suffix.lower() not in binary_exts:
        text = path.read_text(errors="ignore")
        for label, pat in forbidden:
            if pat.search(text):
                leaks.append(f"{rel}: matched {label}")
        if rel.parts[0] in ("router", "example", "gui", "docker") and path.suffix.lower() not in header_skip_exts:
            if "Real-Time Innovations" not in text[:600]:
                missing_headers.append(str(rel))

if leaks:
    print("ERROR: Sanitization check failed:", file=sys.stderr)
    for item in leaks:
        print("  -", item, file=sys.stderr)
    sys.exit(1)

if missing_headers:
    print("ERROR: Missing RTI Connext license header:", file=sys.stderr)
    for item in missing_headers:
        print("  -", item, file=sys.stderr)
    sys.exit(1)

file_count = sum(1 for p in root.rglob("*") if p.is_file())
print(f"Exported {file_count} files to {root} — sanitization & license checks PASSED.")
PY
