# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""End-to-end Routing Service test for libact_gateway_processor.so + gateway.xml."""

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_SO = ROOT / "router/build/libact_gateway_processor.so"
GATEWAY_XML = ROOT / "router/config/gateway.xml"
TYPES_XML = ROOT / "example/datamodel/gen/ActTypes.xml"
QOS_XML = ROOT / "example/qos/act_qos_profiles.xml"

SCRIPTS_DIR = ROOT / "example/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _routing_service_bin() -> str:
    nddshome = os.environ.get("NDDSHOME", "")
    candidate = Path(nddshome) / "bin/rtiroutingservice"
    return str(candidate) if candidate.is_file() else ""


def _can_run_live() -> bool:
    if not (PLUGIN_SO.is_file() and GATEWAY_XML.is_file() and _routing_service_bin()):
        return False
    try:
        import rti.connextdds  # noqa: F401
        import rti.rpc  # noqa: F401
        return True
    except ImportError:
        return False


@unittest.skipUnless(
    _can_run_live(),
    "Requires built libact_gateway_processor.so, rtiroutingservice, and rti.connextdds",
)
class GatewayProcessorE2ETests(unittest.TestCase):
    def test_auto_discover_forwarding_control_rpc_and_presence_stale(self):
        import rti.connextdds as dds
        from gw_orchestrator_policy import GatewayControlClient

        # Domains <= 232 (isolated from live 20/30/200 and custom_router 101-199).
        ctrl_lan_domain = 21
        plat30_lan_domain = 22
        plat31_lan_domain = 24
        wan_domain = 23

        with tempfile.TemporaryDirectory(prefix="act-rs-e2e-") as tmpdir:
            tmp = Path(tmpdir)
            base_env = {
                **os.environ,
                "NDDS_QOS_PROFILES": str(QOS_XML),
                "ACT_TYPES_XML": str(TYPES_XML),
                "ACT_PLUGIN_LIB": str(PLUGIN_SO),
                "ACT_WAN_DOMAIN": str(wan_domain),
                "ACT_WAN_QOS_PROFILE": "ACT_QOS_LIB::rs_six_topic_participant_v6",
                "ACT_LAN_QOS_PROFILE": "ACT_QOS_LIB::lan_router_participant",
                "WAN_PEER_V6": "::1",
            }

            def spawn_gateway(node_name: str, role: str, router_name: str, lan_domain: int):
                log_file = (tmp / f"{router_name}.log").open("w", encoding="utf-8")
                env = {
                    **base_env,
                    "ACT_NODE_NAME": node_name,
                    "ACT_ROLE": role,
                    "ACT_ROUTER_NAME": router_name,
                    "ACT_LAN_DOMAIN": str(lan_domain),
                }
                proc = subprocess.Popen(
                    [
                        _routing_service_bin(),
                        "-cfgFile",
                        f"{TYPES_XML};{GATEWAY_XML}",
                        "-cfgName",
                        "ACTGateway",
                        "-verbosity",
                        "1",
                    ],
                    env=env,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    text=True,
                    start_new_session=True,
                )
                return proc, log_file

            def stop_gateway(proc: subprocess.Popen):
                if proc.poll() is not None:
                    return
                try:
                    os.killpg(proc.pid, signal.SIGINT)
                    proc.wait(timeout=8)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait(timeout=5)

            ctrl_proc, ctrl_log = spawn_gateway(
                "Control_20", "control", "ctrl-gw", ctrl_lan_domain
            )
            plat30_proc, plat30_log = spawn_gateway(
                "Platform_30", "platform", "plat30-gw", plat30_lan_domain
            )
            plat31_proc, plat31_log = spawn_gateway(
                "Platform_31", "platform", "plat31-gw", plat31_lan_domain
            )

            qos_provider = dds.QosProvider(str(QOS_XML))
            types_provider = dds.QosProvider(str(TYPES_XML))
            lan_dp_qos = qos_provider.participant_qos_from_profile(
                "ACT_QOS_LIB::lan_router_participant"
            )
            ctrl_dp = None
            plat_dp = None
            ctrl_rpc = None
            plat_rpc = None
            try:
                ctrl_dp = dds.DomainParticipant(ctrl_lan_domain, lan_dp_qos)
                plat_dp = dds.DomainParticipant(plat30_lan_domain, lan_dp_qos)

                # Define an application struct NOT present in ActTypes.xml to prove
                # zero-schema TypeLookup + binary WanFrame tunneling.
                sensor_type = dds.StructType("CustomSensorSample")
                sensor_type.add_member(
                    dds.Member("sensor_id", dds.StringType(64), is_key=True)
                )
                sensor_type.add_member(dds.Member("reading", dds.Float64Type()))

                plat_topic = dds.DynamicData.Topic(
                    plat_dp, "CustomSensorTelemetry", sensor_type
                )
                ctrl_topic = dds.DynamicData.Topic(
                    ctrl_dp, "CustomSensorTelemetry", sensor_type
                )
                writer_qos = qos_provider.datawriter_qos_from_profile(
                    "ACT_QOS_LIB::lan_status"
                )
                reader_qos = qos_provider.datareader_qos_from_profile(
                    "ACT_QOS_LIB::lan_status"
                )
                plat_writer = dds.DynamicData.DataWriter(
                    dds.Publisher(plat_dp), plat_topic, writer_qos
                )
                ctrl_reader = dds.DynamicData.DataReader(
                    dds.Subscriber(ctrl_dp), ctrl_topic, reader_qos
                )

                gw_status_type = types_provider.type("RouterStatus")
                status_reader_qos = qos_provider.datareader_qos_from_profile(
                    "ACT_QOS_LIB::router_admin_status"
                )
                ctrl_status_reader = dds.DynamicData.DataReader(
                    dds.Subscriber(ctrl_dp),
                    dds.DynamicData.Topic(ctrl_dp, "GwStatus", gw_status_type),
                    status_reader_qos,
                )

                ctrl_rpc = GatewayControlClient(
                    ctrl_dp, types_provider, "Control_20", timeout_sec=5.0
                )
                plat_rpc = GatewayControlClient(
                    plat_dp, types_provider, "Platform_30", timeout_sec=5.0
                )

                # Wait for auto_topic_route to discover TX on Platform_30 & RX on Control_20
                # and forward samples across the 6-channel WAN.
                sample = dds.DynamicData(sensor_type)
                sample["sensor_id"] = "depth-1"
                sample["reading"] = 42.5
                received = None
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline and received is None:
                    self.assertIsNone(ctrl_proc.poll(), "Control gateway exited early")
                    self.assertIsNone(plat30_proc.poll(), "Platform_30 gateway exited early")
                    self.assertIsNone(plat31_proc.poll(), "Platform_31 gateway exited early")
                    plat_writer.write(sample)
                    for item in ctrl_reader.take():
                        if item.info.valid:
                            received = (
                                item.data["sensor_id"],
                                float(item.data["reading"]),
                            )
                            break
                    time.sleep(0.1)
                self.assertEqual(received, ("depth-1", 42.5))

                # Verify GW_SET_BANDWIDTH_BPS scales token-bucket period below 819.2 kbps.
                bw_reply = plat_rpc.set_bandwidth_bps(256000)
                self.assertIsNotNone(bw_reply)
                self.assertTrue(bool(bw_reply["accepted"]), bw_reply["message"])
                self.assertEqual(int(bw_reply["async_bandwidth_bps"]), 256000)

                # Verify GwStatus reports auto-discovered routes (`routes` + `n_routes > 0`),
                # both peers `PRESENCE_ALIVE`, and sender-side CFT observations.
                latest_status = None
                peers_alive = False
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    for st in ctrl_status_reader.take():
                        if st.info.valid:
                            latest_status = st.data
                    if latest_status is not None:
                        route_names = [
                            r["route_name"] for r in latest_status["routes"]
                        ]
                        peer_map = {
                            p["health.router"]: p for p in latest_status["peers"]
                        }
                        p30 = peer_map.get("Platform_30/plat30-gw")
                        p31 = peer_map.get("Platform_31/plat31-gw")
                        if (
                            "CustomSensorTelemetry.rx" in route_names
                            and int(latest_status["observer_wan_writer_filters_age_ms"]) >= 0
                            and p30 is not None
                            and p31 is not None
                            and int(p30["presence"]) == 0  # PRESENCE_ALIVE
                            and int(p31["presence"]) == 0  # PRESENCE_ALIVE
                            and int(p30["health.n_routes"]) >= 1
                        ):
                            peers_alive = True
                            break
                    plat_writer.write(sample)
                    time.sleep(0.2)
                self.assertTrue(
                    peers_alive,
                    "Control_20 never observed both Platform_30 and Platform_31 ALIVE",
                )

                # Abruptly SIGKILL both peers simultaneously (no graceful unregister;
                # WAN participant lease is 300 s) so both miss the 10 s High_Periodic
                # Deadline together, proving coalesced deadline misses transition
                # BOTH peers to PRESENCE_STALE.
                for proc in (plat30_proc, plat31_proc):
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait(timeout=5)
                both_stale = False
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline and not both_stale:
                    for st in ctrl_status_reader.take():
                        if not st.info.valid:
                            continue
                        peer_states = {
                            p["health.router"]: int(p["presence"])
                            for p in st.data["peers"]
                        }
                        if (
                            peer_states.get("Platform_30/plat30-gw") == 1
                            and peer_states.get("Platform_31/plat31-gw") == 1
                        ):
                            both_stale = True
                            break
                    time.sleep(0.25)
                self.assertTrue(
                    both_stale,
                    "Control_20 did not transition both SIGKILLed peers to PRESENCE_STALE",
                )
            finally:
                for client in (ctrl_rpc, plat_rpc):
                    if client is not None:
                        client.close()
                for dp in (ctrl_dp, plat_dp):
                    if dp is not None:
                        dp.close()
                for proc, handle in (
                    (ctrl_proc, ctrl_log),
                    (plat30_proc, plat30_log),
                    (plat31_proc, plat31_log),
                ):
                    stop_gateway(proc)
                    handle.close()


if __name__ == "__main__":
    unittest.main()
