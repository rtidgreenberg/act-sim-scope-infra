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

"""Create a compact delivery-audit verdict from node-owned JSONL event logs."""

import argparse
import html
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from example.receive_policy import ReceivePolicyHistory
from example.routing_history import MAX_GAP_NS
from example.scripts.compile_delivery_expectations import event_node_name
from example.sims.delivery_audit import sample_key


def load_events(debug_root, run_id, nodes):
    events = []
    errors = []
    event_paths = [Path(debug_root) / f"{node}_debug/events.jsonl" for node in nodes]
    for path in event_paths:
        if not path.exists():
            errors.append(f"missing event log {path}")
            continue
        with path.open(encoding="utf-8") as event_file:
            for line_number, line in enumerate(event_file, 1):
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as error:
                    errors.append(f"invalid JSON in {path}:{line_number}: {error.msg}")
                    continue
                if event.get("run_id") == run_id:
                    required = {"event", "node", "topic", "source_node", "sequence"}
                    if event.get("topic") == "RouterHealth":
                        required.add("sent_at_ns")
                    missing = sorted(required - event.keys())
                    if missing:
                        errors.append(f"missing {', '.join(missing)} in {path}:{line_number}")
                    else:
                        events.append(event)
    return events, [path for path in event_paths if path.exists()], errors


def load_manifest(path, run_id):
    try:
        manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return {}, [f"invalid manifest {path}: {error}"]
    if manifest.get("run_id") != run_id:
        return {}, [f"manifest run_id does not match {run_id}"]
    topics = manifest.get("topics")
    nodes = manifest.get("nodes")
    if not isinstance(nodes, list) or not nodes or not all(isinstance(node, str) for node in nodes):
        return {}, ["manifest has no node list"]
    if not isinstance(topics, dict) or not topics:
        return {}, ["manifest has no topic requirements"]
    for topic, requirement in topics.items():
        if not isinstance(requirement, dict):
            return {}, [f"manifest topic {topic} is not an object"]
        if not isinstance(requirement.get("minimum_sent"), int):
            return {}, [f"manifest topic {topic} has no integer minimum_sent"]
        if not isinstance(requirement.get("completion_threshold_percent"), (int, float)):
            return {}, [f"manifest topic {topic} has no completion threshold"]
    observed = manifest.get("routing_snapshots", False)
    if not isinstance(observed, bool):
        return {}, ["manifest routing_snapshots must be a boolean"]
    return {"nodes": nodes, "topics": topics, "routing_snapshots": observed}, []


def load_expectations(path, manifest, run_id):
    try:
        snapshot = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return {}, [f"invalid expectations {path}: {error}"]
    if snapshot.get("run_id") != run_id:
        return {}, [f"expectations run_id does not match {run_id}"]
    if snapshot.get("nodes") != manifest.get("nodes"):
        return {}, ["expectations node list does not match manifest"]
    topics = snapshot.get("topics")
    if not isinstance(topics, dict) or set(topics) != set(manifest.get("topics", {})):
        return {}, ["expectations topics do not match manifest"]
    for topic, expectation in topics.items():
        if not isinstance(expectation, dict):
            return {}, [f"invalid expectation for topic {topic}"]
        rule = expectation.get("recipient_rule")
        if not isinstance(expectation.get("enabled"), bool) \
                or not isinstance(expectation.get("source_nodes"), list) \
                or not isinstance(rule, dict) \
                or rule.get("kind") not in {"fixed_nodes", "fixed_nodes_except_source",
                                            "sample_destination", "mission_navigation"} \
                or not isinstance(rule.get("nodes"), list):
            return {}, [f"invalid expectation for topic {topic}"]
    return topics, []


def expected_receivers(event, expectation, policies=None):
    if not expectation["enabled"]:
        return []
    rule = expectation["recipient_rule"]
    if rule["kind"] == "fixed_nodes":
        return [node for node in rule["nodes"] if node != "Control_20" or
                policies is None or policies.control_expects(event, node)]
    if rule["kind"] == "fixed_nodes_except_source":
        return [node for node in rule["nodes"] if node != event["source_node"]]
    if rule["kind"] == "mission_navigation":
        if policies is None:
            raise ValueError("mission navigation requires receive-policy audit history")
        return [
            node for node in rule["nodes"]
            if node == "Control_20" or node != event["source_node"]
            and policies.state_at(event.get("run_id"), node, event.get("sent_at_ns"))
            ["receive_profile"] == "ActiveMission"
        ]
    destination = event.get("destination")
    return [destination] if destination in rule["nodes"] else []


