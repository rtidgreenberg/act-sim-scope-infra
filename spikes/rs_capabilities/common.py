"""Shared service lifecycle and DDS fixtures. Run from the disposable workspace."""
import copy
import json
import os
from pathlib import Path
import signal
import subprocess
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
import rti.connextdds as d

clock = time.monotonic
sleep = time.sleep
os.environ["SPIKE_PLUGIN_LIB"]=str(Path("build/libspike_auto_processor.so").resolve())
pq = d.QosProvider("base.xml").participant_qos_from_profile("SpikeQos::udpv4_only")
qos = d.QosProvider("profiles.xml")
names = ["Probe%d" % i for i in range(4)]
domain = "ON_DOMAIN_MATCH"
modes = [domain, "ON_ROUTE_MATCH", "ON_DOMAIN_OR_ROUTE_MATCH",
         "ON_DOMAIN_AND_ROUTE_MATCH", "IMMEDIATE"]


def wait(test, seconds=4):
    end = clock()+seconds
    while clock()<end:
        if test():
            return True
        sleep(.02)
    return False


def session(parent, name, ms=0):
    s = ET.SubElement(parent,"session",name=name)
    ET.SubElement(ET.SubElement(s,"thread_pool"),"size").text="1"
    if ms:
        s.append(ET.fromstring(f"<periodic_action><sec>0</sec><nanosec>{ms*1000000}</nanosec></periodic_action>"))
    return s


def config(kind, ms=0, pair=None, profile="Event"):
    root = ET.parse("base.xml").getroot()
    root.insert(1, ET.parse("profiles.xml").find("qos_library"))
    typ = root.find("types/struct")
    typ.clear()
    typ.set("name","WanEnvelope")
    ET.SubElement(typ,"member",name="id",type="long")
    dr = root.find(".//domain_route")
    dr.remove(dr.find("participant[@name='lan_b']"))
    old = dr.find("session")
    dr.remove(old)
    s = session(dr,"main",ms)
    hub = old.find("topic_route")
    if kind not in ("output","exact","matrix","explicit"):
        s.append(hub)
        for side, tag in (("input","datareader_qos"),("output","datawriter_qos")):
            ET.SubElement(hub.find(side),tag,base_name="Probe::"+(profile if side=="output" else "Event"))
    tx,rx = old.findall("auto_topic_route")
    rx.find("output").set("participant","lan_a")
    for port in (tx.find("input"),rx.find("output")):
        port.find("allow_topic_name_filter").text="Probe*"
    if kind in ("output","exact"):
        for name in names if kind=="exact" else ["Probe*"]:
            route=copy.deepcopy(rx)
            route.set("name",name.replace("*","All"))
            route.find("output/allow_topic_name_filter").text=name
            s.append(route)
    elif kind in ("split","sessions","named"):
        for route in (tx,rx):
            dest=session(dr,route.get("name")) if kind=="sessions" else s
            if kind=="named" and route is rx:
                for name in names:
                    clone=copy.deepcopy(rx)
                    clone.set("name",name)
                    clone.find("output/allow_topic_name_filter").text=name
                    dest.append(clone)
            else:
                dest.append(route)
    elif kind!="explicit":
        tx.append(rx.find("output"))
        s.append(tx)
        if pair:
            for side,mode in zip(("input","output"),pair):
                port=tx.find(side)
                port.find("creation_mode").text=mode
                port.find("auto_configure_qos").text="false"
    return root


types = {}
def topic(p,name,typename="ProbeType"):
    t=d.StructType(typename)
    t.add_member(d.Member("id",d.Int32Type()))
    if os.getenv("KEYED") and name.startswith("Probe"):
        t.add_member(d.Member("key_id",d.Int32Type(),is_key=True))
    types[name] = t
    return d.DynamicData.Topic(p,name,t)


def sample(t,i):
    x=d.DynamicData(types[t.name])
    x["id"]=i
    return x


def metrics(pid):
    # The launcher shell stays alive. Measure its multi-threaded service child.
    members=[p.read_text().split() for p in Path("/proc").glob("[0-9]*/stat")]
    stat=max((row for row in members if int(row[4])==pid),key=lambda row:int(row[19]))
    assert int(stat[19])>1, stat[:2]
    return [round((int(stat[13])+int(stat[14]))/os.sysconf("SC_CLK_TCK"),3),
            int(stat[23])*os.sysconf("SC_PAGE_SIZE")//1024,int(stat[19])]


@contextmanager
def service(case,root,**env):
    path=Path("logs")/case
    path.parent.mkdir(exist_ok=True)
    ET.ElementTree(root).write(str(path)+".xml")
    result={"case":case}
    def trace():
        return [l.split("CAP ",1)[1] for l in path.read_text(errors="replace").splitlines() if "CAP " in l]
    with path.open("w") as log:
        p=subprocess.Popen([os.environ["NDDSHOME"]+"/bin/rtiroutingservice","-cfgFile",str(path)+".xml",
                            "-cfgName","SpikeAutoGateway","-verbosity","LOCAL:ERROR"],
                           env=dict(os.environ,**env),
                           stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        try:
            yield result,trace,p
        finally:
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGINT)
            try:
                result["exit"]=p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid,signal.SIGKILL)
                result["exit"]=p.wait()
            lines=trace()
            result["events"]=[l for l in lines if " SCAN " not in l][:90]
            result["event_count"]=len(lines)
            print(json.dumps(result),flush=True)
