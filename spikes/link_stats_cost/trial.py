"""Time a fixed-rate command/ack stream with real, monitored six-topic gateways."""

from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, "/workspace/spikes/full_union_compression")
import runner as rig


def summary(values):
    ordered = sorted(values)
    return {"count": len(values), "mean": statistics.mean(values),
            **{f"p{p}": ordered[math.ceil(p / 100 * len(ordered)) - 1] for p in (50, 95, 99)},
            "max": ordered[-1]}


def main(label, platforms=2):
    if platforms not in (2, 6):
        raise ValueError("supported platform counts: 2, 6")
    nodes = (*rig.NODES, *((f"Platform_{i}", "platform", i + 82) for i in range(32, 30 + platforms)))
    assert {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}
    fields = json.loads(Path("/work/fields.json").read_text())
    assert bool(fields) == label.startswith("full")
    for i in range(1, 12):
        os.environ["WAN_PEER" + (str(i) if i > 1 else "")] = "[0-15]@builtin.udpv4://127.0.0.1"
        os.environ["WAN_PEER_V6" + (f"_{i}" if i > 1 else "")] = "::1"
    home = Path(os.environ["NDDSHOME"])
    exe, = (home / "resource/app/bin").glob("*/rtiroutingserviceapp")
    env = dict(os.environ, LD_LIBRARY_PATH=os.pathsep.join([
        str(home / "resource/app/lib" / exe.parent.name), str(home / "lib" / exe.parent.name),
        os.environ.get("LD_LIBRARY_PATH", "")]))
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp, ExitStack() as stack:
        directory = Path(tmp)
        procs, probes, monitors, logs = [], [], [], []
        for node, role, domain in nodes:
            path, _ = rig.prepare(node, role, domain, directory, "production")
            log = Path("/results") / f"{label}-{node}.log"
            stream = stack.enter_context(log.open("w"))
            proc = subprocess.Popen([exe, "-cfgFile", path, "-cfgName", "ACTGateway",
                                     "-verbosity", "WARN"], env=env, stdout=stream, stderr=subprocess.STDOUT)
            stack.callback(rig.stop, proc)
            procs.append(proc)
            logs.append(log)
            probe = rig.Probe(domain)
            stack.callback(probe.close)
            probes.append(probe)
            monitors.append(probe.reader("ActRouterLinkStats", "RouterLinkStats",
                                         rig.reader_qos("router_link_stats")))
        command = probes[0].writer("Mission", "control_command", rig.writer_qos("lan_event"))
        incoming = probes[1].reader("Mission", "control_command", rig.reader_qos("lan_event"))
        ack = probes[1].writer("PlatformCommandAck", "control_command_ack", rig.writer_qos("lan_event"))
        replies = probes[0].reader("PlatformCommandAck", "control_command_ack", rig.reader_qos("lan_event"))
        peers = [set() for _ in probes]

        def ready():
            for idx, monitor in enumerate(monitors):
                for data, info in monitor.take():
                    if info.valid and len(data["topic_stats"]) == 12:
                        peers[idx].add(data["peer_router"])
            return (all(len(names) == platforms for names in peers) and
                    all(w.publication_matched_status.current_count for w in (command, ack)) and
                    all(r.subscription_matched_status.current_count for r in (incoming, replies)))

        rig.wait(ready, "all peers with twelve endpoint rows at each gateway", timeout=60)
        # Prepare the exact workload before starting the timer.
        n = 2800
        requests = [rig.sample(probes, 0, seq, "small") for seq in range(n)]
        answers = [rig.sample(probes, 3, seq, "small") for seq in range(n)]
        sent, forwarded, finished = {}, {}, {}
        cadence = 10_000_000  # 100 commands/second, independent of responses
        origin = time.monotonic_ns()
        start = origin + 300 * cadence
        seq = 0
        while len(finished) < n:
            now = time.monotonic_ns()
            if now > origin + n * cadence + 5_000_000_000:
                raise TimeoutError((seq, len(forwarded), len(finished)))
            if seq < n and now >= origin + seq * cadence:
                if seq == 300:
                    cpu_start = rig.cpu(procs)
                sent[seq] = time.monotonic_ns()
                command.write(requests[seq])
                seq += 1
            for data, info in incoming.take():
                if info.valid:
                    k = int(data["audit_sequence"])
                    assert k in sent and k not in forwarded
                    forwarded[k] = time.monotonic_ns()
                    assert data == requests[k]
                    ack.write(answers[k])
            for data, info in replies.take():
                if info.valid:
                    k = int(data["audit_sequence"])
                    assert k in forwarded and k not in finished
                    finished[k] = time.monotonic_ns()
                    assert data == answers[k]
            time.sleep(.0002)
        end = time.monotonic_ns()
        cpu_s = rig.cpu(procs) - cpu_start
        sizes = []
        for i, monitor in enumerate(monitors):
            observed = set()
            for data, info in monitor.take():
                if not info.valid:
                    continue
                observed.add(data["peer_router"])
                rows = json.loads(data.to_json())["topic_stats"]
                assert {(r["direction"], r["topic_name"]) for r in rows} == {
                    (d, t) for d in ("reader", "writer") for t in rig.FAMILIES}
                for row in rows:
                    role = row["direction"]
                    if fields:
                        snap, = row[role + "_protocol"]
                        assert set(snap) == set(fields[role])
                        assert not row[("reader" if role == "writer" else "writer") + "_protocol"]
                    else:
                        assert role + "_protocol" not in row
                sizes.append(len(data.to_cdr_buffer()))
            assert observed == peers[i], (observed, peers[i])
        ticks = []
        for log in logs:
            text = log.read_text()
            assert not re.search(r"level=ERROR|\bFATAL\b|link_stats_write_failed", text), log
            node_ticks = [int(duration) / 1000 for stamp, duration in
                          re.findall(r"BENCH_TICK (\d+) (\d+)", text) if start <= int(stamp) <= end]
            assert len(node_ticks) >= 23, (log, len(node_ticks))
            ticks.extend(node_ticks)
        result = {"variant": label, "commands_per_second": 100, "nodes": len(nodes),
                  "measured_commands": n - 300, "exact_pairs_including_warmup": n,
                  "gateway_cpu_ms_per_second": cpu_s * 1e12 / (end - start),
                  "tick_us": summary(ticks), "cdr_bytes_per_peer_record": summary(sizes),
                  "protocol_fields": fields}
        for key, times in (("forward_ms", forwarded), ("rtt_ms", finished)):
            result[key] = summary([(times[k] - sent[k]) / 1e6 for k in range(300, n)])
        result["offer_lag_ms"] = summary([(sent[k] - origin - cadence * k) / 1e6 for k in range(300, n)])
        (Path("/results") / f"{label}.json").write_text(json.dumps(result, indent=2) + "\n")
        print(label, result["forward_ms"], result["tick_us"], flush=True)


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 2)
