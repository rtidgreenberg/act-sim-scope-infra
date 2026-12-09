"""Pure accounting regressions; no DDS entities or live network required."""

import json
import io
import ipaddress
import shutil
import struct
import sys
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "debug/scripts"))
sys.path.insert(0, str(ROOT / "gui/mesh_dashboard/server"))

from traffic_accounting import FIELDS, TX_CLASSES, FrameAccounting, classify_packet
from domain_traffic_monitor import (TrafficAccumulator, EmaneSampler, PendingTraffic, build_port_filter,
                                   _start_tshark_live, CaptureBatches, interface_ip_addresses)
from traffic_metrics import aggregate, chart_record, counter_fields, validate_sample


PREFIX = "0102030405060708090a0b0c"
WRITER = "00001002"


def frame(**changes):
    row = dict.fromkeys(FIELDS, "")
    row.update({
        "frame.time_epoch": "100", "frame.len": "120",
        "ip.src": "10.0.0.1", "ip.dst": "10.0.0.2", "ip.id": "0x1234",
        "ip.proto": "17",
        "ip.frag_offset": "0", "ip.flags.mf": "0", "udp.dstport": "57400",
        "rtps.guidPrefix.src": PREFIX, "rtps.sm.wrEntityId": WRITER,
        "rtps.sm.id": "0x15",
    })
    row.update(changes)
    return "|".join(row[field] for field in FIELDS)


