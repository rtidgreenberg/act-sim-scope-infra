# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""One bounded, capture-timed discovery experiment per platform in the current run."""

import asyncio
import json
import logging
import time

from .traffic_metrics import capture_valid

SECONDS = 10


class DiscoveryWindows:
    _span = SECONDS * 1000

    def __init__(self, observers):
        self.observers = frozenset(observers)
        self.recent = {}
        self.pinned = {}

    @staticmethod
    def _remember(rows, begin, end, value):
        if end in rows:
            previous, old_value = rows[end]
            if previous != begin or value is None:
                rows[end] = min(previous, begin), None
            return
        rows[end] = begin, value

    def _pin(self, pin, node, begin, end, value):
        start, before, after = pin
        for left, side in ((start - self._span, before), (start, after)):
            right = left + self._span
            if begin < right and end > left:
                # Bytes cannot be apportioned when an interval straddles a boundary.
                whole = begin >= left and end <= right
                self._remember(side.setdefault(node, {}), max(begin, left), min(end, right),
                               value if whole else None)

    def ingest(self, sample):
        node = sample["observer"]
        end = sample["capture_timestamp"]
        if (sample["domain_id"] != 200 or node not in self.observers
                or sample.get("schema_version", 1) < 4):
            return
        begin = sample["capture_window_start_ms"]
        if end % 1 or begin % 1 or begin >= end or end - begin != sample["interval_ms"]:
            return
        valid = capture_valid(sample) and sample["unclassified_tx_bytes"] == 0
        value = sample["discovery_payload_tx_bytes"] if valid else None
        # A bucket has at most 1000 distinct capture-end milliseconds, at any cadence.
        second = (end - 1) // 1000
        recent = self.recent.setdefault(node, {})
        if second not in recent:
            recent[second] = {}
            cutoff = max(recent) - 40
            for old in list(recent):
                if old <= cutoff:
                    del recent[old]
        if second in recent:
            self._remember(recent[second], begin, end, value)
        for pin in self.pinned.values():
            self._pin(pin, node, begin, end, value)

    def mark(self, node, stamp):
        # Include the partial restart second in the post-restart total, not the baseline.
        start = stamp // 1000 * 1000
        pin = self.pinned[node] = start, {}, {}
        for name, history in self.recent.items():
            for bucket in history.values():
                for end, (begin, value) in bucket.items():
                    self._pin(pin, name, begin, end, value)

    def measurement(self, node):
        start, before, after = self.pinned[node]

        def count(rows, left):
            cursor, total = left, 0
            for end in sorted(rows):
                begin, value = rows[end]
                if begin != cursor or value is None:
                    return None
                total += value
                cursor = end
            return total if cursor == left + self._span else None

        result = {"seconds": SECONDS, "complete": True}
        for label, left, side in (("before", start - self._span, before), ("after", start, after)):
            totals = {name: count(side.get(name, {}), left) for name in self.observers}
            result[label] = {"node_bytes": totals.get(node),
                             "fleet_bytes": sum(totals.values()) if totals and None not in totals.values() else None}
            result["complete"] &= None not in result[label].values()
        return result


class LaunchFailed(RuntimeError):
    """The owner finished stopping all workers after a failed launch."""

    def __init__(self, message, stamp, token):
        super().__init__(message)
        self.started_at_ms = stamp
        self.retry_token = token


async def restart_stack(path, node, run, retry_token=None):
    reader, writer = await asyncio.open_unix_connection(str(path), limit=4096)
    try:
        request = {"operation": "restart", "platform_node": node, "run_id": run}
        if retry_token is not None:
            request.update(operation="retry", retry_token=retry_token)
        writer.write(json.dumps(request).encode() + b"\n")
        await writer.drain()
        reply = json.loads(await reader.readline())
        if not isinstance(reply, dict):
            raise RuntimeError("Invalid response from the platform lifecycle owner")
        stamp = reply.get("started_at_ms")
        valid_stamp = type(stamp) is int and stamp > 0
        if (set(reply) == {"launch_failed_no_workers", "started_at_ms", "retry_token", "error"}
                and reply["launch_failed_no_workers"] is True and valid_stamp
                and isinstance(reply["retry_token"], str) and reply["retry_token"]
                and isinstance(reply["error"], str)):
            raise LaunchFailed(reply["error"], stamp, reply["retry_token"])
        if reply.get("accepted") is not True or not valid_stamp:
            raise RuntimeError(reply.get("error", "Invalid response from the platform lifecycle owner"))
        return reply["started_at_ms"]
    finally:
        writer.close()
        await writer.wait_closed()


