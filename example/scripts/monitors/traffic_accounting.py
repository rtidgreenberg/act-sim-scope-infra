# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Physical-frame accounting for the UDPv4/UDPv6 RTPS monitor (no DDS participant)."""

import csv
import ipaddress
import json
import logging
import math
import struct
import time
import zlib
from pathlib import Path


DISCOVERY_KINDS = {0xc2, 0xc3, 0xc4, 0xc7}
# Connext 7.7 transport_common.h: SPDP2 bootstrap, config, and secure config writers.
SPDP2_DISCOVERY_WRITERS = {0x00010082, 0x00010182, 0xff010182}
WRITER_KINDS = {0x02, 0x03}
DATA_SUBMESSAGES = {0x02, 0x03, 0x10, 0x11, 0x14, 0x15, 0x16, 0x18, 0x81}
CONTROL_SUBMESSAGES = {0x06, 0x07, 0x08, 0x12, 0x13, 0x17, 0x19,
                       0x1a, 0x1b, 0x1c, 0x1d, 0x1e}
# Keep retired probe captures classified as infrastructure for historical reports.
INFRASTRUCTURE_TOPICS = {"RouterHealth", "RouterConfig", "RouterLinkProbe", "GwDiagnostics", "ActRouterDiagnostics"}
SIX_TOPICS = {"High_Event", "High_State", "High_Periodic", "Low_Event", "Low_State", "Low_Periodic"}
PERIODIC_APPLICATION_TOPICS = {"PlatformStatus", "PlatformData", "PlatformMissionStatus",
                              "PlatformWaypointStatus", "PlatformDetailStatus", "PlatformDebugStatus",
                              "PlatformThrusterStatus", "PlatformPowerStatus"}
FRAME_CLASSES = ("discovery", "data", "reliability", "mixed", "unknown")
TX_CLASSES = ("application", "infrastructure", "discovery", "reliability", "mixed", "unknown")
FRAME_ROLE = {"overhead": "infrastructure", "unclassified": "unknown",
              "application": "application", "discovery": "discovery"}
COUNTER_PREFIXES = (*FRAME_CLASSES, *(name + "_tx" for name in TX_CLASSES),
                    "data_tx", "tx", "rx", "total", "incomplete_fragment")
BREAKDOWN_FIELDS = ("discovery_payload_tx_bytes", "overhead_tx_bytes",
                    "application_payload_tx_bytes", "unclassified_tx_bytes")
FIELDS = ("frame.time_epoch", "frame.len", "ip.src", "ip.dst", "ip.id",
          "ip.proto", "ip.frag_offset", "ip.flags.mf", "udp.dstport", "rtps.guidPrefix.src",
          "rtps.sm.wrEntityId", "rtps.sm.id", "rtps.param.endpoint_guid",
          "rtps.param.topicName", "data.data", "udp.payload", "frame.protocols",
          "ipv6.src", "ipv6.dst", "ipv6.nxt", "ipv6.fraghdr.nxt",
          "ipv6.fraghdr.ident", "ipv6.fraghdr.offset", "ipv6.fraghdr.more",
          "ip.hdr_len", "ip.len", "ipv6.plen")


def empty_counters():
    return {**{f"{prefix}_{unit}": 0 for prefix in COUNTER_PREFIXES
               for unit in ("packets", "bytes")},
            **dict.fromkeys(BREAKDOWN_FIELDS, 0)}


def values(text):
    return [value.strip() for value in text.split(",") if value.strip()]


def entity_ids(text):
    return [int(value.replace(":", ""), 16) for value in values(text)]


def is_discovery_entity(entity):
    return entity & 0xff in DISCOVERY_KINDS or entity in SPDP2_DISCOVERY_WRITERS


def classify_packet(entity_text, submessage_text):
    entities = entity_ids(entity_text)
    kinds = {entity & 0xff for entity in entities}
    submessages = {int(value, 0) for value in values(submessage_text)}
    classes = set()
    if submessages & DATA_SUBMESSAGES:
        if any(is_discovery_entity(entity) for entity in entities):
            classes.add("discovery")
        if kinds & WRITER_KINDS:
            classes.add("data")
    if submessages & CONTROL_SUBMESSAGES:
        classes.add("reliability")
    if len(classes) > 1:
        return "mixed"
    return next(iter(classes), "unknown")


