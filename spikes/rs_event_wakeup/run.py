"""Run from the spike directory in a private network/IPC namespace."""
import json
import os
from pathlib import Path
import signal
import subprocess
import time
import xml.etree.ElementTree as ET

import rti.connextdds as d

ROOT = Path.cwd()
SETTLED = os.getenv("SETTLED") == "1"
OUT = ROOT / "evidence" / ("settled" if SETTLED else "initial")
OUT.mkdir(parents=True, exist_ok=True)
os.environ["SPIKE_PLUGIN_LIB"] = str(ROOT / "build/libspike_auto_processor.so")
RS = os.environ["NDDSHOME"] + "/bin/rtiroutingservice"
QOS = d.QosProvider("base.xml").participant_qos_from_profile("SpikeQos::udpv4_only")


def launch(mode, side, domain, log):
    cfg = ET.parse("base.xml")
    dr = cfg.find(".//domain_route")
    dr.find("participant/domain_id").text = str(domain)
    dr.remove(dr.find("participant[@name='lan_b']"))
    session = dr.find("session")
    tx, rx = session.findall("auto_topic_route")
    tx.set("name", "combined")
    tx.append(rx.find("output"))
    session.remove(rx)
    tx.find("output").set("participant", "lan_a")
    for f in tx.findall(".//allow_topic_name_filter"):
        f.text = "*Sensor"
    env = os.environ.copy()
    if mode.startswith("owned"):
        dr.remove(dr.find("participant[@name='wan']"))
        session.remove(session.find("topic_route"))
        env["OWN_WAN"] = "1"
    if mode.endswith("callback"):
        env["CALLBACK_ONLY"] = "1"
    path = ROOT / "build" / (side + ".xml")
    cfg.write(path)
    return subprocess.Popen([RS, "-cfgFile", str(path), "-cfgName", "SpikeAutoGateway",
                             "-appName", side, "-verbosity", "LOCAL:ERROR"],
                            env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


def run(mode):
    procs = []
    results = []
    try:
        for side, domain in [("A", 150), ("B", 151)]:
            with (OUT / f"{mode}-{side}.txt").open("w") as log:
                procs.append(launch(mode, side, domain, log))
        time.sleep(6 if SETTLED else 1.5)
        assert all(p.poll() is None for p in procs)
        a, b = d.DomainParticipant(150, QOS), d.DomainParticipant(151, QOS)
        active = {}

        def add(name, reverse=False):
            t = d.StructType(name + "Type")
            t.add_member(d.Member("id", d.Int32Type(), is_key=True))
            if name == "BetaSensor":
                t.add_member(d.Member("extra", d.Int32Type()))
            ta = d.DynamicData.Topic(a, name, t)
            tb = d.DynamicData.Topic(b, name, t)
            if reverse:
                reader = d.DynamicData.DataReader(tb)
                time.sleep(.2)
            writer = d.DynamicData.DataWriter(ta)
            if not reverse:
                time.sleep(.2)
                reader = d.DynamicData.DataReader(tb)
            active[name] = (writer, reader, d.DynamicData(t), ta, tb)
            time.sleep(.8)

        def phase(label):
            result = dict(phase=label, topics={})
            for name, (w, r, _, *_) in active.items():
                result["topics"][name] = dict(
                    readers=list(map(str, w.matched_subscriptions)),
                    writers=list(map(str, r.matched_publications)), sent=[], seen=[])
            for i in range(20):
                seq = 100 * (len(results) + 1) + i
                for name, (w, r, data, *_) in active.items():
                    data["id"] = seq
                    w.write(data)
                    result["topics"][name]["sent"].append(seq)
                time.sleep(.025)
            time.sleep(.2)
            for name, (_, r, *_) in active.items():
                result["topics"][name]["seen"] = [s.data["id"] for s in r.take() if s.info.valid]
            results.append(result)
            print(mode, label, {n: len(v["seen"]) for n, v in result["topics"].items()}, flush=True)

        add("AlphaSensor")
        phase("publisher-only")
        add("BetaSensor", reverse=True)
        phase("added")
        w, r, _, ta, tb = active.pop("BetaSensor")
        for obj in (w, r, ta, tb):
            obj.close()
        time.sleep(.5)
        phase("removed")
        add("BetaSensor")
        phase("returned")
        local = d.DynamicData.DataReader(active["AlphaSensor"][3])
        time.sleep(.7)
        phase("local-reader")
        local.close()
        (OUT / (mode + ".json")).write_text(json.dumps(results, indent=2) + "\n")
        a.close()
        b.close()
    finally:
        for p in procs:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGINT)
        for p in procs:
            print("exit", p.wait(timeout=12), flush=True)


for owner in ("hub", "owned"):
    for trigger in (("wait",) if SETTLED else ("callback", "wait")):
        run(owner + "-" + trigger)