class AccountingTests(unittest.TestCase):
    def setUp(self):
        self.accumulator = TrafficAccumulator()
        self.parser = FrameAccounting([200], {"10.0.0.1"}, self.accumulator)

    def test_receive_frames_keep_discovery_and_delivery_without_tx_decode(self):
        self.parser.wire_capture = Mock()
        with patch.object(self.parser, "_payload_ranges", side_effect=AssertionError):
            self.parser.process(frame(**{"ip.src": "10.0.0.2", "udp.payload": "abcd",
                                         "rtps.param.endpoint_guid": PREFIX + WRITER,
                                         "rtps.param.topicName": "RouterHealth"}))
        self.parser.wire_capture.process.assert_called_once()
        self.parser.process(frame())
        counts = self.accumulator.drain()[200]
        self.assertEqual((counts["rx_packets"], counts["infrastructure_tx_packets"]), (1, 1))

    def test_failed_batch_retries_before_new_windows_and_expires_oldest_explicitly(self):
        queue = PendingTraffic(1)
        rows = [dict(capture_timestamp=i, run_id="mesh-a") for i in range(10)]
        calls = []

        def post(_url, batch):
            calls.append(batch.copy())
            return len(calls) == 3

        with patch("domain_traffic_monitor._post_stats", post), patch("sys.stderr") as errors:
            self.assertFalse(queue.publish("unused", rows[:2]))
            self.assertFalse(queue.publish("unused", rows[2:9]))
            self.assertTrue(queue.publish("unused", rows[9:]))
            self.assertIn("1 unacknowledged windows expired", str(errors.write.call_args_list))
        self.assertEqual(calls, [rows[:2], rows[:9], rows[1:]])
        self.assertFalse(queue.rows)

    def test_submessage_payloads_and_headers_are_accounted_separately(self):
        prefix = bytes.fromhex(PREFIX)
        application = bytes.fromhex("80006402")
        health = bytes.fromhex("80002102")
        topics = {
            "80000002": "High_Event", "80002102": "High_State",
            "80004202": "High_Periodic", "80006302": "Low_Event",
            "80008402": "Low_State", "8000a502": "Low_Periodic",
        }
        for entity, topic in topics.items():
            self.parser._learn(200, PREFIX + entity, topic, 100)

        def data(writer, payload):
            body = struct.pack("<HH", 0, 16) + b"\0" * 4 + writer + b"\0" * 8 + payload
            return bytes((0x15, 5)) + struct.pack("<H", len(body)) + body

        payload = (b"RTPS" + b"\0" * 4 + prefix + data(application, b"app!")
                   + data(health, b"health!!") + data(bytes.fromhex("000003c2"), b"disc")
                   + bytes((7, 1, 4, 0)) + b"ctrl")
        ranges = self.parser._payload_ranges(200, payload)
        full = self.parser._frame_breakdown(len(payload) + 62, (0, len(payload) + 8),
                                            ranges, len(payload))
        self.assertEqual(full["application_payload_tx_bytes"], 4)
        self.assertEqual(full["discovery_payload_tx_bytes"], 4)
        self.assertEqual(full["unclassified_tx_bytes"], 0)
        self.assertEqual(full["overhead_tx_bytes"], len(payload) + 54)

        first = self.parser._frame_breakdown(90, (0, 70), ranges, len(payload))
        second = self.parser._frame_breakdown(len(payload) + 8 - 70 + 62,
                                              (70, len(payload) + 8 - 70),
                                              ranges, len(payload))
        for field in ("application_payload_tx_bytes", "discovery_payload_tx_bytes",
                      "unclassified_tx_bytes"):
            self.assertEqual(first[field] + second[field], full[field])

    def test_unknown_and_malformed_payloads_do_not_become_application_data(self):
        payload = (b"RTPS" + b"\0" * 4 + bytes.fromhex(PREFIX)
                   + b"\x15\x05\x18\x00" + struct.pack("<HH", 0, 16)
                   + b"\0" * 4 + bytes.fromhex(WRITER) + b"\0" * 8 + b"data")
        ranges = self.parser._payload_ranges(200, payload)
        result = self.parser._frame_breakdown(len(payload) + 62, (0, len(payload) + 8),
                                               ranges, len(payload))
        self.assertEqual(result["unclassified_tx_bytes"], 4)
        self.assertEqual(result["application_payload_tx_bytes"], 0)
        with self.assertRaises(ValueError):
            self.parser._payload_ranges(200, payload[:-1])

    def test_shared_legacy_topics_are_not_assumed_to_be_application_payload(self):
        key = f"200:{PREFIX}{WRITER}"
        for topic in ("Event", "Status", "Periodic"):
            self.parser.topics[key] = {"topic": topic, "seen_at": 100}
            self.assertEqual(self.parser._payload_role(200, PREFIX + WRITER), "unclassified")

    @staticmethod
    def periodic_sample(topic, compressed):
        # Native PL_CDR1 string members use PID_EXTENDED and padded values.
        def member(number, text):
            name = text.encode("ascii") + b"\0"
            value = struct.pack("<I", len(name)) + name + b"\0" * (-len(name) % 4)
            return struct.pack("<HHII", 0x7f01, 8, number, len(value)) + value
        body = member(0, "ActRouterDiagnostics") + member(1, topic) + b"\x02\x7f\0\0"
        if compressed:
            return b"\0\3\0\4" + struct.pack(">I", len(body)) + zlib.compress(body)
        return b"\0\3\0\0" + body

    def test_shared_periodic_uses_original_and_counts_compressed_wire_size(self):
        from test_wire_delivery import message
        self.parser.topics[f"200:{PREFIX}{WRITER}"] = {"topic": "High_Periodic", "seen_at": 100}
        for compressed in (True, False):
            app = self.periodic_sample("PlatformStatus", compressed)
            diag = self.periodic_sample("ActRouterDiagnostics", compressed)
            unknown = self.periodic_sample("FutureReport", compressed)
            unsupported = app[:3] + b"\x0c" + app[4:]
            for samples, frame_role, app_bytes, unknown_bytes in (
                ([diag], "infrastructure", 0, 0), ([app], "application", len(app), 0),
                ([diag, app], "mixed", len(app), 0),
                ([app[:-6]], "unknown", 0, len(app) - 6),
                ([unknown], "unknown", 0, len(unknown)),
                ([unsupported], "unknown", 0, len(unsupported)),
            ):
                with self.subTest(compressed=compressed, frame_role=frame_role):
                    packet = message(payload=samples[0])
                    for sample in samples[1:]:
                        packet += message(payload=sample, virtual_sequence=2)[20:]
                    self.parser.process(frame(**{
                        "udp.payload": packet.hex(), "frame.len": str(len(packet) + 42),
                        "ip.hdr_len": "20", "ip.len": str(len(packet) + 28),
                    }))
                    counts = self.accumulator.drain()[200]
                    self.assertEqual(counts[f"{frame_role}_tx_bytes"], counts["tx_bytes"])
                    self.assertEqual(counts["application_payload_tx_bytes"], app_bytes)
                    self.assertEqual(counts["unclassified_tx_bytes"], unknown_bytes)
                    self.assertEqual(counts["overhead_tx_bytes"],
                                     counts["tx_bytes"] - app_bytes - unknown_bytes)

    def test_incomplete_rtps_fragments_do_not_inherit_periodic_writer_role(self):
        from test_wire_delivery import message
        self.parser.topics[f"200:{PREFIX}{WRITER}"] = {"topic": "High_Periodic", "seen_at": 100}
        payload = self.periodic_sample("PlatformStatus", True)
        for virtual in (None, 42):
            for first in (1, 2):
                packet = message(payload=payload, virtual_sequence=virtual,
                                 fragment=(first, 1, len(payload), len(payload) * 2))
                self.assertEqual(self.parser._payload_ranges(200, packet)[0][2], "unclassified")
            packet = message(payload=payload, virtual_sequence=virtual,
                             fragment=(1, 2, (len(payload) + 1) // 2, len(payload)))
            self.assertEqual(self.parser._payload_ranges(200, packet)[0][2], "application")

    def test_key_only_lifecycle_data_retains_its_topic_role(self):
        self.parser.topics[f"200:{PREFIX}{WRITER}"] = {"topic": "ContactReport", "seen_at": 100}
        body = struct.pack("<HH", 0, 16) + b"\0" * 4 + bytes.fromhex(WRITER) + b"\0" * 8 + b"key!"
        payload = b"RTPS" + b"\0" * 4 + bytes.fromhex(PREFIX) + b"\x15\x09" + struct.pack("<H", len(body)) + body
        ranges = self.parser._payload_ranges(200, payload)
        result = self.parser._frame_breakdown(len(payload) + 62, (0, len(payload) + 8),
                                               ranges, len(payload))
        self.assertEqual(result["application_payload_tx_bytes"], 4)

    def test_ipv6_fragments_conserve_physical_bytes_across_windows(self):
        accumulator = TrafficAccumulator(start_ms=100000)
        parser = FrameAccounting([200], {"fd42:88::2"}, accumulator)
        parser.topics[f"200:{PREFIX}{WRITER}"] = {"topic": "PlatformStatus", "seen_at": 100}
        payload = (b"RTPS" + b"\0" * 4 + bytes.fromhex(PREFIX)
                   + b"\x15\x05\x18\x00" + struct.pack("<HH", 0, 16)
                   + b"\0" * 4 + bytes.fromhex(WRITER) + b"\0" * 8 + b"data")
        udp = b"\0\0" + (57400).to_bytes(2, "big") + b"\0" * 4 + payload
        common = {"ip.src": "", "ip.dst": "", "ip.proto": "",
                  "frame.protocols": "eth:ipv6:ipv6.fraghdr",
                  "ipv6.src": "fd42:88::2", "ipv6.dst": "fd42:88::1",
                  "ipv6.nxt": "44", "ipv6.fraghdr.nxt": "17", "ipv6.fraghdr.ident": "1"}
        parser.process(frame(**dict(common, **{
            "frame.time_epoch": "100.9", "frame.len": "102", "ipv6.plen": "48",
            "ipv6.fraghdr.offset": "0", "ipv6.fraghdr.more": "1",
            "rtps.guidPrefix.src": "", "udp.dstport": "", "data.data": udp[:40].hex(),
        })))
        parser.process(frame(**dict(common, **{
            "frame.time_epoch": "101.1", "frame.len": str(62 + len(udp) - 40),
            "ipv6.plen": str(8 + len(udp) - 40), "ipv6.fraghdr.offset": "5",
            "ipv6.fraghdr.more": "0", "udp.payload": payload.hex(),
        })))
        accumulator.processed_through(104000)
        first = accumulator.drain_ready(103000)[0][0][200]
        second = accumulator.drain_ready(104000)[0][0][200]
        self.assertEqual(first["application_payload_tx_bytes"], 0)
        self.assertEqual(second["application_payload_tx_bytes"], 4)
        for sample in (first, second):
            self.assertEqual(sample["tx_bytes"], sum(sample[field] for field in (
                "application_payload_tx_bytes", "discovery_payload_tx_bytes",
                "overhead_tx_bytes", "unclassified_tx_bytes")))

    def test_ipv6_tx_rx_and_icmp_error_quotation(self):
        parser = FrameAccounting([200], {"fd42:88::1"}, self.accumulator)
        base = {"ip.src": "", "ip.dst": "", "ip.proto": "",
                "frame.protocols": "eth:ethertype:ipv6:udp:rtps",
                "ipv6.src": "fd42:88:0:0:0:0:0:1", "ipv6.dst": "fd42:88::2",
                "ipv6.nxt": "17"}
        parser.process(frame(**base))
        parser.process(frame(**dict(base, **{
            "ipv6.src": "fd42:88::2", "ipv6.dst": "fd42:88::1"})))
        parser.process(frame(**dict(base, **{
            "ipv6.nxt": "58,17", "frame.protocols": "eth:ipv6:icmpv6:ip:udp:rtps",
            "ip.src": "10.0.0.1", "ip.dst": "10.0.0.2", "ip.proto": "17"})))
        counters = self.accumulator.drain()[200]
        self.assertEqual(counters["tx_packets"], 1)
        self.assertEqual(counters["rx_packets"], 1)
        self.assertEqual(counters["total_bytes"], 240)

    def test_interface_addresses_include_both_ip_versions(self):
        result = Mock(stdout=json.dumps([{"addr_info": [
            {"family": "inet", "local": "10.88.0.1"},
            {"family": "inet6", "local": "fd42:88::1"},
            {"family": "inet6", "local": "fe80::1"},
        ]}]))
        with patch("domain_traffic_monitor.subprocess.run", return_value=result):
            self.assertEqual(interface_ip_addresses("emane0"),
                             {"10.88.0.1", "fd42:88::1", "fe80::1"})

    def test_application_ack_is_control_not_data(self):
        for control in ("0x1c", "0x1d", "0x06", "0x1a", "0x1e"):
            with self.subTest(control=control):
                self.assertEqual(classify_packet(WRITER, control), "reliability")
        self.assertEqual(classify_packet(WRITER, "0x15,0x07"), "mixed")

    def test_spdp2_discovery_writers_do_not_require_topic_metadata(self):
        for entity in ("0x00010082", "00:01:00:82", "0x00010182", "0xff010182"):
            with self.subTest(entity=entity):
                self.parser.process(frame(**{
                    "frame.len": "230", "rtps.sm.wrEntityId": entity,
                    "rtps.sm.id": "0x09,0x15",
                }))
                self.assertEqual(classify_packet(entity, "0x09,0x15"), "discovery")
                counters = self.accumulator.drain()[200]
                self.assertEqual(counters["discovery_bytes"], 230)
                self.assertEqual(counters["discovery_tx_bytes"], 230)
                self.assertEqual(counters["unknown_tx_bytes"], 0)
                self.assertEqual(counters["application_tx_bytes"], 0)
                self.assertEqual(counters["tx_bytes"], 230)
                self.assertEqual(counters["tx_packets"], 1)

    def test_spdp2_control_and_bundled_frames_keep_exclusive_accounting(self):
        for entities, submessages, frame_class, tx_class in (
            ("0x00010182", "0x07", "reliability", "discovery"),
            ("0x00010182", "0x15,0x07", "mixed", "discovery"),
            ("0x00010082," + WRITER, "0x15,0x15", "mixed", "mixed"),
        ):
            with self.subTest(entities=entities, submessages=submessages):
                self.parser.process(frame(**{
                    "rtps.sm.wrEntityId": entities, "rtps.sm.id": submessages,
                }))
                self.assertEqual(classify_packet(entities, submessages), frame_class)
                counters = self.accumulator.drain()[200]
                self.assertEqual(counters[f"{tx_class}_tx_bytes"], 120)
                self.assertEqual(counters["tx_bytes"],
                                 sum(counters[f"{kind}_tx_bytes"] for kind in TX_CLASSES))

    def test_other_vendor_specific_writers_remain_unknown(self):
        for entity in ("0x00019982", "0xff020082"):
            with self.subTest(entity=entity):
                self.parser.process(frame(**{"rtps.sm.wrEntityId": entity}))
                self.assertEqual(classify_packet(entity, "0x15"), "unknown")
                counters = self.accumulator.drain()[200]
                self.assertEqual(counters["unknown_tx_bytes"], 120)
                self.assertEqual(counters["discovery_tx_bytes"], 0)

    def test_icmp_quoted_udp_is_not_counted_as_transmitted_rtps(self):
        self.parser.process(frame(**{
            "ip.proto": "1,17", "ip.src": "10.0.0.1,10.0.0.2",
            "ip.frag_offset": "0,0", "ip.flags.mf": "0,0",
        }))
        self.assertEqual(self.accumulator.drain(), {})

    def test_guid_scoped_topics_and_exclusive_conservation(self):
        self.parser.process(frame(**{
            "rtps.sm.wrEntityId": "000003c2", "rtps.param.endpoint_guid": PREFIX + WRITER,
            "rtps.param.topicName": "RouterHealth",
        }))
        self.parser.process(frame())
        self.parser.process(frame(**{"rtps.guidPrefix.src": "111111111111111111111111"}))
        self.parser.process(frame(**{"rtps.sm.id": "0x1c"}))
        counters = self.accumulator.drain()[200]
        self.assertEqual(counters["infrastructure_tx_packets"], 1)
        self.assertEqual(counters["unknown_tx_packets"], 1)
        self.assertEqual(counters["reliability_tx_packets"], 1)
        self.assertEqual(counters["discovery_tx_packets"], 1)
        for unit in ("bytes", "packets"):
            self.assertEqual(counters[f"tx_{unit}"],
                             sum(counters[f"{kind}_tx_{unit}"] for kind in TX_CLASSES))

    def test_fragment_reassembly_counts_all_physical_frames(self):
        payload = (b"\x00\x00" + (57400).to_bytes(2, "big") + b"\x00" * 4 + b"RTPS").hex()
        for offset, size, final in [(0, 1514, False), (1480, 1514, False), (2960, 398, True)]:
            self.parser.process(frame(**{
                "frame.len": str(size), "ip.frag_offset": str(offset),
                "ip.flags.mf": "0" if final else "1",
                "rtps.guidPrefix.src": PREFIX if final else "",
                "udp.dstport": "57400" if final else "",
                "data.data": payload if offset == 0 else "",
            }))
        counters = self.accumulator.drain()[200]
        self.assertEqual(counters["tx_bytes"], 3426)
        self.assertEqual(counters["tx_packets"], 3)
        self.assertEqual(counters["unknown_tx_bytes"], 3426)
        self.assertFalse(self.parser.fragments)

    def test_missing_and_orphan_fragments_are_explicit(self):
        payload = (b"\x00\x00" + (57400).to_bytes(2, "big") + b"\x00" * 4 + b"RTPS").hex()
        self.parser.process(frame(**{
            "ip.flags.mf": "1", "rtps.guidPrefix.src": "", "udp.dstport": "", "data.data": payload,
        }))
        self.parser.process(frame(**{
            "ip.id": "0x5678", "ip.frag_offset": "1480",
            "rtps.guidPrefix.src": "", "udp.dstport": "",
        }))
        self.parser.expire(106)
        counters = self.accumulator.drain()[200]
        self.assertEqual(counters["incomplete_fragment_packets"], 1)
        self.assertEqual(counters["unknown_tx_packets"], 1)
        self.assertEqual(self.accumulator.orphan_fragment_packets, 1)

    def test_expired_orphans_only_invalidate_their_original_windows(self):
        accumulator = TrafficAccumulator(start_ms=100000)
        parser = FrameAccounting([200], {"10.0.0.1"}, accumulator)
        parser.process(frame(**{"frame.time_epoch": "101.5", "ip.frag_offset": "1480",
                                "rtps.guidPrefix.src": "", "udp.dstport": ""}))
        parser.expire(108)
        accumulator.processed_through(108000)
        windows = accumulator.drain_ready(108000)
        self.assertEqual([meta["capture_window_start_ms"] for _, meta in windows
                          if meta["orphan_fragment_packets_interval"]], [101000])

    def test_fragment_loss_only_invalidates_sender_rate_at_source(self):
        for orphan in (False, True):
            for local in (False, True):
                with self.subTest(orphan=orphan, local=local):
                    acc = TrafficAccumulator(start_ms=99000)
                    acc.set_capture_status("live", 99000)
                    parser = FrameAccounting([200], {"10.0.0.1"}, acc)
                    parser.process(frame())
                    parser.process(frame(**{
                        "ip.src": "10.0.0.1" if local else "10.0.0.2",
                        "ip.frag_offset": "1480" if orphan else "0",
                        "ip.flags.mf": "0" if orphan else "1",
                        "rtps.guidPrefix.src": "", "udp.dstport": "",
                        "data.data": "" if orphan else "0000e0380000000052545053",
                    }))
                    parser.expire(108)
                    acc.processed_through(108000)
                    snapshot, meta = next((s, m) for s, m in acc.drain_ready(108000)
                                          if m["capture_window_start_ms"] == 100000)
                    sample = dict(meta, **snapshot[200], observer="a", domain_id=200)
                    validate_sample(sample)
                    record = chart_record(aggregate({"a": sample}, ["a"], historical=True))
                    self.assertFalse(record["capture_complete"])
                    self.assertEqual(record["tx_bytes_per_second"], None if local else 120)
                    del sample["tx_fragment_error"]
                    self.assertIsNone(chart_record(aggregate({"a": sample}, ["a"], historical=True))
                                      ["tx_bytes_per_second"])

    def test_reordered_and_duplicate_fragments_keep_physical_counts(self):
        for fragments in (
            [(1480, 1514), (2960, 398), (0, 1514)],
            [(0, 1514), (0, 1514), (1480, 1514), (2960, 398)],
        ):
            with self.subTest(fragments=fragments):
                accumulator = TrafficAccumulator()
                parser = FrameAccounting([200], {"10.0.0.1"}, accumulator)
                for index, (offset, size) in enumerate(fragments):
                    reconstructed = index == len(fragments) - 1
                    parser.process(frame(**{
                        "frame.len": str(size), "ip.frag_offset": str(offset),
                        "ip.flags.mf": "0" if offset == 2960 else "1",
                        "rtps.guidPrefix.src": PREFIX if reconstructed else "",
                        "udp.dstport": "57400" if reconstructed else "",
                    }))
                counters = accumulator.drain()[200]
                self.assertEqual(counters["tx_packets"], len(fragments))
                self.assertEqual(counters["tx_bytes"], sum(size for _, size in fragments))

    def test_bad_or_missing_metadata_does_not_discard_frame(self):
        for metadata in (
            {"rtps.param.endpoint_guid": "bad", "rtps.param.topicName": "RouterHealth"},
            {"rtps.param.endpoint_guid": PREFIX + WRITER, "rtps.param.topicName": ""},
            {"rtps.param.endpoint_guid": PREFIX + WRITER, "rtps.param.topicName": "one,two"},
        ):
            self.parser.process(frame(**metadata))
        self.assertEqual(self.accumulator.drain()[200]["tx_packets"], 3)

    def test_topic_cache_supports_warm_monitor_restart(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "topics.json"
            self.parser.topic_cache = path
            self.parser.process(frame(**{
                "frame.time_epoch": str(__import__("time").time()),
                "rtps.param.endpoint_guid": PREFIX + WRITER,
                "rtps.param.topicName": "RouterLinkStats",
            }))
            self.parser.save_topics()
            restored = FrameAccounting([200], {"10.0.0.1"}, self.accumulator, path)
            restored.process(frame())
            self.assertEqual(self.accumulator.drain()[200]["application_tx_packets"], 2)
            self.assertEqual(len(json.loads(path.read_text())), 1)

    def test_domain_limits_and_fragment_filter(self):
        self.assertIn("ip[6:2]", build_port_filter([200]))
        self.assertIn("65535", build_port_filter([232]))
        with self.assertRaises(ValueError):
            build_port_filter([233])

    def test_invalid_topic_cache_fails_explicitly(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "topics.json"
            for value in ([], {"writer": {"topic": "RouterHealth", "seen_at": None}}):
                path.write_text(json.dumps(value))
                with self.assertRaisesRegex(ValueError, "Invalid topic cache"):
                    FrameAccounting([200], {"10.0.0.1"}, self.accumulator, path)

    def test_capture_time_windows_do_not_move_a_delayed_burst(self):
        accumulator = TrafficAccumulator(start_ms=100000)
        parser = FrameAccounting([200], {"10.0.0.1"}, accumulator)
        with patch("traffic_accounting.time.time", return_value=102.8):
            for timestamp in ("100.010", "100.990", "101.010"):
                parser.process(frame(**{"frame.time_epoch": timestamp}))
        self.assertEqual(accumulator.drain_ready(106000), [])
        accumulator.processed_through(104000)
        self.assertEqual(accumulator.drain_ready(102999), [])
        first = accumulator.drain_ready(103000)
        self.assertEqual(len(first), 1)
        counters, metadata = first[0]
        self.assertEqual(counters[200]["tx_bytes"], 240)
        self.assertEqual(metadata["capture_timestamp"], 101000)
        self.assertEqual(metadata["capture_window_start_ms"], 100000)
        self.assertEqual(metadata["interval_ms"], 1000)
        self.assertEqual(metadata["reported_at_ms"], 103000)
        second = accumulator.drain_ready(104000)
        self.assertEqual(second[0][0][200]["tx_bytes"], 120)

    def test_fragment_frames_keep_their_own_windows_and_delay_finalization(self):
        accumulator = TrafficAccumulator(start_ms=100000)
        parser = FrameAccounting([200], {"10.0.0.1"}, accumulator)
        payload = (b"\x00\x00" + (57400).to_bytes(2, "big") + b"\x00" * 4 + b"RTPS").hex()
        parser.process(frame(**{
            "frame.time_epoch": "100.9", "frame.len": "1514", "ip.flags.mf": "1",
            "rtps.guidPrefix.src": "", "udp.dstport": "", "data.data": payload,
        }))
        accumulator.processed_through(104000)
        self.assertEqual(accumulator.drain_ready(103000), [])
        parser.process(frame(**{
            "frame.time_epoch": "101.1", "frame.len": "398", "ip.frag_offset": "1480",
        }))
        first = accumulator.drain_ready(103000)
        second = accumulator.drain_ready(104000)
        self.assertEqual(first[0][0][200]["tx_bytes"], 1514)
        self.assertEqual(second[0][0][200]["tx_bytes"], 398)
        self.assertFalse(accumulator.pending_fragments)

    def test_late_frames_invalidate_rates_instead_of_polluting_the_next_window(self):
        accumulator = TrafficAccumulator(start_ms=100000)
        parser = FrameAccounting([200], {"10.0.0.1"}, accumulator)
        accumulator.processed_through(105000)
        accumulator.drain_ready(103000)
        parser.process(frame(**{"frame.time_epoch": "100.99"}))
        (counters, metadata), (_, next_metadata) = accumulator.drain_ready(104000)
        self.assertEqual(counters, {})
        self.assertEqual(metadata["capture_window_start_ms"], 100000)
        self.assertFalse(metadata["capture_timing_valid"])
        self.assertEqual(metadata["late_capture_packets_interval"], 1)
        self.assertTrue(next_metadata["capture_timing_valid"])
        self.assertEqual(next_metadata["late_capture_packets_interval"], 0)
        self.assertTrue(accumulator.drain_ready(105000)[0][1]["capture_timing_valid"])

    def test_restart_marks_every_intersected_window_and_then_recovers(self):
        accumulator = TrafficAccumulator(start_ms=100000)
        accumulator.set_capture_status("live", 100100)
        accumulator.set_capture_status("restarting", 101500)
        accumulator.set_capture_status("live", 102200)
        accumulator.processed_through(106000)
        windows = accumulator.drain_ready(106000)
        self.assertEqual([metadata["capture_gap"] for _, metadata in windows],
                         [True, True, True, False])

    def test_invalid_decoded_row_marks_its_capture_window_not_an_earlier_report(self):
        accumulator = TrafficAccumulator(start_ms=100000)
        accumulator.note_invalid_row(101500)
        accumulator.processed_through(105000)
        self.assertEqual(accumulator.drain_ready(103000)[0][1]["capture_invalid_rows_interval"], 0)
        self.assertEqual(accumulator.drain_ready(104000)[0][1]["capture_invalid_rows_interval"], 1)
        self.assertEqual(accumulator.drain_ready(105000)[0][1]["capture_invalid_rows_interval"], 0)

    def test_mac_sampler_uses_own_interval_and_rebaselines_reset(self):
        with patch("domain_traffic_monitor.read_emane_mac_counters",
                   side_effect=[{"count": 5}, {"count": 8}, {"count": 2}, {"count": 4}]), \
             patch("domain_traffic_monitor.time.monotonic",
                   side_effect=[0, .2, 1, 1.2, 2, 2.2, 3, 3.2]):
            sampler = EmaneSampler(1, "node")
            self.assertIsNone(sampler.poll())
            sample = sampler.poll()
            self.assertEqual(sample["count"], 3)
            self.assertAlmostEqual(sample["interval_ms"], 1000)
            self.assertIsNone(sampler.poll())
            self.assertEqual(sampler.poll()["count"], 2)

    def test_native_mac_reader_checks_response_identity_and_keeps_64_bit_counts(self):
        try:
            from emane.shell import remotecontrolportapi_pb2 as api
        except ModuleNotFoundError as error:
            if error.name != "emane":
                raise
            self.skipTest("requires the EMANE control-port protocol")
        from domain_traffic_monitor import EMANE_MAC_COUNTERS, read_emane_mac_counters

        manifest = api.Response(sequence=10, reference=1, type=api.Response.TYPE_RESPONSE_QUERY)
        manifest.query.type = api.TYPE_QUERY_MANIFEST
        manifest.query.manifest.nems.add(id=12).components.add(
            buildId=19, type=api.Response.Query.Manifest.NEM.Component.TYPE_COMPONENT_MAC, plugin="mac")
        counters = api.Response(sequence=11, reference=2, type=api.Response.TYPE_RESPONSE_QUERY)
        counters.query.type = api.TYPE_QUERY_STATISTIC
        stats = counters.query.statistic
        stats.buildId = 19
        for i, name in enumerate(EMANE_MAC_COUNTERS):
            value = stats.elements.add(name=name).value
            value.type, value.u64Value = api.Any.TYPE_ANY_UINT64, (1 << 55) + i
        for build in (19, 20):
            stats.buildId = build
            response = b"".join(struct.pack("!I", len(body)) + body for body in
                                (manifest.SerializeToString(), counters.SerializeToString()))
            conn = MagicMock()
            conn.__enter__.return_value.makefile.return_value = io.BytesIO(response)
            with patch("domain_traffic_monitor.socket.create_connection", return_value=conn):
                result = read_emane_mac_counters(12)
            if build == 19:
                self.assertEqual(result, {v: (1 << 55) + i for i, v in enumerate(EMANE_MAC_COUNTERS.values())})
            else:
                self.assertIsNone(result)


class LiveCaptureTests(unittest.TestCase):
    header = struct.pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 262144, 1)

    @staticmethod
    def record(line):
        payload = line.encode()
        return struct.pack("<IIII", 100, 0, len(payload), len(payload)) + payload

    @staticmethod
    def decode(command, **kwargs):
        data = kwargs["input"][24:]
        rows = []
        while data:
            length = struct.unpack_from("<I", data, 8)[0]
            rows.append(data[16:16 + length] + f'|"{len(rows) + 1}"\n'.encode())
            data = data[16 + length:]
        return Mock(returncode=0, stdout=b"".join(rows), stderr=b"")

    def run_capture(self, segments, stop_on_eof=True, decoder_error=None, exit_code=0,
                    loss_summary=b"", during_decode=None):
        self.stop = threading.Event()
        self.accumulator = TrafficAccumulator(start_ms=100000)
        self.capture = Mock(stderr=Mock(), poll=Mock(return_value=None),
                            communicate=Mock(return_value=(None, loss_summary)))
        self.commands = []
        chunks = []

        def spawn(command, **kwargs):
            self.commands.append(command)
            if len(self.commands) > 1:
                raise AssertionError("Capture restarted")
            self.ringdir = Path(command[-1]).parent
            for idx, data in enumerate(segments):
                timestamp = time.strftime("%Y%m%d%H%M%S", time.gmtime(100 + idx))
                path = self.ringdir / f"capture_{idx+1:05d}_{timestamp}.pcap"
                path.write_bytes(data)
                message = f"File: {path}\n".encode()
                chunks.extend([message[:12], message[12:]])
            chunks.append(b"")
            return self.capture

        def decode(command, **kwargs):
            if decoder_error:
                raise decoder_error
            if during_decode:
                during_decode(self.accumulator)
            result = self.decode(command, **kwargs)
            result.returncode = exit_code
            return result

        def read(fd, size):
            chunk = chunks.pop(0)
            if not chunk and stop_on_eof:
                self.stop.set()
            return chunk

        with tempfile.TemporaryDirectory() as work, \
             patch("domain_traffic_monitor.time.time", return_value=100.1), \
             patch("domain_traffic_monitor.subprocess.Popen", side_effect=spawn), \
             patch("domain_traffic_monitor.subprocess.run", side_effect=decode) as runner, \
             patch("domain_traffic_monitor.CAPTURE_BATCH_PACKETS", 1), \
             patch("domain_traffic_monitor.select.select",
                   return_value=([self.capture.stderr], [], [])), \
             patch("domain_traffic_monitor.os.read", side_effect=read):
            _start_tshark_live("test", "udp portrange 57400-57649",
                               self.accumulator, self.stop, {"10.0.0.1"}, [200],
                               Path(work) / "topics.json", Path(work) / "ready",
                               capture_root=Path(work))
            self.decoder_calls = runner.call_args_list

    def test_continuous_capture_across_bounded_decoder_sessions(self):
        rows = [self.record(frame(**{"frame.time_epoch": timestamp}))
                for timestamp in ("100.1", "401.1", "702.1")]
        self.run_capture([self.header + rows[0] + rows[1], self.header + rows[2], self.header])
        self.assertEqual([command[0] for command in self.commands], ["dumpcap"])
        self.assertNotIn("-a", self.commands[0])
        self.assertIn("interval:1", self.commands[0])
        self.assertIn("files:32", self.commands[0])
        self.assertIn("-P", self.commands[0])
        self.assertEqual(len(self.decoder_calls), 3)
        for call in self.decoder_calls:
            self.assertEqual(call.args[0][:3], ["tshark", "-r", "-"])
            self.assertEqual(call.kwargs["timeout"], 5)
        self.assertEqual(self.accumulator.capture_restarts, 0)
        self.assertEqual(self.accumulator.capture_status, "live")
        self.assertEqual(self.accumulator.drain()[200]["tx_bytes"], 360)
        self.capture.terminate.assert_called_once()
        self.capture.communicate.assert_called_once()
        self.assertFalse(self.ringdir.exists())

    def test_quiet_closed_files_and_delayed_decoder_watermark(self):
        during = []
        self.run_capture([self.header + self.record(frame()), *([self.header] * 5)],
                         during_decode=lambda acc: during.append(acc.drain_ready(999000)),
                         loss_summary=b"Packets received/dropped on interface 'test': "
                                      b"1/3 (pcap:2/dumpcap:0/flushed:1/ps_ifdrop:0)\n")
        self.assertEqual(during, [[]])
        windows = self.accumulator.drain_ready(999000)
        self.assertEqual([data.get(200, {}).get("tx_packets", 0) for data, _ in windows],
                         [1, 0, 0])
        self.assertEqual([meta["capture_timestamp"] for _, meta in windows], [101000, 102000, 103000])
        self.assertTrue(all(meta["kernel_drop_count"] is None for _, meta in windows))
        self.assertEqual(self.accumulator.capture_loss_summary["scope"], "capture_session")
        self.assertEqual(self.accumulator.capture_loss_summary["kernel_drop_count"], 2)

    def test_unavailable_kernel_stats_are_unknown_even_if_dumpcap_prints_zero(self):
        self.run_capture([self.header], loss_summary=b"Can't get packet-drop statistics: failed\n"
                         b"Packets received/dropped on interface 'test': "
                         b"0/0 (pcap:0/dumpcap:0/flushed:0/ps_ifdrop:0)\n")
        self.assertIsNone(self.accumulator.capture_loss_summary)

    def test_unexpected_clean_eof_is_an_explicit_failure_not_a_silent_restart(self):
        with self.assertRaisesRegex(RuntimeError, "dumpcap exited unexpectedly"):
            self.run_capture([], stop_on_eof=False)
        self.capture.terminate.assert_called_once()
        self.assertFalse(self.ringdir.exists())

    def test_decoder_failure_surfaces_status_and_cleans_up_capture(self):
        with self.assertRaisesRegex(RuntimeError, "tshark batch failed.*2"):
            self.run_capture([self.header + self.record(frame()), self.header], exit_code=2)
        self.capture.terminate.assert_called_once()
        self.assertIsNone(self.accumulator.processed_through_ms)
        self.assertFalse(self.ringdir.exists())

    def test_decoder_start_failure_still_reaps_capture(self):
        with self.assertRaisesRegex(OSError, "missing decoder"):
            self.run_capture([self.header + self.record(frame()), self.header],
                             decoder_error=OSError("missing decoder"))
        self.capture.terminate.assert_called_once()
        self.capture.communicate.assert_called_once()
        self.assertFalse(self.ringdir.exists())

    def test_invalid_capture_header_and_oversized_records_fail_explicitly(self):
        for data in (b"x" * 24, self.header + struct.pack("<IIII", 100, 0, 262145, 262145)):
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    self.run_capture([data, self.header])
                self.capture.terminate.assert_called_once()


class CaptureBatchTests(unittest.TestCase):
    def setUp(self):
        self.accumulator = TrafficAccumulator()
        self.accounting = FrameAccounting([200], {"10.0.0.1"}, self.accumulator)
        self.batches = CaptureBatches(LiveCaptureTests.header, self.accounting)

    def test_ip_fragments_replay_without_double_counting_across_decoder_batches(self):
        first = frame(**{
            "frame.time_epoch": "100.1", "frame.len": "1514", "ip.flags.mf": "1",
            "rtps.guidPrefix.src": "", "udp.dstport": "",
            "data.data": (b"\0\0" + (57400).to_bytes(2, "big") + b"\0" * 4 + b"RTPS").hex(),
        })
        last = frame(**{
            "frame.time_epoch": "101.1", "frame.len": "398", "ip.frag_offset": "1480",
        })
        with patch("domain_traffic_monitor.time.time", return_value=101.2), \
             patch("domain_traffic_monitor.subprocess.run",
                   side_effect=LiveCaptureTests.decode) as runner:
            self.batches.decode([(0, LiveCaptureTests.record(first))])
            self.assertEqual(len(self.batches.replay()), 1)
            self.batches.decode([(1, LiveCaptureTests.record(last))])
        self.assertIn(LiveCaptureTests.record(first), runner.call_args.kwargs["input"])
        self.assertFalse(self.batches.replay())
        counts = self.accumulator.drain()[200]
        self.assertEqual(counts["tx_packets"], 2)
        self.assertEqual(counts["tx_bytes"], 1912)
        self.assertEqual(counts["incomplete_fragment_packets"], 0)

    def test_fragmented_discovery_replays_until_complete(self):
        from test_wire_delivery import message, metadata
        payload = metadata(topic="RouterHealth")
        size = len(payload)
        with patch("domain_traffic_monitor.time.time", return_value=100.2), \
             patch("domain_traffic_monitor.subprocess.run", side_effect=LiveCaptureTests.decode):
            for number in (1, 2):
                fragment_size = (size + 1) // 2
                part = payload[(number - 1) * fragment_size:number * fragment_size]
                line = frame(**{
                    "rtps.sm.wrEntityId": "000003c2", "rtps.sm.id": "0x16",
                    "udp.payload": message(payload=part, writer=bytes.fromhex("000003c2"),
                                           fragment=(number, 1, fragment_size, size)).hex(),
                })
                self.batches.decode([(number, LiveCaptureTests.record(line))])
                self.assertEqual(bool(self.batches.replay()), number == 1)
        self.assertEqual(self.accumulator.drain()[200]["tx_packets"], 2)

    def test_replay_budget_and_expiry_are_explicit(self):
        self.batches.discovery_fragments["sample"] = {
            "at": 100, "records": {0: b"xx"}, "parts": {1}}
        with patch("domain_traffic_monitor.CAPTURE_REPLAY_BYTES", 1):
            with self.assertRaisesRegex(RuntimeError, "replay memory limit"):
                self.batches.replay()
        self.batches.prune(161)
        self.assertFalse(self.batches.replay())

    def test_missing_decoded_frames_fail_instead_of_reporting_success(self):
        with patch("domain_traffic_monitor.subprocess.run",
                   return_value=Mock(returncode=0, stdout=b"", stderr=b"")):
            with self.assertRaisesRegex(RuntimeError, "every captured frame"):
                self.batches.decode([(0, LiveCaptureTests.record(frame()))])

    def test_invalid_decoder_row_uses_independent_pcap_timestamp(self):
        accumulator = TrafficAccumulator(start_ms=99000)
        batches = CaptureBatches(LiveCaptureTests.header, FrameAccounting([200], set(), accumulator))
        with patch("domain_traffic_monitor.subprocess.run", side_effect=LiveCaptureTests.decode):
            batches.decode([(0, LiveCaptureTests.record("not even a timestamp"))])
        batches.fence(105000)
        self.assertEqual([meta["capture_window_start_ms"] for _, meta in accumulator.drain_ready(105000)
                          if meta["capture_invalid_rows_interval"]], [100000])


@unittest.skipUnless(shutil.which("tshark"), "tshark is required for offline decoder verification")
class NativeCaptureBatchTests(unittest.TestCase):
    def test_native_rotation_fence_waits_for_decoder_and_revises_exact_late_window(self):
        from domain_traffic_monitor import CaptureRing
        from test_wire_delivery import message
        accumulator = TrafficAccumulator(start_ms=100000, settle_ms=0)
        accounting = FrameAccounting([200], {"10.0.0.1"}, accumulator)
        packet = self.packet(self.udp(message()), 100)
        with tempfile.TemporaryDirectory() as work:
            ring = CaptureRing(Path(work), accounting)
            paths = [Path(work) / f"capture_{idx:05d}_197001010001{40+idx:02d}.pcap"
                     for idx in range(4)]
            for path, data in zip(paths, (packet, b"", packet, b"")):
                path.write_bytes(LiveCaptureTests.header + data)
            entered, release = threading.Event(), threading.Event()
            decode = CaptureBatches.decode

            def slow_decode(decoder, records):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("test decoder was not released")
                decode(decoder, records)

            ring.opened(paths[0])
            with patch.object(CaptureBatches, "decode", slow_decode):
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(1) as pool:
                    work = pool.submit(ring.opened, paths[1])
                    try:
                        self.assertTrue(entered.wait(2))
                        self.assertEqual(accumulator.drain_ready(999000), [])
                    finally:
                        release.set()
                    work.result(timeout=10)
            (snapshot, original), = accumulator.drain_ready(999000)
            self.assertEqual(snapshot[200]["tx_bytes"], len(packet) - 16)
            self.assertEqual(original["capture_window_start_ms"], 100000)
            ring.opened(paths[2])
            (quiet, quiet_meta), = accumulator.drain_ready(999000)
            self.assertEqual(quiet, {})
            self.assertEqual(quiet_meta["capture_window_start_ms"], 101000)
            ring.opened(paths[3])
            (corrected, revision), (following, following_meta) = accumulator.drain_ready(999000)
            self.assertEqual(corrected, snapshot)
            self.assertEqual(revision["capture_timestamp"], original["capture_timestamp"])
            self.assertFalse(revision["capture_timing_valid"])
            self.assertEqual(revision["late_capture_packets_interval"], 1)
            self.assertTrue(following_meta["capture_timing_valid"])
            self.assertEqual(following, {})

    @staticmethod
    def ipv6_packet(payload, timestamp, *, offset=None, more=False):
        next_header = 17
        if offset is not None:
            payload = struct.pack("!BBHI", 17, 0, offset | int(more), 1) + payload
            next_header = 44
        ip = struct.pack("!IHBB16s16s", 6 << 28, len(payload), next_header, 64,
                         ipaddress.ip_address("fd42:88::1").packed,
                         ipaddress.ip_address("fd42:88::2").packed)
        packet = b"\0" * 12 + b"\x86\xdd" + ip + payload
        return struct.pack("<IIII", timestamp, 0, len(packet), len(packet)) + packet

    def test_ipv6_frames_and_fragments_span_decoder_batches(self):
        from test_wire_delivery import GUID, message
        for fragmented in (False, True):
            with self.subTest(fragmented=fragmented):
                accumulator = TrafficAccumulator()
                accounting = FrameAccounting([200], {"fd42:88::1"}, accumulator)
                accounting.topics["200:" + GUID] = {"topic": "PlatformStatus", "seen_at": time.time()}
                batches = CaptureBatches(LiveCaptureTests.header, accounting)
                raw = self.udp(message(payload=b"\0\1\0\0" + b"x" * 600))
                now = int(time.time())
                packets = ([self.ipv6_packet(raw[400:], now, offset=400),
                            self.ipv6_packet(raw[:400], now, offset=0, more=True)]
                           if fragmented else [self.ipv6_packet(raw, now)])
                for number, packet in enumerate(packets):
                    batches.decode([(number, packet)])
                counts = accumulator.drain()[200]
                self.assertEqual(counts["tx_packets"], len(packets))
                self.assertEqual(counts["tx_bytes"], sum(len(p) - 16 for p in packets))
                self.assertEqual(counts["application_payload_tx_bytes"], 604)
                self.assertEqual(counts["unclassified_tx_bytes"], 0)
                self.assertEqual(counts["overhead_tx_bytes"] + counts["application_payload_tx_bytes"],
                                 counts["tx_bytes"])
                self.assertEqual(counts["incomplete_fragment_packets"], 0)
                self.assertFalse(batches.replay())

    def test_compressed_diagnostics_on_shared_writer_across_ipv6_fragments(self):
        from test_wire_delivery import GUID, message
        accumulator = TrafficAccumulator()
        accounting = FrameAccounting([200], {"fd42:88::1"}, accumulator)
        accounting.topics["200:" + GUID] = {"topic": "Low_Periodic", "seen_at": time.time()}
        batches = CaptureBatches(LiveCaptureTests.header, accounting)
        sample = AccountingTests.periodic_sample("ActRouterDiagnostics", True)
        raw = self.udp(message(payload=sample))
        now = int(time.time())
        packets = [self.ipv6_packet(raw[72:], now, offset=72),
                   self.ipv6_packet(raw[:72], now, offset=0, more=True)]
        for number, packet in enumerate(packets):
            batches.decode([(number, packet)])
        counts = accumulator.drain()[200]
        self.assertEqual(counts["tx_bytes"], sum(len(packet) - 16 for packet in packets))
        self.assertEqual(counts["overhead_tx_bytes"], counts["tx_bytes"])
        self.assertEqual(counts["infrastructure_tx_packets"], 2)

    @staticmethod
    def packet(payload, timestamp, *, offset=0, more=False, ident=1):
        ip = struct.pack(
            "!BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), ident,
            (0x2000 if more else 0) | (offset // 8), 64, 17, 0,
            b"\x0a\0\0\1", b"\x0a\0\0\2")
        packet = b"\0" * 12 + b"\x08\0" + ip + payload
        return struct.pack("<IIII", timestamp, 0, len(packet), len(packet)) + packet

    @staticmethod
    def udp(payload):
        return struct.pack("!HHHH", 57411, 57411, len(payload) + 8, 0) + payload

    def test_reordered_duplicate_ip_fragments_span_real_decoder_sessions(self):
        from test_wire_delivery import GUID, message
        for order in ((0, 1), (1, 0), (0, 0, 1)):
            with self.subTest(order=order):
                accumulator = TrafficAccumulator()
                accounting = FrameAccounting([200], {"10.0.0.1"}, accumulator)
                accounting.topics["200:" + GUID] = {"topic": "PlatformStatus", "seen_at": time.time()}
                batches = CaptureBatches(LiveCaptureTests.header, accounting)
                raw = self.udp(message(payload=b"\0\1\0\0" + b"x" * 600))
                now = int(time.time())
                fragments = (
                    self.packet(raw[:400], now, more=True),
                    self.packet(raw[400:], now, offset=400))
                for number, index in enumerate(order):
                    batches.decode([(number, fragments[index])])
                counts = accumulator.drain()[200]
                self.assertEqual(counts["tx_packets"], len(order))
                self.assertEqual(counts["tx_bytes"], sum(len(fragments[i]) - 16 for i in order))
                self.assertEqual(counts["application_payload_tx_bytes"], 604 + 348 * (len(order) - 2))
                self.assertEqual(counts["unclassified_tx_bytes"], 0)
                self.assertEqual(counts["overhead_tx_bytes"] + counts["application_payload_tx_bytes"],
                                 counts["tx_bytes"])
                self.assertEqual(counts["incomplete_fragment_packets"], 0)
                self.assertFalse(batches.replay())

    def test_fragmented_sedp_keeps_topic_learning_across_real_decoder_sessions(self):
        from test_wire_delivery import message, metadata, GUID
        accumulator = TrafficAccumulator()
        accounting = FrameAccounting([200], {"10.0.0.1"}, accumulator)
        batches = CaptureBatches(LiveCaptureTests.header, accounting)
        payload = metadata(topic="RouterHealth")
        fragment_size = (len(payload) + 1) // 2
        for index in (0, 1):
            sample = message(
                writer=bytes.fromhex("000003c2"),
                payload=payload[index * fragment_size:(index + 1) * fragment_size],
                fragment=(index + 1, 1, fragment_size, len(payload)))
            batches.decode([(index, self.packet(self.udp(sample), int(time.time()), ident=index))])
        self.assertEqual(accounting.topics["200:" + GUID]["topic"], "RouterHealth")
        self.assertEqual(accumulator.drain()[200]["tx_packets"], 2)
        self.assertFalse(batches.replay())


class AggregateTests(unittest.TestCase):
    def capture_sample(self, observer, end=10000):
        sample = self.sample(observer, 1000)
        sample.update(schema_version=3, capture_timestamp=end,
                      capture_window_start_ms=end - 1000, reported_at_ms=end + 2000,
                      timestamp_basis="capture", capture_timing_valid=True,
                      capture_invalid_rows_interval=0, late_capture_packets_interval=0,
                      orphan_fragment_packets_interval=0)
        return sample

    def test_capture_time_metadata_is_validated_and_report_time_controls_freshness(self):
        sample = self.capture_sample("a")
        validate_sample(sample)
        self.assertTrue(aggregate({"a": sample}, ["a"], now_ms=16000)["complete"])
        for field, value in (("capture_window_start_ms", 8000), ("timestamp_basis", "processing"),
                             ("reported_at_ms", 9999), ("capture_timing_valid", "true"),
                             ("late_capture_packets_interval", -1)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_sample(dict(sample, **{field: value}))

    def test_tx_breakdown_requires_conservation_and_reports_unclassified(self):
        sample = self.capture_sample("a")
        sample.update(schema_version=4, tx_bytes=100,
                      discovery_payload_tx_bytes=10, overhead_tx_bytes=30,
                      application_payload_tx_bytes=55, unclassified_tx_bytes=5)
        validate_sample(sample)
        result = aggregate({"a": sample}, ["a"], now_ms=13000)
        self.assertEqual(result["overhead_tx_bytes_per_second"], 30)
        self.assertFalse(result["classification_complete"])
        with self.assertRaisesRegex(ValueError, "must equal"):
            validate_sample(dict(sample, tx_bytes=101))
        for field in ("overhead_tx_bytes", "tx_bytes"):
            missing = dict(sample)
            del missing[field]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                validate_sample(missing)

    def test_network_rates_require_aligned_capture_intervals(self):
        a = self.capture_sample("a")
        b = self.capture_sample("b")
        newer = self.capture_sample("a", end=11000)
        newer["application_tx_bytes"] = 9000
        samples = {"a": newer, "b": b}
        unaligned = aggregate(samples, ["a", "b"], now_ms=13000)
        self.assertFalse(unaligned["complete"])
        result = aggregate({"a": a, "b": b}, ["a", "b"], now_ms=13000)
        self.assertTrue(result["complete"])
        self.assertEqual(result["capture_timestamp"], 10000)
        self.assertEqual(result["application_tx_bytes_per_second"], 2000)

    def test_late_capture_rows_are_not_healthy_and_orphan_errors_can_recover(self):
        sample = self.capture_sample("a")
        sample["capture_timing_valid"] = False
        self.assertFalse(aggregate({"a": sample}, ["a"], now_ms=13000)["capture_complete"])
        sample.update(capture_timing_valid=True, orphan_fragment_packets=5,
                      orphan_fragment_packets_interval=0)
        self.assertTrue(aggregate({"a": sample}, ["a"], now_ms=13000)["capture_complete"])

    def sample(self, observer, interval, count=1000, mac=False):
        sample = dict.fromkeys(counter_fields(mac), 0)
        sample.update(observer=observer, interval_ms=interval, capture_timestamp=10000,
                      domain_id=200, schema_version=2, capture_status="live")
        sample["mac_tx_unicast_bytes" if mac else "application_tx_bytes"] = count
        return sample

    def test_sum_of_individually_normalized_rates(self):
        for mac in (False, True):
            samples = {node: self.sample(node, interval, mac=mac)
                       for node, interval in (("a", 1000), ("b", 2000))}
            result = aggregate(samples, ["a", "b"], mac, now_ms=10000)
            field = "mac_tx_bytes" if mac else "application_tx_bytes"
            self.assertEqual(result[field], 2000)
            self.assertEqual(result[f"{field}_per_second"], 1500)
            self.assertTrue(result["complete"])

    def test_missing_and_stale_sources_are_not_healthy_zero(self):
        sample = self.sample("a", 1000)
        result = aggregate({"a": sample}, ["a", "b"], now_ms=10000)
        self.assertFalse(result["complete"])
        self.assertEqual(result["missing_contributors"], ["b"])
        result = aggregate({"a": sample}, ["a", "b"], now_ms=16000)
        self.assertTrue(result["stale"])
        self.assertEqual(result["contributors"], [])

    def test_interval_drop_count_requires_every_observer_to_report(self):
        samples = {n: dict(self.sample(n, 1000), kernel_drop_count=0) for n in ("a", "b")}
        def result():
            return aggregate(samples, ["a", "b"], now_ms=10000)
        self.assertEqual(result()["kernel_drop_count"], 0)
        self.assertEqual(result()["capture_loss_status"], "none")
        samples["a"]["kernel_drop_count"] = 4
        samples["b"]["kernel_drop_count"] = 2
        self.assertEqual(result()["kernel_drop_count"], 6)
        self.assertFalse(result()["capture_complete"])
        samples["b"]["kernel_drop_count"] = None
        self.assertIsNone(result()["kernel_drop_count"])
        self.assertEqual(result()["capture_loss_status"], "detected")
        samples["a"]["kernel_drop_count"] = 0
        self.assertEqual(result()["capture_loss_status"], "unknown")
        samples["b"]["capture_loss_status"] = "detected"
        self.assertEqual(result()["capture_loss_status"], "detected")
        self.assertFalse(result()["capture_complete"])
        del samples["b"]
        row = result()
        self.assertIsNone(row["kernel_drop_count"])
        self.assertEqual(row["capture_loss_status"], "unknown")
        self.assertEqual((row["observer_count"], row["expected_observer_count"]), (1, 2))
        for invalid in (-1, False, 2.5):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "kernel_drop_count"):
                validate_sample(dict(samples["a"], kernel_drop_count=invalid))

    def test_delayed_contributor_advances_aggregate_order_not_source_timestamp(self):
        samples = {"a": self.sample("a", 1000), "b": self.sample("b", 1000)}
        samples["a"]["capture_timestamp"] = 9000
        before = aggregate(samples, ["a", "b"], now_ms=10000)
        samples["a"].update(capture_timestamp=9900, application_tx_bytes=9900)
        after = aggregate(samples, ["a", "b"], now_ms=10001)
        self.assertEqual(before["capture_timestamp"], after["capture_timestamp"])
        self.assertLess(before["aggregated_at_ms"], after["aggregated_at_ms"])
        self.assertEqual(after["application_tx_bytes_per_second"], 10900)
        expired = aggregate(samples, ["a", "b"], now_ms=15001)
        self.assertGreater(expired["aggregated_at_ms"], after["aggregated_at_ms"])
        self.assertTrue(expired["stale"])

    def test_invalid_inputs_are_rejected(self):
        for field, value in (("interval_ms", 0), ("interval_ms", float("nan")),
                             ("application_tx_bytes", -1), ("domain_id", 233),
                             ("total_bytes", True), ("capture_invalid_rows", -1),
                             ("capture_invalid_rows", "1"), ("capture_invalid_rows", True),
                             ("capture_restarts", -1)):
            sample = self.sample("a", 1000)
            sample[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                validate_sample(sample)

    def test_capture_gaps_invalid_rows_and_unknown_roles_are_not_complete(self):
        for field in ("capture_gap", "capture_invalid_rows", "orphan_fragment_packets",
                      "incomplete_fragment_packets"):
            sample = self.sample("a", 1000)
            sample[field] = 1
            with self.subTest(field=field):
                self.assertFalse(aggregate({"a": sample}, ["a"], now_ms=10000)["capture_complete"])
        sample = self.sample("a", 1000)
        sample["unknown_tx_bytes"] = 100
        self.assertFalse(aggregate({"a": sample}, ["a"], now_ms=10000)["classification_complete"])

    def test_capture_health_uses_interval_errors_not_the_lifetime_total(self):
        sample = self.sample("a", 1000)
        sample.update(capture_invalid_rows=7, capture_invalid_rows_interval=0)
        self.assertTrue(aggregate({"a": sample}, ["a"], now_ms=10000)["capture_complete"])
        sample["capture_invalid_rows_interval"] = 1
        self.assertFalse(aggregate({"a": sample}, ["a"], now_ms=10000)["capture_complete"])
        self.assertEqual(sample["capture_invalid_rows"], 7)


class DiagnosticsCacheTests(unittest.TestCase):
    def setUp(self):
        try:
            from c2_gw_control import DdsBridge
        except ModuleNotFoundError as error:
            if error.name in ("rti", "rti.connextdds"):
                self.skipTest("Connext binding required for bridge module (no DDS entities created)")
            raise
        self.bridge = DdsBridge.__new__(DdsBridge)
        self.bridge.cache_lock = threading.Lock()
        self.router = "Platform_30/router"
        self.summary = {"router": self.router, "config_hash": "current", "state_revision": 5,
                        "routes": [{"route_name": "platform_debug_status", "state": "ROUTE_ENABLED"}]}
        self.bridge.cache = {"Control_20": {"peers": [{"health": self.summary}]}}
        self.bridge.router_diagnostics_cache = {}
        self.bridge.platform_status_modes = {}
        self.bridge.platform_status_mode_changed_ns = {}
        self.bridge._broadcast = lambda payload: None
        self.sample = {"router": self.router, "config_hash": "current", "state_revision": 5,
                       "snapshot_seq": 10, "send_timestamp": time.time_ns(), "routes": []}
        self.bridge.record_router_diagnostics(self.sample)

    def state(self):
        return self.bridge.router_diagnostics_snapshot()["rows"][0]["state"]

    def test_debug_exit_reentry_cannot_reuse_old_snapshot(self):
        self.assertEqual(self.state(), "live")
        self.bridge.platform_status_modes["Platform_30"] = "mission"
        self.summary["routes"][0]["state"] = "ROUTE_DISABLED"
        self.assertEqual(self.state(), "debug off / historical")
        self.bridge.platform_status_modes["Platform_30"] = "debug"
        self.summary["routes"][0]["state"] = "ROUTE_ENABLED"
        cutoff = time.time_ns()
        self.bridge.platform_status_mode_changed_ns["Platform_30"] = cutoff
        self.assertEqual(self.state(), "awaiting fresh debug snapshot")
        self.bridge.record_router_diagnostics(dict(self.sample, send_timestamp=cutoff + 1, snapshot_seq=11))
        self.assertEqual(self.state(), "live")

    def test_reported_debug_route_overrides_previous_ui_request(self):
        self.bridge.platform_status_modes["Platform_30"] = "mission"
        self.assertEqual(self.state(), "live")
        self.bridge.platform_status_modes["Platform_30"] = "debug"
        self.summary["routes"][0]["state"] = "ROUTE_DISABLED"
        self.assertEqual(self.state(), "debug off / historical")
        self.bridge.cache.clear()
        self.assertEqual(self.state(), "awaiting health")

    def test_wrong_config_revision_stale_and_out_of_order(self):
        self.bridge.record_router_diagnostics(dict(self.sample, send_timestamp=1, config_hash="old"))
        self.assertEqual(self.state(), "live")
        self.summary["config_hash"] = "new"
        self.assertEqual(self.state(), "configuration mismatch")
        self.summary["config_hash"] = "current"
        self.summary["state_revision"] = 6
        self.assertEqual(self.state(), "awaiting matching health revision")
        self.summary["state_revision"] = 5
        self.bridge.router_diagnostics_cache[self.router]["received_at"] = int(time.time() * 1000) - 6000
        self.assertEqual(self.state(), "stale")


if __name__ == "__main__":
    unittest.main()