def tshark_fields():
    args = ["-n", "-T", "fields", "-E", "separator=|", "-E", "occurrence=a", "-E", "quote=d"]
    for field in FIELDS:
        args.extend(["-e", field])
    return args


def cdr_body(payload):
    """Unwrap complete plain/zlib wire samples without trusting the advertised size."""
    if len(payload) < 4:
        return None
    compression = (int.from_bytes(payload[2:4], "big") >> 2) & 7
    body = payload[4:]
    if compression == 1:
        # Connext ZLIB: network-order uncompressed size, then the compressed CDR body.
        size = int.from_bytes(body[:4], "big")
        if not 0 < size <= 1024 * 1024:
            return None
        stream = zlib.decompressobj()
        try:
            body = stream.decompress(body[4:], size + 1)
        except zlib.error:
            return None
        if not stream.eof or len(body) != size or len(stream.unused_data) > 3:
            return None
    elif compression:
        return None
    return body


def periodic_original_role(payload):
    """Read only the top-level original_topic key in the captured PL_CDR1 envelope."""
    if payload[:2] not in (b"\x00\x02", b"\x00\x03"):
        return "unclassified"
    endian = "<" if payload[1] == 3 else ">"
    body = cdr_body(payload)
    if body is None:
        return "unclassified"

    cursor, original = 0, None
    while cursor + 4 <= len(body):
        member, length = struct.unpack_from(endian + "HH", body, cursor)
        cursor += 4
        member &= 0x3fff  # PL_CDR1 short member ID, without header flags
        if member == 0x3f02:  # PID_LIST_END
            if length or len(body) - cursor > 3:
                break
            if original in ("GwDiagnostics", "ActRouterDiagnostics"):
                return "overhead"
            if original in PERIODIC_APPLICATION_TOPICS:
                return "application"
            break
        if member == 0x3f01:  # PID_EXTENDED
            if length != 8 or cursor + 8 > len(body):
                break
            member, length = struct.unpack_from(endian + "II", body, cursor)
            member &= 0x0fffffff
            cursor += 8
        if cursor + length > len(body):
            break
        if member == 1:  # WanFrame.original_topic
            if original is not None or length < 5:
                break
            n = struct.unpack_from(endian + "I", body, cursor)[0]
            if not 1 <= n <= length - 4 or body[cursor + 3 + n] != 0:
                break
            try:
                original = body[cursor + 4:cursor + 3 + n].decode("ascii")
            except UnicodeDecodeError:
                break
        cursor += (length + 3) & ~3
    return "unclassified"


