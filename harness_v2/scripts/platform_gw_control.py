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

"""Customer-example Platform gateway orchestrator.

Demonstrates how a platform application uses the application-agnostic Connext ACT
GatewayControl RPC API to drive dynamic team and mission-state filtering:

Subscribes on the platform LAN domain to:
  - Team (TeamAssignment, delivered from C2 over High_State TRANSIENT_LOCAL)
  - PlatformMissionStatus (local mission state driving IDLE vs. Active Mission filters)
  - GwLinkStats (RouterLinkStats)
  - GwMeshStatus (RouterMeshStatus)
  - GwStatus (RouterStatus)
  - GwLinkThresholds (LinkDegradationThresholds)

Controls the local gateway via the RTI Connext Request-Reply API
(service_name="GatewayControl", GatewayControlRequest / GatewayControlReply).

Usage:
    python3 platform_gw_control.py --domain 30 --node Platform_30 \
        --router-name platform-30-control-platform
"""

import argparse
import os
import signal
import sys
import time
from pathlib import Path

import rti.connextdds as dds
import rti.rpc as rpc

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
TYPES_XML = REPO_ROOT / "harness_v2" / "datamodel" / "gen" / "ActTypes.xml"

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from gw_orchestrator_policy import (  # noqa: E402
    DEFAULT_POLICY_PATH,
    GatewayControlClient,
    MissionPolicy,
    PlatformMissionTracker,
)


def local_destination_ids(reader, node, current):
    for sample in reader.take():
        if not sample.info.valid or sample.data["target_node"] != node:
            continue
        current = {node}
        raw_teams = (
            sample.data.get("active_teams")
            if isinstance(sample.data, dict)
            else sample.data["active_teams"]
        )
        active_teams = list(raw_teams or [])
        if active_teams:
            current.update(str(name) for name in active_teams if name not in ("SHARED", "*"))
        else:
            for participant in sample.data["participants"]:
                if participant["name"] == "platform_wan":
                    names = participant["team_partition"] or participant["participant_partition"]
                    current.update(name for name in names if name != "SHARED" and name != "*")
    return current


def _sample_timestamp_ns(data) -> int:
    sent = int(data["sent_at_ns"] or 0)
    if sent > 0:
        return sent
    micros = int(data["timestamp"] or 0)
    return micros * 1000 if micros > 0 else 0


def get_types_xml():
    if not TYPES_XML.exists():
        sys.exit(f"Types XML not found at {TYPES_XML} — run: "
                 f"rtiddsgen -convertToXml -d harness_v2/datamodel/gen "
                 f"harness_v2/datamodel/ActTypes.idl")
    return TYPES_XML


def _qos_provider_for(types_xml):
    resolved = Path(types_xml).resolve()
    for entry in os.environ.get("NDDS_QOS_PROFILES", "").split(";"):
        entry = entry.strip()
        if entry and Path(entry).resolve() == resolved:
            return dds.QosProvider.default
    return dds.QosProvider(str(types_xml))


