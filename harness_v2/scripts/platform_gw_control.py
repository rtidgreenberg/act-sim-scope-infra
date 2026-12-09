#!/usr/bin/env python3
"""Platform gateway controller — reconciles desired team state & monitors local link/mesh health.

Subscribes on the platform LAN domain to:
  - Team (TeamAssignment, delivered from C2 over High_State TRANSIENT_LOCAL)
  - GwLinkStats (RouterLinkStats)
  - GwMeshStatus (RouterMeshStatus)
  - GwStatus (RouterStatus)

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

# GatewayControlOp ordinals (ActTypes.idl declaration order)
GW_SET_TEAMS = 0
GW_SET_SUBSCRIPTIONS = 1
GW_SET_TOPIC_PRIORITY = 2
GW_SET_REPORT_SELECTION = 3


def local_destination_ids(reader, node, current):
    for sample in reader.take():
        if not sample.info.valid or sample.data["target_node"] != node:
            continue
        current = {node}
        for participant in sample.data["participants"]:
            if participant["name"] == "platform_wan":
                names = participant["team_partition"] or participant["participant_partition"]
                current.update(name for name in names if name != "SHARED" and name != "*")
    return current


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
    args = parser.parse_args()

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

    request_type = provider.type("GatewayControlRequest")
    reply_type = provider.type("GatewayControlReply")
    requester = rpc.Requester(
        request_type=request_type,
        reply_type=reply_type,
        participant=participant,
        service_name="GatewayControl",
    )

    req_seq = 0
    desired_team = None
    tracked_team = None
    next_retry_at = 0.0
    latest_mesh = None
    latest_link_stats = {}
    destination_ids = {args.node}

    def send_control(operation, *, teams=None, topics=None, topic_name="", priority=""):
        nonlocal req_seq
        req_seq += 1
        req = dds.DynamicData(request_type)
        req["request_id"] = f"gw-ctrl-{args.node}-{req_seq}"
        req["target_node"] = args.node
        req["operation"] = operation
        if teams is not None:
            req["teams"] = list(teams)
        if topics is not None:
            req["topics"] = list(topics)
        if topic_name:
            req["topic_name"] = topic_name
        if priority:
            req["priority"] = priority
        requester.wait_for_service(dds.Duration.from_seconds(5))
        req_id = requester.send_request(req)
        replies = requester.receive_replies(
            dds.Duration.from_seconds(5), min_count=1, related_request_id=req_id)
        for sample in replies:
            if sample.info.valid:
                return bool(sample.data["accepted"]), str(sample.data["message"]), int(sample.data["state_revision"])
        return False, "timed out waiting for GatewayControlReply", 0

    running = True

    def on_signal(_signum, _frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    waitset = dds.WaitSet()
    waitset += dds.ReadCondition(team_reader, dds.DataState.any_data)
    waitset += dds.ReadCondition(gw_status_reader, dds.DataState.any_data)
    waitset += dds.ReadCondition(mesh_reader, dds.DataState.any_data)
    waitset += dds.ReadCondition(link_stats_reader, dds.DataState.any_data)
    waitset += dds.ReadCondition(thresholds_reader, dds.DataState.any_data)
    latest_thresholds = None

    print(f"[platform_gw_control] {args.node} domain={args.domain} "
          f"router={args.router_name} — subscribed to Team, GwMeshStatus, GwLinkStats, GwStatus",
          flush=True)

    while running:
        try:
            waitset.dispatch(dds.Duration.from_milliseconds(500))
        except dds.TimeoutError:
            pass

        destination_ids = local_destination_ids(gw_status_reader, args.node, destination_ids)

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
            if sample.data["platform_node"] != args.node:
                continue
            desired_team = str(sample.data["team_name"] or "")
            next_retry_at = 0.0

        now = time.monotonic()
        if desired_team is not None and desired_team != tracked_team and now >= next_retry_at:
            teams = [desired_team] if desired_team else []
            try:
                accepted, message, rev = send_control(GW_SET_TEAMS, teams=teams)
                print(f"[platform_gw_control] GW_SET_TEAMS teams={teams} "
                      f"accepted={accepted} rev={rev} msg='{message}'", flush=True)
                if accepted:
                    tracked_team = desired_team
                else:
                    next_retry_at = now + 2.0
            except Exception as exc:
                print(f"[platform_gw_control] GW_SET_TEAMS failed (will retry): {exc}", flush=True)
                next_retry_at = now + 2.0

    print("[platform_gw_control] shutting down", flush=True)
    requester.close()
    participant.close()


if __name__ == "__main__":
    main()
