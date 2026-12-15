#!/usr/bin/env python3
"""Empirical spike: 6 per-channel env vars concatenated into RS <allow_topic_name_filter>."""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import rti.connextdds as dds

SPIKE_XML = Path(__file__).resolve().parent / "spike_rs.xml"
RS_BIN = Path(os.environ["NDDSHOME"]) / "bin" / "rtiroutingservice"

ALL_TEST_TOPICS = [
    "Mission",
    "PlatformCommandAck",
    "LowEvt",
    "Team",
    "ContactReport",
    "LowSt",
    "PlatformStatus",
    "PlatformDetailStatus",
    "PlatformPowerStatus",
    "PlatformData",
    "UnlistedTopic",
]


def make_type():
    t = dds.StructType("SpikeMsg")
    t.add_member(dds.Member("seq", dds.Int32Type()))
    return t


def run_case(name, env_overrides, expected_routed, src_domain, dst_domain):
    print(f"\n=== {name} ===")
    env = os.environ.copy()
    env.update({
        "SPIKE_SRC_DOMAIN": str(src_domain),
        "SPIKE_DST_DOMAIN": str(dst_domain),
        "ACT_HIGH_EVENT_TOPICS": "",
        "ACT_LOW_EVENT_TOPICS": "",
        "ACT_HIGH_STATE_TOPICS": "",
        "ACT_LOW_STATE_TOPICS": "",
        "ACT_HIGH_PERIODIC_TOPICS": "",
        "ACT_LOW_PERIODIC_TOPICS": "",
    })
    env.update(env_overrides)

    expanded = ",".join(env[k] for k in (
        "ACT_HIGH_EVENT_TOPICS", "ACT_LOW_EVENT_TOPICS",
        "ACT_HIGH_STATE_TOPICS", "ACT_LOW_STATE_TOPICS",
        "ACT_HIGH_PERIODIC_TOPICS", "ACT_LOW_PERIODIC_TOPICS",
    ))
    print(f"  Expanded filter: {expanded!r}")

    log_path = Path(tempfile.gettempdir()) / f"spike_rs_{src_domain}.log"
    log_file = open(log_path, "w")
    proc = subprocess.Popen(
        [str(RS_BIN), "-cfgFile", str(SPIKE_XML), "-cfgName", "SpikeChannelFilter", "-verbosity", "WARN"],
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )

    received = set()
    rs_exited_early = None
    try:
        # Give RS a moment to parse XML & start
        time.sleep(1.5)
        if proc.poll() is not None:
            rs_exited_early = proc.returncode
        else:
            qp = dds.QosProvider(str(SPIKE_XML))
            pqos = qp.participant_qos_from_profile("SPIKE_QOS::loopback_udp")
            src_dp = dds.DomainParticipant(src_domain, pqos)
            dst_dp = dds.DomainParticipant(dst_domain, pqos)
            msg_type = make_type()

            writers = {}
            readers = {}
            for topic_name in ALL_TEST_TOPICS:
                st = dds.DynamicData.Topic(src_dp, topic_name, msg_type)
                dt = dds.DynamicData.Topic(dst_dp, topic_name, msg_type)
                writers[topic_name] = dds.DynamicData.DataWriter(dds.Publisher(src_dp), st)
                readers[topic_name] = dds.DynamicData.DataReader(dds.Subscriber(dst_dp), dt)

            # Pump samples for 4 seconds to allow ON_DOMAIN_MATCH route creation + delivery
            for seq in range(1, 9):
                for topic_name, w in writers.items():
                    s = dds.DynamicData(msg_type)
                    s["seq"] = seq
                    w.write(s)
                time.sleep(0.5)
                for topic_name, r in readers.items():
                    for sample in r.take():
                        if sample.info.valid:
                            received.add(topic_name)

            src_dp.close()
            dst_dp.close()
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        log_file.close()

    rs_log = log_path.read_text().strip()
    expected = set(expected_routed)
    ok = (rs_exited_early is None) and (received == expected)
    print(f"  RS exited early: {rs_exited_early}")
    print(f"  Expected routed: {sorted(expected)}")
    print(f"  Actually routed: {sorted(received)}")
    if received != expected:
        print(f"  MISSING: {sorted(expected - received)} | UNEXPECTED: {sorted(received - expected)}")
    if rs_log:
        print(f"  RS log:\n    " + "\n    ".join(rs_log.splitlines()[:10]))
    print(f"  RESULT: {'PASS' if ok else 'FAIL/DIFF'}")
    return ok


def main():
    cases = [
        (
            "Case 1: All 6 channel vars populated",
            {
                "ACT_HIGH_EVENT_TOPICS": "Mission,PlatformCommandAck",
                "ACT_LOW_EVENT_TOPICS": "LowEvt",
                "ACT_HIGH_STATE_TOPICS": "Team,ContactReport",
                "ACT_LOW_STATE_TOPICS": "LowSt",
                "ACT_HIGH_PERIODIC_TOPICS": "PlatformStatus",
                "ACT_LOW_PERIODIC_TOPICS": "PlatformDetailStatus,PlatformData",
            },
            ["Mission", "PlatformCommandAck", "LowEvt", "Team", "ContactReport",
             "LowSt", "PlatformStatus", "PlatformDetailStatus", "PlatformData"],
            150, 151,
        ),
        (
            "Case 2: Sparse/empty vars (leading, consecutive, trailing commas)",
            {
                "ACT_HIGH_EVENT_TOPICS": "",
                "ACT_LOW_EVENT_TOPICS": "",
                "ACT_HIGH_STATE_TOPICS": "Team,ContactReport",
                "ACT_LOW_STATE_TOPICS": "",
                "ACT_HIGH_PERIODIC_TOPICS": "PlatformStatus",
                "ACT_LOW_PERIODIC_TOPICS": "",
            },
            ["Team", "ContactReport", "PlatformStatus"],
            152, 153,
        ),
        (
            "Case 3: Wildcard pattern inside a channel var (Platform*Status)",
            {
                "ACT_HIGH_EVENT_TOPICS": "Mission",
                "ACT_LOW_PERIODIC_TOPICS": "Platform*Status",
            },
            ["Mission", "PlatformStatus", "PlatformDetailStatus", "PlatformPowerStatus"],
            154, 155,
        ),
        (
            "Case 4: All 6 channel vars empty (',,,,,')",
            {},
            [],
            156, 157,
        ),
        (
            "Case 5: Spaces around commas ('Mission, Team') — check if RS trims or silently misses!",
            {
                "ACT_HIGH_EVENT_TOPICS": "Mission, PlatformCommandAck",
                "ACT_HIGH_STATE_TOPICS": " Team , ContactReport ",
            },
            ["Mission", "PlatformCommandAck", "Team", "ContactReport"],
            158, 159,
        ),
    ]
    results = [run_case(*c) for c in cases]
    print(f"\nSummary: {sum(results)}/{len(results)} matched expected")


if __name__ == "__main__":
    main()
