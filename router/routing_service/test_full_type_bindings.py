"""Prepared non-ACT bindings; native traffic requires a private network namespace."""

from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET

import yaml

from run import preflight, write_bundle


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).parent / "fixtures/full_type_bindings.xml"
ACT_TYPES = ROOT / "harness_v2/datamodel/gen/ActTypes.xml"
CUSTOM_CASES = (
    ("command", "DeviceCommands", "DeviceCommand", "device_command", "request_id", "event_high"),
    ("status", "DeviceUpdates", "DeviceStatus", "device_status", "device_id", "periodic_normal"))
ACT_CASES = (
    ("command", "Mission", "control_command", "command", "source", "event_high"),
    ("status", "PlatformPowerStatus", "platform_power_status", "power", "source", "periodic_normal"))


def properties(node, domain, act=False, monitoring=False, types_uri=None):
    result = {
        "act.version": "1", "act.types_uri": str(types_uri or (ACT_TYPES if act else FIXTURE)),
        "act.node": node, "act.role": "platform", "act.router": "rs",
        "act.wan_contract": "three_topic_union", "act.receive_policy": "static",
        "act.monitoring": "true" if monitoring else "false", "act.admin_participant": "lan",
        "act.lan_participant": "lan", "act.lan_domain": str(domain),
        "act.wan_participant": "wan", "act.wan_domain": "102",
    }
    for identifier, topic, type_name, branch, key, channel in ACT_CASES if act else CUSTOM_CASES:
        prefix = f"act.binding.{identifier}."
        result.update({prefix + field: value for field, value in {
            "topic_name": topic, "type": type_name, "branch": branch, "instance_id": key,
            "channel": channel, "tx.port": "input_" + identifier, "tx.recipients": "global",
            "rx.port": "output_" + identifier, "rx.recipients": "global",
        }.items()})
    return result


