#!/usr/bin/env python3
"""Empirical spike: one-sided <auto_topic_route> (input-only + output-only)
bridging arbitrary LAN DynamicTypes onto a single shared WanEnvelope topic."""
import os
import subprocess
import sys
import time
import rti.connextdds as dds

SPIKE_DIR = os.path.dirname(os.path.abspath(__file__))
BUILD_DIR = "/tmp/spike_rs_auto_build"
PLUGIN_LIB = os.path.join(BUILD_DIR, "libspike_auto_processor.so")
XML_PATH = os.path.join(SPIKE_DIR, "spike_router.xml")


def make_udpv4_pqos():
    qos = dds.DomainParticipantQos()
    qos.transport_builtin.mask = dds.TransportBuiltinMask.UDPv4
    return qos


def main():
    env = os.environ.copy()
    env["SPIKE_PLUGIN_LIB"] = PLUGIN_LIB
    rs_bin = os.path.join(env["NDDSHOME"], "bin", "rtiroutingservice")
    rs_log = open("/tmp/spike_rs.log", "w")
    rs = subprocess.Popen(
        [rs_bin, "-cfgFile", XML_PATH, "-cfgName", "SpikeAutoGateway", "-verbosity", "2"],
        env=env,
        stdout=rs_log,
        stderr=subprocess.STDOUT,
    )
    time.sleep(2.0)
    if rs.poll() is not None:
        rs_log.close()
        print("RS EXITED EARLY:", rs.returncode)
        print(open("/tmp/spike_rs.log").read())
        return 1

    # Arbitrary runtime DynamicType NEVER mentioned in spike_router.xml!
    sensor_type = dds.StructType("AlphaSensorType")
    sensor_type.add_member(dds.Member("sensor_id", dds.StringType(64), is_key=True))
    sensor_type.add_member(dds.Member("reading", dds.Float64Type()))

    p_a = dds.DomainParticipant(150, make_udpv4_pqos())
    p_b = dds.DomainParticipant(151, make_udpv4_pqos())

    t_allow_a = dds.DynamicData.Topic(p_a, "AlphaSensor", sensor_type)
    t_block_a = dds.DynamicData.Topic(p_a, "BlockedInternal", sensor_type)
    t_allow_b = dds.DynamicData.Topic(p_b, "AlphaSensor", sensor_type)
    t_block_b = dds.DynamicData.Topic(p_b, "BlockedInternal", sensor_type)

    w_allow = dds.DynamicData.DataWriter(t_allow_a)
    w_block = dds.DynamicData.DataWriter(t_block_a)
    r_allow = dds.DynamicData.DataReader(t_allow_b)
    r_block = dds.DynamicData.DataReader(t_block_b)

    received_allow = []
    received_block = []
    for i in range(10):
        s1 = dds.DynamicData(sensor_type)
        s1["sensor_id"] = "S1"
        s1["reading"] = 42.0 + i
        w_allow.write(s1)

        s2 = dds.DynamicData(sensor_type)
        s2["sensor_id"] = "B1"
        s2["reading"] = 99.0 + i
        w_block.write(s2)

        time.sleep(0.4)
        for sample in r_allow.take():
            if sample.info.valid:
                received_allow.append((sample.data["sensor_id"], sample.data["reading"]))
        for sample in r_block.take():
            if sample.info.valid:
                received_block.append((sample.data["sensor_id"], sample.data["reading"]))
        if received_allow:
            break

    p_a.close()
    p_b.close()
    rs.terminate()
    try:
        rs.wait(timeout=5)
    except subprocess.TimeoutExpired:
        rs.kill()
        rs.wait()
    rs_log.close()
    out = open("/tmp/spike_rs.log").read()

    print("=== RS OUTPUT ===")
    print(out)
    print(f"=== RESULT === received_allow={received_allow} received_block={received_block}")
    return 0 if (received_allow and not received_block) else 1


if __name__ == "__main__":
    sys.exit(main())
