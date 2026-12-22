"""Run from the spike directory in a private network/IPC namespace."""
import os
from pathlib import Path
import signal
import subprocess
import time
import xml.etree.ElementTree as ET

import rti.connextdds as d

ROOT = Path.cwd()
ORDER = os.environ["ORDER"]
if ORDER == "stale":
    os.environ["KEEP_STALE"] = "1"
if ORDER == "filter":
    os.environ["NO_REQUEST"] = "1"
OUT = ROOT / "evidence" / ORDER
OUT.mkdir(parents=True, exist_ok=True)
os.environ["SPIKE_PLUGIN_LIB"] = str(ROOT / "build/libspike_auto_processor.so")
RS = os.environ["NDDSHOME"] + "/bin/rtiroutingservice"
QOS = d.QosProvider("base.xml").participant_qos_from_profile("SpikeQos::udpv4_only")


def launch(side, domain, log):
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
    import copy
    cfg.getroot().insert(1, ET.parse("profiles.xml").find("qos_library"))
    session.remove(tx)
    for family in ("State",):
        route = copy.deepcopy(tx)
        route.set("name", family)
        for f in route.findall(".//allow_topic_name_filter"):
            f.text = "ProbeState"
        out = route.find("output")
        out.find("creation_mode").text = "IMMEDIATE"
        out.find("auto_configure_qos").text = "false"
        out.insert(3, ET.Element("datawriter_qos", base_name="Probe::"+family))
        session.append(route)
    for port, tag in (("input","datareader_qos"), ("output","datawriter_qos")):
        ET.SubElement(session.find("topic_route/"+port), tag, base_name="Probe::Event")
    session.insert(1, ET.fromstring("<periodic_action><sec>0</sec><nanosec>50000000</nanosec></periodic_action>"))
    ET.SubElement(ET.SubElement(session.find("topic_route/input"), "content_filter"), "expression").text = "topic = \x27Request\x27"
    path = OUT / (side + ".xml")
    cfg.write(path)
    return subprocess.Popen([RS, "-cfgFile", str(path), "-cfgName", "SpikeAutoGateway",
                             "-appName", side, "-verbosity", "LOCAL:ERROR"],
                            env=dict(os.environ, CALLBACK_ONLY="1"), stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)


def wait(test):
    end = time.monotonic()+10
    while not test():
        if time.monotonic()>end:
            raise TimeoutError(test)
        time.sleep(.05)


def run():
    procs = []
    def logged(side, msg, count=1):
        return (OUT / (side+".txt")).read_text().count(msg) >= count

    try:
        def start(side):
            with (OUT / (side+".txt")).open("w") as log:
                procs.append(launch(side, 150 if side=="A" else 151, log))
            wait(lambda: logged(side, "MATCH 0 FILTER"))
        start("A")
        if ORDER != "cold":
            start("B")
        a,b = [d.DomainParticipant(i,QOS) for i in (150,151)]
        qos = d.QosProvider("profiles.xml")
        t = d.StructType("ProbeType")
        t.add_member(d.Member("id",d.Int32Type(),is_key=True))
        t.add_member(d.Member("version",d.Int32Type()))
        ta = d.DynamicData.Topic(a,"ProbeState",t)
        tb = d.DynamicData.Topic(b,"ProbeState",t)
        def join(n, count=1):
            r = d.DynamicData.DataReader(d.Subscriber(b),tb,qos.datareader_qos_from_profile("Probe::State"))
            wait(lambda: len(r.matched_publications)==1 and logged("B",f"MATCH {n} FILTER",count))
            return r

        def read(r, label):
            values = []
            end = time.monotonic()+1.2
            while time.monotonic()<end:
                for s in r.take():
                    if s.info.valid:
                        values.append((s.data["id"],s.data["version"]))
                time.sleep(.01)
            print(label,values)

        if ORDER=="reader":
            r=join(1)
            wait(lambda: logged("B","RX Done"))
        w = d.DynamicData.DataWriter(d.Publisher(a),ta,qos.datawriter_qos_from_profile("Probe::State"))
        wait(lambda: len(w.matched_subscriptions)==1)
        def write(key,v):
            data = d.DynamicData(t)
            data["id"],data["version"]=key,v
            w.write(data)
            wait(lambda: logged("A",f"CACHE {key} {v}"))
            return data
        write(1,1)
        if ORDER=="cold":
            start("B")
        if ORDER!="reader":
            time.sleep(1)
            r=join(1)
        read(r,"first")
        old=write(2,1)
        read(r,"live")
        other=join(2)
        r.close()
        wait(lambda: logged("B","MATCH 1 FILTER",2))
        read(other,"remaining")
        other.close()
        wait(lambda: logged("B","MATCH 0 FILTER",2))
        time.sleep(.5)
        write(1,2)
        write(1,3)
        w.dispose_instance(w.lookup_instance(old))
        wait(lambda: logged("A","ERASE 2"))
        time.sleep(.5)
        last=join(1,3)
        read(last,"rejoin")
        write(2,2)
        read(last,"revive")
        last.close()
        wait(lambda: logged("B","MATCH 0 FILTER",3))
        a.close()
        b.close()
    finally:
        for p in procs:
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGINT)
        for p in procs:
            print("exit",p.wait(timeout=12))


run()
