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

"""Unit tests for the customer-example platform and C2 gateway orchestrators."""

import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from gw_orchestrator_policy import (  # noqa: E402
    C2MissionTracker,
    DEFAULT_POLICY_PATH,
    MissionPolicy,
    PlatformMissionTracker,
)


class TestMissionOrchestratorPolicy(unittest.TestCase):
    def setUp(self):
        self.policy = MissionPolicy.from_yaml(DEFAULT_POLICY_PATH)

    def test_platform_idle_to_active_and_back(self):
        tracker = PlatformMissionTracker("Platform_30", self.policy)
        self.assertEqual(tracker.state, "IDLE")
        self.assertEqual(tracker.desired_subscriptions(), ["Mission", "Team"])

        # Other platform sample is ignored
        self.assertFalse(tracker.observe_mission_status(
            source="Platform_31", mission_phase="TRANSIT", timestamp=100, sequence=1
        ))
        self.assertEqual(tracker.state, "IDLE")

        # Transition to active mission
        self.assertTrue(tracker.observe_mission_status(
            source="Platform_30", mission_phase="TRANSIT", timestamp=100, sequence=1
        ))
        self.assertEqual(
            tracker.desired_subscriptions(),
            ["ContactReport", "Mission", "PlatformMissionStatus", "PlatformStatus", "Team"],
        )

        # Stale timestamp/sequence is rejected
        self.assertFalse(tracker.observe_mission_status(
            source="Platform_30", mission_phase="IDLE", timestamp=99, sequence=5
        ))
        self.assertFalse(tracker.observe_mission_status(
            source="Platform_30", mission_phase="IDLE", timestamp=100, sequence=1
        ))
        self.assertEqual(tracker.state, "TRANSIT")

        # Complete returns to minimal subscriptions
        self.assertTrue(tracker.observe_mission_status(
            source="Platform_30", mission_phase="COMPLETE", timestamp=200, sequence=2
        ))
        self.assertEqual(tracker.desired_subscriptions(), ["Mission", "Team"])

    def test_platform_respects_available_rx_topics_and_teams(self):
        tracker = PlatformMissionTracker(
            "Platform_30", self.policy, available_rx_topics=["Mission", "Team", "PlatformStatus"]
        )
        tracker.observe_mission_status(
            source="Platform_30", mission_phase="ORBIT", timestamp=100, sequence=1
        )
        self.assertEqual(tracker.desired_subscriptions(), ["Mission", "PlatformStatus", "Team"])
        self.assertTrue(tracker.observe_team("Platform_30", "TEAM_A"))
        self.assertEqual(tracker.desired_teams, ["TEAM_A"])
        self.assertFalse(tracker.observe_team("Platform_30", "TEAM_A"))
        self.assertTrue(tracker.observe_team("Platform_30", ""))
        self.assertEqual(tracker.desired_teams, [])

    def test_c2_per_platform_selection_final_report_hold_and_override(self):
        tracker = C2MissionTracker(self.policy)
        # Idle baseline: only always_subscribed with all_sources=True
        base = {s["topic_name"]: s for s in tracker.desired_source_subscriptions()}
        self.assertEqual(set(base.keys()), {"PlatformCommandAck", "PlatformStatus"})
        self.assertTrue(base["PlatformStatus"]["all_sources"])

        # Platform_30 enters active mission
        self.assertTrue(tracker.observe_report(
            topic="PlatformStatus", source="Platform_30", run_id="r1",
            mission_id="m1", mission_phase="TRANSIT", timestamp=100, sequence=1,
        ))
        subs = {s["topic_name"]: s for s in tracker.desired_source_subscriptions()}
        self.assertIn("PlatformMissionStatus", subs)
        self.assertFalse(subs["PlatformMissionStatus"]["all_sources"])
        self.assertEqual(subs["PlatformMissionStatus"]["source_nodes"], ["Platform_30"])

        # PlatformStatus reports COMPLETE: still held until final PlatformMissionStatus arrives
        self.assertFalse(tracker.observe_report(
            topic="PlatformStatus", source="Platform_30", run_id="r1",
            mission_id="m1", mission_phase="COMPLETE", timestamp=200, sequence=2,
        ))
        subs = {s["topic_name"]: s for s in tracker.desired_source_subscriptions()}
        self.assertEqual(subs["PlatformMissionStatus"]["source_nodes"], ["Platform_30"])

        # Final PlatformMissionStatus arrives -> drops back to idle minimal set
        self.assertTrue(tracker.observe_report(
            topic="PlatformMissionStatus", source="Platform_30", run_id="r1",
            mission_id="m1", mission_phase="COMPLETE", timestamp=201, sequence=3,
        ))
        subs = {s["topic_name"]: s for s in tracker.desired_source_subscriptions()}
        self.assertEqual(set(subs.keys()), {"PlatformCommandAck", "PlatformStatus"})

        # Operator override on idle platform enables single topic for that platform
        tracker.set_override("Platform_30", "PlatformDebugStatus", True)
        subs = {s["topic_name"]: s for s in tracker.desired_source_subscriptions()}
        self.assertIn("PlatformDebugStatus", subs)
        self.assertEqual(subs["PlatformDebugStatus"]["source_nodes"], ["Platform_30"])

    def test_c2_retries_rx_discovery_after_empty_or_partial_bootstrap(self):
        tracker = C2MissionTracker(self.policy)
        self.assertTrue(tracker.needs_rx_discovery())

        # Empty initial GW_GET_TOPICS must keep needs_rx_discovery() True
        tracker.set_available_rx_topics([])
        self.assertTrue(tracker.needs_rx_discovery())
        self.assertEqual(tracker.desired_source_subscriptions(), [])

        # Partial discovery missing PlatformStatus still needs discovery
        tracker.set_available_rx_topics(["PlatformCommandAck"])
        self.assertTrue(tracker.needs_rx_discovery())

        # Once always-subscribed topics appear, idle state is satisfied
        tracker.set_available_rx_topics(["PlatformCommandAck", "PlatformStatus"])
        self.assertFalse(tracker.needs_rx_discovery())

        # Entering active mission requires active topics to be discovered
        tracker.observe_report(
            topic="PlatformStatus", source="Platform_30", run_id="r1",
            mission_id="m1", mission_phase="TRANSIT", timestamp=100, sequence=1,
        )
        self.assertTrue(tracker.needs_rx_discovery())
        tracker.set_available_rx_topics(
            ["PlatformCommandAck", "PlatformStatus", *self.policy.control_active_topics]
        )
        self.assertFalse(tracker.needs_rx_discovery())


if __name__ == "__main__":
    unittest.main()