class RestartExperiments:
    """The HTTP event loop owns experiment state. Capture windows use the bridge cache lock."""

    def __init__(self, bridge, debug_root, on_change=None):
        self.bridge = bridge
        self.debug_root = debug_root
        self.records = {}
        self._retries = {}
        self.tasks = {}
        self.on_change = on_change

    def _target(self, node):
        run = self.bridge._report_run(node)
        path = self.debug_root / (node.lower() + "_debug") / "restart.sock"
        available = (run == self.bridge.traffic_run_id and node in self.bridge.traffic_observers
                     and path.is_socket())
        return run, path, available

    def status(self, node):
        run, _, available = self._target(node)
        with self.bridge.cache_lock:
            record = self.records.get(node)
            record = self._public_locked(record) if record and record["run_id"] == run else None
        return {"available": available, "experiment": record}

    def _public_locked(self, record):
        measurement = (None if record["started_at_ms"] is None else
                       self.bridge.discovery_windows.measurement(record["platform_node"]))
        return dict(record, measurement=measurement)

    def snapshot(self):
        """Latest record for each platform. Call without the bridge cache lock."""
        with self.bridge.cache_lock:
            return [self._public_locked(record) for record in self.records.values()]

    def _changed(self, record):
        if self.on_change is not None:
            with self.bridge.cache_lock:
                public = self._public_locked(record)
            try:
                self.on_change(public)
            except Exception:
                logging.getLogger(__name__).exception("Restart state notification failed")

    def _evidence(self, run, node, since_ns=0):
        gateway_topics = (self.bridge._live_c2_topics()
                          if hasattr(self.bridge, "_live_c2_topics") else None)
        with self.bridge.cache_lock:
            snapshot = self.bridge._report_snapshot_locked(
                run, node, since_ns=since_ns, gateway_topics=gateway_topics)
            policy = self.bridge.audit_policy_history.records[run, "Control_20"][-1][1]
            overrides = dict(policy["report_overrides"].get(node, {}))
            peers = self.bridge.cache.get("Control_20", {}).get("peers", ())
            sessions = [p["health"].get("session_id") for p in peers
                        if p.get("presence") == "PRESENCE_ALIVE"
                        and p["health"]["router"].partition("/")[0] == node]
        rows = {r["name"]: r for r in snapshot["topics"]
                if r["sample_available"] or r["name"] in ("RouterHealth", "RouterConfig")}
        return sessions[0] if len(sessions) == 1 else None, rows, overrides

    def start(self, node):
        run, path, available = self._target(node)
        if not available:
            raise RuntimeError("Platform restart is unavailable for this run")
        existing = self.tasks.get(node)
        if existing and not existing.done():
            raise RestartBusy(f"{node} restart is already in progress")
        retry = self._retries.get(node)
        if retry and retry[0] == run:
            _, session, overrides, token, prior_stamp = retry
        else:
            token = prior_stamp = None
            session, rows, overrides = self._evidence(run, node)
            if not session or not rows or any(r["verification"] != "verified" for r in rows.values()):
                raise RestartBusy("Wait for a live platform session and verified C2 topic filters")
        self._retries.pop(node, None)
        now = time.time_ns() // 1_000_000
        with self.bridge.cache_lock:
            record = self.records[node] = dict(platform_node=node, run_id=run, requested_at_ms=now,
                                              started_at_ms=None, state="restarting", retryable=False,
                                              message="Waiting for the platform lifecycle owner")
        self.tasks[node] = asyncio.create_task(
            self._run(record, path, run, node, session, overrides, token, prior_stamp)
        )
        self._changed(record)
        return self.status(node)

    def start_all(self):
        with self.bridge.cache_lock:
            observers = list(self.bridge.traffic_observers)
        candidates = sorted(
            node for node in observers
            if node.startswith("Platform_") and self._target(node)[2]
        )
        if not candidates:
            raise RuntimeError("No restartable platforms are available for this run")
        started = []
        skipped = {}
        for node in candidates:
            try:
                self.start(node)
                started.append(node)
            except (RestartBusy, RuntimeError) as exc:
                skipped[node] = str(exc)
        if not started:
            raise RestartBusy("All available platforms are already restarting or not ready")
        return {"started": started, "skipped": skipped, "experiments": self.snapshot()}

    async def _run(self, record, path, run, node, previous, original_overrides, token, prior_stamp):
        def confirm(stamp, **changes):
            with self.bridge.cache_lock:
                # A scoped relaunch continues the original stop's pinned capture.
                if stamp != prior_stamp:
                    self.bridge.discovery_windows.mark(node, stamp)
                record.update(started_at_ms=stamp, **changes)
            self._changed(record)

        try:
            stamp = await asyncio.wait_for(restart_stack(path, node, run, token), timeout=30)
            confirm(stamp, state="recovering", message="Waiting for a new router session")
            deadline = time.monotonic() + 90
            launched_ns = time.time_ns()
            while time.monotonic() < deadline:
                await asyncio.sleep(1)
                session, rows, overrides = self._evidence(run, node, stamp * 1_000_000)
                status = (rows.get("PlatformStatus") or {}).get("sample") or {}
                if not session or session == previous:
                    record["message"] = "Waiting for a new router session"
                elif status.get("sent_at_ns", 0) <= launched_ns:
                    record["message"] = "Waiting for fresh PlatformStatus at C2"
                elif original_overrides != overrides:
                    record["message"] = "C2 topic selections differ from the pre-restart selections"
                elif any(r["verification"] != "verified" for r in rows.values()):
                    record["message"] = "Waiting for the platform writer to verify C2 topic selections"
                else:
                    # Keep overlapping restarts out of the measured post-restart interval.
                    if time.time() * 1000 < stamp + SECONDS * 1000:
                        continue
                    record.update(state="recovered", message="New session, fresh status and C2 topic filters verified")
                    self._changed(record)
                    return
            raise RuntimeError("Recovery timed out: " + record["message"])
        except LaunchFailed as exc:
            self._retries[node] = (run, previous, original_overrides, exc.retry_token, exc.started_at_ms)
            confirm(exc.started_at_ms, state="failed", retryable=True, message=str(exc))
        except (OSError, ValueError, RuntimeError, asyncio.TimeoutError) as exc:
            record.update(state="failed", message=str(exc) or "Platform lifecycle request timed out")
            self._changed(record)
        finally:
            if self.tasks.get(node) is asyncio.current_task():
                self.tasks.pop(node, None)

    async def close(self):
        active = [task for task in self.tasks.values() if task and not task.done()]
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)


class RestartBusy(RuntimeError):
    pass
