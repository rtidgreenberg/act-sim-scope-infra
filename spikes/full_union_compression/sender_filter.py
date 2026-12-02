"""Isolate periodic writer-side CFT behavior in two real IPv6 gateways."""

import argparse
from collections import Counter
from contextlib import ExitStack
import copy
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

import runner as rig
from traffic_accounting import cdr_body


COUNT = 12
MARKER = re.compile(rb"wireprobe-(idle|active|narrow)-(detail|status)-(\d{2})\x00")


def variant(path, bands, uncompressed):
    root = ET.parse(path)
    lib = root.find("./qos_library[@name='ACT_QOS_LIB']")
    base = "rs_three_topic_periodic"
    leaf = "rs_six_topic_p2_periodic"
    for name in (base, leaf):
        profile = copy.deepcopy(lib.find(f"qos_profile[@name='{name}']"))
        profile.set("name", name + "_probe")
        if name == leaf:
            profile.set("base_name", "ACT_QOS_LIB::" + base + "_probe")
        writer = profile.find("datawriter_qos")
        if name == base and uncompressed:
            writer.remove(writer.find("representation"))
        if name == leaf and bands:
            writer.remove(writer.find("multi_channel"))
            split = copy.deepcopy(lib.find(f"qos_profile[@name='{base}']/datawriter_qos/multi_channel"))
            for expression in split.iter("filter_expression"):
                expression.text = expression.text.replace("400", "250")
            writer.append(split)
        lib.append(profile)
    root.find(".//output[@name='wan_out_P2_Periodic']/datawriter_qos").set(
        "base_name", "ACT_QOS_LIB::" + leaf + "_probe")
    root.write(path)


def wire_counts(path):
    rows = subprocess.check_output([
        "tshark", "-2", "-r", str(path), "-Y", "rtps", "-T", "fields",
        "-e", "udp.dstport", "-e", "udp.payload"], text=True)
    counts = Counter()
    ports = set()
    for row in rows.splitlines():
        port, raw = row.split("\t")
        packet = bytes.fromhex(raw.replace(":", ""))
        if len(packet) < 20:
            continue
        for item in rig.submessages(packet):
            payload = item.get("payload", b"")
            if len(payload) < 8:
                continue
            if item.get("first") is not None:
                continue  # Probe originals are small, unfragmented samples.
            data = cdr_body(payload)
            if data is None:
                continue
            markers = set(MARKER.findall(data))
            if markers:
                assert len(markers) == 1, markers
                counts[markers.pop()] += 1
                ports.add(port)
    assert len(ports) == 1, ("expected a single remote WAN destination", ports)
    return counts


def run(bands, uncompressed):
    home = Path(os.environ["NDDSHOME"])
    executable, = (home / "resource/app/bin").glob("*/rtiroutingserviceapp")
    arch = executable.parent.name
    env = dict(os.environ, LD_LIBRARY_PATH=os.pathsep.join([
        str(home / "resource/app/lib" / arch), str(home / "lib" / arch),
        os.environ.get("LD_LIBRARY_PATH", "")]))
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as cleanup:
        work = Path(tmp)
        probes = []
        logs = []
        for node, role, domain in rig.NODES[:2]:
            path, _ = rig.prepare(node, role, domain, work, "production")
            if (bands or uncompressed) and role == "platform":
                variant(path, bands, uncompressed)
            log = work / (node + ".log")
            logs.append(log)
            output = cleanup.enter_context(log.open("w"))
            process = subprocess.Popen([str(executable), "-cfgFile", str(path),
                                        "-cfgName", "ACTGateway", "-verbosity", "WARN"],
                                       env=env, stdout=output, stderr=subprocess.STDOUT)
            cleanup.callback(rig.stop, process)
            probe = rig.Probe(domain)
            cleanup.callback(probe.close)
            probes.append(probe)
        rig.wait(lambda: all("rs.gateway.started" in p.read_text() for p in logs), "startup")
        c2, platform = probes
        topics = {"status": ("PlatformStatus", "platform_init_status"),
                  "detail": ("PlatformDetailStatus", "platform_detail_status")}
        writers = {k: platform.writer(*t, rig.writer_qos("lan_event")) for k, t in topics.items()}
        readers = {k: c2.reader(*t, rig.reader_qos("lan_event")) for k, t in topics.items()}
        rig.wait(lambda: all(w.publication_matched_status.current_count for w in writers.values()),
                 "local input matches")

        def send(key, seq, marker, active=False):
            sample = platform.sample(topics[key][1], source="Platform_30", source_node="Platform_30",
                                     audit_sequence=seq, sent_at_ns=time.time_ns(), run_id=marker)
            if key == "status":
                sample["mission_phase"] = "ORBIT" if active else "IDLE"
                sample["mission_id"] = "probe-mission" if active else ""
            writers[key].write(sample)

        def warm():
            send("status", 1, "warmup")
            return any(info.valid for _, info in readers["status"].take())

        rig.wait(warm, "C2 receiving idle high-level status")
        capture = work / "wire.pcapng"
        capture_log = work / "capture.log"
        with capture_log.open("w") as log:
            proc = subprocess.Popen(["dumpcap", "-i", "lo", "-f", "ip6 and udp dst portrange 35150-35399",
                                     "-a", "duration:90", "-w", str(capture)], stderr=log)
            try:
                rig.wait(lambda: capture.exists() and capture.stat().st_size > 0, "capture ready", 5)
                seen = Counter()
                for i, stage in enumerate(("idle", "active", "narrow")):
                    seq = 2 + i * (COUNT + 1)
                    time.sleep(1.1)
                    send("status", seq, "transition", stage == "active")
                    rig.wait(lambda: any(info.valid and sample["audit_sequence"] == seq
                                         for sample, info in readers["status"].take()),
                             "C2 observed transition")
                    time.sleep(1)
                    for n in range(COUNT):
                        time.sleep(1.1)  # Outside the native periodic input time filter.
                        for key in topics:
                            send(key, seq + 1 + n, f"wireprobe-{stage}-{key}-{n:02}", stage == "active")
                        time.sleep(0.2)
                        for reader in readers.values():
                            for sample, info in reader.take():
                                if info.valid and str(sample["run_id"]).startswith("wireprobe-"):
                                    seen[str(sample["run_id"])] += 1
                time.sleep(2)  # Allow the capture buffer to drain before SIGINT.
            finally:
                rig.stop(proc)
        rig.capture_drops(capture_log)
        counts = wire_counts(capture)
        expected_lan = Counter()
        expected_wire = Counter()
        for stage in ("idle", "active", "narrow"):
            for key in topics:
                for n in range(COUNT):
                    if key == "status" or stage == "active":
                        expected_lan[f"wireprobe-{stage}-{key}-{n:02}"] += 1
                    if key == "status" or stage == "active" or bands:
                        expected_wire[stage.encode(), key.encode(), f"{n:02}".encode()] += 1
            totals = Counter()
            for (phase, topic, _), count in counts.items():
                if phase == stage.encode():
                    totals[topic] += count
            print(f"bands={bands} uncompressed={uncompressed} {stage}: WAN status/detail "
                  f"{totals[b'status']}/{totals[b'detail']}", flush=True)
        assert seen == expected_lan, (seen - expected_lan, expected_lan - seen)
        assert counts == expected_wire, (counts - expected_wire, expected_wire - counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bands", action="store_true", help="restore the former P2_Periodic split")
    parser.add_argument("--uncompressed", action="store_true")
    args = parser.parse_args()
    run(args.bands, args.uncompressed)
