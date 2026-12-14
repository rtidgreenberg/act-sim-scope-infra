# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Own a platform's four DDS processes, never its EMANE radio or traffic collector."""

import asyncio
import ctypes
import fcntl
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import stat
import subprocess
import sys
import time


WORKERS = ("router", "journal_subscriber", "simulator", "mesh_control")
STOP_GRACE = 12  # The native Routing Service launcher has its own 10-second grace.
KILL_GRACE = 2


class Stack:
    def __init__(self, debug, entrypoint):
        self.debug = debug
        self.entrypoint = entrypoint
        self.processes = {}
        self.generation = 0

    async def start(self):
        (self.debug / "simulator_ready").unlink(missing_ok=True)
        env = dict(os.environ, ACT_AUDIT_SEQUENCE_BASE=str(self.generation << 32))
        self.generation += 1
        for name in WORKERS:
            with (self.debug / "logs" / f"{name}.log").open("ab") as log:
                self.processes[name] = subprocess.Popen(
                    ["bash", self.entrypoint, "--dds-worker", name], env=env,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        # Catch immediate exec/config failures. DDS discovery is not a launch acknowledgment.
        await asyncio.sleep(.25)
        failed = self.failed()
        if failed:
            raise RuntimeError(f"{failed} exited during launch")

    def failed(self):
        return next((name for name, p in self.processes.items() if p.poll() is not None), None)

    def children(self):
        for proc in self.processes.values():
            proc.poll()
        # As a Linux child subreaper we also own native service processes whose
        # launcher exited, even when they created their own session/process group.
        if all(proc.returncode is not None for proc in self.processes.values()):
            try:
                while os.waitpid(-1, os.WNOHANG)[0]:
                    pass
            except ChildProcessError:
                pass
        return [int(pid) for pid in Path("/proc/thread-self/children").read_text().split()]

    async def stop(self):
        if self.processes:
            (self.debug / "simulator_ready").unlink(missing_ok=True)
        for sig, timeout in ((signal.SIGTERM, STOP_GRACE), (signal.SIGKILL, KILL_GRACE)):
            signalled = set()
            deadline = time.monotonic() + timeout
            while True:
                children = set(self.children())
                if not children:
                    self.processes.clear()
                    return
                for pid in children - signalled:
                    try:
                        simulator = self.processes.get("simulator")
                        # The simulator's graceful exit is KeyboardInterrupt;
                        # the other workers explicitly handle SIGTERM.
                        os.kill(pid, signal.SIGINT if sig == signal.SIGTERM
                                and simulator and pid == simulator.pid else sig)
                    except ProcessLookupError:
                        pass
                signalled = children
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(.05)
        raise RuntimeError("DDS processes still present after bounded shutdown")


async def serve(stack, run, node):
    closing = asyncio.Event()
    lock = asyncio.Lock()
    monitor = True
    retry = None
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, closing.set)

    async def handle(reader, writer):
        nonlocal monitor, retry
        try:
            line = await asyncio.wait_for(reader.readuntil(b"\n"), 2)
            request = json.loads(line)
            identity = {"run_id": run, "platform_node": node}
            relaunch = retry is not None and request == dict(identity, operation="retry", retry_token=retry[0])
            if not relaunch and request != dict(identity, operation="restart"):
                raise ValueError("invalid run, platform or operation")
            if closing.is_set() or lock.locked():
                raise ValueError("DDS owner busy")
            async with lock:
                if relaunch:
                    if stack.children():
                        raise ValueError("DDS workers present; relaunch refused")
                    _, started = retry
                    retry = None
                else:
                    if not monitor or stack.failed():
                        raise ValueError("DDS stack is not running normally")
                    monitor = False
                    started = time.time_ns() // 1_000_000
                    await stack.stop()
                if closing.is_set():
                    raise ValueError("DDS owner shutting down")
                try:
                    await stack.start()
                    monitor = True
                except Exception as error:
                    await stack.stop()
                    retry = (secrets.token_urlsafe(24), started)
                    response = {"error": str(error), "launch_failed_no_workers": True,
                                "started_at_ms": started, "retry_token": retry[0]}
                else:
                    response = {"accepted": True, "started_at_ms": started}
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError,
                UnicodeError, json.JSONDecodeError, RecursionError):
            response = {"error": "expected one bounded newline-delimited JSON request"}
        except (OSError, ValueError, RuntimeError) as error:
            response = {"error": str(error)}
        try:
            writer.write(json.dumps(response).encode() + b"\n")
            await asyncio.wait_for(writer.drain(), 1)
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()

    path = stack.debug / "restart.sock"
    # Lock the directory itself; only one harness owner may reclaim a stale socket.
    directory = os.open(stack.debug, os.O_RDONLY | os.O_DIRECTORY)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        bound = False
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if path.exists() and stat.S_ISSOCK(path.lstat().st_mode):
                path.unlink()
            mask = os.umask(0o177)
            try:
                listener.bind(str(path))
                bound = True
            finally:
                os.umask(mask)
            listener.setblocking(False)
            await stack.start()
            async with await asyncio.start_unix_server(handle, sock=listener, limit=1024):
                while not closing.is_set():
                    await asyncio.sleep(.2)
                    if monitor and not lock.locked() and (failed := stack.failed()):
                        monitor = False
                        print(f"DDS worker {failed} exited; stopping remaining workers", file=sys.stderr)
                        async with lock:
                            try:
                                await stack.stop()
                            except (OSError, RuntimeError) as error:
                                print(f"DDS cleanup failed: {error}", file=sys.stderr)
        finally:
            closing.set()
            if bound:
                path.unlink(missing_ok=True)
            try:
                async with lock:
                    await stack.stop()
            finally:
                os.close(directory)


def main():
    env = os.environ
    if (env["NODE_ROLE"] != "platform" or env["EMANE_ENABLED"] != "1"
            or env["PLATFORM_DDS_RESTART"] != "1" or not env["ACT_RUN_ID"]
            or env["NODE_ID"] not in {str(i) for i in range(30, 100)}
            or env["NODE_NAME"] != "Platform_" + env["NODE_ID"]):
        raise ValueError("expected restart-enabled platform and nonempty harness run identity")
    # PR_SET_CHILD_SUBREAPER: never allow an orphaned native Routing Service
    # from the previous DDS generation to escape the stop-before-launch barrier.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0):
        raise OSError(ctypes.get_errno(), "cannot own descendant DDS processes")
    workspace = Path(env.get("ACT_WORKSPACE", "/workspace"))
    stack = Stack(Path(env["NODE_DEBUG_DIR"]), workspace / "docker/connext-7.7/node-entrypoint.sh")
    asyncio.run(serve(stack, env["ACT_RUN_ID"], env["NODE_NAME"]))


if __name__ == "__main__":
    main()
