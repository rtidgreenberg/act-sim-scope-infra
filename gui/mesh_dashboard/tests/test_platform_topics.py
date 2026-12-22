# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

import asyncio
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from gui.mesh_dashboard.server.platform_topics import FRESH_NS, ReportSamples
from example.receive_policy import ReceivePolicyHistory


NODE = "Platform_30"
DETAIL = "PlatformDetailStatus"


def policy(history, stamp, *, active=False, overrides=None):
    history.add(dict(node="Control_20", run_id="run", sent_at_ns=stamp,
                     receive_profile="PerPlatformMission", detail_sources=[NODE] if active else [],
                     report_topics=["PlatformStatus", "PlatformMissionStatus", DETAIL,
                                    "ContactReport"],
                     report_overrides=overrides or {}, observed_sources=[NODE]))


def rows(snapshot):
    return {row["name"]: row for row in snapshot["topics"]}


class InspectorTests(unittest.TestCase):
    def test_delivery_audit_uses_selection_at_send_not_current_selection(self):
        from example.scripts.delivery_audit_report import expected_receivers
        history = ReceivePolicyHistory()
        policy(history, 100)
        policy(history, 200, overrides={NODE: {DETAIL: True}})
        policy(history, 300, active=True, overrides={NODE: {DETAIL: False}})
        rule = {"enabled": True, "recipient_rule": {"kind": "fixed_nodes", "nodes": ["Control_20"]}}
        sent = dict(run_id="run", topic=DETAIL, source_node=NODE)
        for timestamp, recipients in ((150, []), (250, ["Control_20"]), (350, [])):
            self.assertEqual(expected_receivers(dict(sent, sent_at_ns=timestamp), rule, history), recipients)
        self.assertEqual(expected_receivers(dict(sent, sent_at_ns=250, source_node="Platform_31"),
                                            rule, history), [])

    def test_original_samples_must_postdate_enable_and_match_source_run(self):
        samples = ReportSamples()
        history = ReceivePolicyHistory()
        now = time.time_ns()
        policy(history, now - 60, active=True)
        records = history.records["run", "Control_20"]
        contact = dict(source=NODE, source_node=NODE, run_id="run", contact_id="17",
                       sent_at_ns=now - 50, classification="unknown")
        ack = dict(source=NODE, source_node=NODE, run_id="run", sent_at_ns=now - 55,
                   command_id="cmd-17", accepted=True)
        samples.record("run", "PlatformCommandAck", ack)
        samples.record("run", "ContactReport", contact)
        samples.record("run", "ContactReport", dict(contact, run_id="old", sent_at_ns=now))
        samples.record("run", "ContactReport", dict(contact, run_id="run", sent_at_ns=now - 55))
        first = rows(samples.snapshot("run", NODE, records))
        self.assertEqual(first["ContactReport"]["sample"], contact)
        self.assertIn(str(contact["sent_at_ns"]), first["ContactReport"]["sample_json"])
        self.assertFalse(first["PlatformMissionStatus"]["editable"])
        self.assertFalse(first["PlatformData"]["selected"])
        self.assertFalse(first["PlatformData"]["editable"])
        self.assertTrue(first["PlatformStatus"]["selected"])
        self.assertFalse(first["PlatformStatus"]["editable"])
        self.assertFalse(first["PlatformCommandAck"]["editable"])
        self.assertEqual(first["PlatformCommandAck"]["sample"], ack)
        self.assertTrue(first["PlatformCommandAck"]["sample_available"])
        for topic in ("RouterConfig", "RouterHealth"):
            self.assertTrue(first[topic]["selected"])
            self.assertFalse(first[topic]["sample_available"])
            self.assertIn("not published on the control LAN", first[topic]["reason"])
            self.assertIsNone(first[topic]["sample"])
        policy(history, now - 40)
        policy(history, now - 30, overrides={NODE: {"ContactReport": True}})
        result = samples.snapshot("run", NODE, records)
        self.assertEqual(result["mission_state"], "Idle")
        self.assertTrue(rows(result)["ContactReport"]["selected"])
        self.assertIsNone(rows(result)["ContactReport"]["sample"])
        samples.record("run", "ContactReport", dict(contact, sent_at_ns=now, contact_id="18"))
        self.assertEqual(rows(samples.snapshot("run", NODE, records))["ContactReport"]["sample"]["contact_id"], "18")
        with patch("time.time_ns", return_value=now + FRESH_NS + 1):
            self.assertIsNone(rows(samples.snapshot("run", NODE, records))["ContactReport"]["sample"])
        unknown = samples.snapshot("run", "Platform_31", records)
        self.assertIsNone(rows(unknown)["ContactReport"]["sample"])
        self.assertEqual(unknown["mission_state"], "Unknown")
        self.assertFalse(any(row["editable"] for row in unknown["topics"]))


class InspectorHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp.test_utils import TestClient, TestServer
        try:
            from gui.mesh_dashboard.server import c2_gw_control as module
        except ModuleNotFoundError as e:
            if e.name not in ("rti", "rti.connextdds"):
                raise
            self.skipTest("Connext is required to exercise the dashboard bridge")
        self.module = module
        b = self.bridge = module.DdsBridge.__new__(module.DdsBridge)
        b._init_traffic(["Control_20", NODE], "run")
        b.ws_clients = set()
        b.start_poll_thread = Mock()
        b.cache_lock = threading.Lock()
        b.report_changed = threading.Condition(b.cache_lock)
        b.cache = {"Control_20": {"observer_router": "control-router"}}
        b.mesh_received_at = {}
        b.delivery_config = {}
        b.report_samples = ReportSamples()
        b.control_request_type = None
        b.control_requester = Mock()
        b.control_lock = threading.Lock()
        b.audit_run_id = "run"
        b.audit_policy_record_errors = {}
        b.audit_policy_history = ReceivePolicyHistory()
        b._mission_audit_path = Mock()
        self.run_id = b._mission_audit_path.return_value.with_name.return_value.read_text
        self.run_id.return_value = "run"
        b._audit_nodes_for_run = lambda run: [NODE]
        self.now = time.time_ns()
        policy(b.audit_policy_history, self.now)
        schema = os.environ.get("ACT_REPORT_TEST_TYPES")
        if schema:
            self.types = module.dds.QosProvider(schema)
            b.control_request_type = self.types.type("GatewayControlRequest")
        else:
            patcher = patch.object(module.dds, "DynamicData", lambda _: {})
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(TestServer(module.build_app(b, module.DEFAULT_STATIC_DIR)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.url = "/api/platform_topics"
        self.body = dict(platform_node=NODE, mission_state="Idle", topic=DETAIL, enabled=True)

    @staticmethod
    def reply_sample(accepted=True, message=""):
        sample = Mock()
        sample.info.valid = True
        sample.data = {"accepted": accepted, "message": message}
        return sample

    async def test_application_scope_replays_lan_observations_and_real_receipts(self):
        b = self.bridge
        b.audit_sent, b.audit_received, b.audit_versions, b.audit_offsets = {}, {}, {}, {}
        b._audit_nodes_for_run = lambda run: ["Control_20", NODE, "Platform_31"]
        stamp = time.time_ns() - 3_000_000_000
        sent = dict(event="sent", source_node="Control_20", node="Control_20",
                    topic="Mission", sequence=7, run_id="run", sent_at_ns=stamp, destination="TEAM_A")
        events = [sent, dict(sent, event="received", node=NODE),
                  dict(sent, event="received", node="Platform_31")]
        rule = dict(enabled=True, matched=True, channel="High_Event", audience=["addressed"])
        for node in b._audit_nodes_for_run("run"):
            state = dict(observer=node, revision=1, aliases=["TEAM_A"] if node == NODE else [],
                         tx={"Mission": dict(rule, min_separation_ms=0)} if node == "Control_20" else {},
                         rx={"Mission": dict(rule, sources=None)} if node != "Control_20" else {})
            for offset in (-200_000_000, 200_000_000):
                events.append(dict(sent, event="routing_snapshot", topic="GwStatus", node=node,
                                   source_node=node, sent_at_ns=stamp + offset, routing=state))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.jsonl"
            path.write_text("".join(json.dumps(e) + "\n" for e in events))
            b._active_audit_event_paths = lambda: [path]
            self.assertTrue(b.poll_audit_events())
        response = await self.client.get("/api/delivery_stats?scope=application")
        self.assertEqual(response.status, 200)
        snapshot = await response.json()
        self.assertTrue(snapshot["coverage_complete"])
        self.assertEqual([(r["recipient"], r["received"]) for r in snapshot["rows"]], [(NODE, 1)])
        self.assertEqual([e["recipient"] for e in snapshot["unexpected"]], ["Platform_31"])

    async def test_restart_compares_effective_selections_without_legacy_audit(self):
        b = self.bridge
        b.audit_policy_history.records.clear()
        b.cache["Control_20"]["peers"] = [
            dict(presence="PRESENCE_ALIVE", health=dict(router=NODE, session_id=12))]
        b._live_c2_topics = Mock(return_value=[
            dict(topic_name=DETAIL, direction="rx", enabled=True, all_sources=False, source_nodes=[NODE])])
        manager = self.module.RestartExperiments(b, Path("/tmp"))
        session, _, selections = manager._evidence("run", NODE)
        self.assertEqual(session, 12)
        self.assertTrue(selections[DETAIL])
        b._live_c2_topics.return_value[0]["source_nodes"] = ["Platform_31"]
        self.assertFalse(manager._evidence("run", NODE)[2][DETAIL])

    async def test_observers_receive_restart_state_without_opening_platform_menu(self):
        manager = self.module.RestartExperiments
        owner_reply = asyncio.Future()

        async def owner(*_args):
            return await owner_reply

        async with self.client.ws_connect("/ws") as observer:
            seed = await observer.receive_json(timeout=3)
            self.assertEqual(seed["type"], "platform_restarts")
            self.assertEqual(seed["data"]["experiments"], [])
            with patch.object(manager, "_target", return_value=("run", "/unused", True)), \
                    patch.object(manager, "_evidence", return_value=(
                        "session", {"PlatformStatus": {"verification": "verified"}}, {})), \
                    patch("gui.mesh_dashboard.server.platform_restart.restart_stack", owner):
                reply = await self.client.post("/api/platform_restart", json={"platform_node": NODE})
                self.assertEqual(reply.status, 202, await reply.text())
                pending = (await observer.receive_json(timeout=3))["data"]
                self.assertGreater(pending["revision"], seed["data"]["revision"])
                self.assertEqual(pending["experiments"][0]["platform_node"], NODE)
                self.assertIsNone(pending["experiments"][0]["started_at_ms"])
                async with self.client.ws_connect("/ws") as reloaded:
                    self.assertEqual((await reloaded.receive_json(timeout=3))["data"], pending)
                    owner_reply.set_exception(RuntimeError("owner declined before stop"))
                    failed = (await reloaded.receive_json(timeout=3))["data"]
                    self.assertGreater(failed["revision"], pending["revision"])
                    self.assertEqual(failed["experiments"][0]["state"], "failed")
                    self.assertIsNone(failed["experiments"][0]["started_at_ms"])
                    current = await self.client.get("/api/platform_restarts")
                    self.assertEqual(await current.json(), failed)

    async def test_post_command_ack_and_authoritative_policy(self):
        b = self.bridge
        def accept(req):
            self.assertEqual(req["target_node"], "Control_20")
            subs_req = req["body.subscriptions"]
            self.assertFalse(subs_req["replace_all"])
            self.assertEqual(len(subs_req["subscriptions"]), 1)
            entry = subs_req["subscriptions"][0]
            self.assertEqual(entry["topic_name"], DETAIL)
            self.assertTrue(entry["enabled"])
            self.assertFalse(entry["all_sources"])
            self.assertEqual(entry["source_nodes"], [NODE])
            with b.report_changed:
                policy(b.audit_policy_history, self.now + 1, overrides={NODE: {DETAIL: True}})
                b.report_changed.notify_all()
            return "req-id-1"

        b.control_requester.send_request.side_effect = accept
        b.control_requester.receive_replies.return_value = [self.reply_sample(accepted=True)]
        response = await self.client.post(self.url, json=self.body)
        self.assertEqual(response.status, 200, await response.text())
        payload = await response.json()
        self.assertTrue(rows(payload)[DETAIL]["selected"])
        self.assertEqual(payload, await (await self.client.get(self.url, params={"platform_node": NODE})).json())

    async def test_dds_poll_updates_topic_get_without_delivery_requests(self):
        b = self.bridge
        read = lambda: self.client.get(self.url, params={"platform_node": NODE})
        self.assertFalse(rows(await (await read()).json())[DETAIL]["selected"])
        event = json.dumps(dict(event="receive_policy", run_id="run", node="Control_20",
                                topic="PlatformStatus", sequence=2, source_node="Control_20",
                                sent_at_ns=self.now + 1, receive_profile="PerPlatformMission",
                                detail_sources=[], observed_sources=[NODE], report_topics=["PlatformStatus", DETAIL],
                                report_overrides={NODE: {DETAIL: True}})) + "\n"
        log = Mock()
        log.stat.return_value.st_size = len(event)
        log.open.return_value = io.StringIO(event)
        b._active_audit_event_paths = lambda: [log]
        b.audit_offsets, b.audit_sent, b.audit_received = {}, {}, {}
        b.poll_wire_events = lambda: False
        b.expire_mission_commands = b.reconcile_team_missions = Mock()
        empty = Mock()
        empty.take.return_value = []
        b.reader = b.admin_ack_reader = b.command_ack_reader = b.diagnostics_reader = b.scenario_reader = empty
        b.platform_readers = []
        b._stop = threading.Event()
        b._stop.wait = lambda _: b._stop.set()
        b.poll_interval = 0
        b._poll_loop()
        self.assertTrue(rows(await (await read()).json())[DETAIL]["selected"])

    async def test_rejection_missing_ack_or_audit_never_succeeds(self):
        b = self.bridge
        for replies, status in (
                ([self.reply_sample(accepted=False, message="not accepted")], 409),
                ([], 503),
                ([self.reply_sample(accepted=True)], 503)):
            b.control_requester.send_request.return_value = "req-id"
            b.control_requester.receive_replies.return_value = replies
            with patch.object(self.module, "REPORT_COMMAND_TIMEOUT", 0.02):
                reply = await self.client.post(self.url, json=self.body)
            self.assertEqual(reply.status, status, await reply.text())
        b.control_requester.send_request.reset_mock()
        for changes, status in (({"topic": "PlatformStatus"}, 409), ({"topic": "PlatformData"}, 409),
                                ({"mission_state": "Mission"}, 409), ({"enabled": "true"}, 400)):
            self.assertEqual((await self.client.post(self.url, json=dict(self.body, **changes))).status, status)
        self.run_id.return_value = "other"
        self.assertEqual((await self.client.get(self.url, params={"platform_node": NODE})).status, 503)
        self.run_id.return_value = "run"
        b.audit_policy_history = ReceivePolicyHistory()
        self.assertEqual((await self.client.post(self.url, json=self.body)).status, 503)
        mutating_calls = [
            call for call in b.control_requester.send_request.call_args_list
            if "body.include_matched" not in call.args[0]
        ]
        self.assertEqual(mutating_calls, [])

    async def test_get_platform_topics_uses_live_gateway_topics(self):
        from types import SimpleNamespace
        b = self.bridge
        b.audit_policy_history = ReceivePolicyHistory()
        b.control_requester.send_request.side_effect = lambda req: "req-topics"
        b.control_requester.receive_replies.return_value = [
            SimpleNamespace(
                info=SimpleNamespace(valid=True),
                data={
                    "accepted": True,
                    "source_node": "Control_20",
                    "state_revision": 7,
                    "message": "topics listed",
                    "active_teams": [],
                    "async_bandwidth_bps": 4000000,
                    "publications": [],
                    "subscriptions": [
                        {"topic_name": "PlatformStatus", "enabled": True,
                         "wan_channel": "High_Periodic", "audience_scope": "control",
                         "lan_matched": True, "all_sources": True, "source_nodes": []},
                        {"topic_name": DETAIL, "enabled": True,
                         "wan_channel": "Low_Periodic", "audience_scope": "control",
                         "lan_matched": True, "all_sources": False, "source_nodes": [NODE]},
                    ],
                },
            )
        ]
        response = await self.client.get(self.url, params={"platform_node": NODE})
        self.assertEqual(response.status, 200, await response.text())
        payload = await response.json()
        by_name = {row["name"]: row for row in payload["topics"]}
        self.assertTrue(by_name[DETAIL]["selected"])
        self.assertEqual(by_name[DETAIL]["wan_channel"], "Low_Periodic")
        self.assertTrue(by_name[DETAIL]["lan_matched"])
