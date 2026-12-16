# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import time
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[2]
OWNER = ROOT / "example/scripts/platform_dds_owner.py"
ENTRYPOINT = ROOT / "docker/connext-7.7/node-entrypoint.sh"
REQUEST = {"operation": "restart", "platform_node": "Platform_30", "run_id": "test-run"}

STANDIN = """import os, signal, sys, time
from pathlib import Path
d = Path(os.environ["NODE_DEBUG_DIR"])
name = Path(sys.argv[0]).name
if name == 'router_main':
    if (d / 'fail-router').exists(): sys.exit(7)
    if os.fork() == 0:
        os.setsid()
        name = 'native'
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
if name == 'platform_sim.py':
    with (d / 'bases').open('a') as f: print(os.environ['ACT_AUDIT_SEQUENCE_BASE'], file=f)
with (d / 'pids').open('a') as f: print(name, os.getpid(), file=f)
def stop(*unused):
    with (d / 'stops').open('a') as f: print(name, time.time_ns() // 1000000, file=f)
    sys.exit(0)
if name != 'native': signal.signal(signal.SIGTERM, stop)
if name == 'platform_sim.py': signal.signal(signal.SIGINT, stop)
while True: signal.pause()
"""


class PlatformOwnerTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.root = Path(tempfile.mkdtemp(prefix="dds-owner-")).resolve()
        self.addCleanup(shutil.rmtree, self.root)
        self.debug = self.root / "node"
        (self.debug / "logs").mkdir(parents=True)
        (self.root / "docker/connext-7.7").mkdir(parents=True)
        (self.root / "docker/connext-7.7/node-entrypoint.sh").symlink_to(ENTRYPOINT)
        for path in ["custom_router/build/router_main", "example/scripts/monitors/router_journal_subscriber.py",
                     "example/scripts/platform_gw_control.py", "example/sims/platform_sim.py"]:
            f = self.root / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("#!/usr/bin/env python3\n" + STANDIN)
            f.chmod(0o755)
        (self.root / "example/scripts/start_platform_sim.sh").write_text(
            'exec python3 "$ACT_WORKSPACE/example/sims/platform_sim.py" "$@"\n')
        # A detached native stand-in ignores TERM; shorten only this test's stop grace.
        self.owner = subprocess.Popen(
            [sys.executable, "-c",
             "import platform_dds_owner as m; m.STOP_GRACE=.35; m.main()"],
            env=dict(os.environ, PYTHONPATH=str(OWNER.parent), ACT_WORKSPACE=str(self.root),
                     NODE_DEBUG_DIR=str(self.debug), NODE_NAME="Platform_30", NODE_ID="30",
                     NODE_ROUTER_NAME="Router_30", NODE_ROLE="platform", ACT_RUN_ID="test-run",
                     PLATFORM_DDS_RESTART="1", EMANE_ENABLED="1", ROUTER_BACKEND="custom"))
        self.addCleanup(self.shutdown)
        self.path = self.debug / "restart.sock"
        for _ in range(100):
            try:
                self.request({})
                break
            except (FileNotFoundError, ConnectionRefusedError):
                self.assertIsNone(self.owner.poll())
                time.sleep(.025)
        else:
            self.fail("owner did not listen")

    def shutdown(self):
        self.owner.terminate()
        self.assertEqual(self.owner.wait(5), 0)
        self.assertFalse(self.path.exists())

    def request(self, obj):
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode() + b"\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(4)
            s.connect(str(self.path))
            s.sendall(data)
            s.shutdown(socket.SHUT_WR)
            with s.makefile("rb") as stream:
                return json.loads(stream.readline())

    def pids(self):
        return [(name, int(pid)) for name, pid in
                (line.split() for line in (self.debug / "pids").read_text().splitlines())]

    def test_scoped_validated_restart_replaces_whole_stack_after_stop(self):
        old = self.pids()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        for invalid in [dict(REQUEST, run_id="stale"), dict(REQUEST, platform_node="Platform_31"),
                        dict(REQUEST, operation="stop"), dict(REQUEST, command="false"),
                        b"not-json\n", b"x" * 1025 + b"\n", json.dumps(REQUEST).encode()]:
            self.assertIn("error", self.request(invalid))
        self.assertEqual(old, self.pids())
        before = time.time_ns() // 1_000_000
        reply = self.request(REQUEST)
        after = time.time_ns() // 1_000_000
        self.assertEqual(set(reply), {"accepted", "started_at_ms"})
        self.assertIs(reply["accepted"], True)
        first_stop = min(int(line.split()[1]) for line in (self.debug / "stops").read_text().splitlines())
        self.assertLessEqual(before, reply["started_at_ms"])
        self.assertLessEqual(reply["started_at_ms"], first_stop)
        self.assertLessEqual(first_stop, after)
        new = self.pids()[len(old):]
        self.assertEqual({name for name, _ in new},
                         {"router_main", "native", "router_journal_subscriber.py",
                          "platform_sim.py", "platform_gw_control.py"})
        self.assertEqual(sorted(name for name, _ in old), sorted(name for name, _ in new))
        self.assertEqual((self.debug / "bases").read_text().splitlines(), ["0", str(1 << 32)])
        for _, pid in old:
            self.assertFalse(Path(f"/proc/{pid}").exists())
        for _, pid in new:
            self.assertTrue(Path(f"/proc/{pid}").exists())

    def test_failed_launch_cleans_partial_stack_and_can_retry(self):
        (self.debug / "fail-router").touch()
        failure = self.request(REQUEST)
        self.assertIs(failure["launch_failed_no_workers"], True)
        first_stop = min(int(line.split()[1]) for line in (self.debug / "stops").read_text().splitlines())
        self.assertLessEqual(failure["started_at_ms"], first_stop)
        for _, pid in self.pids():
            self.assertFalse(Path(f"/proc/{pid}").exists())
        retry = dict(REQUEST, operation="retry", retry_token=failure["retry_token"])
        count = len(self.pids())
        for invalid in [REQUEST, dict(retry, run_id="stale"), dict(retry, platform_node="Platform_31"),
                        dict(retry, retry_token="expired"), dict(retry, extra=True)]:
            self.assertIn("error", self.request(invalid))
        self.assertEqual(len(self.pids()), count)
        second_failure = self.request(retry)
        self.assertEqual(second_failure["started_at_ms"], failure["started_at_ms"])
        self.assertNotEqual(second_failure["retry_token"], retry["retry_token"])
        (self.debug / "fail-router").unlink()
        self.assertIn("error", self.request(retry))
        retry.update(retry_token=second_failure["retry_token"])
        self.assertEqual(self.request(retry), {"accepted": True, "started_at_ms": failure["started_at_ms"]})
        live = self.pids()
        self.assertIn("error", self.request(retry))
        self.assertEqual(live, self.pids())

    def test_overlapping_request_does_not_restart_twice(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as first:
            first.settimeout(4)
            first.connect(str(self.path))
            first.sendall(json.dumps(REQUEST).encode() + b"\n")
            for _ in range(100):
                if (self.debug / "stops").exists():
                    break
                time.sleep(.005)
            self.assertIn("busy", self.request(REQUEST)["error"])
            with first.makefile("rb") as stream:
                self.assertTrue(json.loads(stream.readline())["accepted"])
        self.assertEqual(len(self.pids()), 10)
