# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

import os
from pathlib import Path
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from example.qos.wan_policy import resolve_wan_policy


class WanPolicyTests(unittest.TestCase):
    def test_static_xml_defaults_match_resolver(self):
        variables = ET.parse((Path(__file__).resolve().parents[1] / "qos/act_qos_profiles.xml")).getroot().find(
            "configuration_variables")
        defaults = {item.findtext("name"): item.findtext("value") for item in variables}
        for key, value in resolve_wan_policy({}).items():
            self.assertEqual(defaults[key], value)

    def test_defaults_and_ceiling(self):
        self.assertEqual(resolve_wan_policy({}), {
            "WAN_TIMEOUT_SEC": "300", "WAN_HB_PERIOD_SEC": "3", "WAN_HB_RETRIES": "100"})
        self.assertEqual(resolve_wan_policy({"WAN_TIMEOUT_SEC": "301"})["WAN_HB_RETRIES"], "101")
        self.assertEqual(resolve_wan_policy({
            "WAN_TIMEOUT_SEC": "300", "WAN_HB_PERIOD_SEC": "7"})["WAN_HB_RETRIES"], "43")
        self.assertEqual(resolve_wan_policy({
            "WAN_TIMEOUT_SEC": "32", "WAN_HB_RETRIES": "11"})["WAN_HB_RETRIES"], "11")

    def test_invalid_or_conflicting_settings_fail(self):
        for name in ("WAN_TIMEOUT_SEC", "WAN_HB_PERIOD_SEC", "WAN_HB_RETRIES"):
            for value in ("", "0", "-1", "nan", "inf", "3.5", " 3", "\u0663",
                          "2147483648", "9" * 100):
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    resolve_wan_policy({name: value})
        with self.assertRaisesRegex(ValueError, "derived"):
            resolve_wan_policy({"WAN_HB_RETRIES": "10"})