@unittest.skipUnless(os.environ.get("ACT_RS_BUILD_DIR"), "requires a fresh native processor build")
class FullTypeConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.build = Path(os.environ["ACT_RS_BUILD_DIR"]).resolve()
        work = tempfile.TemporaryDirectory(dir=os.environ.get("ACT_RS_TEST_WORKDIR", "."))
        self.addCleanup(work.cleanup)
        self.work = Path(work.name).resolve()

    def combined_types_xml(self):
        target = self.work / "custom_with_monitoring.types.xml"
        if target.exists():
            return target
        base = ET.parse(ACT_TYPES).getroot()
        base_types = base.find("types")
        existing = {el.attrib.get("name") for el in base_types}
        for el in ET.parse(FIXTURE).getroot().find("types"):
            if el.attrib.get("name") in ("DeviceCommand", "SensorReading", "DeviceStatus") and el.attrib.get("name") not in existing:
                base_types.append(el)
        ET.ElementTree(base).write(target, encoding="utf-8", xml_declaration=True)
        return target

    def model(self, node="DeviceA", domain=103, act=False, dotted=False,
              contract="three_topic_union", monitoring=False):
        path = self.work / (node + ".yaml")
        types_uri = self.combined_types_xml() if (monitoring and not act) else None
        config = properties(node, domain, act, monitoring=monitoring, types_uri=types_uri)
        config["act.wan_contract"] = contract
        if dotted:
            config["act.binding.command.topic_name"] = "devices.commands"
            config["act.binding.status.topic_name"] = "devices.updates"
        path.write_text(yaml.safe_dump(config))
        generated = subprocess.run(
            [str(self.build / "act_rs_config"), "--properties", str(path)],
            text=True, capture_output=True, check=True, cwd=ROOT)
        model = yaml.safe_load(generated.stdout)
        model["qos_libraries"] = [str(ROOT / "harness_v2/qos/act_qos_profiles.xml")]
        for participant in model["participants"]:
            participant["profile"] = "ACT_QOS_LIB::" + (
                "router_journal_participant" if participant["name"] == "lan"
                else "wan_three_topic_participant")
            participant["partitions"] = [] if participant["name"] == "lan" else ["SHARED"]
        for port in model["inputs"] + model["outputs"]:
            port["profile"] = "ACT_QOS_LIB::lan_event"
        for family in model["wan"]:
            family["profile"] = (family["writer_profile"] if contract == "six_topic_union"
                                 else "ACT_QOS_LIB::" + {
                "Event": "wan_three_topic_event" if contract == "three_topic_union" else "wan_event",
                "State": "wan_union_contacts", "Status": "wan_union_periodic",
                "Periodic": "wan_union_periodic"}[family["name"]])
        return model

    def test_native_model_render_and_frozen_bundle(self):
        model = self.model()
        path = write_bundle(model, self.build / "libact_gateway_processor.so",
                            True, self.work / "gateway.xml")
        prepared = preflight(path)
        self.assertEqual(prepared["act.binding.command.type"], "DeviceCommand")
        self.assertEqual(prepared["act.binding.status.instance_id"], "device_id")
        self.assertEqual(Path(prepared["act.types_uri"]).read_bytes(), FIXTURE.read_bytes())
        self.assertEqual({family["name"] for family in model["wan"]}, {"Event", "State", "Periodic"})

    def test_native_dotted_topic_bundle_preserves_binding_ids(self):
        model = self.model(dotted=True)
        path = write_bundle(model, self.build / "libact_gateway_processor.so",
                            True, self.work / "dotted.xml")
        prepared = preflight(path)
        self.assertEqual(prepared["act.binding.command.topic_name"], "devices.commands")
        self.assertEqual(prepared["act.binding.status.topic_name"], "devices.updates")
        again = self.work / "again.yaml"
        again.write_text(yaml.safe_dump(prepared))
        generated = subprocess.run(
            [str(self.build / "act_rs_config"), "--properties", str(again)],
            text=True, capture_output=True, check=True, cwd=ROOT)
        self.assertEqual(yaml.safe_load(generated.stdout)["properties"], prepared)
        self.assertEqual({port["topic"] for port in model["inputs"]},
                         {"devices.commands", "devices.updates"})

    def test_native_registry_rejects_insufficient_capacities(self):
        cases = [
            (envelope, field, minimum - 1, field)
            for envelope in ("WanEvent", "WanStatus")
            for field, minimum in (("source_id", 255), ("original_topic", 255),
                                   ("instance_id", 512), ("source_role", 255), ("run_id", 255))
        ] + [
            ("WanAudience", "destination_ids", 15, "sequence"),
            ("WanAudience", "destination_ids", 254, "string"),
            ("DeviceCommand", "request_id", 513, "key"),
        ]
        for structure, field, bound, kind in cases:
            with self.subTest(structure=structure, field=field, bound=bound, kind=kind):
                root = ET.parse(FIXTURE)
                member = root.find(f"./types/struct[@name='{structure}']/member[@name='{field}']")
                member.set("sequenceMaxLength" if kind == "sequence" else "stringMaxLength",
                           str(bound))
                xml = self.work / "capacity.xml"
                root.write(xml)
                config = properties("DeviceGateway", 103)
                config["act.types_uri"] = str(xml)
                path = self.work / "capacity.yaml"
                path.write_text(yaml.safe_dump(config))
                result = subprocess.run(
                    [str(self.build / "act_rs_config"), "--properties", str(path)],
                    text=True, capture_output=True, cwd=ROOT)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("capacity", result.stderr)

    def test_native_registry_accepts_exact_capacity_key(self):
        root = ET.parse(FIXTURE)
        root.find("./types/struct[@name='DeviceCommand']/member[@name='request_id']").set(
            "stringMaxLength", "512")
        xml = self.work / "boundary.xml"
        root.write(xml)
        result = subprocess.run(
            [str(self.build / "test_full_type_bindings"), str(xml)],
            text=True, capture_output=True, cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_native_registry_rejects_malformed_prepared_schemas(self):
        for name in ("missing_key", "integer_key", "extra_key", "missing_metadata",
                     "wrong_metadata", "duplicate_member_id", "duplicate_label", "multiple_labels",
                     "default_label", "negative_label"):
            with self.subTest(schema=name):
                root = ET.parse(FIXTURE).getroot()
                command = root.find("./types/struct[@name='DeviceCommand']")
                envelope = root.find("./types/struct[@name='WanEvent']")
                union = root.find("./types/union[@name='DeviceEvents']")
                if name == "missing_key":
                    command.find("member[@name='request_id']").attrib.pop("key")
                elif name == "integer_key":
                    field = command.find("member[@name='request_id']")
                    field.set("type", "int32")
                    field.attrib.pop("stringMaxLength")
                elif name == "extra_key":
                    command.find("member[@name='opcode']").set("key", "true")
                elif name == "missing_metadata":
                    envelope.remove(envelope.find("member[@name='sent_at_ns']"))
                elif name == "wrong_metadata":
                    envelope.find("member[@name='schema_version']").set("type", "uint64")
                elif name == "multiple_labels":
                    union.find("case").insert(1, ET.Element("caseDiscriminator", value="42"))
                elif name in ("default_label", "negative_label"):
                    union.find("case/caseDiscriminator").set(
                        "value", "default" if name == "default_label" else "-1")
                else:
                    case = ET.SubElement(union, "case")
                    ET.SubElement(case, "caseDiscriminator", value="41" if name == "duplicate_label" else "42")
                    ET.SubElement(case, "member", name="other", id="17" if name == "duplicate_member_id" else "18",
                                  type="nonBasic", nonBasicTypeName="DeviceCommand")
                xml = self.work / (name + ".xml")
                ET.ElementTree(root).write(xml)
                config = properties("DeviceA", 103)
                config["act.types_uri"] = str(xml)
                path = self.work / (name + ".yaml")
                path.write_text(yaml.safe_dump(config))
                result = subprocess.run(
                    [str(self.build / "act_rs_config"), "--properties", str(path)],
                    text=True, capture_output=True, cwd=ROOT)
                self.assertNotEqual(result.returncode, 0, name)
                self.assertTrue(result.stderr.strip(), name)

    @unittest.skipUnless(os.environ.get("ACT_RS_SCHEMA_ISOLATED") == "1",
                         "requires an owned private network namespace")
    def test_native_processor_command_and_nested_status_round_trip(self):
        self.native_round_trip()

    @unittest.skipUnless(os.environ.get("ACT_RS_SCHEMA_ISOLATED") == "1",
                         "requires an owned private network namespace")
    def test_native_processor_existing_act_command_and_status_round_trip(self):
        self.native_round_trip(act=True)

    @unittest.skipUnless(os.environ.get("ACT_RS_SCHEMA_ISOLATED") == "1",
                         "requires an owned private network namespace")
    def test_native_processor_dotted_topics_round_trip(self):
        self.native_round_trip(dotted=True)

    @unittest.skipUnless(os.environ.get("ACT_RS_SCHEMA_ISOLATED") == "1",
                         "requires an owned private network namespace")
    def test_native_six_topic_common_type_custom_round_trip(self):
        self.native_round_trip(contract="six_topic_union")

    @unittest.skipUnless(os.environ.get("ACT_RS_SCHEMA_ISOLATED") == "1",
                         "requires an owned private network namespace")
    def test_native_six_topic_common_type_act_round_trip(self):
        self.native_round_trip(act=True, contract="six_topic_union")

    def test_custom_bindings_allow_monitoring_only_for_six_topic_union(self):
        model = self.model(contract="six_topic_union", monitoring=True)
        self.assertTrue(model["presence"])
        self.assertEqual(model["properties"]["act.monitoring"], "true")
        wan_by_name = {family["name"]: family for family in model["wan"]}
        self.assertIn("RouterConfig", wan_by_name["High_State"]["expression"])
        self.assertIn("RouterHealth", wan_by_name["High_Periodic"]["expression"])
        path = write_bundle(model, self.build / "libact_gateway_processor.so",
                            False, self.work / "custom_monitored.xml")
        prepared = preflight(path)
        self.assertEqual(prepared["act.monitoring"], "true")
        self.assertEqual(prepared["act.binding.command.type"], "DeviceCommand")

        legacy_path = self.work / "legacy_monitored.yaml"
        legacy_cfg = properties("DeviceA", 103, act=False, monitoring=True,
                                types_uri=self.combined_types_xml())
        legacy_cfg["act.wan_contract"] = "three_topic_union"
        legacy_path.write_text(yaml.safe_dump(legacy_cfg))
        rejected = subprocess.run(
            [str(self.build / "act_rs_config"), "--properties", str(legacy_path)],
            text=True, capture_output=True, cwd=ROOT)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("monitoring=false", rejected.stderr)

    @unittest.skipUnless(os.environ.get("ACT_RS_SCHEMA_ISOLATED") == "1",
                         "requires an owned private network namespace")
    def test_native_six_topic_custom_with_monitoring(self):
        self.native_round_trip(contract="six_topic_union", monitoring=True)

    @unittest.skipUnless(os.environ.get("ACT_RS_SCHEMA_ISOLATED") == "1",
                         "requires an owned private network namespace")
    def test_native_two_topic_act_round_trip(self):
        self.native_round_trip(act=True, contract="two_topic_union")

    def native_round_trip(self, act=False, dotted=False, contract="three_topic_union",
                          monitoring=False):
        import rti.connextdds as dds

        with ExitStack() as cleanup:
            env = dict(os.environ)
            for index in range(1, 12):
                env["WAN_PEER" + (str(index) if index > 1 else "")] = "[0-15]@builtin.udpv4://127.0.0.1"
            processes, logs, participants = [], [], []
            types_path = (self.combined_types_xml() if (monitoring and not act)
                          else (ACT_TYPES if act else FIXTURE))
            types = dds.QosProvider(str(types_path))
            qos = dds.QosProvider(str(ROOT / "harness_v2/qos/act_qos_profiles.xml"))
            for node, domain in (("DeviceA", 103), ("DeviceB", 105)):
                model = self.model(node, domain, act, dotted, contract, monitoring=monitoring)
                path = write_bundle(model, self.build / "libact_gateway_processor.so",
                                    not monitoring, self.work / (node + ".xml"))
                preflight(path)
                log_path = self.work / (node + ".log")
                log = cleanup.enter_context(log_path.open("w"))
                process = subprocess.Popen(
                    [sys.executable, str(ROOT / "router/routing_service/run.py"),
                     "--xml", str(path)], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
                def stop(process=process):
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=20)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                cleanup.callback(stop)
                processes.append(process)
                logs.append(log_path)
                participant = dds.DomainParticipant(
                    domain, qos.participant_qos_from_profile("ACT_QOS_LIB::router_journal_participant"))
                cleanup.callback(participant.close)
                participants.append(participant)

            def wait(predicate):
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    self.assertTrue(all(p.poll() is None for p in processes),
                                    [path.read_text() for path in logs])
                    if predicate():
                        return
                    time.sleep(0.05)
                self.fail("\n".join(path.read_text() for path in logs))

            wait(lambda: all("rs.gateway.started" in path.read_text() for path in logs))
            live_writers = {}
            live_readers = {}
            live_topics = {}
            for identifier, topic, type_name, _, key, _ in ACT_CASES if act else CUSTOM_CASES:
                if dotted:
                    topic = "devices.commands" if identifier == "command" else "devices.updates"
                topics = [dds.DynamicData.Topic(p, topic, types.type(type_name)) for p in participants]
                writer = dds.DynamicData.DataWriter(
                    dds.Publisher(participants[0]), topics[0],
                    qos.datawriter_qos_from_profile("ACT_QOS_LIB::lan_event"))
                cleanup.callback(writer.close)
                reader = dds.DynamicData.DataReader(
                    dds.Subscriber(participants[1]), topics[1],
                    qos.datareader_qos_from_profile("ACT_QOS_LIB::lan_event"))
                cleanup.callback(reader.close)
                live_writers[topic] = writer
                live_readers[topic] = reader
                live_topics[topic] = topics[1]
                sample = dds.DynamicData(types.type(type_name))
                sample[key] = "original-instance"
                if type_name == "DeviceCommand":
                    sample["opcode"] = -731
                    sample["bytes"] = [0, 1, 127, 255]
                elif type_name == "DeviceStatus":
                    sample["serial"] = (1 << 60) + 71
                    reading = dds.DynamicData(types.type("SensorReading"))
                    reading["label"] = "temperature"
                    reading["values"] = [-0.125, 123456.75]
                    sample["readings"] = [reading]
                else:
                    sample["run_id"] = "unchanged-act"
                    sample["audit_sequence"] = (1 << 40) + 71
                    sample["sent_at_ns"] = 1234567890123456
                    if type_name == "control_command":
                        sample["destination"] = "DeviceB"
                        sample["payload"] = list(range(256)) * 32
                    else:
                        sample["battery_soc_pct"] = 81.5
                        sample["charging"] = True
                seen = []

                def delivered():
                    writer.write(sample)
                    seen.extend(data for data, info in reader.take() if info.valid)
                    return any(data == sample for data in seen)

                wait(delivered)
                self.assertTrue(any(data == sample for data in seen), topic)

            if monitoring:
                import rti.rpc as rpc

                mesh_topic = dds.DynamicData.Topic(
                    participants[0], "GwMeshStatus", types.type("RouterMeshStatus"))
                mesh_reader = dds.DynamicData.DataReader(
                    dds.Subscriber(participants[0]), mesh_topic,
                    qos.datareader_qos_from_profile("ACT_QOS_LIB::router_mesh_status"))
                cleanup.callback(mesh_reader.close)

                links_topic = dds.DynamicData.Topic(
                    participants[0], "GwLinkStats", types.type("RouterLinkStats"))
                links_reader = dds.DynamicData.DataReader(
                    dds.Subscriber(participants[0]), links_topic,
                    qos.datareader_qos_from_profile("ACT_QOS_LIB::router_link_stats"))
                cleanup.callback(links_reader.close)

                mesh_alive = [False]
                config_seen = [False]
                links_seen = [False]

                def monitoring_ready():
                    for data, info in mesh_reader.take():
                        if not info.valid:
                            continue
                        for peer in data["peers"]:
                            if peer["health"]["router"] == "DeviceB/rs" and "ALIVE" in str(peer["presence"]):
                                mesh_alive[0] = True
                                if peer["wan_writer_filters_age_ms"] >= 0:
                                    config_seen[0] = True
                    for data, info in links_reader.take():
                        if (info.valid and data["observer_router"] == "DeviceA/rs"
                                and data["peer_router"] == "DeviceB/rs"):
                            links_seen[0] = True
                    return mesh_alive[0] and config_seen[0] and links_seen[0]

                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    self.assertTrue(all(p.poll() is None for p in processes),
                                    [path.read_text() for path in logs])
                    if monitoring_ready():
                        break
                    time.sleep(0.05)
                self.assertTrue(mesh_alive[0], f"mesh_alive={mesh_alive[0]} config_seen={config_seen[0]} links_seen={links_seen[0]}")
                self.assertTrue(config_seen[0], f"mesh_alive={mesh_alive[0]} config_seen={config_seen[0]} links_seen={links_seen[0]}")
                self.assertTrue(links_seen[0], f"mesh_alive={mesh_alive[0]} config_seen={config_seen[0]} links_seen={links_seen[0]}")

                # Verify Connext Request-Reply control API (GW_SET_TEAMS, GW_SET_SUBSCRIPTIONS, GW_SET_TOPIC_PRIORITY)
                req_type = types.type("GatewayControlRequest")
                rep_type = types.type("GatewayControlReply")
                requester = rpc.Requester(
                    request_type=req_type,
                    reply_type=rep_type,
                    participant=participants[0],
                    service_name="GatewayControl",
                )
                cleanup.callback(requester.close)
                requester.wait_for_service(dds.Duration.from_seconds(10))

                def send_ctrl(request_id, operation, **fields):
                    req = dds.DynamicData(req_type)
                    req["request_id"] = request_id
                    req["target_node"] = "DeviceA"
                    req["operation"] = operation
                    for k, v in fields.items():
                        req[k] = v
                    rid = requester.send_request(req)
                    replies = requester.receive_replies(
                        dds.Duration.from_seconds(5), min_count=1, related_request_id=rid)
                    valid = [s.data for s in replies if s.info.valid]
                    self.assertEqual(len(valid), 1, request_id)
                    return valid[0]

                r1 = send_ctrl("req-teams", 0, teams=["TEAM_ALPHA"])
                self.assertTrue(r1["accepted"], r1["message"])
                self.assertEqual(r1["source_node"], "DeviceA")

                r2 = send_ctrl("req-subs", 1, topics=["DeviceCommands"])
                self.assertTrue(r2["accepted"], r2["message"])
                self.assertGreater(r2["state_revision"], r1["state_revision"])

                r3 = send_ctrl("req-prio", 2, topic_name="DeviceUpdates", priority="high")
                self.assertTrue(r3["accepted"], r3["message"])
                self.assertGreater(r3["state_revision"], r2["state_revision"])

                r4 = send_ctrl("req-topics", 4)
                self.assertTrue(r4["accepted"], r4["message"])
                self.assertEqual(r4["state_revision"], r3["state_revision"])
                by_name = {t["topic_name"]: t for t in r4["available_topics"]}
                self.assertIn("DeviceUpdates", by_name)
                self.assertIn("DeviceCommands", by_name)
                self.assertEqual(by_name["DeviceUpdates"]["wan_channel"], "High_Periodic")

                r_bad = send_ctrl("req-bad", 2, topic_name="DeviceUpdates", priority="bogus")
                self.assertFalse(r_bad["accepted"])

                # Full E2E on receiver gateway (DeviceB):
                # 1. Get available topics via GW_GET_AVAILABLE_TOPICS
                # 2. Unsubscribe DeviceCommands and verify traffic stops
                # 3. Re-subscribe DeviceCommands and verify traffic resumes
                # 4. Start a LAN writer on DeviceB and verify ON_DOMAIN_MATCH flips lan_matched to True
                req_b = rpc.Requester(
                    request_type=req_type,
                    reply_type=rep_type,
                    participant=participants[1],
                    service_name="GatewayControl",
                )
                cleanup.callback(req_b.close)
                req_b.wait_for_service(dds.Duration.from_seconds(10))

                def send_ctrl_b(request_id, operation, **fields):
                    req = dds.DynamicData(req_type)
                    req["request_id"] = request_id
                    req["target_node"] = "DeviceB"
                    req["operation"] = operation
                    for k, v in fields.items():
                        req[k] = v
                    rid = req_b.send_request(req)
                    replies = req_b.receive_replies(
                        dds.Duration.from_seconds(5), min_count=1, related_request_id=rid)
                    valid = [s.data for s in replies if s.info.valid]
                    self.assertEqual(len(valid), 1, request_id)
                    return valid[0]

                # 1. Initial available topics on DeviceB
                b_init = send_ctrl_b("b-topics-init", 4)
                self.assertTrue(b_init["accepted"], b_init["message"])
                b_rx = {t["topic_name"]: t for t in b_init["available_topics"] if t["direction"] == "rx"}
                self.assertIn("DeviceCommands", b_rx)
                self.assertIn("DeviceUpdates", b_rx)
                self.assertTrue(b_rx["DeviceCommands"]["enabled"])

                # 2. Unsubscribe DeviceCommands (keep only DeviceUpdates) and verify blocked
                b_unsub = send_ctrl_b("b-unsub", 1, topics=["DeviceUpdates"])
                self.assertTrue(b_unsub["accepted"], b_unsub["message"])
                b_after_unsub = {
                    t["topic_name"]: t
                    for t in send_ctrl_b("b-topics-unsub", 4)["available_topics"]
                    if t["direction"] == "rx"
                }
                self.assertFalse(b_after_unsub["DeviceCommands"]["enabled"])
                self.assertTrue(b_after_unsub["DeviceUpdates"]["enabled"])

                # Allow WAN CFT update to propagate, drain readers, then write 5 blocked samples
                # and verify BOTH: (a) DeviceB receives nothing AND (b) DeviceA's WAN High_Event
                # writer pushes 0 samples onto the WAN link (sender-side CFT suppression).
                time.sleep(1.2)
                live_readers["DeviceCommands"].take()
                links_reader.take()
                for seq in range(5):
                    blocked_cmd = dds.DynamicData(types.type("DeviceCommand"))
                    blocked_cmd["request_id"] = f"unsub-check-{seq}"
                    blocked_cmd["opcode"] = 111
                    blocked_cmd["bytes"] = [1, 2, 3]
                    live_writers["DeviceCommands"].write(blocked_cmd)
                blocked_deadline = time.monotonic() + 2.2
                blocked_seen = []
                high_event_pushed_unsub = 0
                while time.monotonic() < blocked_deadline:
                    blocked_seen.extend(
                        d for d, info in live_readers["DeviceCommands"].take()
                        if info.valid and d["opcode"] == 111
                    )
                    for data, info in links_reader.take():
                        if info.valid and data["observer_router"] == "DeviceA/rs" and data["peer_router"] == "DeviceB/rs":
                            for ts in data["topic_stats"]:
                                if ts["topic_name"] == "High_Event":
                                    high_event_pushed_unsub += ts["pushed_samples"]
                    time.sleep(0.05)
                self.assertEqual(blocked_seen, [], "Unsubscribed DeviceCommands should not be delivered")
                self.assertEqual(
                    high_event_pushed_unsub, 0,
                    f"Sender-side CFT should suppress WAN TX on High_Event (pushed={high_event_pushed_unsub})"
                )

                # 3. Re-subscribe DeviceCommands and verify delivery + WAN TX resume
                b_resub = send_ctrl_b("b-resub", 1, topics=["DeviceCommands", "DeviceUpdates"])
                self.assertTrue(b_resub["accepted"], b_resub["message"])
                b_after_resub = {
                    t["topic_name"]: t
                    for t in send_ctrl_b("b-topics-resub", 4)["available_topics"]
                    if t["direction"] == "rx"
                }
                self.assertTrue(b_after_resub["DeviceCommands"]["enabled"])

                links_reader.take()
                resumed_cmd = dds.DynamicData(types.type("DeviceCommand"))
                resumed_cmd["request_id"] = "resub-check"
                resumed_cmd["opcode"] = 222
                resumed_cmd["bytes"] = [4, 5, 6]
                resumed_seen = []
                high_event_pushed_resub = [0]

                def resumed_delivered():
                    live_writers["DeviceCommands"].write(resumed_cmd)
                    resumed_seen.extend(
                        d for d, info in live_readers["DeviceCommands"].take()
                        if info.valid and d["opcode"] == 222
                    )
                    for data, info in links_reader.take():
                        if info.valid and data["observer_router"] == "DeviceA/rs" and data["peer_router"] == "DeviceB/rs":
                            for ts in data["topic_stats"]:
                                if ts["topic_name"] == "High_Event":
                                    high_event_pushed_resub[0] += ts["pushed_samples"]
                    return len(resumed_seen) > 0 and high_event_pushed_resub[0] > 0

                wait(resumed_delivered)

                # 4. Verify live LAN endpoint match detection on the single gateway participant:
                # DeviceB has no LAN writer for DeviceUpdates yet -> tx lan_matched is False.
                # Creating a LAN writer on DeviceB triggers ON_DOMAIN_MATCH -> tx lan_matched flips to True.
                b_tx_before = {
                    t["topic_name"]: t
                    for t in send_ctrl_b("b-topics-tx-before", 4)["available_topics"]
                    if t["direction"] == "tx"
                }
                self.assertIn("DeviceUpdates", b_tx_before)
                self.assertFalse(b_tx_before["DeviceUpdates"]["lan_matched"])

                b_tx_writer = dds.DynamicData.DataWriter(
                    dds.Publisher(participants[1]), live_topics["DeviceUpdates"],
                    qos.datawriter_qos_from_profile("ACT_QOS_LIB::lan_event"))
                cleanup.callback(b_tx_writer.close)

                def tx_topic_matched():
                    rep = send_ctrl_b("b-topics-tx-after", 4)
                    for t in rep["available_topics"]:
                        if t["topic_name"] == "DeviceUpdates" and t["direction"] == "tx":
                            return bool(t["lan_matched"])
                    return False

                wait(tx_topic_matched)

                # 5. Verify generic per-source subscription, TX publication gating, and live bandwidth_bps (256 kbps)
                src_rep = send_ctrl_b(
                    "b-src-sub", 3, topic_name="DeviceCommands", source_node="DeviceA", enabled=True
                )
                self.assertTrue(src_rep["accepted"], src_rep["message"])
                b_after_src = {
                    t["topic_name"]: t
                    for t in send_ctrl_b("b-topics-src", 4)["available_topics"]
                    if t["direction"] == "rx"
                }
                self.assertFalse(bool(b_after_src["DeviceCommands"]["all_sources"]))
                self.assertEqual(list(b_after_src["DeviceCommands"]["source_nodes"]), ["DeviceA"])

                b_mute_tx = send_ctrl_b("b-mute-tx", 5, topics=[])
                self.assertTrue(b_mute_tx["accepted"], b_mute_tx["message"])
                b_tx_muted = {
                    t["topic_name"]: t
                    for t in send_ctrl_b("b-topics-tx-muted", 4)["available_topics"]
                    if t["direction"] == "tx"
                }
                self.assertFalse(bool(b_tx_muted["DeviceUpdates"]["enabled"]))
                b_unmute_tx = send_ctrl_b("b-unmute-tx", 5, topics=["DeviceUpdates"])
                self.assertTrue(b_unmute_tx["accepted"], b_unmute_tx["message"])

                bw_rep = send_ctrl_b("b-bw-256k", 6, bandwidth_bps=256000)
                self.assertTrue(bw_rep["accepted"], bw_rep["message"])
                self.assertEqual(int(bw_rep["async_bandwidth_bps"]), 256000)

                # 6. Verify live LAN DataReader TimeBasedFilter (GW_SET_TOPIC_MIN_SEPARATION)
                tbf_rep = send_ctrl_b(
                    "b-tbf-500", 7, topic_name="DeviceUpdates", min_separation_ms=500
                )
                self.assertTrue(tbf_rep["accepted"], tbf_rep["message"])
                b_tx_tbf = {
                    t["topic_name"]: t
                    for t in send_ctrl_b("b-topics-tbf", 4)["available_topics"]
                    if t["direction"] == "tx"
                }
                self.assertEqual(int(b_tx_tbf["DeviceUpdates"]["min_separation_ms"]), 500)
                tbf_reset = send_ctrl_b(
                    "b-tbf-0", 7, topic_name="DeviceUpdates", min_separation_ms=0
                )
                self.assertTrue(tbf_reset["accepted"], tbf_reset["message"])


if __name__ == "__main__":
    unittest.main()
