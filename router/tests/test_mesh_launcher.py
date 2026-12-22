# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

import subprocess
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "example/scripts/run_container_baseline.sh"


class MeshLauncherTests(unittest.TestCase):
    def test_generated_gateway_slots_span_one_second(self):
        with tempfile.TemporaryDirectory(prefix="startup-compose-") as directory:
            root = Path(directory)
            scripts = root / "example/scripts"
            scripts.mkdir(parents=True)
            shutil.copyfile(RUNNER, scripts / RUNNER.name)
            (root / "router").symlink_to(ROOT / "router", target_is_directory=True)
            (root / "example/datamodel").symlink_to(
                ROOT / "example/datamodel", target_is_directory=True)
            (root / "example/qos").symlink_to(
                ROOT / "example/qos", target_is_directory=True)
            for count, dashboard in ((1, []), (6, ["--with-dashboard"])):
                work = root / "debug/render"
                subprocess.run(
                    ["bash", str(scripts / RUNNER.name), "render", "--emane",
                     "--router-backend", "routing_service", "--wan-contract", "six_channel",
                     "--platforms", str(count), "--workdir", str(work), *dashboard],
                    env={**os.environ, "CONNEXT_SHARED_DIR": "/unused-license"},
                    check=True, capture_output=True, text=True)
                services = yaml.safe_load((work / "compose.yaml").read_text())["services"]
                delays = [float(service["environment"]["WAN_STARTUP_DELAY_SEC"])
                          for service in services.values()]
                self.assertEqual(len(delays), count + 1)
                self.assertEqual(delays[0], 0)
                self.assertEqual(delays[-1], 1)
                self.assertNotIn("PLATFORM_DDS_RESTART", services["control-20"]["environment"])
                for name, service in services.items():
                    if name != "control-20":
                        self.assertEqual(service["environment"]["PLATFORM_DDS_RESTART"],
                                         "1" if dashboard else "0")
                for slot, delay in enumerate(delays):
                    self.assertAlmostEqual(delay, slot / count, places=8)

    def test_entrypoint_delays_actual_gateway_launch(self):
        with tempfile.TemporaryDirectory(prefix="startup-entrypoint-") as directory:
            root = Path(directory)
            for subdir in ("custom_router/build", "example/scripts/monitors", "example/qos"):
                (root / subdir).mkdir(parents=True)
            shutil.copyfile(ROOT / "example/qos/wan_policy.py",
                            root / "example/qos/wan_policy.py")
            router = root / "custom_router/build/router_main"
            router.write_text(
                "#!/usr/bin/env python3\nimport os,time\nfrom pathlib import Path\n"
                "Path(os.environ['NODE_DEBUG_DIR'],'started').write_text(str(time.monotonic()))\n"
                "time.sleep(1.2)\n")
            router.chmod(0o755)
            (root / "example/scripts/monitors/router_journal_subscriber.py").write_text(
                "import time; time.sleep(3)\n")
            (root / "example/scripts/start_control_sim.sh").write_text("sleep 3\n")
            entrypoint = ROOT / "docker/connext-7.7/node-entrypoint.sh"
            processes = []
            try:
                for delay in ("0", "1"):
                    debug = root / ("node-" + delay)
                    process = subprocess.Popen(
                        ["bash", str(entrypoint)],
                        env={**os.environ, "ACT_WORKSPACE": str(root), "NODE_DEBUG_DIR": str(debug),
                             "NODE_ROLE": "control", "NODE_ID": "20", "NODE_NAME": "StartupTest",
                             "ROUTER_BACKEND": "custom", "EMANE_ENABLED": "0",
                             "EMANE_TRAFFIC_MONITOR": "0", "MESH_DASHBOARD": "0",
                             "WAN_STARTUP_DELAY_SEC": delay},
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    processes.append((process, debug))
                for process, debug in processes:
                    stdout, stderr = process.communicate(timeout=8)
                    self.assertEqual(process.returncode, 0, stdout + stderr)
                started = [float((debug / "started").read_text()) for _, debug in processes]
                self.assertGreaterEqual(started[1] - started[0], 0.8)
                self.assertLess(started[1] - started[0], 1.5)
            finally:
                for process, _ in processes:
                    if process.poll() is None:
                        process.terminate()
                        process.communicate(timeout=5)

    def test_backend_validation_is_independent_of_argument_order(self):
        for options in (
            ["--router-backend", "routing_service", "--wan-contract", "six_channel"],
            ["--wan-contract", "six_channel", "--router-backend", "routing_service"],
        ):
            with self.subTest(options=options):
                result = subprocess.run(
                    ["bash", str(RUNNER), "render", "--emane", *options,
                     "--workdir", "/tmp/act-rs-parser-check"],
                    text=True, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("--workdir must be beneath", result.stderr)

    def test_processor_rejects_legacy_contract(self):
        result = subprocess.run(
            ["bash", str(RUNNER), "render", "--emane",
             "--router-backend", "routing_service", "--wan-contract", "legacy"],
            text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires --wan-contract six_channel", result.stderr)

    def test_default_render_uses_six_channel_and_ipv6(self):
        with tempfile.TemporaryDirectory(prefix="default-render-", dir=ROOT / "debug") as directory:
            work = Path(directory) / "render"
            subprocess.run(
                ["bash", str(RUNNER), "render", "--emane",
                 "--platforms", "2", "--workdir", str(work)],
                env={**os.environ, "CONNEXT_SHARED_DIR": "/unused-license"},
                check=True, capture_output=True, text=True)
            compose = yaml.safe_load((work / "compose.yaml").read_text())["services"]
            self.assertEqual(compose["control-20"]["environment"]["ROUTER_BACKEND"], "routing_service")
            self.assertEqual(compose["control-20"]["environment"]["EMANE_IPV6"], "fd42:88::1")
            self.assertEqual(compose["control-20"]["environment"]["WAN_PEER_V6"], "fd42:88::1")
            self.assertEqual(compose["control-20"]["environment"]["WAN_PEER_V6_2"], "fd42:88::2")
            self.assertIn("Control_20=fd42:88::1",
                          compose["control-20"]["environment"]["WAN_DELIVERY_NODES"])
            self.assertIn("Platform_30=fd42:88::2",
                          compose["control-20"]["environment"]["WAN_DELIVERY_NODES"])
            gw_xml = ROOT / "router/config/gateway.xml"
            self.assertTrue(gw_xml.is_file())
            rendered_xml = gw_xml.read_text()
            for service, identity in (("control-20", "Control_20"), ("platform-30", "Platform_30")):
                env = compose[service]["environment"]
                self.assertEqual(env["ROUTER_NAME"], identity)
                self.assertEqual(env["DESTINATION_FIELD"], "destination")
                self.assertNotIn("NODE_NAME", env)
                self.assertNotIn("NODE_ROUTER_NAME", env)
            self.assertNotIn("$(NODE_NAME)", rendered_xml)
            self.assertIn("<name>$(ROUTER_NAME)</name>", rendered_xml)
            self.assertIn('<auto_topic_route name="lan_auto">', rendered_xml)
            self.assertNotIn("binding.", rendered_xml)
            self.assertIn("$(LAN_DOMAIN)", rendered_xml)
            for family in ("High_Event", "High_State", "High_Periodic", "Low_Event", "Low_State", "Low_Periodic"):
                self.assertIn(f'name="wan_out_{family}"', rendered_xml)
