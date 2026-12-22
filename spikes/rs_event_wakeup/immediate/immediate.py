"""Run from the spike directory in a private network/IPC namespace."""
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
    for family in ("Event", "State", "Periodic"):
        route = copy.deepcopy(tx)
        route.set("name", family)
        for f in route.findall(".//allow_topic_name_filter"):
            f.text = "*" + family
        out = route.find("output")
        out.find("creation_mode").text = "IMMEDIATE"
        out.find("auto_configure_qos").text = "false"
        out.insert(3, ET.Element("datawriter_qos", base_name="Probe::"+family))
        session.append(route)
    for port, tag in (("input","datareader_qos"), ("output","datawriter_qos")):
        ET.SubElement(session.find("topic_route/"+port), tag, base_name="Probe::Event")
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
    def start(side, domain):
        with (OUT / (side+".txt")).open("w") as log:
            procs.append(launch(side, domain, log))
    def logged(side, msg):
        return msg in (OUT / (side+".txt")).read_text()
    try:
        start("A",150)
        if SETTLED:
            start("B",151)
        a,b = [d.DomainParticipant(i,QOS) for i in (150,151)]
        qos = d.QosProvider("profiles.xml")
        def topic(name, family):
            t = d.StructType(name+"Type")
            t.add_member(d.Member("id",d.Int32Type(),is_key=True))
            ta = d.DynamicData.Topic(a,name,t)
            tb = d.DynamicData.Topic(b,name,t)
            profile = "Probe::"+family
            w = d.DynamicData.DataWriter(d.Publisher(a),ta,qos.datawriter_qos_from_profile(profile))
            def reader():
                r = d.DynamicData.DataReader(d.Subscriber(b),tb,qos.datareader_qos_from_profile(profile))
                wait(lambda: len(r.matched_publications)==1)
                return r
            wait(lambda: len(w.matched_subscriptions)==1)
            def send(ids):
                data = d.DynamicData(t)
                for i in ids:
                    data["id"]=i
                    w.write(data)
                print(name,"sent",list(ids),"matches",len(w.matched_subscriptions))
            return send,reader
        def seen(r):
            time.sleep(1)
            print("seen",[s.data["id"] for s in r.take() if s.info.valid])
        event,read = topic("AlphaEvent","Event")
        if not SETTLED:
            event([0])
            wait(lambda: logged("A","TX AlphaEvent 0 peers 0"))
            start("B",151)
        r = read()
        for i in range(20,40):
            event([i])
            time.sleep(.3)
            if logged("B",f"RX AlphaEvent {i} "):
                break
        else:
            raise RuntimeError("WAN unavailable")
        seen(r)
        event(range(100,228))
        seen(r)
        periodic,pr = topic("BetaPeriodic","Periodic")
        p = pr()
        periodic(range(10))
        seen(p)
        for name in ("LateJoinState","GapState"):
            send,reader = topic(name,"State")
            if name=="GapState":
                first=reader()
                first.close()
                time.sleep(1)
            send([1])
            wait(lambda: logged("B","RX "+name+" 1 ") or logged("B","NO_OUTPUT "+name))
            late=reader()
            seen(late)
            late.close()
        a.close()
        b.close()
    finally:
        for proc in procs:
            if proc.poll() is None:
                os.killpg(proc.pid,signal.SIGINT)
        for proc in procs:
            print("exit",proc.wait(timeout=12))


run()
