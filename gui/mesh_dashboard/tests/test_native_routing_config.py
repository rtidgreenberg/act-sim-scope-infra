# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Static Routing Service gateway.xml configuration snapshots; no DDS entities are created."""

from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

from gui.mesh_dashboard.server.delivery_config import load_delivery_config, load_router_config
from gui.mesh_dashboard.server.gateway_config import default_draft, draft_from_router_xml, validate_draft
from gui.mesh_dashboard.server.system_config import load_system_config


ROOT = Path(__file__).resolve().parents[3]
GATEWAY_XML = ROOT / "router/config/gateway.xml"


def has_connext():
    try:
        import rti.connextdds  # noqa: F401
        return True
    except ImportError:
        return False


class StaticGatewayXmlTests(unittest.TestCase):
    def test_static_gateway_xml_has_auto_topic_route_and_zero_app_bindings(self):
        text = GATEWAY_XML.read_text(encoding="utf-8")
        self.assertNotIn("<name>auto_discover</name>", text)
        self.assertNotIn("<name>runtime_mode</name>", text)
        self.assertIn('<auto_topic_route name="lan_auto">', text)
        for var in (
            "$(HIGH_EVENT_TOPICS)",
            "$(LOW_EVENT_TOPICS)",
            "$(HIGH_STATE_TOPICS)",
            "$(LOW_STATE_TOPICS)",
            "$(HIGH_PERIODIC_TOPICS)",
            "$(LOW_PERIODIC_TOPICS)",
        ):
            self.assertIn(var, text)
        self.assertIn("$(PERIODIC_MIN_SEPARATION_MS)", text)
        self.assertIn("$(EXCLUDED_LAN_TOPICS)", text)
        self.assertNotIn("binding.", text)
        ET.fromstring(text)

    @unittest.skipUnless(has_connext(), "installed Connext binding required; no DDS entities created")
    def test_static_gateway_xml_resolves_six_channel_qos_and_flow_controller(self):
        import rti.connextdds as dds
        delivery = load_delivery_config(GATEWAY_XML, dds.QosProvider, dds.Duration.infinite)
        self.assertTrue(delivery.get("available"), delivery)
        system = load_system_config(GATEWAY_XML, dds.QosProvider, dds.Duration.infinite)
        self.assertTrue(system.get("available"), system)
        sections = {section["id"]: section for section in system["sections"]}
        overview = {row[0]: row[1] for row in sections["system"]["rows"]}
        self.assertEqual(overview["WAN contract"], "Six-channel (WanFrame)")
        self.assertEqual(
            overview["WAN flow controller"],
            "DDS_HPF_FLOW_CONTROLLER_SCHED_POLICY (2500 B / 10 ms)",
        )
        wan_writers = {row[0]: row[-1] for row in sections["wan-qos"]["rows"] if row[1] == "Writer"}
        self.assertEqual(wan_writers["High_Event"], "192 (DSCP 48)")

    @unittest.skipUnless(has_connext(), "installed Connext binding required; no DDS entities created")
    def test_validate_draft_parameterizes_static_gateway_xml_without_router_tooling(self):
        import rti.connextdds as dds
        draft = default_draft()
        draft["node_role"] = "platform"
        draft["router_name"] = "Robot_30"
        draft["destination_field"] = "target_robot"
        draft["teams"] = ["SEARCH", "SQUAD_1"]
        draft["lan_domain"] = 42
        draft["wan_domain"] = 202
        res = validate_draft(draft, qos_provider_cls=dds.QosProvider)
        self.assertTrue(res["valid"], res["errors"])
        with tempfile.TemporaryDirectory() as directory:
            xml_path = Path(directory) / "gateway.xml"
            xml_path.write_text(res["xml_preview"], encoding="utf-8")
            _, cfg, _, _ = load_router_config(xml_path, dds.QosProvider)
            self.assertEqual(cfg["node"]["name"], "Robot_30")
            self.assertEqual(cfg["node"]["role"], "platform")
            restored = draft_from_router_xml(xml_path)
            self.assertEqual(restored["router_name"], "Robot_30")
            self.assertEqual(restored["destination_field"], "target_robot")
            self.assertEqual(restored["teams"], ["SEARCH", "SQUAD_1"])
            self.assertIn("TEAMS=SEARCH,SQUAD_1", res["env_preview"])
            self.assertIn("DESTINATION_FIELD=target_robot", res["env_preview"])
            self.assertNotIn("node_name", restored)
            self.assertEqual(restored["lan_domain"], 42)
            self.assertEqual(restored["wan_domain"], 202)


if __name__ == "__main__":
    unittest.main()
