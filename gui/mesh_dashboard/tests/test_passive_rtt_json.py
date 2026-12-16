# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Bridge JSON contracts without importing Connext or creating DDS entities."""

import ast
import json
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from example.receive_policy import ReceivePolicyHistory


class PassiveRttJsonTests(unittest.TestCase):
    def test_single_wan_health_and_direct_peer_delivery_audiences(self):
        path = Path(__file__).resolve().parents[1] / "server/c2_gw_control.py"
        source = ast.parse(path.read_text())
        bridge_class = next(node for node in source.body
                            if isinstance(node, ast.ClassDef) and node.name == "DdsBridge")
        bridge_class.body = [node for node in bridge_class.body
                             if isinstance(node, ast.FunctionDef) and node.name in
                             {"_expected_recipients", "_team_names_for_node",
                              "_receive_profile_for_node", "_receive_policy_at"}]
        namespace = {
            "EmaneControllerMixin": object,
            "FIXED_CONTROL_RECIPIENT_TOPICS": {"PlatformMissionStatus", "ContactReport"},
        }
        exec(compile(ast.Module(body=[bridge_class], type_ignores=[]), str(path), "exec"),
             namespace)
        bridge = namespace["DdsBridge"]()
        bridge.audit_policy_history = ReceivePolicyHistory()
        bridge.audit_policy_errors = set()
        nodes = ["Control_20", "Platform_30", "Platform_31", "Platform_32"]
        bridge._audit_nodes_for_run = lambda _: nodes
        bridge._health_discovery_is_global = lambda _: True
        event = {"topic": "RouterHealth", "source_node": "Platform_30", "run_id": "run"}
        self.assertEqual(bridge._expected_recipients(event),
                         ["Control_20", "Platform_31", "Platform_32"])
        bridge._health_discovery_is_global = lambda _: False
        self.assertEqual(bridge._expected_recipients(event), ["Control_20"])
        bridge.cache = {"observer": {"peers": [
            {"health": {"router": "Platform_30/router", "team_partition": ["Platform_30"]}},
            {"health": {"router": "Platform_31/router",
                        "team_partition": ["Platform_31", "Platform_30"]}},
            {"health": {"router": "Platform_32/router", "team_partition": ["Platform_32"]}},
        ]}}
        event["topic"] = "PlatformData"
        self.assertEqual(bridge._expected_recipients(event), ["Platform_31"])
        event["source_node"] = "Platform_31"
        self.assertEqual(bridge._expected_recipients(event), ["Platform_30"])
        event["source_node"] = "Platform_32"
        self.assertEqual(bridge._expected_recipients(event), [])
        bridge._platform_topic_expected = lambda *args: True
        peers = bridge.cache["observer"]["peers"]
        peers[0]["health"].update(receive_profile="Init", team_partition=["Platform_30", "TEAM_A"])
        peers[1]["health"].update(receive_profile="ActiveMission",
                                  team_partition=["Platform_31", "TEAM_A"])
        peers[2]["health"].update(receive_profile="ActiveMission",
                                  team_partition=["Platform_32", "TEAM_B"])
        event["sent_at_ns"] = 150
        for node, teams, profile in (
                ("Platform_30", ["TEAM_A"], "Init"),
                ("Platform_31", ["TEAM_A"], "ActiveMission"),
                ("Platform_32", ["TEAM_B"], "ActiveMission")):
            for timestamp, selected in ((1, "Init"), (100, profile)):
                bridge.audit_policy_history.add({
                    "run_id": "run", "node": node, "sent_at_ns": timestamp,
                    "receive_profile": selected, "teams": teams,
                })
        event["source_node"] = "Platform_30"
        for topic in ("PlatformMissionStatus", "ContactReport"):
            event["topic"] = topic
            self.assertEqual(bridge._expected_recipients(event), ["Control_20", "Platform_31"])
        event["topic"] = "PlatformStatus"
        self.assertEqual(bridge._expected_recipients(event),
                         ["Control_20", "Platform_31", "Platform_32"])
        event["topic"] = "PlatformData"
        self.assertEqual(bridge._expected_recipients(event), [])
        peers[1]["health"]["receive_profile"] = "Init"
        # Latest health must not rewrite earlier eligibility.
        event["topic"] = "PlatformMissionStatus"
        self.assertEqual(bridge._expected_recipients(event), ["Control_20", "Platform_31"])
        bridge.audit_policy_history.add({
            "run_id": "run", "node": "Platform_31", "sent_at_ns": 200,
            "receive_profile": "Init", "teams": ["TEAM_A"],
        })
        event["sent_at_ns"] = 250
        event["topic"] = "PlatformMissionStatus"
        self.assertEqual(bridge._expected_recipients(event), ["Control_20"])
        peers[1]["health"].update(receive_profile="ActiveMission", team_partition=["Platform_31"])
        bridge.audit_policy_history.add({
            "run_id": "run", "node": "Platform_31", "sent_at_ns": 300,
            "receive_profile": "ActiveMission", "teams": [],
        })
        event["sent_at_ns"] = 350
        self.assertEqual(bridge._expected_recipients(event), ["Control_20"])
        event["sent_at_ns"] = 150
        self.assertEqual(bridge._expected_recipients(event), ["Control_20", "Platform_31"])
        self.assertEqual(set(), bridge.audit_policy_errors)
        bridge.audit_policy_history = ReceivePolicyHistory()
        event["topic"] = "PlatformStatus"
        self.assertEqual(bridge._expected_recipients(event), ["Control_20"])
        self.assertEqual(2, len(bridge.audit_policy_errors))

    def test_poll_and_snapshots_preserve_session_ack_and_rtt_metadata(self):
        path = Path(__file__).resolve().parents[1] / "server/c2_gw_control.py"
        source = ast.parse(path.read_text())
        bridge_class = next(node for node in source.body
                            if isinstance(node, ast.ClassDef) and node.name == "DdsBridge")
        bridge_class.body = [node for node in bridge_class.body
                             if isinstance(node, ast.FunctionDef) and node.name in
                             {"_poll_loop", "snapshot", "link_stats_snapshot"}]
        clock = Mock(wraps=time)
        clock.monotonic.return_value = 100
        namespace = {"EmaneControllerMixin": object, "json": json, "time": clock, "uuid": uuid}
        exec(compile(ast.Module(body=[bridge_class], type_ignores=[]), str(path), "exec"),
             namespace)
        bridge = namespace["DdsBridge"]()
        session = (1 << 64) - 1
        ack = {"router": "Control_20/router", "presence": "PRESENCE_ALIVE",
               "last_seen_delta_ms": 700, "ack_session_id": session,
               "ack_heartbeat_seq": session - 1, "ack_age_at_send_us": 680_000}
        health = {"router": "Platform_30/router", "session_id": session - 2,
                  "heartbeat_seq": 42, "peers_seen": [ack]}
        stats = {"observer_router": "Control_20/router", "peer_router": health["router"],
                 "network": "wan", "rtt_valid": True, "rtt_count": 1,
                 "rtt_min_us": 45_000, "rtt_mean_us": 45_000, "rtt_max_us": 45_000,
                 "rtt_last_sample_age_ms": 250, "rtt_last_ack_age_us": 680_000}
        gw_status = {"target_node": "Control_20", "target_router": "router",
                     "state_revision": 1,
                     "observer_health": {}, "observer_health_age_ms": 0,
                     "observer_wan_writer_filters_age_ms": -1,
                     "peers": [{"health": health, "presence": "PRESENCE_ALIVE",
                                "last_seen_delta_ms": 1000}],
                     "link_stats": [stats]}

        def reader(payload=None):
            samples = [] if payload is None else [
                (SimpleNamespace(to_json=lambda: json.dumps(payload)),
                 SimpleNamespace(valid=True))]
            return SimpleNamespace(take=lambda: samples)

        bridge.reader = reader(gw_status)
        bridge.admin_ack_reader = reader()
        bridge.command_ack_reader = reader()
        bridge.diagnostics_reader = None
        bridge.scenario_reader = reader()
        bridge.platform_readers = [("init", "PlatformStatus", reader())]
        bridge.link_stats_reader = None
        bridge.cache_lock = threading.RLock()
        bridge.cache = {}
        bridge.mesh_updated_at = {}
        bridge.mesh_received_at = {}
        bridge.link_stats_cache = {}
        bridge.link_stats_received_at = {}
        bridge._stop = threading.Event()
        bridge._stop.wait = lambda _: bridge._stop.set()
        bridge.poll_interval = 0
        bridge._broadcast = Mock()
        bridge.mission_inventory_snapshot = lambda: {}
        bridge.poll_audit_events = Mock()
        bridge.poll_wire_events = lambda: False
        bridge.expire_mission_commands = Mock()
        bridge.reconcile_team_missions = Mock()
        bridge._poll_loop()

        expected_mesh = {
            "observer_node": "Control_20",
            "observer_router": "router",
            "state_revision": 1,
            "peers": gw_status["peers"],
            "observer_health": {},
            "observer_health_age_ms": 0,
            "observer_wan_writer_filters_age_ms": -1,
        }
        self.assertEqual(json.loads(json.dumps(bridge.snapshot())),
                         [{"data": expected_mesh, "telemetry_age_ms": 0}])
        self.assertEqual(bridge.snapshot()[0]["data"]["peers"][0]["health"]["peers_seen"][0], ack)
        snapshot = bridge.link_stats_snapshot()
        stats["telemetry_sample_id"] = snapshot["rows"][0]["telemetry_sample_id"]
        self.assertTrue(stats["telemetry_sample_id"])
        expected = {"rows": [dict(stats, telemetry_age_ms=0)]}
        self.assertEqual(json.loads(json.dumps(snapshot)), expected)
        payloads = [call.args[0] for call in bridge._broadcast.call_args_list]
        self.assertIn({"type": "mesh_status", "data": expected_mesh}, payloads)
        self.assertIn({"type": "link_stats", "data": expected}, payloads)
        clock.monotonic.return_value = 106
        for wall_time in (-1_000_000, 1_000_000):
            clock.time.return_value = wall_time
            aged = bridge.link_stats_snapshot()["rows"][0]
            self.assertEqual(aged["telemetry_age_ms"], 6000)
            self.assertEqual(bridge.snapshot()[0]["telemetry_age_ms"], 6000)
            self.assertEqual(aged["telemetry_sample_id"], stats["telemetry_sample_id"])
        self.assertNotIn("telemetry_age_ms", next(iter(bridge.link_stats_cache.values())))

        stats.update(rtt_valid=False, rtt_count=0, rtt_last_sample_age_ms=0,
                     rtt_last_ack_age_us=0)
        bridge.link_stats_cache = {("Control_20/router", health["router"], "wan"): stats}
        self.assertEqual(bridge.link_stats_snapshot()["rows"][0]["rtt_count"], 0)
        self.assertIs(bridge.link_stats_snapshot()["rows"][0]["rtt_valid"], False)
