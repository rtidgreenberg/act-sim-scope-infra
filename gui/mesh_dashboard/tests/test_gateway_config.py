# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Tests for Milestone U3 Gateway Config Builder, validation, export, and live control."""

import io
import tarfile
import threading
import unittest
from unittest.mock import Mock, patch

from aiohttp.test_utils import TestClient, TestServer

from gui.mesh_dashboard.server.gateway_config import (
    RADIO_PRESETS,
    default_draft,
    export_bundle_tar_gz,
    validate_draft,
)
from gui.mesh_dashboard.tests.http_fixture import http_bridge_module


class GatewayConfigValidationTests(unittest.TestCase):
    def test_destination_field_must_be_a_single_member_name(self):
        for field in ("", "header.target", "1target", None):
            result = validate_draft(dict(default_draft(), destination_field=field))
            self.assertFalse(result["valid"])
            self.assertIn("destination_field", result["errors"][0])

    def test_presets_have_valid_consistent_values(self):
        self.assertEqual(
            set(RADIO_PRESETS),
            {"tactical_rf_2mbps", "constrained_rf_256kbps", "satcom_high_latency", "bench_loopback"},
        )
        for name, spec in RADIO_PRESETS.items():
            self.assertGreaterEqual(spec["wan_bandwidth_bps"], 2000000, name)
            self.assertEqual(spec["wan_bandwidth_bps"] % 800, 0, name)
            self.assertGreaterEqual(spec["wan_timeout_sec"], 5, name)
            self.assertGreaterEqual(spec["wan_hb_period_sec"], 1, name)

    def test_default_draft_validates_with_real_qos_provider_and_exports_bundle(self):
        import rti.connextdds as dds

        draft = default_draft()
        res = validate_draft(draft, qos_provider_cls=dds.QosProvider)
        self.assertTrue(res["valid"], res["errors"])
        self.assertIn("High_State", res["xml_preview"])
        self.assertIn("ROUTER_NAME=Node_30", res["env_preview"])
        self.assertNotIn("NODE_NAME=", res["env_preview"])
        self.assertIn("rtiroutingservice", res["run_script"])

        filename, raw = export_bundle_tar_gz(draft, qos_provider_cls=dds.QosProvider)
        self.assertTrue(filename.endswith("-bundle.tar.gz"))
        slug = res["slug"]
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
            names = set(tar.getnames())
            bundled_xml = tar.extractfile(f"{slug}/{slug}.xml").read().decode("utf-8")
            bundled_env = tar.extractfile(f"{slug}/.env").read().decode("utf-8")
        for expected in (
            f"{slug}/{slug}.xml",
            f"{slug}/{slug}.types.xml",
            f"{slug}/act_qos_profiles.xml",
            f"{slug}/.env",
            f"{slug}/run.sh",
            f"{slug}/README.md",
        ):
            self.assertIn(expected, names)
        self.assertIn(f"{slug}.types.xml", bundled_xml)
        self.assertIn("$(PLUGIN_LIB)", bundled_xml)
        self.assertNotIn("/example/datamodel/gen/ActTypes.xml", bundled_xml)
        self.assertIn("<name>HIGH_EVENT_TOPICS</name>", bundled_xml)
        self.assertIn("Mission", bundled_xml)
        self.assertIn("WAN_PEER_V6=fd42:88::1", bundled_env)
        self.assertNotIn("builtin.udpv6://", bundled_env)

    def test_draft_from_router_xml_expands_configuration_variables(self):
        import rti.connextdds as dds
        from gui.mesh_dashboard.server.gateway_config import (
            DEFAULT_GATEWAY_XML,
            draft_from_router_xml,
        )
        for role in ("platform", "control"):
            draft = draft_from_router_xml(DEFAULT_GATEWAY_XML, role=role)
            self.assertIsInstance(draft["lan_domain"], int)
            self.assertIsInstance(draft["wan_domain"], int)
            self.assertEqual(draft["wan_domain"], 200)
            self.assertGreater(len(draft["bindings"]), 0, role)
            res = validate_draft(draft, qos_provider_cls=dds.QosProvider)
            self.assertTrue(res["valid"], f"{role}: {res['errors']}")
            self.assertIn("<name>HIGH_EVENT_TOPICS</name>\n        <value>Mission,Team</value>",
                          res["xml_preview"])
            filename, raw = export_bundle_tar_gz(draft, qos_provider_cls=dds.QosProvider)
            self.assertTrue(filename.endswith("-bundle.tar.gz"))
            self.assertGreater(len(raw), 0)

    def test_invalid_draft_returns_structured_errors(self):
        draft = default_draft()
        draft["lan_domain"] = 250  # > 232 RTPS wrap ceiling
        draft["wan_bandwidth_bps"] = 2000123  # not a multiple of 800
        draft["bindings"].append(dict(draft["bindings"][0]))  # duplicate topic
        res = validate_draft(draft)
        self.assertFalse(res["valid"])
        joined = " | ".join(res["errors"])
        self.assertIn("lan_domain", joined)
        self.assertIn("800", joined)
        self.assertIn("duplicate topic_name", joined)


class GatewayConfigHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.module = http_bridge_module()
        b = object.__new__(self.module.DdsBridge)
        b.ws_clients = set()
        b.start_poll_thread = Mock()
        b.cache_lock = threading.Lock()
        b.cache = {}
        b.mesh_received_at = {}
        b.delivery_config = {}
        b.system_config = {"available": True, "sections": []}
        b.router_config_path = None
        b.participant = None
        b.control_request_type = None
        b.control_requester = Mock()
        b.control_lock = threading.Lock()
        self.bridge = b

        patcher = patch.object(self.module.dds, "DynamicData", lambda _: {}, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        dur_patcher = patch.object(self.module.dds, "Duration", Mock(), create=True)
        dur_patcher.start()
        self.addCleanup(dur_patcher.stop)

        self.client = TestClient(TestServer(self.module.build_app(b, self.module.DEFAULT_STATIC_DIR)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_draft_discover_validate_and_live_control_routes(self):
        resp = await self.client.get("/api/gateway_config/draft")
        self.assertEqual(resp.status, 200)
        draft = await resp.json()
        self.assertIn("bindings", draft)
        self.assertIn("presets", draft)

        disc = await self.client.get("/api/gateway_config/discover")
        self.assertEqual(disc.status, 200)
        self.assertEqual((await disc.json())["topics"], [])

        bad = dict(draft, lan_domain=999)
        bad_resp = await self.client.post("/api/gateway_config/validate", json=bad)
        self.assertEqual(bad_resp.status, 400)
        self.assertFalse((await bad_resp.json())["valid"])

        reply = Mock()
        reply.info.valid = True
        reply.data = {
            "accepted": True,
            "source_node": "Control_20",
            "state_revision": 42,
            "message": "publications updated",
            "active_teams": [],
            "async_bandwidth_bps": 4000000,
            "publications": [{
                "topic_name": "ContactReport",
                "enabled": True,
                "wan_channel": "High_Event",
                "min_separation_ms": 0,
                "audience_scope": "team",
                "lan_matched": True,
            }],
            "subscriptions": [],
        }
        self.bridge.control_requester.send_request.return_value = "req-1"
        self.bridge.control_requester.receive_replies.return_value = [reply]
        live = await self.client.post(
            "/api/gateway_config/live_control",
            json={
                "operation": "set_publications",
                "replace_all": False,
                "publications": [{
                    "topic_name": "ContactReport",
                    "enabled": True,
                    "wan_channel": "High_Event",
                    "min_separation_ms": -1,
                }],
            },
        )
        self.assertEqual(live.status, 200, await live.text())
        body = await live.json()
        self.assertTrue(body["accepted"])
        self.assertEqual(body["state_revision"], 42)
        self.assertEqual(body["publications"][0]["wan_channel"], "High_Event")


if __name__ == "__main__":
    unittest.main()
