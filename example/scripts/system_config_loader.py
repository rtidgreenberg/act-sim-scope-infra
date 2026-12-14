#!/usr/bin/env python3
# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Load and validate example/config/system_config.yaml and render gateway env vars.

Translates the single user-facing system_config.yaml into the environment variables
consumed by router/config/gateway.xml and rtiroutingservice without requiring C++
YAML dependencies or hand-editing XML.
"""

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Dict, Tuple

import yaml

DEFAULT_SYSTEM_CONFIG_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "system_config.yaml"
)

VALID_CHANNELS = {
    "High_Event",
    "Low_Event",
    "High_State",
    "Low_State",
    "High_Periodic",
    "Low_Periodic",
    "High_Auto",
    "Low_Auto",
    "Auto",
}

VALID_VERBOSITIES = {
    "SILENT",
    "EXCEPTION",
    "WARNING",
    "STATUS_LOCAL",
    "STATUS_REMOTE",
    "STATUS_ALL",
}

VALID_LOG_CATEGORIES = {
    "platform",
    "communication",
    "database",
    "entities",
    "api",
    "discovery",
    "security",
    "user",
    "all_categories",
}

VALID_PRINT_FORMATS = {
    "DEFAULT",
    "TIMESTAMPED",
    "VERBOSE",
    "VERBOSE_TIMESTAMPED",
    "DEBUG",
    "MINIMAL",
    "MAXIMAL",
}

RS_CLI_VERBOSITY = {
    "SILENT": "SILENT",
    "EXCEPTION": "ERROR",
    "WARNING": "WARN",
    "STATUS_LOCAL": "LOCAL",
    "STATUS_REMOTE": "REMOTE",
    "STATUS_ALL": "ALL",
}


def compute_flow_bucket(bandwidth_bps: int) -> Tuple[int, int, int]:
    """Compute (bytes_per_period, period_sec, period_nanosec) for >= 1024-byte token bucket."""
    if not isinstance(bandwidth_bps, int) or isinstance(bandwidth_bps, bool) or bandwidth_bps < 8000:
        raise ValueError(f"gateway.bandwidth_bps must be an integer >= 8000, got {bandwidth_bps!r}")
    bytes_per_sec = bandwidth_bps / 8.0
    if bytes_per_sec >= 102400.0:
        # 10 ms period (>= 1024 B per period)
        return int(round(bytes_per_sec * 0.01)), 0, 10_000_000
    # Scale period so bytes_per_period stays >= 1024 (Connext 7.7 minimum).
    period_ns = int(round((1024.0 / bytes_per_sec) * 1_000_000_000.0))
    return 1024, period_ns // 1_000_000_000, period_ns % 1_000_000_000


def load_system_config_env(path: Path = DEFAULT_SYSTEM_CONFIG_PATH) -> Dict[str, str]:
    """Validate system_config.yaml and return gateway XML / CLI environment variables."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping in {path}")

    gateway = raw.get("gateway") or {}
    if not isinstance(gateway, dict):
        raise ValueError("gateway section must be a mapping")
    bandwidth_bps = gateway.get("bandwidth_bps", 4_000_000)
    bytes_per_period, period_sec, period_ns = compute_flow_bucket(bandwidth_bps)

    topics_raw = raw.get("topics")
    if not isinstance(topics_raw, dict) or not topics_raw:
        raise ValueError("topics section must be a non-empty mapping")

    allow_topics = []
    channel_specs = []
    for topic_name, cfg in topics_raw.items():
        if not isinstance(topic_name, str) or not topic_name.strip():
            raise ValueError(f"Invalid topic name: {topic_name!r}")
        if any(c in topic_name for c in (",", "=", ":", " ")):
            raise ValueError(f"Topic name contains forbidden delimiter: {topic_name!r}")
        spec = cfg if cfg is not None else {}
        if not isinstance(spec, dict):
            raise ValueError(f"Topic {topic_name!r} config must be a mapping")
        channel = str(spec.get("channel", "Auto"))
        if channel not in VALID_CHANNELS:
            raise ValueError(
                f"Topic {topic_name!r} has invalid channel {channel!r}; "
                f"expected one of {sorted(VALID_CHANNELS)}"
            )
        min_sep = spec.get("min_separation_ms", 0)
        if not isinstance(min_sep, int) or isinstance(min_sep, bool) or min_sep < 0:
            raise ValueError(
                f"Topic {topic_name!r} min_separation_ms must be a non-negative integer, got {min_sep!r}"
            )
        if min_sep > 0 and channel in {"High_Event", "Low_Event"}:
            raise ValueError(
                f"Topic {topic_name!r} cannot set min_separation_ms on Event channel {channel!r}"
            )
        allow_topics.append(topic_name)
        if min_sep > 0:
            channel_specs.append(f"{topic_name}={channel}:{min_sep}")
        elif channel != "Auto":
            channel_specs.append(f"{topic_name}={channel}")

    logging_cfg = raw.get("logging") or {}
    if not isinstance(logging_cfg, dict):
        raise ValueError("logging section must be a mapping")

    svc_verb = str(logging_cfg.get("service_verbosity", "WARNING")).upper()
    dds_verb = str(logging_cfg.get("dds_verbosity", "EXCEPTION")).upper()
    if svc_verb not in VALID_VERBOSITIES:
        raise ValueError(f"Invalid logging.service_verbosity: {svc_verb!r}")
    if dds_verb not in VALID_VERBOSITIES:
        raise ValueError(f"Invalid logging.dds_verbosity: {dds_verb!r}")

    categories = logging_cfg.get("categories") or {"user": "STATUS_LOCAL"}
    if not isinstance(categories, dict):
        raise ValueError("logging.categories must be a mapping")
    cat_entries = []
    for cat, verb in categories.items():
        cat_s = str(cat).lower()
        verb_s = str(verb).upper()
        if cat_s not in VALID_LOG_CATEGORIES:
            raise ValueError(f"Invalid logging category: {cat!r}")
        if verb_s not in VALID_VERBOSITIES:
            raise ValueError(f"Invalid verbosity {verb!r} for category {cat!r}")
        cat_entries.append(f"{cat_s}={verb_s}")

    print_fmt = str(logging_cfg.get("print_format", "")).upper()
    if print_fmt and print_fmt not in VALID_PRINT_FORMATS:
        raise ValueError(f"Invalid logging.print_format: {print_fmt!r}")

    output_file = str(logging_cfg.get("output_file", "") or "")
    output_suffix = str(logging_cfg.get("output_file_suffix", ".log") or ".log")
    max_bytes = logging_cfg.get("max_bytes_per_file", 0)
    max_files = logging_cfg.get("max_files", 5)
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 0:
        raise ValueError(f"logging.max_bytes_per_file must be >= 0, got {max_bytes!r}")
    if not isinstance(max_files, int) or isinstance(max_files, bool) or max_files < 1:
        raise ValueError(f"logging.max_files must be >= 1, got {max_files!r}")

    return {
        "ACT_LAN_ALLOW_TOPICS": ",".join(allow_topics),
        "ACT_TOPIC_CHANNELS": ",".join(channel_specs),
        "RS_FLOW_BYTES_PER_PERIOD": str(bytes_per_period),
        "RS_FLOW_PERIOD_SEC": str(period_sec),
        "RS_FLOW_PERIOD_NANOSEC": str(period_ns),
        "ACT_LOG_SERVICE_VERBOSITY": RS_CLI_VERBOSITY[svc_verb],
        "ACT_LOG_DDS_VERBOSITY": dds_verb,
        "ACT_LOG_CATEGORIES": ",".join(cat_entries),
        "ACT_LOG_PRINT_FORMAT": print_fmt,
        "ACT_LOG_FILE": output_file,
        "ACT_LOG_FILE_SUFFIX": output_suffix,
        "ACT_LOG_MAX_BYTES": str(max_bytes),
        "ACT_LOG_MAX_FILES": str(max_files),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_SYSTEM_CONFIG_PATH,
        help="Path to system_config.yaml",
    )
    parser.add_argument(
        "--format",
        choices=("sh", "json"),
        default="sh",
        help="Output format (shell exports or JSON)",
    )
    args = parser.parse_args(argv)
    env_map = load_system_config_env(args.config)
    if args.format == "json":
        print(json.dumps(env_map, indent=2))
    else:
        for key, value in env_map.items():
            print(f"{key}={shlex.quote(value)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