class FrameAccounting:
    def __init__(self, domains, local_ips, accumulator, topic_cache=None, wire_capture=None):
        self.domains = set(domains)
        self.local_ips = {str(ipaddress.ip_address(address)) for address in local_ips}
        self.accumulator = accumulator
        self.fragments = {}
        self.topics = {}
        self.topic_cache = Path(topic_cache) if topic_cache else None
        self.wire_capture = wire_capture
        self.last_saved = 0
        self.dirty = False
        if self.topic_cache and self.topic_cache.exists():
            saved = json.loads(self.topic_cache.read_text())
            if not isinstance(saved, dict) or any(
                not isinstance(value, dict)
                or not isinstance(value.get("topic"), str) or not value["topic"]
                or isinstance(value.get("seen_at"), bool)
                or not isinstance(value.get("seen_at"), (int, float))
                or not math.isfinite(value["seen_at"]) for value in saved.values()
            ):
                raise ValueError(f"Invalid topic cache: {self.topic_cache}")
            self.topics = {key: value for key, value in saved.items()
                           if time.time() - value["seen_at"] < 86400}
        self._index_families()

    def _index_families(self):
        self.families = {}
        for key, entry in self.topics.items():
            if entry["topic"] in SIX_TOPICS:
                self.families.setdefault(key[:-8], set()).add(entry["topic"])

    def save_topics(self):
        if not self.topic_cache or not self.dirty:
            return
        self.topic_cache.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.topic_cache.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.topics, separators=(",", ":")))
        temporary.replace(self.topic_cache)
        self.dirty = False
        self.last_saved = time.time()

    def _learn(self, domain, guids, topics, timestamp):
        names, endpoints = values(topics), values(guids)
        if not names:
            return
        if len(names) != len(endpoints):
            logging.warning("Ambiguous SEDP topic/endpoint correspondence; retaining unknown attribution")
            return
        for endpoint, topic in zip(endpoints, names):
            guid = endpoint.replace(":", "").lower()
            if len(guid) != 32 or any(char not in "0123456789abcdef" for char in guid):
                logging.warning("Invalid SEDP endpoint GUID; retaining unknown attribution")
                continue
            if int(guid[-2:], 16) in WRITER_KINDS:
                key = f"{domain}:{guid}"
                old = self.topics.get(key)
                self.topics[key] = {"topic": topic, "seen_at": timestamp}
                if old and old["topic"] != topic and old["topic"] in SIX_TOPICS:
                    self._index_families()
                elif topic in SIX_TOPICS:
                    self.families.setdefault(key[:-8], set()).add(topic)
                self.dirty = True
        if len(self.topics) > 10000:
            self.topics = dict(sorted(self.topics.items(),
                                     key=lambda item: item[1]["seen_at"])[-10000:])
            self._index_families()

    def _tx_class(self, domain, prefix, entity_text, submessage_text, ranges=None):
        entities = entity_ids(entity_text)
        submessages = {int(value, 0) for value in values(submessage_text)}
        discovery = any(is_discovery_entity(entity) for entity in entities)
        if not submessages & DATA_SUBMESSAGES:
            if discovery:
                return "discovery"
            return "reliability" if submessages & CONTROL_SUBMESSAGES else "unknown"
        if ranges:
            roles = {FRAME_ROLE[role] for _, _, role in ranges}
            return next(iter(roles)) if len(roles) == 1 else "mixed"
        roles = set()
        if discovery:
            roles.add("discovery")
        for entity in entities:
            if entity & 0xff not in WRITER_KINDS:
                continue
            guid = f"{prefix.replace(':', '').lower()}{entity:08x}"
            role = self._payload_role(domain, guid)
            roles.add(FRAME_ROLE[role])
        return next(iter(roles), "unknown") if len(roles) <= 1 else "mixed"

    def _payload_role(self, domain, guid, sample=b""):
        entity = int(guid[-8:], 16)
        if is_discovery_entity(entity):
            return "discovery"
        key = f"{domain}:{guid}"
        six_topic_writer = self.families.get(key[:-8]) == SIX_TOPICS
        entry = self.topics.get(key)
        if entry is None and guid[24:26] == "80" and six_topic_writer:
            candidates = []
            for channel in (1, 2):
                base = entity - (channel << 8)
                if base < 0:
                    continue
                candidate = self.topics.get(f"{domain}:{guid[:24]}{base:08x}")
                if candidate and candidate["topic"] in SIX_TOPICS:
                    candidates.append(candidate)
            if len(candidates) == 1:
                entry = candidates[0]
        if entry is None:
            return "unclassified"
        topic = entry["topic"]
        entry["seen_at"] = time.time()
        self.dirty = True
        if topic in INFRASTRUCTURE_TOPICS:
            return "overhead"
        if topic in {"High_Periodic", "Low_Periodic"}:
            return periodic_original_role(sample)
        if topic == "High_State":
            if six_topic_writer:
                return "overhead"
            return "unclassified"
        if topic in {"Event", "State", "Status", "Periodic", "Telemetry"}:
            return "unclassified"
        return "application"

    def _payload_ranges(self, domain, payload):
        """Return category ranges inside an RTPS UDP payload."""
        if len(payload) < 20 or payload[:4] != b"RTPS":
            raise ValueError("missing RTPS header")
        prefix = payload[8:20].hex()
        ranges = []
        offset = 20
        while offset < len(payload):
            if len(payload) - offset < 4:
                raise ValueError("truncated RTPS submessage")
            kind, flags = payload[offset:offset + 2]
            endian = "<" if flags & 1 else ">"
            size = struct.unpack_from(endian + "H", payload, offset + 2)[0]
            end = offset + 4 + size if size or kind in (0x01, 0x09) else len(payload)
            if end > len(payload):
                raise ValueError("truncated RTPS submessage")
            start = offset + 4
            body = payload[start:end]
            if kind == 0x0c:
                if len(body) < 20:
                    raise ValueError("truncated INFO_SRC")
                prefix = body[8:20].hex()
            elif kind in (0x14, 0x15, 0x16, 0x81):
                minimum = {0x14: 28, 0x15: 20, 0x16: 32, 0x81: 40}[kind]
                if len(body) < minimum:
                    raise ValueError("truncated DATA submessage")
                cursor = 4 + struct.unpack_from(endian + "H", body, 2)[0]
                if not minimum <= cursor <= len(body):
                    raise ValueError("invalid inline QoS offset")
                if flags & 2:
                    while True:
                        if cursor + 4 > len(body):
                            raise ValueError("truncated inline QoS")
                        pid, length = struct.unpack_from(endian + "HH", body, cursor)
                        cursor += 4
                        if pid == 1:
                            break
                        cursor += (length + 3) & ~3
                        if cursor > len(body):
                            raise ValueError("truncated inline QoS parameter")
                has_data = True if kind in (0x16, 0x81) else bool(flags & 0x0c)
                if has_data:
                    sample = body[cursor:]
                    if kind in (0x16, 0x81):
                        first, count, frag_size, total = struct.unpack_from(
                            endian + "IHHI", body, 28 if kind == 0x81 else 20)
                        # Individual RTPS fragments are not standalone envelopes.
                        complete = (first == 1 and frag_size and total > 0
                                    and count == (total + frag_size - 1) // frag_size
                                    and 0 <= len(sample) - total <= 3)
                        sample = sample[:total] if complete else b""
                    ranges.append((start + cursor, end,
                                   self._payload_role(domain, prefix + body[8:12].hex(), sample)))
            elif kind not in CONTROL_SUBMESSAGES and kind not in (0x01, 0x09, 0x0e):
                ranges.append((start, end, "unclassified"))
            offset = end
        return ranges

    def _emit(self, domain, source, size, timestamp, frame_class, tx_class,
              incomplete=False, breakdown=None):
        self.accumulator.add_packet(domain, size, frame_class, source in self.local_ips,
                                    tx_class, incomplete=incomplete, timestamp_ms=int(timestamp * 1000),
                                    breakdown=breakdown)

    @staticmethod
    def _frame_span(row, fragmented, ipv6):
        try:
            if ipv6:
                length = int(row["ipv6.plen"].split(",", 1)[0])
                if fragmented:
                    return int(row["ipv6.fraghdr.offset"].split(",", 1)[0]) * 8, length - 8
                return 0, length
            length = int(row["ip.len"].split(",", 1)[0]) - int(row["ip.hdr_len"].split(",", 1)[0])
            return int(row["ip.frag_offset"] or 0), length
        except ValueError:
            return None

    @staticmethod
    def _frame_breakdown(size, span, ranges, payload_length):
        if span is None:
            return None
        offset, length = span
        if offset < 0 or length < 0 or length > size or offset + length > payload_length + 8:
            return None
        result = dict.fromkeys(BREAKDOWN_FIELDS, 0)
        result["overhead_tx_bytes"] = size
        for start, end, role in ranges:
            overlap = max(0, min(offset + length, end + 8) - max(offset, start + 8))
            if role == "overhead":
                continue
            field = {"discovery": "discovery_payload_tx_bytes",
                     "application": "application_payload_tx_bytes",
                     "unclassified": "unclassified_tx_bytes"}[role]
            result[field] += overlap
            result["overhead_tx_bytes"] -= overlap
        return result

    def expire(self, now):
        for key, group in list(self.fragments.items()):
            if now - group["at"] < 5:
                continue
            self.fragments.pop(key)
            if group["domain"] in self.domains:
                for timestamp, size, _span in group["frames"]:
                    self._emit(group["domain"], key[0], size, timestamp,
                               "unknown", "unknown", incomplete=True)
            else:
                self.accumulator.note_orphans(group["frames"], key[0] in self.local_ips)
            self.accumulator.release_fragment(key)
        if self.dirty and now - self.last_saved >= 5:
            self.save_topics()

    def process(self, line):
        """Account a frame and return its normalized UDP fields for replay tracking."""
        parts = next(csv.reader([line], delimiter="|"))
        if len(parts) != len(FIELDS):
            raise ValueError("unexpected tshark field count")
        row = dict(zip(FIELDS, parts))
        network_protocols = [protocol for protocol in row["frame.protocols"].split(":")
                             if protocol in ("ip", "ipv6")]
        ipv6 = bool(row["ipv6.src"] and (not network_protocols or network_protocols[0] == "ipv6"))
        if ipv6:
            next_header = row["ipv6.nxt"].split(",", 1)[0]
            if next_header == "44":
                next_header = row["ipv6.fraghdr.nxt"].split(",", 1)[0]
            if next_header != "17":
                return
            # Keep downstream fragment and delivery tracking independent of IP version.
            row.update({
                "ip.src": str(ipaddress.ip_address(row["ipv6.src"].split(",", 1)[0])),
                "ip.dst": str(ipaddress.ip_address(row["ipv6.dst"].split(",", 1)[0])),
                "ip.proto": "17",
                "ip.id": row["ipv6.fraghdr.ident"],
                "ip.frag_offset": row["ipv6.fraghdr.offset"] or "0",
                "ip.flags.mf": row["ipv6.fraghdr.more"] or "0",
            })
        if not row["ip.src"]:
            return
        # ICMP error quotations can contain a second IP header and apparent RTPS.
        protocols = values(row["ip.proto"])
        if not protocols:
            raise ValueError("IP packet missing protocol")
        if protocols[0] != "17":
            return
        for field in ("ip.src", "ip.dst", "ip.id", "ip.frag_offset", "ip.flags.mf", "udp.dstport"):
            row[field] = row[field].split(",", 1)[0]
        timestamp = float(row["frame.time_epoch"])
        if not math.isfinite(timestamp) or timestamp <= 0:
            raise ValueError("Invalid capture timestamp")
        self.expire(timestamp)
        size = int(row["frame.len"])
        port = int(row["udp.dstport"]) if row["udp.dstport"] else None
        domain = (port - 7400) // 250 if port is not None and port >= 7400 else None
        fragmented = row["ip.flags.mf"] == "1" or int(row["ip.frag_offset"] or 0) > 0
        span = self._frame_span(row, fragmented, ipv6)
        group = None
        if fragmented:
            key = (row["ip.src"], row["ip.dst"], row["ip.id"])
            group = self.fragments.setdefault(key, {
                "at": timestamp, "domain": None, "frames": []})
            self.accumulator.hold_fragment(key, int(timestamp * 1000))
            group["frames"].append((timestamp, size, span))
            if row["ip.frag_offset"] == "0" and row["data.data"]:
                payload = bytes.fromhex(row["data.data"].replace(":", ""))
                if len(payload) >= 12 and payload[8:12] == b"RTPS":
                    group["domain"] = (int.from_bytes(payload[2:4], "big") - 7400) // 250
            if not row["rtps.guidPrefix.src"]:
                return row
        if domain not in self.domains or not row["rtps.guidPrefix.src"]:
            if group:
                self.fragments.pop(key)
                self.accumulator.release_fragment(key)
            return row
        self._learn(domain, row["rtps.param.endpoint_guid"], row["rtps.param.topicName"], timestamp)
        frame_class = classify_packet(row["rtps.sm.wrEntityId"], row["rtps.sm.id"])
        ranges = None
        payload = b""
        is_tx = row["ip.src"] in self.local_ips
        if is_tx and row["udp.payload"]:
            try:
                payload = bytes.fromhex(row["udp.payload"].replace(":", ""))
                ranges = self._payload_ranges(domain, payload)
            except ValueError as exc:
                logging.warning("Cannot classify RTPS payload: %s", exc)
        tx_class = (self._tx_class(domain, row["rtps.guidPrefix.src"],
                                   row["rtps.sm.wrEntityId"], row["rtps.sm.id"], ranges)
                    if is_tx else None)
        for captured_at, frame_size, frame_span in group["frames"] if group else [(timestamp, size, span)]:
            breakdown = (self._frame_breakdown(frame_size, frame_span, ranges, len(payload))
                         if ranges is not None else None)
            self._emit(domain, row["ip.src"], frame_size, captured_at, frame_class, tx_class,
                       breakdown=breakdown)
        if group:
            self.fragments.pop(key)
            self.accumulator.release_fragment(key)
        if self.wire_capture:
            self.wire_capture.process(row, domain)
        return row