class NativeWanPolicyTests(unittest.TestCase):
    def test_only_six_topic_state_retains_latest_per_key(self):
        try:
            import rti.connextdds as dds
        except ModuleNotFoundError as error:
            if error.name not in ("rti", "rti.connextdds"):
                raise
            self.skipTest("Installed Connext binding required")
        provider = dds.QosProvider(str((Path(__file__).resolve().parents[1] / "qos/act_qos_profiles.xml")))
        for profile in ("rs_six_topic_high_event", "rs_six_topic_high_state", "rs_six_topic_high_periodic",
                        "rs_six_topic_low_event", "rs_six_topic_low_state", "rs_six_topic_low_periodic",
                        "wan_union_contacts",
                        "lan_event", "lan_status"):
            with self.subTest(profile=profile):
                writer = provider.datawriter_qos_from_profile("ACT_QOS_LIB::" + profile)
                reader = provider.datareader_qos_from_profile("ACT_QOS_LIB::" + profile)
                is_six_state = profile in ("rs_six_topic_high_state", "rs_six_topic_low_state")
                expected = (dds.DurabilityKind.TRANSIENT_LOCAL
                            if is_six_state else dds.DurabilityKind.VOLATILE)
                self.assertEqual(writer.durability.kind, expected)
                self.assertEqual(reader.durability.kind, expected)
                if is_six_state:
                    self.assertEqual(writer.history.kind, dds.HistoryKind.KEEP_LAST)
                    self.assertEqual(writer.history.depth, 1)
                    self.assertEqual(reader.history.kind, dds.HistoryKind.KEEP_ALL)
                    self.assertEqual(writer.reliability.kind, dds.ReliabilityKind.RELIABLE)
                    self.assertEqual(reader.reliability.kind, dds.ReliabilityKind.RELIABLE)

    def test_only_six_topic_rs_writers_enable_zlib(self):
        try:
            import rti.connextdds as dds
        except ModuleNotFoundError as error:
            if error.name not in ("rti", "rti.connextdds"):
                raise
            self.skipTest("Installed Connext binding required")
        provider = dds.QosProvider(str((Path(__file__).resolve().parents[1] / "qos/act_qos_profiles.xml")))
        compressed = (
            "rs_six_topic_high_event", "rs_six_topic_high_state", "rs_six_topic_high_periodic",
            "rs_six_topic_low_event", "rs_six_topic_low_state", "rs_six_topic_low_periodic",
        )
        for profile in compressed:
            with self.subTest(profile=profile):
                writer = provider.datawriter_qos_from_profile("ACT_QOS_LIB::" + profile)
                reader = provider.datareader_qos_from_profile("ACT_QOS_LIB::" + profile)
                self.assertEqual(writer.data_representation.compression_settings.compression_ids,
                                 dds.CompressionIdMask.ZLIB)
                settings = ET.fromstring(writer.to_string(print_all=True)).find(
                    "representation/compression_settings")
                self.assertEqual(settings.findtext("writer_compression_level"), "1")
                self.assertEqual(settings.findtext("writer_compression_threshold"), "0")
                self.assertEqual(reader.data_representation.compression_settings.compression_ids
                                 & dds.CompressionIdMask.ZLIB, dds.CompressionIdMask.ZLIB)
                self.assertEqual(writer.publish_mode.kind, dds.PublishModeKind.ASYNCHRONOUS)
                self.assertEqual(writer.publish_mode.flow_controller_name,
                                 "dds.flow_controller.token_bucket.act_rs")
                self.assertEqual(len(writer.multi_channel.channels), 0)
        for profile in ("lan_event", "lan_status", "wan_event", "wan_periodic",
                        "wan_three_topic_event", "wan_union_contacts", "wan_union_periodic"):
            with self.subTest(uncompressed=profile):
                writer = provider.datawriter_qos_from_profile("ACT_QOS_LIB::" + profile)
                self.assertEqual(
                    ET.fromstring(writer.to_string(print_all=True)).findtext(
                        "representation/compression_settings/compression_ids"), "MASK_NONE")

    def test_wan_discovery_responses_span_one_second(self):
        try:
            import rti.connextdds as dds
        except ModuleNotFoundError as error:
            if error.name not in ("rti", "rti.connextdds"):
                raise
            self.skipTest("Installed Connext binding required")
        provider = dds.QosProvider(str((Path(__file__).resolve().parents[1] / "qos/act_qos_profiles.xml")))
        for profile in (
                "wan_router_participant", "wan_router_participant_emane",
                "wan_two_topic_participant", "wan_two_topic_participant_emane",
                "wan_three_topic_participant", "wan_three_topic_participant_emane",
                "rs_six_topic_participant_v6", "rs_six_topic_participant_emane_v6"):
            qos = provider.participant_qos_from_profile("ACT_QOS_LIB::" + profile)
            effective = ET.fromstring(qos.to_string(print_all=True))
            for name in ("publication_reader", "subscription_reader", "participant_configuration_reader"):
                with self.subTest(profile=profile, reader=name):
                    reader = effective.find("./discovery_config/" + name)
                    for field, seconds in (("min_heartbeat_response_delay", "0"),
                                           ("max_heartbeat_response_delay", "1")):
                        self.assertEqual(reader.findtext(field + "/sec"), seconds)
                        self.assertEqual(reader.findtext(field + "/nanosec"), "0")

    def test_wan_readers_inherit_preemptive_nack_suppression(self):
        try:
            import rti.connextdds as dds
        except ModuleNotFoundError as error:
            if error.name not in ("rti", "rti.connextdds"):
                raise
            self.skipTest("Installed Connext binding required")
        provider = dds.QosProvider(str((Path(__file__).resolve().parents[1] / "qos/act_qos_profiles.xml")))
        for profile in (
                "wan_event", "wan_three_topic_event",
                "wan_union_contacts",
                "rs_six_topic_high_event", "rs_six_topic_high_state",
                "rs_six_topic_low_event", "rs_six_topic_low_state",
        ):
            with self.subTest(profile=profile):
                reader = provider.datareader_qos_from_profile("ACT_QOS_LIB::" + profile)
                self.assertEqual(
                    reader.property.get("dds.data_reader.protocol.disable_preemptive_nack"),
                    "true")
                self.assertFalse(reader.protocol.disable_positive_acks)
        for profile in ("lan_event", "lan_status", "wan_periodic", "wan_union_periodic",
                        "rs_six_topic_high_periodic", "rs_six_topic_low_periodic"):
            with self.subTest(profile=profile):
                reader = provider.datareader_qos_from_profile("ACT_QOS_LIB::" + profile)
                self.assertNotIn(
                    "dds.data_reader.protocol.disable_preemptive_nack",
                    dict(reader.property.get_all()))

    def test_periodic_profiles_remain_best_effort_without_preemptive_nacks(self):
        try:
            import rti.connextdds as dds
        except ModuleNotFoundError as error:
            if error.name not in ("rti", "rti.connextdds"):
                raise
            self.skipTest("Installed Connext binding required")
        provider = dds.QosProvider(str((Path(__file__).resolve().parents[1] / "qos/act_qos_profiles.xml")))
        for profile in ("wan_periodic", "wan_union_periodic",
                        "rs_six_topic_high_periodic",
                        "rs_six_topic_low_periodic"):
            with self.subTest(profile=profile):
                reader = provider.datareader_qos_from_profile("ACT_QOS_LIB::" + profile)
                writer = provider.datawriter_qos_from_profile("ACT_QOS_LIB::" + profile)
                self.assertEqual(reader.reliability.kind, dds.ReliabilityKind.BEST_EFFORT)
                self.assertEqual(writer.reliability.kind, dds.ReliabilityKind.BEST_EFFORT)
                self.assertFalse(reader.property.exists(
                    "dds.data_reader.protocol.disable_preemptive_nack"))

    def test_effective_xml_defaults_and_custom_policy(self):
        try:
            import rti.connextdds as dds
        except ModuleNotFoundError as error:
            if error.name not in ("rti", "rti.connextdds"):
                raise
            self.skipTest("Installed Connext binding required")
        for requested in ({}, {"WAN_TIMEOUT_SEC": "301", "WAN_HB_PERIOD_SEC": "7"}):
            policy = resolve_wan_policy(requested)
            with self.subTest(policy=policy), patch.dict(os.environ, policy):
                provider = dds.QosProvider(str((Path(__file__).resolve().parents[1] / "qos/act_qos_profiles.xml")))
                writer = provider.datawriter_qos_from_profile("ACT_QOS_LIB::wan_event")
                protocol = writer.protocol.rtps_reliable_writer
                self.assertEqual(protocol.max_heartbeat_retries, int(policy["WAN_HB_RETRIES"]))
                self.assertEqual(float(protocol.heartbeat_period), int(policy["WAN_HB_PERIOD_SEC"]))
                self.assertEqual(writer.liveliness.lease_duration, dds.Duration.infinite)
                self.assertEqual(writer.durability.kind, dds.DurabilityKind.VOLATILE)
                reader = provider.datareader_qos_from_profile("ACT_QOS_LIB::wan_union_periodic")
                self.assertEqual(reader.property.get("act.presence.dead_timeout_sec"),
                                 policy["WAN_TIMEOUT_SEC"])
                self.assertEqual(float(reader.deadline.period), 10)
                for profile in ("wan_two_topic_participant", "wan_two_topic_participant_emane"):
                    participant = provider.participant_qos_from_profile("ACT_QOS_LIB::" + profile)
                    self.assertEqual(
                        float(participant.discovery_config.participant_liveliness_lease_duration),
                        int(policy["WAN_TIMEOUT_SEC"]))


if __name__ == "__main__":
    unittest.main()
