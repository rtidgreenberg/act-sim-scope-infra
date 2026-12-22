# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

import threading
import time
import unittest
from unittest.mock import patch

from gui.mesh_dashboard.server.platform_topics import ReportSamples
from gui.mesh_dashboard.server.topic_verification import verify_topics
from example.receive_policy import ReceivePolicyHistory


NOW = 1_800_000_000_000_000_000
C2 = "Control_20/c2-router"
STATUS, DETAIL, POWER = "PlatformStatus", "PlatformDetailStatus", "PlatformPowerStatus"
A, B = "Platform_30", "Platform_31"
SQL = ("source_id <> %0 AND (((original_topic = 'PlatformStatus' OR "
       "(original_topic = 'PlatformDetailStatus' AND (source_id = %2)) OR "
       "(original_topic = 'PlatformPowerStatus' AND (source_id = %1 OR source_id = %2))) "
       "AND ((audience.control = TRUE))))")


def observation(node):
    reader = dict(peer_router=C2, reader_id="reader", has_filter=True, last_error="",
                  expression=SQL, parameters=["'Control_20'", "'Platform_31'", "'Platform_30'"])
    writer = dict(topic_name="High_Periodic", poll_ok=True, truncated=False, last_error="",
                  observed_at_ns=NOW-1, matched_readers=1, reader_filters=[reader])
    peer = dict(presence="PRESENCE_ALIVE", health_age_ms=100, wan_writer_filters_age_ms=200,
                health=dict(router=node + "/p-router", role="platform", wan_writer_filters=[writer]))
    return peer, writer, reader


