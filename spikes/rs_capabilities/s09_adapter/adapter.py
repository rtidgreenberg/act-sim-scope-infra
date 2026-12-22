from common import *


def install(root):
    if not Path("pulse").exists():
        os.mkfifo("pulse")
    plugin=ET.SubElement(root.find("plugin_library"),"adapter_plugin",name="Pulse")
    ET.SubElement(plugin,"dll").text=str(Path("build/libpulse.so").resolve())
    ET.SubElement(plugin,"create_function").text="Pulse_create_adapter_plugin"
    dr=root.find(".//domain_route")
    conn=ET.Element("connection",name="door",plugin_name="SpikePlugins::Pulse")
    ET.SubElement(conn,"registered_type",name="WanEnvelope",type_name="WanEnvelope")
    dr.insert(0,conn)
    hub=dr.find("session/topic_route")
    hub.tag="route"
    hub.find("output").tag="dds_output"
    hub.remove(hub.find("input"))
    port=ET.Element("input",name="notify",connection="door")
    ET.SubElement(port,"stream_name").text="Pulse"
    ET.SubElement(port,"registered_type_name").text="WanEnvelope"
    ET.SubElement(port,"creation_mode").text="IMMEDIATE"
    hub.insert(1,port)
