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

"""Write the immutable route/topology expectation snapshot for the container baseline."""

import argparse
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as output:
        output.write(content)
        temporary_name = output.name
    os.replace(temporary_name, path)


def event_node_name(node):
    match = re.fullmatch(r"(control|platform)_(\d+)", node)
    if not match:
        raise ValueError(f"invalid baseline node identifier: {node}")
    return f"{match.group(1).title()}_{match.group(2)}"


def compile_expectations(manifest):
    nodes = manifest["nodes"]
    if len(nodes) != len(set(nodes)):
        raise ValueError("baseline topology contains duplicate node identifiers")
    control_ids = [node for node in nodes if node == "control_20"]
    platform_ids = [node for node in nodes if node.startswith("platform_")]
    if control_ids != ["control_20"] or not platform_ids:
        raise ValueError("baseline topology needs control_20 and at least one platform node")
    control_nodes = [event_node_name(node) for node in control_ids]
    platform_nodes = [event_node_name(node) for node in platform_ids]
    required_topics = manifest["topics"]
    expected_topics = {"Mission", "PlatformStatus"}
    if set(required_topics) != expected_topics:
        raise ValueError("baseline expectations support Mission and PlatformStatus only")
    shared_locations = manifest.get("shared_platform_locations", False)
    if not isinstance(shared_locations, bool):
        raise ValueError("shared_platform_locations must be a boolean")
    receive_policy = manifest.get("platform_receive_policy", "static")
    if receive_policy not in ("static", "mission"):
        raise ValueError("platform_receive_policy must be static or mission")
    if receive_policy == "mission" and shared_locations:
        raise ValueError("mission receive policy cannot declare unconditional shared locations")
    return {
        "schema_version": 1,
        "run_id": manifest["run_id"],
        "nodes": nodes,
        "topics": {
            "Mission": {
                "route": "control_command",
                "enabled": True,
                "source_nodes": control_nodes,
                "recipient_rule": {"kind": "sample_destination", "nodes": platform_nodes},
            },
            "PlatformStatus": {
                "route": "platform_init_status",
                "enabled": True,
                "source_nodes": platform_nodes,
                "recipient_rule": {
                    "kind": ("mission_navigation" if receive_policy == "mission" else
                             "fixed_nodes_except_source" if shared_locations else "fixed_nodes"),
                    "nodes": control_nodes + platform_nodes
                    if shared_locations or receive_policy == "mission" else control_nodes,
                },
            },
        },
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    arguments = parser.parse_args()
    manifest = json.loads(arguments.manifest.read_text(encoding="utf-8"))
    snapshot = compile_expectations(manifest)
    atomic_write(arguments.output, json.dumps(snapshot, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()