def analyze(events, event_paths, evidence_errors, manifest, expectations, run_id):
    requirements = manifest.get("topics", {})
    errors = list(evidence_errors)
    policies = ReceivePolicyHistory(manifest.get("routing_snapshots", False))
    routing = policies.routing
    for event in events:
        if event.get("event") == "routing_snapshot":
            try:
                routing.add(event)
            except (KeyError, TypeError, ValueError) as error:
                errors.append(f"invalid routing snapshot: {error}")
        if event.get("event") == "receive_policy":
            try:
                policies.add(event)
            except ValueError as error:
                errors.append(str(error))
    sends = [event for event in events if event.get("event") == "sent"
             and event.get("topic") in expectations]
    receives = [event for event in events if event.get("event") == "received"
                and event.get("topic") in expectations]
    received_keys = Counter(
        (*sample_key(event), event["node"])
        for event in receives)
    expected = []
    not_expected = []
    uncertain = set()
    conflicts = []
    nodes = []
    if routing.enabled:
        try:
            nodes = [event_node_name(node) for node in manifest.get("nodes", [])]
        except ValueError as error:
            errors.append(str(error))
    for sent in sends:
        expectation = expectations[sent["topic"]]
        if sent["source_node"] not in expectation["source_nodes"]:
            errors.append(f"unexpected source {sent['source_node']} for {sent['topic']}")
            continue
        try:
            if routing.enabled and sent["topic"] != "RouterHealth":
                receivers = routing.recipients(sent, nodes)
                rule = expectation["recipient_rule"]
                if not expectation["enabled"]:
                    required = set()
                elif rule["kind"] == "mission_navigation":
                    required = {"Control_20"}
                else:
                    required = set(expected_receivers(sent, expectation))
                dynamic = expectation["enabled"] and (
                    rule["kind"] == "mission_navigation" or
                    (rule["kind"] == "sample_destination" and sent.get("destination") not in nodes))
                if not required.issubset(receivers) or (not dynamic and required != set(receivers)):
                    conflicts.append({"topic": sent["topic"], "source_node": sent["source_node"],
                                      "sequence": sent["sequence"], "required": sorted(required),
                                      "configured": receivers})
            else:
                receivers = expected_receivers(sent, expectation, policies)
        except ValueError as error:
            errors.append(str(error))
            uncertain.add(sample_key(sent))
            continue
        if not receivers:
            not_expected.append({"topic": sent["topic"], "source_node": sent["source_node"],
                                 "sequence": sent["sequence"]})
        for receiver in receivers:
            expected.append((sent, receiver))

    missing = []
    duplicates = []
    for sent, receiver in expected:
        key = (*sample_key(sent), receiver)
        count = received_keys.pop(key, 0)
        if count == 0:
            missing.append({"topic": sent["topic"], "source_node": sent["source_node"],
                            "sequence": sent["sequence"], "receiver_node": receiver})
        elif count > 1:
            duplicates.append({"topic": sent["topic"], "source_node": sent["source_node"],
                               "sequence": sent["sequence"], "receiver_node": receiver,
                               "count": count})
    unexpected = [
        {"topic": topic, "source_node": source, "sequence": sequence,
         "receiver_node": receiver, "count": count}
        for (topic, source, sequence, stamp, receiver), count in sorted(received_keys.items())
        if (topic, source, sequence, stamp) not in uncertain
    ]
    topic_names = sorted(requirements)
    topics = {}
    for topic in topic_names:
        requirement = requirements[topic]
        topic_sends = [event for event in sends if event["topic"] == topic]
        topic_expected = [item for item in expected if item[0]["topic"] == topic]
        topic_missing = [item for item in missing if item["topic"] == topic]
        topic_duplicates = [item for item in duplicates if item["topic"] == topic]
        topic_unexpected = [item for item in unexpected if item["topic"] == topic]
        received_expected = len(topic_expected) - len(topic_missing)
        completion_percent = (100 * received_expected / len(topic_expected)) \
            if topic_expected else 0
        topic_verdict = "pass"
        if errors or len(topic_sends) < requirement["minimum_sent"]:
            topic_verdict = "inconclusive"
        elif topic_missing or topic_duplicates or topic_unexpected or any(c["topic"] == topic for c in conflicts) \
                or (topic_expected and completion_percent
                    < requirement["completion_threshold_percent"]):
            topic_verdict = "fail"
        topics[topic] = {
            "verdict": topic_verdict,
            "priority": requirement.get("priority", "unspecified"),
            "minimum_sent": requirement["minimum_sent"],
            "completion_threshold_percent": requirement["completion_threshold_percent"],
            "sent": len(topic_sends),
            "expected_deliveries": len(topic_expected),
            "received_expected_deliveries": received_expected,
            "missing": len(topic_missing),
            "duplicates": len(topic_duplicates),
            "unexpected": len(topic_unexpected),
            "completion_percent": completion_percent,
        }
    if not event_paths or errors:
        verdict = "inconclusive"
    elif any(topic["verdict"] == "fail" for topic in topics.values()):
        verdict = "fail"
    elif any(topic["verdict"] == "inconclusive" for topic in topics.values()):
        verdict = "inconclusive"
    else:
        verdict = "pass"
    return {
        "run_id": run_id,
        "verdict": verdict,
        "event_log_paths": [str(path) for path in event_paths],
        "evidence_errors": list(dict.fromkeys(errors)),
        "sent": len(sends),
        "expected_deliveries": len(expected),
        "received_expected_deliveries": len(expected) - len(missing),
        "missing": missing,
        "duplicates": duplicates,
        "unexpected": unexpected,
        "not_expected": not_expected,
        "configuration_conflicts": conflicts,
        "indeterminate": len(uncertain),
        "topics": topics,
        "completion_percent": (100 * (len(expected) - len(missing)) / len(expected))
        if expected else 0,
    }


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as output:
        output.write(content)
        temporary_name = output.name
    os.replace(temporary_name, path)


