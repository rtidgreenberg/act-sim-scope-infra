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

"""Focused unit tests for immutable delivery-audit expectation snapshots."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
SPEC = importlib.util.spec_from_file_location("delivery_audit_report",
                                              SCRIPT_DIR / "delivery_audit_report.py")
REPORT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REPORT)
COMPILER_SPEC = importlib.util.spec_from_file_location(
    "compile_delivery_expectations", SCRIPT_DIR / "compile_delivery_expectations.py")
COMPILER = importlib.util.module_from_spec(COMPILER_SPEC)
COMPILER_SPEC.loader.exec_module(COMPILER)


MANIFEST = {
    "nodes": ["control_20", "platform_30"],
    "topics": {
        "Mission": {"minimum_sent": 1, "completion_threshold_percent": 100},
        "PlatformStatus": {"minimum_sent": 1, "completion_threshold_percent": 100},
    },
}
EXPECTATIONS = {
    "Mission": {
        "enabled": True, "source_nodes": ["Control_20"],
        "recipient_rule": {"kind": "sample_destination", "nodes": ["Platform_30"]},
    },
    "PlatformStatus": {
        "enabled": True, "source_nodes": ["Platform_30"],
        "recipient_rule": {"kind": "fixed_nodes", "nodes": ["Control_20"]},
    },
}


def event(kind, topic, source, sequence, node, **extra):
    return {"event": kind, "topic": topic, "source_node": source,
            "sequence": sequence, "node": node, **extra}


class ObservedRoutingTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {"nodes": ["control_20", "platform_30", "platform_31"],
                         "routing_snapshots": True, "topics": {"Mission": MANIFEST["topics"]["Mission"]}}
        self.sent = event("sent", "Mission", "Control_20", 1, "Control_20",
                          run_id="r", sent_at_ns=150, destination="TEAM_A")
        self.tx = dict(enabled=True, matched=True, channel="event", audience=["addressed"],
                       min_separation_ms=0)
        self.rx = dict(enabled=True, matched=True, channel="event", audience=["addressed"],
                       sources=["Control_20"])

    def snapshots(self, stamp, revision=1):
        for node in ("Control_20", "Platform_30", "Platform_31"):
            source = node == "Control_20"
            yield event("routing_snapshot", "GwStatus", node, revision, node, run_id="r",
                        sent_at_ns=stamp, routing=dict(
                            revision=revision, observer=node, aliases=["TEAM_A"] if not source else [],
                            tx={"Mission": dict(self.tx)} if source else {},
                            rx={} if source else {"Mission": dict(self.rx, sources=[] if node == "Platform_31"
                                                                else self.rx["sources"])}))

    def analyze(self, observations, *received):
        events = [self.sent, *observations]
        events.extend(dict(self.sent, event="received", node=node) for node in received)
        return REPORT.analyze(events, ["events"], [], self.manifest,
                              {"Mission": EXPECTATIONS["Mission"]}, "r")

    def test_team_filter_and_unintended_delivery_at_send_time(self):
        records = [*self.snapshots(200), *self.snapshots(100)]
        self.rx["enabled"] = False
        records.extend(self.snapshots(300, 2))
        good = self.analyze(records, "Platform_30")
        self.assertEqual((good["verdict"], good["expected_deliveries"]), ("pass", 1))
        bad = self.analyze(records, "Platform_31")
        self.assertEqual(bad["verdict"], "fail")
        self.assertEqual(bad["missing"][0]["receiver_node"], "Platform_30")
        self.assertEqual(bad["unexpected"][0]["receiver_node"], "Platform_31")

    def test_disabled_direct_path_cannot_pass_by_removing_its_own_expectation(self):
        self.sent["destination"] = "Platform_30"
        self.tx["enabled"] = False
        result = self.analyze([*self.snapshots(100), *self.snapshots(200)])
        self.assertEqual(result["verdict"], "fail")
        self.assertEqual(result["configuration_conflicts"][0]["required"], ["Platform_30"])

    def test_gaps_transitions_and_rate_filter_are_not_losses_or_unexpected_receipts(self):
        before = list(self.snapshots(100))
        cases = [[], before, before + list(self.snapshots(200, 3)),
                 before + list(self.snapshots(2_000_000_000))]
        self.tx["min_separation_ms"] = 500
        cases.append([*self.snapshots(100), *self.snapshots(200)])
        for records in cases:
            with self.subTest(records=len(records)):
                report = self.analyze(records, "Platform_30")
                self.assertEqual(report["verdict"], "inconclusive")
                self.assertEqual(report["indeterminate"], 1)
                self.assertFalse(report["missing"] or report["unexpected"])

    def test_combined_flags_exact_and_team_selectors_do_not_cross_channels(self):
        self.tx["audience"] = ["control", "exact:TEAM_A"]
        self.rx.update(audience=["teams"], sources=None)
        records = [*self.snapshots(100), *self.snapshots(200)]
        self.assertEqual(self.analyze(records, "Platform_30")["verdict"], "pass")
        self.rx.update(channel="other")
        self.assertEqual(self.analyze([*self.snapshots(100), *self.snapshots(200)])["expected_deliveries"], 0)

    def test_periodic_sends_at_limit_are_eligible_but_closer_sends_are_uncertain(self):
        self.tx["min_separation_ms"] = 1000
        self.sent.update(sent_at_ns=2_000_000_000, previous_sent_at_ns=1_000_000_000)
        records = [*self.snapshots(1_900_000_000), *self.snapshots(2_100_000_000)]
        self.assertEqual(self.analyze(records, "Platform_30")["verdict"], "pass")
        self.sent["previous_sent_at_ns"] += 1
        self.assertEqual(self.analyze(records)["verdict"], "inconclusive")

    def test_container_report_uses_external_status_for_command_and_navigation(self):
        manifest = dict(MANIFEST, run_id="r", routing_snapshots=True, platform_receive_policy="mission")
        records = [self.sent, dict(self.sent, event="received", node="Platform_30")]
        status = dict(self.sent, topic="PlatformStatus", node="Platform_30", source_node="Platform_30",
                      previous_sent_at_ns=0)
        records.extend([status, dict(status, event="received", node="Control_20")])
        for stamp in (100, 200):
            ctrl, plat, _ = self.snapshots(stamp)
            plat["routing"]["tx"]["PlatformStatus"] = dict(self.tx, audience=["global"], min_separation_ms=1000)
            ctrl["routing"]["rx"]["PlatformStatus"] = dict(self.rx, audience=["global"], sources=None)
            records.extend([ctrl, plat])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "manifest.json").write_text(json.dumps(manifest))
            (root / "expectations.json").write_text(json.dumps(COMPILER.compile_expectations(manifest)))
            for node in manifest["nodes"]:
                path = root / f"{node}_debug/events.jsonl"
                path.parent.mkdir()
                path.write_text("".join(json.dumps(e) + "\n" for e in records if e["node"].lower() == node))
            subprocess.run([sys.executable, "-B", str(SCRIPT_DIR / "delivery_audit_report.py"),
                            "--debug-root", directory, "--run-id", "r", "--test-id", "observed",
                            "--manifest", str(root / "manifest.json"),
                            "--expectations", str(root / "expectations.json")], cwd=directory, check=True)
            report = json.loads((root / "test_reports/observed.json").read_text())
            self.assertEqual(report["received_expected_deliveries"], 2)
            self.assertEqual(report["indeterminate"], 0)


class DeliveryAuditExpectationTests(unittest.TestCase):
    def test_restarted_router_heartbeat_is_not_a_duplicate_of_an_old_session(self):
        requirement = {"RouterHealth": MANIFEST["topics"]["PlatformStatus"]}
        expectations = {"RouterHealth": EXPECTATIONS["PlatformStatus"]}
        records = [event(kind, "RouterHealth", "Platform_30", 1, node, sent_at_ns=stamp)
                   for stamp in (100, 200) for kind, node in (
                       ("sent", "Platform_30"), ("received", "Control_20"))]
        result = REPORT.analyze(records, [Path("events.jsonl")], [], dict(MANIFEST, topics=requirement),
                                expectations, "r1")
        self.assertEqual(result["topics"]["RouterHealth"]["completion_percent"], 100)

    def mission_navigation(self, events):
        manifest = {**MANIFEST, "run_id": "r1", "platform_receive_policy": "mission",
                    "nodes": ["control_20", "platform_30", "platform_31"]}
        expectations = COMPILER.compile_expectations(manifest)
        return REPORT.analyze(events, [Path("events.jsonl")], [], manifest,
                              expectations["topics"], "r1")

    @staticmethod
    def policy(timestamp, profile, node="Platform_31", teams=None):
        return event("receive_policy", "PlatformStatus", node, timestamp, node,
                     run_id="r1", sent_at_ns=timestamp, receive_profile=profile,
                     teams=teams or [])

    @staticmethod
    def navigation(timestamp, sequence, peer=False):
        common = {"run_id": "r1", "sent_at_ns": timestamp}
        records = [
            event("sent", "PlatformStatus", "Platform_30", sequence, "Platform_30", **common),
            event("received", "PlatformStatus", "Platform_30", sequence, "Control_20", **common),
        ]
        if peer:
            records.append(event("received", "PlatformStatus", "Platform_30", sequence,
                                 "Platform_31", **common))
        return records

    @staticmethod
    def mission():
        return [
            event("sent", "Mission", "Control_20", 1, "Control_20", destination="Platform_30"),
            event("received", "Mission", "Control_20", 1, "Platform_30"),
        ]

    def test_navigation_uses_applied_selection_at_send_not_final_profile(self):
        records = [
            self.policy(1, "Init"), self.policy(100, "ActiveMission"),
            self.policy(200, "Init"), self.policy(300, "ActiveMission"),
        ]
        for sequence, timestamp in enumerate((50, 150, 250, 350), 1):
            records.extend(self.navigation(timestamp, sequence, peer=timestamp in (150, 350)))
        # Node files need not arrive in chronological order.
        report = self.mission_navigation(list(reversed(records)) + self.mission())
        self.assertEqual("pass", report["verdict"], report)
        self.assertEqual(7, report["expected_deliveries"])
        self.assertEqual([], report["unexpected"])

    def test_navigation_still_counts_active_peer_loss(self):
        report = self.mission_navigation([
            self.policy(1, "Init"), self.policy(100, "ActiveMission"),
            *self.navigation(150, 1), *self.mission(),
        ])
        self.assertEqual("fail", report["verdict"])
        self.assertEqual(["Platform_31"], [row["receiver_node"] for row in report["missing"]])

    def test_init_navigation_receive_remains_unexpected(self):
        report = self.mission_navigation([
            self.policy(1, "Init"), *self.navigation(50, 1, peer=True), *self.mission(),
        ])
        self.assertEqual("fail", report["verdict"])
        self.assertEqual(["Platform_31"], [row["receiver_node"] for row in report["unexpected"]])

    def test_missing_policy_evidence_is_inconclusive_not_a_false_pass(self):
        for policies in ([], [self.policy(100, "ActiveMission")]):
            with self.subTest(policies=policies):
                report = self.mission_navigation([*policies, *self.navigation(150, 1),
                                                 *self.mission()])
                self.assertEqual("inconclusive", report["verdict"])
                self.assertIn("missing initial receive-policy", report["evidence_errors"][0])

    def test_initial_selection_before_startup_and_at_transition_boundaries(self):
        report = self.mission_navigation([
            self.policy(100, "Init"), self.policy(200, "ActiveMission"),
            self.policy(300, "Init"),
            *self.navigation(50, 1), *self.navigation(200, 2, peer=True),
            *self.navigation(300, 3), *self.mission(),
        ])
        self.assertEqual("pass", report["verdict"], report)

    def test_navigation_compiler_rejects_conflicting_or_unknown_policy(self):
        for overrides in ({"platform_receive_policy": "other"},
                          {"platform_receive_policy": "mission", "shared_platform_locations": True}):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    COMPILER.compile_expectations({**MANIFEST, "run_id": "r1", **overrides})

    def test_standalone_report_reads_node_owned_policy_history(self):
        manifest = {**MANIFEST, "run_id": "r1", "platform_receive_policy": "mission",
                    "nodes": ["control_20", "platform_30", "platform_31"]}
        records = [self.policy(1, "Init"), self.policy(100, "ActiveMission"),
                   self.policy(200, "Init"), *self.navigation(150, 1, peer=True),
                   *self.mission()]
        for record in records:
            record.setdefault("run_id", "r1")
        with tempfile.TemporaryDirectory(prefix="receive-policy-audit-") as directory:
            root = Path(directory)
            (root / "manifest.json").write_text(json.dumps(manifest))
            (root / "expectations.json").write_text(json.dumps(COMPILER.compile_expectations(manifest)))
            for node in manifest["nodes"]:
                path = root / f"{node}_debug/events.jsonl"
                path.parent.mkdir()
                path.write_text("".join(
                    json.dumps(record) + "\n" for record in records
                    if record["node"].lower() == node))
            command = [
                sys.executable, "-B", str(SCRIPT_DIR / "delivery_audit_report.py"),
                "--debug-root", directory, "--run-id", "r1", "--test-id", "history",
                "--manifest", str(root / "manifest.json"),
                "--expectations", str(root / "expectations.json"),
            ]
            result = subprocess.run(command, cwd=directory, text=True, capture_output=True)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            report = json.loads((root / "test_reports/history.json").read_text())
            self.assertEqual(3, report["expected_deliveries"])
            self.assertEqual([], report["unexpected"])
            self.assertEqual([], report["evidence_errors"])
            (root / "platform_31_debug/events.jsonl").write_text("".join(
                json.dumps(record) + "\n" for record in records
                if record["node"] == "Platform_31" and record["event"] != "receive_policy"))
            result = subprocess.run(command, cwd=directory, text=True, capture_output=True)
            self.assertEqual(1, result.returncode, result.stdout + result.stderr)
            report = json.loads((root / "test_reports/history.json").read_text())
            self.assertEqual("inconclusive", report["verdict"])

    def test_restart_init_and_other_run_do_not_restore_old_interests(self):
        old = {**self.policy(400, "ActiveMission"), "run_id": "other-run"}
        report = self.mission_navigation([
            self.policy(1, "Init"), self.policy(100, "ActiveMission"),
            self.policy(200, "Init"), old, *self.navigation(450, 1), *self.mission(),
        ])
        self.assertEqual("pass", report["verdict"])

    def test_invalid_or_conflicting_policy_records_are_reported(self):
        for invalid in (
            {**self.policy(100, "Init"), "sent_at_ns": "100"},
            {**self.policy(100, "Init"), "receive_profile": "Unknown"},
            {**self.policy(100, "Init"), "teams": "TEAM_A"},
            self.policy(1, "ActiveMission"),
        ):
            with self.subTest(invalid=invalid):
                report = self.mission_navigation([
                    self.policy(1, "Init"), invalid, *self.navigation(150, 1), *self.mission(),
                ])
                self.assertEqual("inconclusive", report["verdict"])
                self.assertTrue(report["evidence_errors"])

    def test_policy_history_pruning_preserves_startup_and_window_predecessor(self):
        history = REPORT.ReceivePolicyHistory()
        for timestamp, profile in ((1, "Init"), (100, "ActiveMission"), (200, "Init"),
                                   (300, "ActiveMission"), (400, "Init")):
            history.add(self.policy(timestamp, profile))
        history.add({**self.policy(1, "Init"), "run_id": "old"})
        history.prune(350, "r1")
        self.assertEqual("ActiveMission", history.state_at("r1", "Platform_31", 350)["receive_profile"])
        self.assertEqual("Init", history.state_at("r1", "Platform_31", 450)["receive_profile"])
        self.assertFalse(history.has_node("old", "Platform_31"))
        self.assertEqual(3, len(history.records[("r1", "Platform_31")]))

    def test_control_only_expects_details_for_selected_source_at_send_time(self):
        history = REPORT.ReceivePolicyHistory()
        for timestamp, sources in ((1, []), (100, ["Platform_30"]), (200, [])):
            history.add({"node": "Control_20", "run_id": "r1", "sent_at_ns": timestamp,
                         "receive_profile": "PerPlatformMission", "detail_sources": sources})
        rule = {"enabled": True, "recipient_rule": {"kind": "fixed_nodes", "nodes": ["Control_20"]}}
        event = {"run_id": "r1", "source_node": "Platform_30", "topic": "PlatformMissionStatus"}
        for timestamp, expected in ((50, []), (150, ["Control_20"]), (250, [])):
            self.assertEqual(REPORT.expected_receivers(dict(event, sent_at_ns=timestamp), rule, history),
                             expected)
        self.assertFalse(history.control_expects(dict(event, sent_at_ns=150, source_node="Platform_31")))
        self.assertTrue(history.control_expects(dict(event, sent_at_ns=250, topic="PlatformStatus")))

    def test_control_overrides_apply_only_to_the_requested_source_topic_and_time(self):
        history = REPORT.ReceivePolicyHistory()
        for ts, overrides in ((1, {}), (2, {"Boat1": {"PlatformDetailStatus": False},
                                             "Boat2": {"PlatformDetailStatus": True}}), (3, {})):
            history.add({"node": "Control_20", "run_id": "r", "sent_at_ns": ts,
                         "receive_profile": "PerPlatformMission", "detail_sources": ["Boat1"],
                         "report_topics": ["PlatformStatus", "PlatformDetailStatus", "ContactReport"],
                         "report_overrides": overrides})
        def expected(source, topic, ts):
            return history.control_expects({"source_node": source, "topic": topic,
                                            "run_id": "r", "sent_at_ns": ts})
        self.assertEqual([True, False, True], [expected("Boat1", "PlatformDetailStatus", t)
                                               for t in (1, 2, 3)])
        self.assertEqual([False, True, False], [expected("Boat2", "PlatformDetailStatus", t)
                                                for t in (1, 2, 3)])
        self.assertTrue(expected("Boat1", "ContactReport", 2))
        self.assertFalse(expected("Boat1", "PlatformWaypointStatus", 2))
        self.assertFalse(expected("Boat2", "ContactReport", 2))

    def test_shared_location_snapshot_includes_peers_not_source(self):
        manifest = {**MANIFEST, "run_id": "r1", "shared_platform_locations": True,
                    "nodes": ["control_20", "platform_30", "platform_31"]}
        expectation = COMPILER.compile_expectations(manifest)["topics"]["PlatformStatus"]
        self.assertEqual(["Control_20", "Platform_31"],
                         REPORT.expected_receivers({"source_node": "Platform_30"}, expectation))
        legacy = COMPILER.compile_expectations({**manifest, "shared_platform_locations": False})
        self.assertEqual(["Control_20"],
                         REPORT.expected_receivers({"source_node": "Platform_30"},
                                                   legacy["topics"]["PlatformStatus"]))

    def analyze(self, events, expectations=EXPECTATIONS):
        return REPORT.analyze(events, [Path("events.jsonl")], [], MANIFEST, expectations, "r1")

    def test_targeted_command_uses_snapshot_destination_rule(self):
        report = self.analyze([
            event("sent", "Mission", "Control_20", 1, "Control_20",
                destination="Platform_30"),
            event("received", "Mission", "Control_20", 1, "Platform_30"),
            event("sent", "PlatformStatus", "Platform_30", 1, "Platform_30"),
            event("received", "PlatformStatus", "Platform_30", 1, "Control_20"),
        ])
        self.assertEqual("pass", report["verdict"])

    def test_unknown_destination_is_not_counted_as_loss(self):
        expectations = {**EXPECTATIONS, "Mission": {**EXPECTATIONS["Mission"],
                        "enabled": False}}
        report = self.analyze([
            event("sent", "Mission", "Control_20", 1, "Control_20",
                destination="Platform_99"),
            event("sent", "PlatformStatus", "Platform_30", 1, "Platform_30"),
            event("received", "PlatformStatus", "Platform_30", 1, "Control_20"),
        ], expectations)
        self.assertEqual(1, len(report["not_expected"]))
        self.assertEqual("pass", report["verdict"])

    def test_receive_outside_snapshot_is_unexpected(self):
        report = self.analyze([
            event("sent", "Mission", "Control_20", 1, "Control_20",
                destination="Platform_30"),
            event("received", "Mission", "Control_20", 1, "Control_20"),
            event("sent", "PlatformStatus", "Platform_30", 1, "Platform_30"),
            event("received", "PlatformStatus", "Platform_30", 1, "Control_20"),
        ])
        self.assertEqual("fail", report["verdict"])
        self.assertEqual(1, len(report["unexpected"]))


if __name__ == "__main__":
    unittest.main()