class WriterVerificationTests(unittest.TestCase):
    def setUp(self):
        self.a, self.writer, self.reader = observation(A)
        self.b, _, _ = observation(B)
        self.mesh = dict(observer_node="Control_20", observer_router="c2-router", observer_health_age_ms=100,
                         observer_health=dict(role="control", router=C2), peers=[self.a, self.b])
        self.delivery = dict(available=True, topics={
            name: [dict(role="control", enabled=True, endpoint="reader", family="High_Periodic")]
            for name in (STATUS, DETAIL, POWER)})

    def rows(self, node=A, age=50, since=NOW-5, state="Idle"):
        snapshot = dict(platform_node=node, mission_state=state, topics=[
            dict(name=topic, selected=True, editable=(topic != STATUS)) for topic in (STATUS, DETAIL, POWER)])
        verify_topics(snapshot, self.mesh, age, self.delivery, since, NOW)
        return {r['name']: r for r in snapshot["topics"]}

    def test_exact_source_per_topic_and_multi_source_or(self):
        for node, detail in ((A, True), (B, False)):
            rows = self.rows(node)
            self.assertTrue(rows[STATUS]["observed"])
            self.assertTrue(rows[POWER]["observed"])
            self.assertEqual(rows[DETAIL]["observed"], detail)
            self.assertEqual(rows[DETAIL]["verification"], "verified" if detail else "mismatch")
            self.assertTrue(rows[DETAIL]["selected"] and rows[DETAIL]["editable"])
        self.reader["parameters"][1:] = ["'Platform_30'", "'Platform_31'"]
        self.assertEqual(self.rows()[DETAIL]["verification"], "mismatch")

    def test_single_system_identity_and_addressed_ack_require_exact_evidence(self):
        self.mesh["observer_router"] = self.mesh["observer_health"]["router"] = "Control_20"
        self.a["health"]["router"] = A
        self.reader["peer_router"] = "Control_20"
        self.assertEqual(self.rows()[STATUS]["verification"], "verified")
        self.a["health"]["router"] = A + "/old"
        self.assertEqual(self.rows()[STATUS]["verification"], "unknown")
        self.a["health"]["router"] = A
        ack = "PlatformCommandAck"
        self.writer["topic_name"] = "High_Event"
        destinations = " OR ".join(f"audience.destination_ids[{i}] = %0" for i in range(16))
        self.reader.update(parameters=["'Control_20'"], expression=(
            f"source_id <> %0 AND (((original_topic = '{ack}') AND (({destinations}))))"))
        snapshot = dict(platform_node=A, mission_state="Idle",
                        topics=[dict(name=ack, selected=True, wan_channel="High_Event")])
        verify_topics(snapshot, self.mesh, 0, {}, 0, NOW)
        self.assertEqual(snapshot["topics"][0]["verification"], "verified")
        self.reader["expression"] = self.reader["expression"].replace("[15]", "[14]")
        verify_topics(snapshot, self.mesh, 0, {}, 0, NOW)
        self.assertEqual(snapshot["topics"][0]["verification"], "unknown")

    def test_empty_and_internal_only_are_not_blanket_approvals(self):
        self.writer["topic_name"] = "Periodic"
        topics = self.delivery["topics"]
        for topic in topics:
            topics[topic][0]["family"] = "Periodic"
        topics["RouterHealth"] = topics[STATUS]
        self.reader.update(parameters=["'Control_20'"], expression=(
            "(source_id <> %0 AND (original_topic = '')) OR "
            "(source_id <> %0 AND original_topic = 'RouterHealth')"))
        snapshot = dict(platform_node=A, mission_state="Idle", topics=[
            dict(name=STATUS, selected=True), dict(name="RouterHealth", selected=True),
            dict(name=DETAIL, selected=False)])
        verify_topics(snapshot, self.mesh, 0, self.delivery, NOW-5, NOW)
        self.assertEqual([(r["observed"], r["verification"]) for r in snapshot["topics"]],
                         [(False, "mismatch"), (True, "verified"), (False, "verified")])

    def test_event_driven_router_config_stays_verified_while_heartbeat_is_live(self):
        self.a["wan_writer_filters_age_ms"] = 300_000
        self.writer["observed_at_ns"] = NOW - 300_000_000_000
        rows = self.rows(since=NOW - 400_000_000_000)
        self.assertEqual(rows[DETAIL]["verification"], "verified")
        self.assertTrue(rows[DETAIL]["observed"])

    def test_unknown_when_old_incomplete_wrong_identity_family_or_predicate(self):
        for target, key, value in (
                (self.mesh, "observer_node", "Control_21"),
                (self.mesh, "observer_health_age_ms", 9990),
                (self.mesh["observer_health"], "router", "Control_20/retired"),
                (self.a, "presence", "PRESENCE_STALE"),
                (self.a, "health_age_ms", -1),
                (self.a, "wan_writer_filters_age_ms", -1),
                (self.a["health"], "router", A + "0/p-router"),
                (self.mesh, "peers", [self.a, self.a]),
                (self.writer, "poll_ok", False), (self.writer, "truncated", True),
                (self.writer, "matched_readers", 99),
                (self.writer, "reader_filters", [self.reader, self.reader]),
                (self.writer, "topic_name", "Low_Periodic"),
                (self.writer, "observed_at_ns", 0),
                (self.writer, "observed_at_ns", NOW+1),
                (self.reader, "peer_router", "Control_20/other-router"),
                (self.reader, "last_error", "unavailable"), (self.reader, "has_filter", False),
                (self.reader, "parameters", ["'Platform_31'"]),
                (self.reader, "parameters", ["'Control_20'", "'Platform_31'"]),
                (self.reader, "expression", SQL.replace("audience.control", "audience.unknown")),
                (self.reader, "expression", SQL.replace("source_id = %2", "source_id <> %2")),
                (self.reader, "expression", SQL.replace(
                    "(original_topic = 'PlatformDetailStatus' AND (source_id = %2))",
                    "original_topic = 'PlatformDetailStatus'"))):
            with self.subTest(key=key, value=value):
                old = target[key]
                target[key] = value
                try:
                    row = self.rows()[DETAIL]
                    self.assertIsNone(row["observed"])
                    self.assertEqual(row["verification"], "unknown")
                    self.assertTrue(row["verification_reason"])
                finally:
                    target[key] = old
        self.assertIsNone(self.rows(age=11000)[DETAIL]["observed"])
        # When observed disagrees with selected (B has DETAIL unselected on wire) and stamp < since_ns, wait as unknown
        self.assertIsNone(self.rows(B, since=NOW)[DETAIL]["observed"])
        self.assertIsNone(self.rows(state="Unknown")[DETAIL]["observed"])

    def test_other_readers_and_other_platforms_cannot_fill_missing_evidence(self):
        self.reader["peer_router"] = "Control_21/c2-router"
        self.writer["reader_filters"].append(dict(self.reader, expression="original_topic = 'PlatformStatus'"))
        self.writer["matched_readers"] = 2
        self.assertIsNone(self.rows()[DETAIL]["observed"])
        self.assertFalse(self.rows(B)[DETAIL]["observed"])
        self.reader["peer_router"] = C2
        self.assertTrue(self.rows()[DETAIL]["observed"])
        self.writer["reader_filters"][1]["peer_router"] = C2
        self.assertIsNone(self.rows()[DETAIL]["observed"])

    def test_bridge_compares_same_committed_request_to_each_platform_writer(self):
        try:
            from gui.mesh_dashboard.server.c2_gw_control import DdsBridge
        except ModuleNotFoundError as e:
            if e.name not in ("rti", "rti.connextdds"):
                raise
            self.skipTest("Connext is required to import the bridge")
        b = DdsBridge.__new__(DdsBridge)
        b.audit_run_id, b.audit_policy_record_errors = "run", {}
        b.audit_policy_history = ReceivePolicyHistory()
        b.audit_policy_history.add(dict(node="Control_20", run_id="run", sent_at_ns=NOW-5,
                                        receive_profile="PerPlatformMission", detail_sources=[],
                                        report_topics=[STATUS, DETAIL, POWER], observed_sources=[A, B],
                                        report_overrides={A: {DETAIL: True}, B: {DETAIL: True}}))
        b.report_samples = ReportSamples()
        b.cache_lock = threading.Lock()
        b._report_run = lambda node: "run"
        b.cache, b.mesh_received_at = {"Control_20": self.mesh}, {"Control_20": time.monotonic()}
        b.delivery_config = self.delivery
        with patch("time.time_ns", return_value=NOW):
            for node, result in ((A, "verified"), (B, "mismatch")):
                row = next(r for r in b.platform_topics(node)["topics"] if r["name"] == DETAIL)
                self.assertTrue(row["selected"])
                self.assertEqual(row["verification"], result)