def render_html(report):
    rows = "".join(
        f"<tr><td>{html.escape(name)}</td><td>{html.escape(str(value))}</td></tr>"
        for name, value in (
            ("Verdict", report["verdict"]),
            ("Sent", report["sent"]),
            ("Expected deliveries", report["expected_deliveries"]),
            ("Received expected deliveries", report["received_expected_deliveries"]),
            ("Completion", f'{report["completion_percent"]:.1f}%'),
            ("Missing", len(report["missing"])),
            ("Unexpected", len(report["unexpected"])),
        ))
    detail = html.escape(json.dumps(report, indent=2, sort_keys=True))
    topic_rows = "".join(
        "<tr>" + "".join(
            f"<td>{html.escape(str(value))}</td>"
            for value in (topic, summary["verdict"], summary["sent"],
                          summary["expected_deliveries"],
                          summary["received_expected_deliveries"],
                          summary["priority"], f'{summary["completion_percent"]:.1f}%')) + "</tr>"
        for topic, summary in report["topics"].items())
    return ("<!doctype html><html><head><meta charset=\"utf-8\"><title>Delivery audit</title>"
            "</head><body><h1>Delivery audit</h1><table>" + rows +
            "</table><h2>Topic Completion</h2><table><tr><th>Topic</th><th>Verdict</th>"
            "<th>Sent</th><th>Expected</th><th>Received</th><th>Priority</th><th>Completion</th></tr>" +
            topic_rows + "</table><h2>Details</h2><pre>" + detail + "</pre></body></html>\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--debug-root", default="debug")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--test-id", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--expectations", required=True)
    arguments = parser.parse_args()
    manifest, manifest_errors = load_manifest(arguments.manifest, arguments.run_id)
    expectations, expectation_errors = load_expectations(arguments.expectations, manifest,
                                                          arguments.run_id)
    cutoff = time.time_ns()
    if manifest.get("routing_snapshots"):
        # Allow the observers to close the final interval while producers continue.
        time.sleep(MAX_GAP_NS / 1_000_000_000)
    events, paths, evidence_errors = load_events(arguments.debug_root, arguments.run_id,
                                                 manifest.get("nodes", []))
    if manifest.get("routing_snapshots"):
        eligible = []
        for event in events:
            if type(event.get("sent_at_ns")) is not int:
                evidence_errors.append(f"invalid send timestamp for {event['node']}")
            elif event["event"] == "routing_snapshot" or event["sent_at_ns"] <= cutoff:
                eligible.append(event)
        events = eligible
    report = analyze(events, paths, evidence_errors + manifest_errors + expectation_errors,
                     manifest, expectations,
                     arguments.run_id)
    report["test_id"] = arguments.test_id
    report_root = Path(arguments.debug_root) / "test_reports"
    atomic_write(report_root / f"{arguments.test_id}.json",
                 json.dumps(report, indent=2, sort_keys=True) + "\n")
    atomic_write(report_root / f"{arguments.test_id}.html", render_html(report))
    print(f"delivery audit: {report['verdict']} ({report['received_expected_deliveries']}/"
          f"{report['expected_deliveries']} expected deliveries)")
    return 0 if report["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())