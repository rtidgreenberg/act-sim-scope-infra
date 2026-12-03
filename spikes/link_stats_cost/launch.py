"""Repeat the counterbalanced A/B without joining a host DDS domain."""

from datetime import datetime, timezone
import argparse
import os
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--platforms", type=int, choices=(2, 6), default=2)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    license_dir = Path(os.environ.get("CONNEXT_SHARED_DIR", "/home/dgreenberg/rti_connext_dds-7.7.0"))
    if not (license_dir / "rti_license.dat").is_file():
        raise FileNotFoundError("Set CONNEXT_SHARED_DIR to the license directory")
    results = root / "debug/test_reports" / datetime.now(timezone.utc).strftime("link_cost_%Y%m%dT%H%M%SZ")
    results.mkdir()
    print(f"RESULTS={results}", flush=True)
    with tempfile.TemporaryDirectory(prefix="link-cost.") as tmp:
        def run(variant, script, label, mounts=()):
            subprocess.run(["docker", "run", "--rm", "--hostname", "localhost",
                            "--network", "none", "--ipc", "private",
                            "--user", f"{os.getuid()}:{os.getgid()}",
                            "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1",
                            "-e", "RTI_LICENSE_FILE=/shared/rti_license.dat",
                            "-v", f"{license_dir}:/shared:ro", "-v", f"{root}:/workspace:ro",
                            "-v", f"{tmp}/{variant}:/work", "-v", f"{results}:/results",
                            *mounts, "-w", "/workspace", "connext:7.7.0", "python3",
                            f"spikes/link_stats_cost/{script}.py", label,
                            *([str(args.platforms)] if script == "trial" else [])], check=True)

        for variant in ("full", "selected"):
            (Path(tmp) / variant).mkdir()
            run(variant, "build", variant)
        for label in ("selected1", "full1", "full2", "selected2"):
            variant = label[:-1]
            run(variant, "trial", label, ["-v", f"{tmp}/{variant}/ActTypes.xml:"
                                          "/workspace/harness_v2/datamodel/gen/ActTypes.xml:ro"])


if __name__ == "__main__":
    main()
