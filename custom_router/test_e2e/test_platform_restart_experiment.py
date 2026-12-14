import asyncio
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from gui.mesh_dashboard.server.platform_restart import DiscoveryWindows, LaunchFailed, RestartBusy, RestartExperiments, restart_stack


class DiscoveryExperimentTest(unittest.TestCase):
    @staticmethod
    def capture(windows, node, begin, end, size, **overrides):
        windows.ingest(dict(dict(domain_id=200, observer=node, schema_version=4, interval_ms=end - begin,
                                 capture_timestamp=end, capture_window_start_ms=begin,
                                 discovery_payload_tx_bytes=size, capture_status="live",
                                 unclassified_tx_bytes=0), **overrides))

    def test_subsecond_gap_backfill_and_late_loss_at_mixed_observer_cadences(self):
        windows = DiscoveryWindows(["node", "peer"])
        for begin in range(10_000, 30_000, 100):
            if begin != 17_400:
                self.capture(windows, "node", begin, begin + 100, 2)
        windows.mark("node", 20_999)
        for begin in reversed(range(10_000, 30_000, 1250)):
            self.capture(windows, "peer", begin, begin + 1250, 5)
        self.assertEqual(windows.measurement("node")["before"], {"node_bytes": None, "fleet_bytes": None})
        for _ in range(2):
            self.capture(windows, "node", 17_400, 17_500, 2)
        expected = {"node_bytes": 200, "fleet_bytes": 240}
        self.assertEqual(windows.measurement("node"), dict(seconds=10, complete=True, before=expected, after=expected))
        for begin in range(30_000, 80_000, 100):
            self.capture(windows, "peer", begin, begin + 100, 0)
        self.capture(windows, "peer", 23_750, 25_000, 5, unclassified_tx_bytes=1)
        self.capture(windows, "peer", 23_750, 25_000, 5)
        self.assertEqual(windows.measurement("node")["after"], {"node_bytes": 200, "fleet_bytes": None})

    def test_irregular_intervals_must_tile_each_window_without_overlap(self):
        for overlap in ((13_000, 13_250), (13_000, 13_333), (19_900, 20_100)):
            with self.subTest(overlap=overlap):
                windows = DiscoveryWindows(["node"])
                windows.mark("node", 20_001)
                for begin, end in zip((10_000, 13_333, 20_000), (13_333, 20_000, 30_000)):
                    self.capture(windows, "node", begin, end, 1)
                self.assertTrue(windows.measurement("node")["complete"])
                self.capture(windows, "node", *overlap, 1)
                measured = windows.measurement("node")
                self.assertEqual(measured["before"], {"node_bytes": None, "fleet_bytes": None})
                self.assertEqual(measured["after"]["node_bytes"], None if overlap[1] > 20_000 else 1)

    def test_baseline_and_restart_second_are_counted_once_and_late_loss_retracts(self):
        windows = DiscoveryWindows(["Control_20", "Platform_34"])

        def capture(node, second, **overrides):
            self.capture(windows, node, (second - 1) * 1000, second * 1000, second, **overrides)

        for sec in range(1, 21):
            for name in windows.observers:
                capture(name, sec)
        windows.mark("Platform_34", 20_999)
        for sec in range(21, 64):
            for name in windows.observers:
                if (sec, name) != (25, "Control_20"):
                    capture(name, sec)
        measured = windows.measurement("Platform_34")
        self.assertEqual(measured["before"], {"node_bytes": 155, "fleet_bytes": 310})
        self.assertEqual(measured["after"], {"node_bytes": 255, "fleet_bytes": None})
        self.assertFalse(measured["complete"])
        capture("Control_20", 25)
        self.assertTrue(windows.measurement("Platform_34")["complete"])
        capture("Platform_34", 24, capture_timing_valid=False)
        capture("Platform_34", 24)
        self.assertEqual(windows.measurement("Platform_34")["after"], {"node_bytes": None, "fleet_bytes": None})


