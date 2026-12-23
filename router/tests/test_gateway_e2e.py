# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""End-to-end Routing Service test for libact_gateway_processor.so + gateway.xml."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_SO = ROOT / "router/build/libact_gateway_processor.so"
GATEWAY_XML = ROOT / "router/config/gateway.xml"
TYPES_XML = ROOT / "example/datamodel/gen/ActTypes.xml"
QOS_XML = ROOT / "example/qos/act_qos_profiles.xml"

SCRIPTS_DIR = ROOT / "example/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _routing_service_bin() -> str:
    nddshome = os.environ.get("NDDSHOME", "")
    candidate = Path(nddshome) / "bin/rtiroutingservice"
    return str(candidate) if candidate.is_file() else ""


def _can_run_live() -> bool:
    if not (PLUGIN_SO.is_file() and GATEWAY_XML.is_file() and _routing_service_bin()):
        return False
    try:
        import rti.connextdds  # noqa: F401
        import rti.rpc  # noqa: F401
        return True
    except ImportError:
        return False


@unittest.skipUnless(
    _can_run_live(),
    "Requires built libact_gateway_processor.so, rtiroutingservice, and rti.connextdds",
)
class GatewayProcessorE2ETests(unittest.TestCase):
    def test_auto_discover_forwarding_control_rpc_and_presence_stale(self):
        self._run_gateway("act_dest")

    def test_custom_destination_field(self):
        self._run_gateway("target_robot")

    def _run_gateway(self, field):
        import rti.connextdds as dds
        from gw_orchestrator_policy import GatewayControlClient

        # Domains <= 232 (isolated from live 20/30/200 and custom_router 101-199).
        ctrl_lan_domain = 21
        plat30_lan_domain = 22
        plat31_lan_domain = 24
        wan_domain = 23

        with tempfile.TemporaryDirectory(prefix="act-rs-e2e-") as tmpdir:
            tmp = Path(tmpdir)
            # A nondefault writer priority distinguishes native QoS from a lookup table.
            profiles = ET.parse(QOS_XML)
            priority = profiles.find(
                ".//qos_profile[@name='rs_six_topic_high_periodic']/datawriter_qos/publish_mode/priority"
            )
            self.assertIsNotNone(priority)
            priority.text = "517"
            profiles.write(tmp / "qos.xml", encoding="utf-8")
            base_env = {
                **os.environ,
                "NDDS_QOS_PROFILES": str(tmp / "qos.xml"),
                "TYPES_XML": str(TYPES_XML),
                "PLUGIN_LIB": str(PLUGIN_SO),
                "NODE_DEBUG_DIR": str(tmp),
                "ACT_RUN_ID": "audit-probe",
                "WAN_DOMAIN": str(wan_domain),
                "WAN_QOS_PROFILE": "ACT_QOS_LIB::rs_six_topic_participant_v6",
                "LAN_QOS_PROFILE": "ACT_QOS_LIB::lan_router_participant",
                "WAN_PEER_V6": "::1",
            }

            base_env.pop("DESTINATION_FIELD", None)
            if field != "act_dest":
                base_env["DESTINATION_FIELD"] = field

            def spawn_gateway(router_name: str, role: str, lan_domain: int):
                log_file = (tmp / f"{router_name}.log").open("w", encoding="utf-8")
                env = {
                    **base_env,
                    "ROLE": role,
                    "ROUTER_NAME": router_name,
                    "TEAMS": "SEARCH,SQUAD_1" if router_name == "Platform_30" else "",
                    "LAN_DOMAIN": str(lan_domain),
                    "HIGH_EVENT_TOPICS": "BurstControlCommand",
                    "HIGH_STATE_TOPICS": "LateJoinState,ContactReport,AuxContact",
                    "HIGH_PERIODIC_TOPICS": "Custom[ST]ensor*",
                    "PERIODIC_MIN_SEPARATION_MS": "0",
                }
                proc = subprocess.Popen(
                    [
                        _routing_service_bin(),
                        "-cfgFile",
                        f"{TYPES_XML};{GATEWAY_XML}",
                        "-cfgName",
                        "ACTGateway",
                        "-verbosity",
                        "LOCAL:ERROR",
                        "-logFormat",
                        "TIMESTAMPED",
                        "-logFile",
                        str(tmp / f"{router_name}.connext.log"),
                    ],
                    env=env,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    text=True,
                    start_new_session=True,
                )
                return proc, log_file

            def stop_gateway(proc: subprocess.Popen):
                if proc.poll() is not None:
                    return
                try:
                    os.killpg(proc.pid, signal.SIGINT)
                    proc.wait(timeout=8)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait(timeout=5)

            ctrl_proc, ctrl_log = spawn_gateway(
                "Control_20", "control", ctrl_lan_domain
            )
            plat30_proc, plat30_log = spawn_gateway(
                "Platform_30", "platform", plat30_lan_domain
            )
            plat31_proc, plat31_log = spawn_gateway(
                "Platform_31", "platform", plat31_lan_domain
            )

            qos_provider = dds.QosProvider(str(QOS_XML))
            types_provider = dds.QosProvider(str(TYPES_XML))
            lan_dp_qos = qos_provider.participant_qos_from_profile(
                "ACT_QOS_LIB::lan_router_participant"
            )
            ctrl_dp = None
            plat_dp = None
            ctrl_rpc = None
            plat_rpc = None
            try:
                ctrl_dp = dds.DomainParticipant(ctrl_lan_domain, lan_dp_qos)
                plat_dp = dds.DomainParticipant(plat30_lan_domain, lan_dp_qos)

                # Define an application struct NOT present in ActTypes.xml to prove
                # zero-schema TypeLookup + binary WanFrame tunneling.
                sensor_type = dds.StructType("CustomSensorSample")
                sensor_type.add_member(
                    dds.Member("sensor_id", dds.StringType(64), is_key=True)
                )
                sensor_type.add_member(dds.Member("reading", dds.Float64Type()))

                plat_topic = dds.DynamicData.Topic(
                    plat_dp, "CustomSensorTelemetry", sensor_type
                )
                ctrl_topic = dds.DynamicData.Topic(
                    ctrl_dp, "CustomSensorTelemetry", sensor_type
                )
                writer_qos = qos_provider.datawriter_qos_from_profile(
                    "ACT_QOS_LIB::lan_status"
                )
                reader_qos = qos_provider.datareader_qos_from_profile(
                    "ACT_QOS_LIB::lan_status"
                )
                plat_writer = dds.DynamicData.DataWriter(
                    dds.Publisher(plat_dp), plat_topic, writer_qos
                )
                ctrl_reader = dds.DynamicData.DataReader(
                    dds.Subscriber(ctrl_dp), ctrl_topic, reader_qos
                )

                gw_status_type = types_provider.type("RouterStatus")
                status_reader_qos = qos_provider.datareader_qos_from_profile(
                    "ACT_QOS_LIB::router_admin_status"
                )
                ctrl_status_reader = dds.DynamicData.DataReader(
                    dds.Subscriber(ctrl_dp),
                    dds.DynamicData.Topic(ctrl_dp, "GwStatus", gw_status_type),
                    status_reader_qos,
                )

                ctrl_rpc = GatewayControlClient(
                    ctrl_dp, types_provider, "Control_20", timeout_sec=5.0
                )
                plat_rpc = GatewayControlClient(
                    plat_dp, types_provider, "Platform_30", timeout_sec=5.0
                )

                # Wait for auto_topic_route to discover TX on Platform_30 & RX on Control_20
                # and forward samples across the 6-channel WAN.
                sample = dds.DynamicData(sensor_type)
                sample["sensor_id"] = "depth-1"
                sample["reading"] = 42.5
                received = None
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline and received is None:
                    self.assertIsNone(ctrl_proc.poll(), "Control gateway exited early")
                    self.assertIsNone(plat30_proc.poll(), "Platform_30 gateway exited early")
                    self.assertIsNone(plat31_proc.poll(), "Platform_31 gateway exited early")
                    plat_writer.write(sample)
                    for item in ctrl_reader.take():
                        if item.info.valid:
                            received = (
                                item.data["sensor_id"],
                                float(item.data["reading"]),
                            )
                            break
                    time.sleep(0.1)
                self.assertEqual(received, ("depth-1", 42.5))

                # A channel-only patch must not move a throttled reader onto Event.
                for rate, channel, accepted, expected in (
                    (125, "", True, 125),
                    (-2, "", False, 125),
                    (-1, "High_Event", False, 125),
                    (0, "", True, 0),
                ):
                    reply = plat_rpc.set_publications([dict(
                        topic_name="CustomSensorTelemetry", enabled=True,
                        min_separation_ms=rate, wan_channel=channel,
                    )])
                    self.assertIsNotNone(reply)
                    self.assertEqual(bool(reply["accepted"]), accepted, reply["message"])
                    policy = next(pub for pub in reply["publications"]
                                  if pub["topic_name"] == "CustomSensorTelemetry")
                    self.assertEqual(policy["wan_channel"], "High_Periodic")
                    self.assertEqual(policy["min_separation_ms"], expected)

                # Verify GW_SET_BANDWIDTH_BPS scales token-bucket period below 819.2 kbps.
                bw_reply = plat_rpc.set_bandwidth_bps(256000)
                self.assertIsNotNone(bw_reply)
                self.assertTrue(bool(bw_reply["accepted"]), bw_reply["message"])
                self.assertEqual(int(bw_reply["async_bandwidth_bps"]), 256000)

                # Verify a burst of 6 back-to-back reliable lan_event samples sharing
                # the same @key (like a 6-platform Mission dispatch from Control_20)
                # is NOT overwritten by lan_auto's reader/writer History QoS.
                cmd_type = dds.StructType("BurstControlCommand")
                cmd_type.add_member(
                    dds.Member("source", dds.StringType(64), is_key=True)
                )
                cmd_type.add_member(dds.Member("command_id", dds.StringType(64)))
                cmd_type.add_member(dds.Member(field, dds.StringType(64)))
                ctrl_cmd_topic = dds.DynamicData.Topic(
                    ctrl_dp, "BurstControlCommand", cmd_type
                )
                plat_cmd_topic = dds.DynamicData.Topic(
                    plat_dp, "BurstControlCommand", cmd_type
                )
                ctrl_cmd_writer = dds.DynamicData.DataWriter(
                    dds.Publisher(ctrl_dp),
                    ctrl_cmd_topic,
                    qos_provider.datawriter_qos_from_profile("ACT_QOS_LIB::lan_event"),
                )
                plat_cmd_reader = dds.DynamicData.DataReader(
                    dds.Subscriber(plat_dp),
                    plat_cmd_topic,
                    qos_provider.datareader_qos_from_profile("ACT_QOS_LIB::lan_event"),
                )
                # Warm up auto_topic_route discovery for BurstControlCommand.
                warmup = dds.DynamicData(cmd_type)
                warmup["source"] = "Control_20"
                warmup["command_id"] = "warmup"
                warmup[field] = "SQUAD_1"
                warmed = False
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline and not warmed:
                    ctrl_cmd_writer.write(warmup)
                    for item in plat_cmd_reader.take():
                        if item.info.valid and item.data["command_id"] == "warmup":
                            warmed = True
                            break
                    time.sleep(0.1)
                self.assertTrue(warmed, "BurstControlCommand warmup not forwarded")

                # Drain any leftover warmup samples, then write 6 same-key commands back-to-back.
                time.sleep(0.15)
                plat_cmd_reader.take()
                expected_ids = [f"batch-cmd-{i}" for i in range(1, 7)]
                for cid in expected_ids:
                    burst_sample = dds.DynamicData(cmd_type)
                    burst_sample["source"] = "Control_20"
                    burst_sample["command_id"] = cid
                    burst_sample[field] = "Platform_30"
                    ctrl_cmd_writer.write(burst_sample)

                received_ids = []
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline and len(received_ids) < len(expected_ids):
                    for item in plat_cmd_reader.take():
                        if item.info.valid:
                            cid = item.data["command_id"]
                            if cid.startswith("batch-cmd-") and cid not in received_ids:
                                received_ids.append(cid)
                    time.sleep(0.05)
                self.assertEqual(
                    received_ids,
                    expected_ids,
                    f"Same-key lan_event burst lost samples: got {received_ids}",
                )

                # An addressed subscription keeps the robot's own ID after a team update.
                reply = plat_rpc.set_teams(["TEAM_A"])
                self.assertIsNotNone(reply)
                self.assertTrue(reply["accepted"], reply["message"])
                self.assertEqual(list(reply["active_teams"]), ["TEAM_A"])
                deadline = time.monotonic() + 10.0
                selected = []
                while time.monotonic() < deadline and len(selected) < 2:
                    for destination in ("Platform_31", "", "TEAM_A", "Platform_30"):
                        warmup[field] = destination
                        warmup["command_id"] = destination
                        ctrl_cmd_writer.write(warmup)
                    time.sleep(0.2)
                    for item in plat_cmd_reader.take():
                        if item.info.valid:
                            target = item.data["command_id"]
                            self.assertIn(target, ("TEAM_A", "Platform_30"))
                            self.assertEqual(item.data[field], target)
                            if target not in selected:
                                selected.append(target)
                self.assertCountEqual(selected, ["TEAM_A", "Platform_30"])
                if field == "act_dest":
                    self.assertFalse((tmp / "events.jsonl").exists())
                    subprocess.run([
                        sys.executable, str(SCRIPTS_DIR / "monitors/router_journal_subscriber.py"),
                        "--domain", str(plat30_lan_domain), "--node-name", "Platform_30",
                        "--audit-run", "audit-probe", "--output", str(tmp / "journal.jsonl"),
                        "--wait", "0", "--duration", "3",
                    ], check=True, timeout=12)
                    observations = [json.loads(line) for line in (tmp / "events.jsonl").read_text().splitlines()]
                    routes = [e["routing"] for e in observations if e["event"] == "routing_snapshot"]
                    self.assertGreaterEqual(len(routes), 2)
                    self.assertEqual(routes[-1]["aliases"], ["TEAM_A"])
                    self.assertEqual(routes[-1]["rx"]["BurstControlCommand"]["audience"], ["addressed"])
                    self.assertTrue(any(e["event"] == "sent" and e["topic"] == "RouterHealth"
                                        for e in observations))
                reply = plat_rpc.set_teams([])
                self.assertIsNotNone(reply)
                self.assertTrue(reply["accepted"], reply["message"])
                self.assertEqual(list(reply["active_teams"]), [])

                # Verify dispose_instance lifecycle forwards across WAN using the
                # LAN DDS InstanceHandle key hash (WanFrame.instance_id) + RX handle cache.
                dispose_key = dds.DynamicData(cmd_type)
                dispose_key["source"] = "Control_20"
                handle = ctrl_cmd_writer.lookup_instance(dispose_key)
                self.assertNotEqual(handle, dds.InstanceHandle.nil)
                ctrl_cmd_writer.dispose_instance(handle)
                disposed_seen = False
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline and not disposed_seen:
                    for item in plat_cmd_reader.take():
                        if (
                            item.info.state.instance_state
                            == dds.InstanceState.NOT_ALIVE_DISPOSED
                        ):
                            disposed_seen = True
                            break
                    time.sleep(0.05)
                self.assertTrue(
                    disposed_seen,
                    "dispose_instance lifecycle did not forward across binary WanFrame",
                )

                # Verify TRANSIENT_LOCAL late-joiner replay on lan_auto <output> is capped
                # to writer_depth=1 (only latest state) even though history is KEEP_ALL.
                state_type = dds.StructType("LateJoinState")
                state_type.add_member(
                    dds.Member("key_id", dds.StringType(64), is_key=True)
                )
                state_type.add_member(dds.Member("version", dds.Int32Type()))
                ctrl_state_topic = dds.DynamicData.Topic(
                    ctrl_dp, "LateJoinState", state_type
                )
                plat_state_topic = dds.DynamicData.Topic(
                    plat_dp, "LateJoinState", state_type
                )
                ctrl_state_writer = dds.DynamicData.DataWriter(
                    dds.Publisher(ctrl_dp),
                    ctrl_state_topic,
                    qos_provider.datawriter_qos_from_profile("ACT_QOS_LIB::lan_state"),
                )
                plat_state_reader1 = dds.DynamicData.DataReader(
                    dds.Subscriber(plat_dp),
                    plat_state_topic,
                    qos_provider.datareader_qos_from_profile("ACT_QOS_LIB::lan_state"),
                )
                # Write versions 1, 2, 3 and wait for each to arrive on Platform_30
                # so lan_auto's RX writer holds all 3 in its KEEP_ALL history.
                for ver in (1, 2, 3):
                    st_sample = dds.DynamicData(state_type)
                    st_sample["key_id"] = "k1"
                    st_sample["version"] = ver
                    seen_ver = False
                    deadline = time.monotonic() + 15.0
                    while time.monotonic() < deadline and not seen_ver:
                        ctrl_state_writer.write(st_sample)
                        for item in plat_state_reader1.take():
                            if item.info.valid and int(item.data["version"]) == ver:
                                seen_ver = True
                                break
                        time.sleep(0.1)
                    self.assertTrue(seen_ver, f"LateJoinState v{ver} not forwarded")

                # Attach a late-joining TRANSIENT_LOCAL + KEEP_ALL reader on Platform_30;
                # with durability.writer_depth=1 it must receive ONLY v3, not v1/v2.
                late_qos = qos_provider.datareader_qos_from_profile("ACT_QOS_LIB::lan_state")
                late_qos.history.kind = dds.HistoryKind.KEEP_ALL
                plat_state_late = dds.DynamicData.DataReader(
                    dds.Subscriber(plat_dp), plat_state_topic, late_qos
                )
                replayed = []
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not replayed:
                    for item in plat_state_late.take():
                        if item.info.valid:
                            replayed.append(int(item.data["version"]))
                    time.sleep(0.1)
                time.sleep(0.3)
                for item in plat_state_late.take():
                    if item.info.valid:
                        replayed.append(int(item.data["version"]))
                self.assertEqual(
                    replayed,
                    [3],
                    f"Expected writer_depth=1 to replay only latest [3], got {replayed}",
                )

                # Two producers behind one gateway share a contact ID, not a LAN key.
                contact_type = types_provider.type("contact_report")
                tx_contacts = dds.DynamicData.Topic(plat_dp, "ContactReport", contact_type)
                rx_contacts = dds.DynamicData.Topic(ctrl_dp, "ContactReport", contact_type)
                contact_reader = dds.DynamicData.DataReader(
                    dds.Subscriber(ctrl_dp), rx_contacts,
                    qos_provider.datareader_qos_from_profile("ACT_QOS_LIB::lan_state"),
                )
                producers = {}
                for source in ("Platform_30/Radar", "Platform_30/Camera"):
                    writer = dds.DynamicData.DataWriter(
                        dds.Publisher(plat_dp), tx_contacts,
                        qos_provider.datawriter_qos_from_profile("ACT_QOS_LIB::lan_state"),
                    )
                    report = dds.DynamicData(contact_type)
                    report["source"] = source
                    report["contact_id"] = "123"
                    producers[source] = (writer, report)
                handles = {}
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline and len(handles) < len(producers):
                    for source, (writer, report) in producers.items():
                        if source not in handles:
                            writer.write(report)
                    time.sleep(0.1)
                    for item in contact_reader.take():
                        if item.info.valid:
                            self.assertEqual(item.data["contact_id"], "123")
                            self.assertIn(item.data["source"], producers)
                            handles[item.data["source"]] = item.info.instance_handle
                self.assertEqual(handles.keys(), producers.keys())
                self.assertNotEqual(handles["Platform_30/Radar"], handles["Platform_30/Camera"])

                if field == "act_dest":
                    radar, report = producers["Platform_30/Radar"]
                    camera, other = producers["Platform_30/Camera"]
                    # A sibling on the same WAN channel is drained before ContactReport.
                    # Its query must not consume Radar's key-only disposal.
                    aux_writer = dds.DynamicData.DataWriter(
                        dds.Publisher(plat_dp),
                        dds.DynamicData.Topic(plat_dp, "AuxContact", contact_type),
                        qos_provider.datawriter_qos_from_profile("ACT_QOS_LIB::lan_state"),
                    )
                    aux_reader = dds.DynamicData.DataReader(
                        dds.Subscriber(ctrl_dp),
                        dds.DynamicData.Topic(ctrl_dp, "AuxContact", contact_type),
                        qos_provider.datareader_qos_from_profile("ACT_QOS_LIB::lan_state"),
                    )
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        aux_writer.write(report)
                        time.sleep(0.1)
                        if any(item.info.valid for item in aux_reader.take()):
                            break
                    else:
                        self.fail("sibling State route did not forward")
                    radar.dispose_instance(radar.lookup_instance(report))
                    other["classification"] = "still-live"
                    camera.write(other)
                    radar_disposed = False
                    camera_alive = False
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline and not (radar_disposed and camera_alive):
                        for item in contact_reader.take():
                            if item.info.state.instance_state == dds.InstanceState.NOT_ALIVE_DISPOSED:
                                self.assertEqual(item.info.instance_handle, handles["Platform_30/Radar"])
                                radar_disposed = True
                            elif item.info.valid and item.data["classification"] == "still-live":
                                self.assertEqual(item.info.instance_handle, handles["Platform_30/Camera"])
                                camera_alive = True
                        time.sleep(0.05)
                    self.assertTrue(radar_disposed and camera_alive)
                    for item in aux_reader.take():
                        self.assertEqual(item.info.state.instance_state, dds.InstanceState.ALIVE)

                    # Back-to-back dispose/write may coalesce, but the last value must be live.
                    report["classification"] = "revived"
                    radar.write(report)
                    radar.dispose_instance(radar.lookup_instance(report))
                    report["classification"] = "latest"
                    radar.write(report)
                    revived = False
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline and not revived:
                        for item in contact_reader.take():
                            if item.info.valid and item.data["classification"] == "latest":
                                self.assertEqual(item.data["source"], "Platform_30/Radar")
                                self.assertEqual(item.info.state.instance_state, dds.InstanceState.ALIVE)
                                revived = True
                        time.sleep(0.05)
                    self.assertTrue(revived, "latest contact missing after rapid revival")

                    def wait_for_match(expected, rpc=ctrl_rpc, direction="subscriptions"):
                        deadline = time.monotonic() + 12
                        while time.monotonic() < deadline:
                            topics = rpc.get_topics()
                            self.assertIsNotNone(topics)
                            if any(s["topic_name"] == "CustomSensorTelemetry"
                                   and s["enabled"] and bool(s["lan_matched"]) == expected
                                   for s in topics[direction]):
                                return
                            time.sleep(0.1)
                        self.fail(f"{direction} LAN match did not become {expected}")

                    ctrl_reader.close()
                    wait_for_match(False)
                    sample["reading"] = 42.75
                    plat_writer.write(sample)
                    time.sleep(0.4)
                    ctrl_reader = dds.DynamicData.DataReader(
                        dds.Subscriber(ctrl_dp), ctrl_topic, reader_qos
                    )
                    wait_for_match(True)
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        if any(item.info.valid and item.data["reading"] == 42.75
                               for item in ctrl_reader.take()):
                            break
                        time.sleep(0.05)
                    else:
                        self.fail("sample sent without a matched LAN reader was not delivered on rematch")

                    def send_reading(value, timeout):
                        sample["reading"] = value
                        deadline = time.monotonic() + timeout
                        while time.monotonic() < deadline:
                            plat_writer.write(sample)
                            time.sleep(0.1)
                            if any(item.info.valid and item.data["reading"] == value
                                   for item in ctrl_reader.take()):
                                return True
                        return False

                    # A combined LAN route stops when either port disables.
                    # The hub must keep polling the surviving direction.
                    local_reader = dds.DynamicData.DataReader(
                        dds.Subscriber(plat_dp), plat_topic, reader_qos
                    )
                    wait_for_match(True, plat_rpc)
                    local_reader.close()
                    wait_for_match(False, plat_rpc)
                    wait_for_match(True, plat_rpc, "publications")
                    self.assertTrue(send_reading(42.875, 5), "TX lost after RX detached")

                    local_writer = dds.DynamicData.DataWriter(
                        dds.Publisher(ctrl_dp), ctrl_topic, writer_qos
                    )
                    wait_for_match(True, ctrl_rpc, "publications")
                    local_writer.close()
                    wait_for_match(False, ctrl_rpc, "publications")
                    wait_for_match(True)
                    self.assertTrue(send_reading(43.0, 10), "RX lost after TX detached")
                    for enabled in (False, True):
                        reply = ctrl_rpc.set_subscriptions([dict(
                            topic_name="CustomSensorTelemetry", enabled=enabled,
                            all_sources=True, source_nodes=[],
                        )], replace_all=False)
                        self.assertIsNotNone(reply)
                        self.assertTrue(reply["accepted"], reply["message"])
                        if not enabled:
                            self.assertFalse(send_reading(44.0, 1.5))
                        else:
                            self.assertTrue(send_reading(45.0, 10))

                    # Keep the State source gateway alive, drain the LAN reader,
                    # and require replay from the new receiving gateway without a write.
                    stop_gateway(plat30_proc)
                    plat30_log.close()
                    (tmp / "Platform_30.connext.log").rename(tmp / "before-restart.connext.log")
                    plat_state_reader1.take()
                    plat30_proc, plat30_log = spawn_gateway(
                        "Platform_30", "platform", plat30_lan_domain
                    )
                    replayed = []
                    deadline = time.monotonic() + 20
                    while time.monotonic() < deadline and not replayed:
                        self.assertIsNone(plat30_proc.poll())
                        for item in plat_state_reader1.take():
                            if item.info.valid:
                                replayed.append((item.data["key_id"], item.data["version"]))
                        time.sleep(0.1)
                    self.assertEqual(replayed, [("k1", 3)], "retained State after RX restart")

                # Verify GwStatus reports auto-discovered routes (`routes` + `n_routes > 0`),
                # both peers `PRESENCE_ALIVE`, and sender-side CFT observations.
                latest_status = None
                peers_alive = False
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    for st in ctrl_status_reader.take():
                        if st.info.valid:
                            latest_status = st.data
                    if latest_status is not None:
                        route_names = [
                            r["route_name"] for r in latest_status["routes"]
                        ]
                        peer_map = {
                            p["health.router"]: p for p in latest_status["peers"]
                        }
                        p30 = peer_map.get("Platform_30")
                        p31 = peer_map.get("Platform_31")
                        if (
                            "CustomSensorTelemetry.rx" in route_names
                            and int(latest_status["observer_wan_writer_filters_age_ms"]) >= 0
                            and p30 is not None
                            and p31 is not None
                            and int(p30["presence"]) == 0  # PRESENCE_ALIVE
                            and int(p31["presence"]) == 0  # PRESENCE_ALIVE
                            and int(p30["health.n_routes"]) >= 1
                        ):
                            peers_alive = True
                            break
                    plat_writer.write(sample)
                    time.sleep(0.2)
                self.assertTrue(
                    peers_alive,
                    "Control_20 never observed both Platform_30 and Platform_31 ALIVE",
                )
                self.assertEqual(
                    {p["name"]: p["domain"] for p in latest_status["participants"]},
                    {"lan": ctrl_lan_domain, "wan": wan_domain},
                )
                self.assertEqual(latest_status["target_node"], "Control_20")
                self.assertEqual(latest_status["target_router"], "Control_20")
                self.assertEqual(latest_status["observer_health.router"], "Control_20")
                self.assertRegex(latest_status["observer_health.config_hash"], r"^[0-9a-f]{64}$")
                telemetry = next(
                    route for route in latest_status["routes"]
                    if route["route_name"] == "CustomSensorTelemetry.rx"
                )
                self.assertEqual(telemetry["topic_status"][0]["wan_family"], "High_Periodic")
                self.assertEqual(telemetry["topic_status"][0]["publication_priority"], 517)

                # Abruptly SIGKILL both peers simultaneously (no graceful unregister;
                # WAN participant lease is 300 s) so both miss the 10 s High_Periodic
                # Deadline together, proving coalesced deadline misses transition
                # BOTH peers to PRESENCE_STALE.
                for proc in (plat30_proc, plat31_proc):
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)
                both_stale = False
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline and not both_stale:
                    for st in ctrl_status_reader.take():
                        if not st.info.valid:
                            continue
                        peer_states = {
                            p["health.router"]: int(p["presence"])
                            for p in st.data["peers"]
                        }
                        if (
                            peer_states.get("Platform_30") == 1
                            and peer_states.get("Platform_31") == 1
                        ):
                            both_stale = True
                            break
                    time.sleep(0.25)
                self.assertTrue(
                    both_stale,
                    "Control_20 did not transition both SIGKILLed peers to PRESENCE_STALE",
                )

                # Verify -logFile received Connext Routing Service logger output and
                # The wildcard allow-list also selects the High_Periodic channel.
                ctrl_topics = ctrl_rpc.get_topics()
                self.assertIsNotNone(ctrl_topics)
                rx_map = {
                    s["topic_name"]: s["wan_channel"]
                    for s in ctrl_topics["subscriptions"]
                }
                self.assertEqual(rx_map.get("CustomSensorTelemetry"), "High_Periodic")
            finally:
                for client in (ctrl_rpc, plat_rpc):
                    if client is not None:
                        client.close()
                for dp in (ctrl_dp, plat_dp):
                    if dp is not None:
                        dp.close()
                for proc, handle in (
                    (ctrl_proc, ctrl_log),
                    (plat30_proc, plat30_log),
                    (plat31_proc, plat31_log),
                ):
                    stop_gateway(proc)
                    handle.close()
            # After graceful SIGINT shutdown of Control_20, its Connext log file must
            # contain our startup milestone and High_Periodic auto-discovery line,
            # and Platform_30 must not log FlowController destroy ERRORs on set_bandwidth_bps.
            ctrl_connext_log = (tmp / "Control_20.connext.log").read_text(encoding="utf-8")
            plat30_connext_log = (tmp / "Platform_30.connext.log").read_text(encoding="utf-8")
            if field == "act_dest":
                plat30_connext_log += (tmp / "before-restart.connext.log").read_text(encoding="utf-8")
            self.assertNotIn("PRESParticipant_destroyFlowController", plat30_connext_log)
            self.assertNotIn("DDS_FlowController_destroyI", plat30_connext_log)
            self.assertIn("event=rs.gateway.started", ctrl_connext_log)
            self.assertIn("lan=Control_20/lan wan=Control_20", ctrl_connext_log)
            self.assertIn("channel=High_Periodic", ctrl_connext_log)


if __name__ == "__main__":
    unittest.main()
