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

"""Capture router status and controller-journal DDS samples as JSON lines."""

import argparse
import json
import os
import signal
import sys
import time
import uuid
from pathlib import Path

os.environ.setdefault("NDDSHOME", "/opt/rti.com/rti_connext_dds-7.7.0")
os.environ.setdefault(
    "RTI_LICENSE_FILE", os.path.join(os.environ["NDDSHOME"], "rti_license.dat"))

import rti.connextdds as dds  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parents[3]
TYPES_XML = REPO_ROOT / "example" / "datamodel" / "gen" / "ActTypes.xml"
QOS_XML = REPO_ROOT / "example" / "qos" / "act_qos_profiles.xml"
DEFAULT_OUTPUT = REPO_ROOT / "debug" / "logs" / "journal" / "router_journal.jsonl"
TOPICS = (
    ("GwStatus", "RouterStatus", "router_admin_status"),
    ("GwLinkStats", "RouterLinkStats", "lan_status"),
)


def routing_snapshot(sample, node, run, observer, timestamp):
    if sample["target_router"] != node:
        return None

    def rule(item):
        return {"enabled": item["enabled"], "matched": item["lan_matched"],
                "channel": item["wan_channel"], "audience": item["audience_scope"].split(";")}

    tx = {p["topic_name"]: dict(rule(p), min_separation_ms=p["min_separation_ms"])
          for p in sample["publications"]}
    rx = {s["topic_name"]: dict(rule(s), sources=None if s["all_sources"] else s["source_nodes"])
          for s in sample["subscriptions"]}
    revision = int(sample["state_revision"])
    return {"event": "routing_snapshot", "run_id": run, "node": node, "source_node": node,
            "topic": "GwStatus", "sequence": revision, "sent_at_ns": timestamp,
            "routing": {"observer": observer, "revision": revision,
                        "session": int(sample["observer_health"]["session_id"]),
                        "aliases": sample["active_teams"], "tx": tx, "rx": rx}}


def observed_health(sample, node, run, timestamp, previous):
    summaries = [("sent", sample["observer_health"])]
    summaries.extend(("received", peer["health"]) for peer in sample["peers"])
    for kind, health in summaries:
        source, sequence = health["router"], int(health["heartbeat_seq"])
        stamp = int(health["send_timestamp"])
        identity = (int(health["session_id"]), sequence)
        if not source or not sequence or not stamp or previous.get(source) == identity:
            continue
        previous[source] = identity
        yield {"event": kind, "node": node, "run_id": run, "source_node": source,
               "source": source, "topic": "RouterHealth", "sequence": sequence,
               "sent_at_ns": stamp, "recorded_at_ns": timestamp, "sampled": True}


def _qos_provider():
    return dds.QosProvider(str(QOS_XML))


def journal_participant_qos(domain=20):
    profile = "lan_control_participant" if domain == 20 else "lan_platform_participant"
    return _qos_provider().participant_qos_from_profile("ACT_QOS_LIB::" + profile)


def reader_qos(profile):
    return _qos_provider().datareader_qos_from_profile("ACT_QOS_LIB::" + profile)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", type=int, default=20)
    parser.add_argument("--audit-run", help="Append local routing observations to sibling events.jsonl")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help=f"JSONL output path (default: {DEFAULT_OUTPUT})")
    parser.add_argument("--wait", type=float, default=2.0,
                        help="Seconds to wait for discovery before reading (default: 2)")
    parser.add_argument("--duration", type=float, default=0.0,
                        help="Seconds to capture; 0 means run until interrupted")
    parser.add_argument("--node-name", default="",
                        help="Logical node name to include in each envelope")
    parser.add_argument("--participant-name", default="",
                        help="DDS participant EntityName.name for discovery tools")
    parser.add_argument("--participant-role", default="act.journal_subscriber",
                        help="DDS participant EntityName.role_name for discovery tools")
    args = parser.parse_args()
    if args.audit_run and not args.node_name:
        parser.error("--audit-run requires --node-name")

    if not TYPES_XML.is_file():
        raise FileNotFoundError(f"DDS types XML not found: {TYPES_XML}")
    args.output.parent.mkdir(parents=True, exist_ok=True)

    provider = dds.QosProvider(str(TYPES_XML))
    participant_qos = journal_participant_qos(args.domain)
    if args.participant_name or args.participant_role:
        entity_name = participant_qos.participant_name
        if args.participant_name:
            entity_name.name = args.participant_name
        if args.participant_role:
            entity_name.role_name = args.participant_role
        participant_qos.participant_name = entity_name
    participant = dds.DomainParticipant(args.domain, participant_qos)
    subscriber = dds.Subscriber(participant)
    readers = []
    for topic_name, type_name, profile in TOPICS:
        dtype = provider.type(type_name)
        topic = dds.DynamicData.Topic(participant, topic_name, dtype)
        readers.append((topic_name, dds.DynamicData.DataReader(
            subscriber, topic, reader_qos(profile))))

    stop = False

    def request_stop(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    print(f"[router-journal] domain={args.domain}")
    print(f"[router-journal] output={args.output}")
    time.sleep(args.wait)
    started = time.monotonic()
    count = 0
    observer = uuid.uuid4().hex
    previous = {}
    with args.output.open("a", encoding="utf-8") as output:
        while not stop and (args.duration <= 0 or time.monotonic() - started < args.duration):
            received = False
            for topic_name, reader in readers:
                for data, info in reader.take():
                    if not info.valid:
                        continue
                    record = {
                        "received_at_unix_nanos": time.time_ns(),
                        "domain": args.domain,
                        "topic": topic_name,
                        "sample": json.loads(data.to_json()),
                    }
                    if args.node_name:
                        record["node"] = args.node_name
                    output.write(json.dumps(record, separators=(",", ":")) + "\n")
                    output.flush()
                    if args.audit_run and topic_name == "GwStatus":
                        sample = record["sample"]
                        stamp = record["received_at_unix_nanos"]
                        snapshot = routing_snapshot(sample, args.node_name, args.audit_run, observer, stamp)
                        if snapshot:
                            health = observed_health(sample, args.node_name, args.audit_run, stamp, previous)
                            with args.output.with_name("events.jsonl").open("ab", buffering=0) as events:
                                for event in (snapshot, *health):
                                    line = (json.dumps(event, separators=(",", ":")) + "\n").encode()
                                    if events.write(line) != len(line):
                                        raise OSError("short delivery observation write")
                    count += 1
                    received = True
            if not received:
                time.sleep(0.05)

    participant.close()
    print(f"[router-journal] captured={count}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