class LifecycleRequestTest(unittest.IsolatedAsyncioTestCase):
    async def test_recovery_requires_new_session_fresh_status_and_verified_policy(self):
        windows = DiscoveryWindows(["Platform_34"])
        manager = RestartExperiments(SimpleNamespace(discovery_windows=windows, cache_lock=threading.Lock()), None)
        node = "Platform_34"
        manager._target = Mock(return_value=("run", "/unused", True))
        stamp = (time.time_ns() // 1_000_000) - 12_000
        fresh = {"sent_at_ns": time.time_ns() + 1_000_000_000}
        rows = {"PlatformStatus": {"verification": "verified", "sample": fresh}}
        overrides = {"PlatformPowerStatus": True}
        manager._evidence = Mock(side_effect=[
            ("old", rows, overrides), ("old", rows, overrides),
            ("new", {"PlatformStatus": dict(rows["PlatformStatus"], sample={})}, overrides),
            ("new", rows, {}),
            ("new", {"PlatformStatus": dict(rows["PlatformStatus"], verification="unknown")}, overrides),
            ("new", rows, overrides)])
        changes = []
        manager.on_change = changes.append
        with patch("gui.mesh_dashboard.server.platform_restart.restart_stack", AsyncMock(return_value=stamp)), \
                patch("gui.mesh_dashboard.server.platform_restart.asyncio.sleep", AsyncMock()):
            requested = manager.start(node)["experiment"]
            self.assertEqual(requested["state"], "restarting")
            self.assertIsInstance(requested["requested_at_ms"], int)
            self.assertIsNone(requested["started_at_ms"])
            self.assertIsNone(requested["measurement"])
            self.assertNotIn(node, windows.pinned)
            with self.assertRaises(RestartBusy):
                manager.start(node)
            await manager.tasks[node]
        record = manager.status(node)["experiment"]
        self.assertEqual(record["state"], "recovered")
        self.assertEqual(record["started_at_ms"], stamp)
        self.assertFalse(record["measurement"]["complete"])
        self.assertEqual(manager._evidence.call_count, 6)
        self.assertEqual([r["state"] for r in changes], ["restarting", "recovering", "recovered"])
        self.assertEqual(manager.snapshot(), [record])

    async def test_only_confirmed_launch_failure_can_retry_for_same_run_and_node(self):
        node = "Platform_34"
        windows = DiscoveryWindows([node])
        manager = RestartExperiments(SimpleNamespace(discovery_windows=windows, cache_lock=threading.Lock()), None)
        manager._target = Mock(return_value=("run", "/unused", True))
        stamp = time.time_ns() // 1_000_000 - 12_000
        fresh = {"sent_at_ns": time.time_ns() + 1_000_000_000}
        rows = {"PlatformStatus": {"verification": "verified", "sample": fresh}}
        overrides = {"PlatformPowerStatus": True}
        manager._evidence = Mock(return_value=("old", rows, overrides))
        owner = AsyncMock(side_effect=[LaunchFailed("launch failed", stamp, "opaque"), stamp])
        changes = []
        manager.on_change = changes.append
        with patch("gui.mesh_dashboard.server.platform_restart.restart_stack", owner), \
                patch("gui.mesh_dashboard.server.platform_restart.asyncio.sleep", AsyncMock()):
            manager.start(node)
            await manager.tasks[node]
            failed = manager.status(node)["experiment"]
            self.assertTrue(failed["retryable"])
            self.assertEqual(failed["started_at_ms"], stamp)
            self.assertNotIn("opaque", repr(manager.snapshot()))
            manager._evidence.return_value = (None, {}, {})
            with self.assertRaises(RestartBusy):
                manager.start("Platform_35")
            manager._target.return_value = ("other-run", "/unused", True)
            with self.assertRaises(RestartBusy):
                manager.start(node)
            manager._target.return_value = ("run", "/unused", True)
            manager._evidence.reset_mock()
            manager._evidence.side_effect = [("old", rows, overrides), ("new", rows, {}), ("new", rows, overrides)]
            self.assertIsNone(manager.start(node)["experiment"]["started_at_ms"])
            manager._evidence.assert_not_called()
            await manager.tasks[node]
        owner.assert_awaited_with("/unused", node, "run", "opaque")
        self.assertEqual(manager._evidence.call_count, 3)
        self.assertEqual([r["state"] for r in changes],
                         ["restarting", "failed", "restarting", "recovering", "recovered"])
        self.assertEqual(manager.snapshot(), [changes[-1]])
        self.assertFalse(changes[-1]["retryable"])

    async def test_ambiguous_owner_failure_does_not_authorize_retry_or_mark_a_stop(self):
        node = "Platform_34"
        manager = RestartExperiments(SimpleNamespace(discovery_windows=DiscoveryWindows([node]),
                                                     cache_lock=threading.Lock()), None)
        manager._target = Mock(return_value=("run", "/unused", True))
        manager._evidence = Mock(side_effect=[("old", {"RouterHealth": {"verification": "verified"}}, {}),
                                              (None, {}, {})])
        with patch("gui.mesh_dashboard.server.platform_restart.restart_stack",
                   AsyncMock(side_effect=asyncio.TimeoutError())) as owner:
            manager.start(node)
            await manager.tasks[node]
            failed, = manager.snapshot()
            self.assertFalse(failed["retryable"])
            self.assertEqual(failed["state"], "failed")
            self.assertIsNone(failed["started_at_ms"])
            self.assertIsNone(failed["measurement"])
            with self.assertRaises(RestartBusy):
                manager.start(node)
            owner.assert_awaited_once()

    async def test_owner_refusal_is_not_a_successful_restart(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "restart.sock"
            requests = []

            async def refuse(reader, writer):
                requests.append(json.loads(await reader.readline()))
                writer.write(b'{"error":"stale run"}\n')
                await writer.drain()
                writer.close()

            async with await asyncio.start_unix_server(refuse, str(path)):
                with self.assertRaisesRegex(RuntimeError, "stale run"):
                    await restart_stack(path, "Platform_34", "old")
            self.assertEqual(requests, [{"operation": "restart", "platform_node": "Platform_34", "run_id": "old"}])

    async def test_wire_retry_requires_explicit_clean_launch_failure_and_valid_stop_time(self):
        response = dict(error="launch failed", started_at_ms=1234, launch_failed_no_workers=True,
                        retry_token="ticket")
        for reply, confirmed in [(response, True), (dict(response, started_at_ms=True), False),
                                 (dict(response, launch_failed_no_workers=False), False),
                                 (dict(response, retry_token=""), False), ({"error": "busy"}, False)]:
            with self.subTest(reply=reply):
                reader, writer = AsyncMock(), AsyncMock()
                writer.write, writer.close = Mock(), Mock()
                reader.readline.return_value = json.dumps(reply).encode() + b"\n"
                with patch("asyncio.open_unix_connection", AsyncMock(return_value=(reader, writer))):
                    with self.assertRaises(RuntimeError) as caught:
                        await restart_stack("/unused", "Platform_34", "run", "previous")
                self.assertEqual(isinstance(caught.exception, LaunchFailed), confirmed)
                self.assertEqual(json.loads(writer.write.call_args.args[0]),
                                 dict(operation="retry", retry_token="previous", run_id="run",
                                      platform_node="Platform_34"))