def main():
    parser = argparse.ArgumentParser(description="Platform gateway controller")
    parser.add_argument("--domain", type=int, required=True,
                        help="Platform LAN domain ID (e.g. 30)")
    parser.add_argument("--node", type=str, required=True,
                        help="Platform node name (e.g. Platform_30)")
    parser.add_argument("--router-name", type=str, default="",
                        help="Optional router name for logging")
    parser.add_argument("--always-on-reports", action="store_true",
                        help="accepted for launch compatibility")
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PATH,
                        help="Mission policy YAML path")
    args = parser.parse_args()

    policy = MissionPolicy.from_yaml(args.policy)
    tracker = PlatformMissionTracker(args.node, policy)

    types_xml = get_types_xml()
    print(f"[platform_gw_control] types: {types_xml}", flush=True)

    provider = _qos_provider_for(types_xml)
    qos_provider = dds.QosProvider.default
    participant = dds.DomainParticipant(
        args.domain,
        qos_provider.participant_qos_from_profile("ACT_QOS_LIB::lan_platform_participant"),
    )

    subscriber = dds.Subscriber(participant)
    team_reader = dds.DynamicData.DataReader(
        subscriber,
        dds.DynamicData.Topic(participant, "Team", provider.type("TeamAssignment")),
        qos_provider.datareader_qos_from_profile("ACT_QOS_LIB::lan_state"),
    )
    mission_reader = dds.DynamicData.DataReader(
        subscriber,
        dds.DynamicData.Topic(
            participant, "PlatformMissionStatus", provider.type("platform_mission_status")
        ),
        qos_provider.datareader_qos_from_profile("ACT_QOS_LIB::lan_status"),
    )
    gw_status_reader = dds.DynamicData.DataReader(
        subscriber,
        dds.DynamicData.Topic(participant, "GwStatus", provider.type("RouterStatus")),
        qos_provider.datareader_qos_from_profile("ACT_QOS_LIB::router_admin_status"),
    )
    mesh_reader = dds.DynamicData.DataReader(
        subscriber,
        dds.DynamicData.Topic(participant, "GwMeshStatus", provider.type("RouterMeshStatus")),
        qos_provider.datareader_qos_from_profile("ACT_QOS_LIB::router_mesh_status"),
    )
    link_stats_reader = dds.DynamicData.DataReader(
        subscriber,
        dds.DynamicData.Topic(participant, "GwLinkStats", provider.type("RouterLinkStats")),
        qos_provider.datareader_qos_from_profile("ACT_QOS_LIB::router_link_stats"),
    )
    thresholds_reader = dds.DynamicData.DataReader(
        subscriber,
        dds.DynamicData.Topic(participant, "GwLinkThresholds", provider.type("LinkDegradationThresholds")),
        qos_provider.datareader_qos_from_profile("ACT_QOS_LIB::lan_state"),
    )

    client = GatewayControlClient(participant, provider, args.node)

    tracked_teams = None
    tracked_subs = None
    last_gw_rev = 0
    next_retry_at = 0.0
    latest_mesh = None
    latest_link_stats = {}
    destination_ids = {args.node}

    def discover_rx_topics() -> bool:
        try:
            reply = client.get_available_topics()
            if reply is None or not bool(reply["accepted"]):
                return False
            rx_topics = [
                str(item["topic_name"])
                for item in reply["available_topics"]
                if str(item["direction"]) == "rx"
            ]
            tracker.set_available_rx_topics(rx_topics)
            return True
        except Exception as exc:
            print(f"[platform_gw_control] GW_GET_AVAILABLE_TOPICS failed: {exc}", flush=True)
            return False

    running = True

    def on_signal(_signum, _frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    waitset = dds.WaitSet()
    waitset += dds.ReadCondition(team_reader, dds.DataState.any_data)
    waitset += dds.ReadCondition(mission_reader, dds.DataState.any_data)
    waitset += dds.ReadCondition(gw_status_reader, dds.DataState.any_data)
    waitset += dds.ReadCondition(mesh_reader, dds.DataState.any_data)
    waitset += dds.ReadCondition(link_stats_reader, dds.DataState.any_data)
    waitset += dds.ReadCondition(thresholds_reader, dds.DataState.any_data)
    latest_thresholds = None

    print(f"[platform_gw_control] {args.node} domain={args.domain} "
          f"router={args.router_name} policy={args.policy}",
          flush=True)

    while running:
        try:
            waitset.dispatch(dds.Duration.from_milliseconds(500))
        except dds.TimeoutError:
            pass

        for sample in gw_status_reader.take():
            if not sample.info.valid or sample.data["target_node"] != args.node:
                continue
            rev = int(sample.data["state_revision"])
            if rev < last_gw_rev:
                tracked_teams = None
                tracked_subs = None
                next_retry_at = 0.0
            last_gw_rev = rev
            destination_ids = {args.node}
            for name in list(sample.data["active_teams"] or []):
                if name not in ("SHARED", "*"):
                    destination_ids.add(str(name))

        for sample in mesh_reader.take():
            if sample.info.valid:
                latest_mesh = sample.data

        for sample in link_stats_reader.take():
            if sample.info.valid:
                latest_link_stats[str(sample.data["peer_router"])] = sample.data

        for sample in thresholds_reader.take():
            if sample.info.valid:
                latest_thresholds = sample.data

        for sample in team_reader.take():
            if not sample.info.valid:
                continue
            if tracker.observe_team(
                str(sample.data["platform_node"] or ""),
                str(sample.data["team_name"] or ""),
            ):
                next_retry_at = 0.0

        for sample in mission_reader.take():
            if not sample.info.valid:
                continue
            data = sample.data
            source = str(data["source_node"] or data["source"] or "")
            if tracker.observe_mission_status(
                source=source,
                mission_phase=str(data["mission_phase"] or ""),
                timestamp=_sample_timestamp_ns(data),
                sequence=int(data["audit_sequence"] or 0),
            ):
                next_retry_at = 0.0

        now = time.monotonic()
        if tracker.available_rx_topics is None:
            if now >= next_retry_at and not discover_rx_topics():
                next_retry_at = now + 2.0
            continue

        if tracker.desired_teams is not None and tracker.desired_teams != tracked_teams and now >= next_retry_at:
            try:
                reply = client.set_teams(tracker.desired_teams)
                accepted = reply is not None and bool(reply["accepted"])
                rev = int(reply["state_revision"]) if reply is not None else 0
                message = str(reply["message"]) if reply is not None else "timeout"
                print(f"[platform_gw_control] GW_SET_TEAMS teams={tracker.desired_teams} "
                      f"accepted={accepted} rev={rev} msg='{message}'", flush=True)
                if accepted:
                    tracked_teams = list(tracker.desired_teams)
                else:
                    next_retry_at = now + 2.0
            except Exception as exc:
                print(f"[platform_gw_control] GW_SET_TEAMS failed (will retry): {exc}", flush=True)
                next_retry_at = now + 2.0

        desired_subs = tracker.desired_subscriptions()
        if desired_subs != tracked_subs and now >= next_retry_at:
            try:
                reply = client.set_subscriptions(desired_subs)
                accepted = reply is not None and bool(reply["accepted"])
                rev = int(reply["state_revision"]) if reply is not None else 0
                message = str(reply["message"]) if reply is not None else "timeout"
                print(f"[platform_gw_control] GW_SET_SUBSCRIPTIONS state={tracker.state} "
                      f"topics={desired_subs} accepted={accepted} rev={rev} msg='{message}'",
                      flush=True)
                if accepted:
                    tracked_subs = list(desired_subs)
                else:
                    next_retry_at = now + 2.0
            except Exception as exc:
                print(f"[platform_gw_control] GW_SET_SUBSCRIPTIONS failed (will retry): {exc}", flush=True)
                next_retry_at = now + 2.0

    print("[platform_gw_control] shutting down", flush=True)
    client.close()
    participant.close()


if __name__ == "__main__":
    main()
