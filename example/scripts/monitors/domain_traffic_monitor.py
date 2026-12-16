#!/usr/bin/env python3
# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Continuous DDS domain-traffic monitor using tshark on a selected interface.

Captures UDPv4/UDPv6 RTPS and constituent IP fragments on the selected interface,
classifies physical frame bytes by domain and protocol/data role, then POSTs
interval summaries to the dashboard. Topic roles use domain + participant GUID +
writer entity ID learned from SEDP; late unknown writers stay explicitly unknown.
EMANE MAC counters have independent sampling timestamps and accounting units.

This design avoids creating a DDS participant (which would add its own discovery
traffic to the capture) — pure tshark capture + HTTP push.

Port-mapping formulas (OMG interoperable defaults):
  PB=7400, DG=250, PG=2, d0=0, d1=10, d2=1, d3=11
  SPDP multicast meta:  PB + DG*D + d0         = 7400 + 250*D
  User-data multicast:  PB + DG*D + d2         = 7401 + 250*D
  Discovery unicast:    PB + DG*D + d1 + PG*P  = 7410 + 250*D + 2*P
  User-data unicast:    PB + DG*D + d3 + PG*P  = 7411 + 250*D + 2*P

  Given a port, domain = (port - PB) // DG  (if port falls in a valid slot).

Entity-ID classification (last byte = entity kind):
  0xC2 = builtin writer with key (SPDP, SEDP, participant-message) -> discovery
  0xC7 = builtin reader with key -> discovery
  0x02 = user-defined writer with key -> data
  0x03 = user-defined writer without key -> data

Requires: tshark and dumpcap (unprivileged on this VM via cap_net_raw on dumpcap).

Usage:
    python3 example/scripts/monitors/domain_traffic_monitor.py [--domains 200] [--interval 2]
    python3 example/scripts/monitors/domain_traffic_monitor.py --help

When launched by the mesh harness, its log is written to debug/logs/mesh/traffic_monitor.log.
Traffic samples are also appended to debug/logs/network_monitor/traffic_stats.jsonl.
"""

import argparse
import calendar
from collections import OrderedDict, deque
import json
import os
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional
from traffic_accounting import (FrameAccounting, TX_CLASSES, classify_packet,
                                empty_counters, tshark_fields)
from rtps_delivery import WireCapture, submessages

# ── RTPS port-mapping constants (OMG interoperable defaults) ──
PB = 7400   # port base
DG = 250    # domain-ID gain
PG = 2      # participant-ID gain
D0 = 0      # meta multicast offset
D1 = 10     # meta unicast offset
D2 = 1      # user multicast offset
D3 = 11     # user unicast offset

# ── RTPS entity-kind byte classification ──
DISCOVERY_ENTITY_KINDS = {0xc2, 0xc7, 0xc3, 0xc4}   # builtin writers/readers
DATA_ENTITY_KINDS = {0x02, 0x03, 0x04, 0x07}          # user-defined writers/readers
DISCOVERY_WRITER_ENTITY_KINDS = {0xc2, 0xc3}
RELIABILITY_SUBMESSAGE_IDS = {0x06, 0x07, 0x08, 0x12, 0x13}
DEFAULT_OUTPUT = (Path(__file__).resolve().parents[3] / "debug" / "logs"
                  / "network_monitor" / "traffic_stats.jsonl")
CAPTURE_BATCH_SECONDS = 1
CAPTURE_BATCH_PACKETS = 2048
CAPTURE_BATCH_BYTES = 2 * 1024 * 1024
CAPTURE_REPLAY_BYTES = 16 * 1024 * 1024
CAPTURE_RING_FILES = 32
CORRECTION_WINDOWS = 256


def port_to_domain(port: int) -> Optional[int]:
    """Derive the DDS domain ID from a UDP port, or None if it doesn't match
    the standard RTPS port mapping."""
    if port < PB:
        return None
    offset = port - PB
    domain = offset // DG
    remainder = offset % DG
    # Valid remainders: d0=0 (meta mcast), d2=1 (user mcast),
    # d1+2*P = 10,12,14,... (meta unicast), d3+2*P = 11,13,15,... (user unicast)
    if remainder == D0 or remainder == D2:
        return domain
    if remainder >= D1:
        # Could be meta-unicast (even >= 10) or user-unicast (odd >= 11)
        if remainder >= D1:
            return domain
    return None


def _field_values(value: str) -> List[str]:
    return [entry.strip() for entry in value.split(",") if entry.strip()]


def has_writer_entity(entity_ids: str, entity_kinds: set[int]) -> bool:
    """Return whether a frame contains a writer entity in entity_kinds."""
    for entity_id_hex in _field_values(entity_ids):
        try:
            kind_byte = int(entity_id_hex.replace(":", "").lower()[-2:], 16)
        except ValueError:
            continue
        if kind_byte in entity_kinds:
            return True
    return False


def interface_ip_addresses(interface: str) -> set[str]:
    """Return all local addresses so IPv4 and IPv6 frames have correct direction."""
    result = subprocess.run(["ip", "-j", "addr", "show", "dev", interface],
                            text=True, capture_output=True, timeout=3, check=True)
    return {entry["local"] for device in json.loads(result.stdout)
            for entry in device.get("addr_info", [])
            if entry["family"] in ("inet", "inet6")}


class TrafficAccumulator:
    """Accumulates packet counts/bytes per domain, per traffic class."""

    def __init__(self, interval_ms=1000, start_ms=None, settle_ms=2000):
        if interval_ms < 1 or settle_ms < 0:
            raise ValueError("Invalid capture window or settling period")
        self.lock = threading.Lock()
        self.interval_ms = interval_ms
        self.settle_ms = settle_ms
        self.next_window = start_ms // interval_ms * interval_ms if start_ms is not None else None
        self.first_window = self.next_window
        self.closed_before = self.next_window
        self.processed_through_ms = None
        self.finalized = OrderedDict()
        self.late_windows = {}
        self.windows = {}
        self.pending_fragments = {}
        self.gap_windows = set()
        self.gap_started = start_ms
        self.late_packets = 0
        self.invalid_windows = {}
        self.orphan_windows = {}
        self.tx_fragment_error_windows = set()
        self.capture_status = "starting"
        self.capture_error = None
        self.capture_restarts = 0
        self.capture_invalid_rows = 0
        self.capture_gap_at_ms = 0
        self.orphan_fragment_packets = 0
        self.orphan_fragment_bytes = 0
        self.capture_loss_summary = None

    def processed_through(self, timestamp_ms):
        """Only the capture worker may advance this, after decoding a producer fence."""
        with self.lock:
            if self.processed_through_ms is None or timestamp_ms > self.processed_through_ms:
                self.processed_through_ms = timestamp_ms

    def _late(self, window, count):
        self.late_packets += count
        if window not in self.finalized:
            # A record from before monitor startup has no published window.
            if self.first_window is not None and window >= self.first_window:
                raise RuntimeError(f"Late frame predates retained capture windows: {window}")
            return
        self.late_windows[window] = self.late_windows.get(window, 0) + count

    def set_capture_status(self, status, now_ms):
        with self.lock:
            if status == self.capture_status:
                return
            if status == "live":
                start = self.gap_started if self.gap_started is not None else now_ms
                first = int(start) // self.interval_ms * self.interval_ms
                self.gap_windows.update(range(first, int(now_ms) + 1, self.interval_ms))
                self.gap_started = None
            elif self.gap_started is None:
                self.gap_started = now_ms
            self.capture_status = status
            self.capture_gap_at_ms = now_ms

    def hold_fragment(self, key, timestamp_ms):
        with self.lock:
            self.pending_fragments[key] = min(self.pending_fragments.get(key, timestamp_ms),
                                              timestamp_ms)

    def release_fragment(self, key):
        with self.lock:
            self.pending_fragments.pop(key, None)

    def note_invalid_row(self, timestamp_ms):
        with self.lock:
            self.capture_invalid_rows += 1
            window = int(timestamp_ms) // self.interval_ms * self.interval_ms
            if self.closed_before is not None and window < self.closed_before:
                self._late(window, 1)
            else:
                self.invalid_windows[window] = self.invalid_windows.get(window, 0) + 1

    def note_orphans(self, frames, is_local_transmit):
        with self.lock:
            for timestamp, size, _ in frames:
                self.orphan_fragment_packets += 1
                self.orphan_fragment_bytes += size
                window = int(timestamp * 1000) // self.interval_ms * self.interval_ms
                if self.closed_before is not None and window < self.closed_before:
                    self._late(window, 1)
                else:
                    self.orphan_windows[window] = self.orphan_windows.get(window, 0) + 1
                    if is_local_transmit:
                        self.tx_fragment_error_windows.add(window)

    def add_packet(self, domain_id: int, frame_len: int, traffic_class: str,
                   is_local_transmit: bool, tx_class: str, packet_count: int = 1,
                   incomplete: bool = False, *, timestamp_ms, breakdown=None):
        with self.lock:
            window = int(timestamp_ms) // self.interval_ms * self.interval_ms
            if self.next_window is None or (self.closed_before is None and window < self.next_window):
                self.next_window = window
                self.first_window = window
            if self.closed_before is not None and window < self.closed_before:
                self._late(window, packet_count)
                return
            s = self.windows.setdefault(window, {}).setdefault(domain_id, empty_counters())
            s["total_packets"] += packet_count
            s["total_bytes"] += frame_len
            s[f"{traffic_class}_packets"] += packet_count
            s[f"{traffic_class}_bytes"] += frame_len
            if not is_local_transmit:
                s["rx_packets"] += packet_count
                s["rx_bytes"] += frame_len
            else:
                s["tx_packets"] += packet_count
                s["tx_bytes"] += frame_len
                s[f"{tx_class}_tx_packets"] += packet_count
                s[f"{tx_class}_tx_bytes"] += frame_len
                if tx_class in {"application", "infrastructure"}:
                    s["data_tx_packets"] += packet_count
                    s["data_tx_bytes"] += frame_len
                if breakdown is None:
                    s["unclassified_tx_bytes"] += frame_len
                else:
                    for field, amount in breakdown.items():
                        s[field] += amount
            if incomplete:
                if is_local_transmit:
                    self.tx_fragment_error_windows.add(window)
                s["incomplete_fragment_packets"] += packet_count
                s["incomplete_fragment_bytes"] += frame_len

    def drain(self) -> Dict[int, Dict[str, int]]:
        """Return all pending counts, for offline accounting checks."""
        with self.lock:
            snapshot = {}
            for domains in self.windows.values():
                for domain, counters in domains.items():
                    target = snapshot.setdefault(domain, empty_counters())
                    for field, value in counters.items():
                        target[field] += value
            self.windows.clear()
            return snapshot

    def drain_ready(self, now_ms):
        """Close capture-time windows only after decoding and reassembly settle."""
        with self.lock:
            if self.processed_through_ms is None:
                return []
            cutoff = min(now_ms - self.settle_ms, self.processed_through_ms - self.settle_ms,
                         *self.pending_fragments.values())
            result = []
            for start, count in self.late_windows.items():
                snapshot, original = self.finalized[start]
                reported = max(now_ms, original["reported_at_ms"])
                metadata = dict(
                    original, capture_timing_valid=False, late_capture_packets=self.late_packets,
                    late_capture_packets_interval=original["late_capture_packets_interval"] + count,
                    reported_at_ms=reported, finalization_delay_ms=reported - original["capture_timestamp"])
                self.finalized[start] = snapshot, metadata
                result.append((snapshot, metadata))
            self.late_windows.clear()
            while self.next_window is not None and self.next_window + self.interval_ms <= cutoff:
                start, end = self.next_window, self.next_window + self.interval_ms
                gap = start in self.gap_windows or (
                    self.gap_started is not None and end > self.gap_started)
                result.append((self.windows.pop(start, {}), {
                    "schema_version": 4, "capture_timestamp": end,
                    "capture_window_start_ms": start, "interval_ms": self.interval_ms,
                    "reported_at_ms": now_ms, "finalization_delay_ms": now_ms - end,
                    "timestamp_basis": "capture", "capture_timing_valid": True,
                    "capture_processed_through_ms": self.processed_through_ms,
                    # The single dumpcap handle supplies loss statistics only at exit.
                    # Never assign its lifetime count (including zero) to a live window.
                    "kernel_drop_count": None, "capture_loss_status": "unknown",
                    "capture_status": self.capture_status, "capture_gap": gap,
                    "capture_restarts": self.capture_restarts,
                    "capture_invalid_rows": self.capture_invalid_rows,
                    "capture_invalid_rows_interval": self.invalid_windows.pop(start, 0),
                    "late_capture_packets": self.late_packets,
                    "late_capture_packets_interval": 0,
                    "orphan_fragment_packets": self.orphan_fragment_packets,
                    "orphan_fragment_packets_interval": self.orphan_windows.pop(start, 0),
                    "orphan_fragment_bytes": self.orphan_fragment_bytes,
                    "tx_fragment_error": start in self.tx_fragment_error_windows,
                }))
                self.tx_fragment_error_windows.discard(start)
                self.finalized[start] = result[-1]
                if len(self.finalized) > CORRECTION_WINDOWS:
                    self.finalized.popitem(last=False)
                self.gap_windows.discard(start)
                self.next_window = end
                self.closed_before = end
            return result


def build_port_filter(domain_ids: List[int], max_participants: int = 32) -> str:
    """Capture domain port ranges and noninitial fragments for reassembly."""
    if not domain_ids or any(not 0 <= domain <= 232 for domain in domain_ids):
        raise ValueError("DDS domain IDs must be between 0 and 232")
    clauses = " or ".join(
        f"portrange {PB + DG * domain}-{min(65535, PB + DG * domain + DG - 1)}"
        for domain in domain_ids)
    return (f"(ip proto 17 and ((udp and ({clauses})) or (ip[6:2] & 0x1fff != 0)))"
            f" or (ip6 and ((udp and ({clauses})) or ip6[6] == 44))")


def _pcap_format(header):
    fmt = {b"\xd4\xc3\xb2\xa1": ("<", 1000), b"\x4d\x3c\xb2\xa1": ("<", 1000000),
           b"\xa1\xb2\xc3\xd4": (">", 1000), b"\xa1\xb2\x3c\x4d": (">", 1000000)}.get(header[:4])
    if len(header) != 24 or fmt is None or struct.unpack_from(fmt[0] + "HH", header, 4) != (2, 4):
        raise ValueError("Unsupported dumpcap PCAP header")
    return fmt


class CaptureBatches:
    """Replay only unfinished reassembly state into finite decoder sessions."""

    def __init__(self, header, accounting):
        self.header = header
        self.endian, self.ticks_per_ms = _pcap_format(header)
        self.accounting = accounting
        self.ip_fragments = {}
        self.discovery_fragments = {}

    def prune(self, now):
        self.ip_fragments = {key: records for key, records in self.ip_fragments.items()
                             if key in self.accounting.fragments}
        self.discovery_fragments = {
            key: group for key, group in self.discovery_fragments.items()
            if now - group["at"] <= 60}

    def replay(self):
        records = dict(record for group in self.ip_fragments.values() for record in group)
        for group in self.discovery_fragments.values():
            records.update(group["records"])
        if sum(len(record) for record in records.values()) > CAPTURE_REPLAY_BYTES:
            raise RuntimeError("Unfinished capture fragments exceed the replay memory limit")
        return sorted(records.items())

    def decode(self, records):
        prefix = self.replay()
        result = subprocess.run(
            ["tshark", "-r", "-", "-o", "rtps.enable_rtps_reassembly:TRUE"] +
            tshark_fields() + ["-e", "frame.number"],
            input=self.header + b"".join(record for _, record in prefix + records),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5, check=False)
        if result.returncode != 0:
            raise RuntimeError(
                f"tshark batch failed (status {result.returncode}): "
                f"{result.stderr[-4000:].decode('utf-8', errors='replace')}")
        lines = result.stdout.splitlines()
        if len(lines) != len(prefix) + len(records):
            raise RuntimeError("tshark batch did not decode every captured frame")
        for number, line in enumerate(lines, 1):
            fields, ordinal = line.rsplit(b"|", 1)
            if int(ordinal.strip(b'"')) != number:
                raise RuntimeError("tshark batch returned unexpected frame ordering")
            if number <= len(prefix):
                continue
            record = records[number - len(prefix) - 1]
            try:
                row = self.accounting.process(fields.decode("utf-8"))
            except ValueError as exc:
                sec, ticks = struct.unpack_from(self.endian + "II", record[1])
                self.accounting.accumulator.note_invalid_row(sec * 1000 + ticks // self.ticks_per_ms)
                print(f"[traffic-monitor] invalid capture row: {exc}", file=sys.stderr)
                continue
            if not row:
                continue
            datagram = [record]
            if row["ip.flags.mf"] == "1" or int(row["ip.frag_offset"] or 0) > 0:
                key = (row["ip.src"], row["ip.dst"], row["ip.id"])
                datagram = self.ip_fragments.setdefault(key, [])
                datagram.append(record)
                if key not in self.accounting.fragments:
                    del self.ip_fragments[key]
            if not row["rtps.guidPrefix.src"] or not row["udp.payload"]:
                continue
            domain = (int(row["udp.dstport"]) - PB) // DG
            for item in submessages(bytes.fromhex(row["udp.payload"].replace(":", ""))):
                if "first" not in item or int(item["writer_guid"][-2:], 16) not in (0xc2, 0xc3):
                    continue
                key = (domain, row["ip.src"], row["ip.dst"], item["writer_guid"], item["sequence"])
                group = self.discovery_fragments.setdefault(key, {
                    "at": float(row["frame.time_epoch"]), "parts": set(), "records": {},
                    "size": item["sample_size"], "fragment_size": item["fragment_size"]})
                if (group["size"], group["fragment_size"]) != (item["sample_size"], item["fragment_size"]):
                    raise ValueError("Inconsistent discovery DATA_FRAG dimensions")
                group["records"].update(datagram)
                group["parts"].update(range(item["first"], item["first"] + item["count"]))
                total = (group["size"] + group["fragment_size"] - 1) // group["fragment_size"]
                if len(group["parts"]) == total:
                    del self.discovery_fragments[key]
        self.replay()

    def fence(self, timestamp_ms):
        # Never expire fragments using decoder wall time: an already captured
        # continuation may still be waiting behind a slow decoder.
        self.accounting.expire(timestamp_ms / 1000)
        self.prune(timestamp_ms / 1000)
        self.accounting.accumulator.processed_through(timestamp_ms)


class CaptureRing:
    """A new dumpcap file is a producer-side fence, even on an idle interface."""

    def __init__(self, directory, accounting):
        self.directory = directory
        self.accounting = accounting
        self.current = None
        self.decoder = None
        self.sequence = 0

    def opened(self, path):
        match = re.fullmatch(r"capture_\d+_(\d{14})\.pcap", path.name)
        if path.parent != self.directory or not match:
            raise RuntimeError(f"Unexpected dumpcap rotation path: {path}")
        opened_ms = calendar.timegm(time.strptime(match[1], "%Y%m%d%H%M%S")) * 1000
        if self.current is not None:
            # Missing file (ring overrun), truncated file, and decoder failures
            # are fatal: none can safely be converted to an empty interval.
            with self.current.open("rb") as stream:
                self._decode_closed(stream)
            self.current.unlink(missing_ok=True)
            self.decoder.fence(opened_ms)
        self.current = path

    def _decode_closed(self, stream):
        header = stream.read(24)
        endian, _ = _pcap_format(header)
        if self.decoder is None:
            self.decoder = CaptureBatches(header, self.accounting)
        elif self.decoder.header != header:
            raise ValueError("Changed dumpcap PCAP header")
        packets, packet_bytes = [], 0
        while record := stream.read(16):
            if len(record) != 16:
                raise ValueError("Truncated PCAP record header")
            size = struct.unpack_from(endian + "I", record, 8)[0]
            if size > 262144:
                raise ValueError("Captured frame exceeds PCAP memory limit")
            data = stream.read(size)
            if len(data) != size:
                raise ValueError("Truncated PCAP frame")
            packets.append((self.sequence, record + data))
            self.sequence += 1
            packet_bytes += 16 + size
            if len(packets) >= CAPTURE_BATCH_PACKETS or packet_bytes >= CAPTURE_BATCH_BYTES:
                self.decoder.decode(packets)
                packets, packet_bytes = [], 0
        if packets:
            self.decoder.decode(packets)


def _dumpcap_loss_summary(diagnostics):
    """dumpcap reports these counts for its capture handle, not for individual windows."""
    if "Can't get packet-drop statistics" in diagnostics:
        return None
    match = re.search(
        r"Packets received/dropped on interface .+?: (\d+)/(\d+) "
        r"\(pcap:(\d+)/dumpcap:(\d+)/flushed:(\d+)/ps_ifdrop:(\d+)\)", diagnostics)
    if not match:
        return None
    received, total, kernel, internal, flushed, interface = map(int, match.groups())
    if total != kernel + internal + flushed:
        return None
    return {"scope": "capture_session", "source": "dumpcap", "received": received,
            "kernel_drop_count": kernel, "dumpcap_drops": internal,
            "flushed": flushed, "interface_drops": interface}


def _start_tshark_live(interface: str, bpf_filter: str, accumulator: TrafficAccumulator,
                       stop_event: threading.Event, local_ips: set[str],
                       domain_ids: List[int], topic_cache: Path, ready_file: Optional[Path],
                       wire_capture=None, capture_root=None):
    """One capture handle, bounded raw storage and finite decoder sessions."""
    accounting = FrameAccounting(domain_ids, local_ips, accumulator, topic_cache, wire_capture)
    owner = tempfile.TemporaryDirectory(prefix="act-capture-", dir=capture_root)
    directory = Path(owner.name).resolve()
    ring = CaptureRing(directory, accounting)
    command = ["dumpcap", "-i", interface, "-P", "-q", "-f", bpf_filter,
               "-b", f"interval:{CAPTURE_BATCH_SECONDS}", "-b", "filesize:2048",
               "-b", f"files:{CAPTURE_RING_FILES}", "-w", str(directory / "capture.pcap")]
    diagnostics = deque(maxlen=32)
    pending = b""
    try:
        capture = subprocess.Popen(command, stderr=subprocess.PIPE, bufsize=0,
                                   env=dict(os.environ, TZ="UTC", LC_ALL="C"))
        try:
            while not stop_event.is_set():
                readable, _, _ = select.select([capture.stderr], [], [], 0.1)
                if not readable:
                    continue
                chunk = os.read(capture.stderr.fileno(), 16384)
                if not chunk:
                    if stop_event.is_set():
                        break
                    raise RuntimeError(f"dumpcap exited unexpectedly (status {capture.poll()}): "
                                       + "\n".join(diagnostics)[-4000:])
                lines = (pending + chunk).split(b"\n")
                pending = lines.pop()
                if len(pending) > 16384:
                    raise ValueError("Oversize dumpcap diagnostic")
                for raw in lines:
                    line = os.fsdecode(raw)
                    if line.startswith("File: "):
                        ring.opened(Path(line[6:]))
                        if accumulator.capture_status != "live":
                            accumulator.set_capture_status("live", int(time.time() * 1000))
                            if ready_file:
                                ready_file.write_text("ready\n")
                    else:
                        diagnostics.append(line)
        finally:
            if capture.poll() is None:
                capture.terminate()
            try:
                _, tail = capture.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                capture.kill()
                _, tail = capture.communicate()
            diagnostic = "\n".join(diagnostics) + "\n" + os.fsdecode(pending + tail)
            accumulator.capture_loss_summary = _dumpcap_loss_summary(diagnostic)
            print("[traffic-monitor] capture_session_loss=" +
                  json.dumps(accumulator.capture_loss_summary), flush=True)
    finally:
        owner.cleanup()
        accounting.save_topics()


def _post_stats(url: str, payload) -> bool:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                headers={"Content-Type": "application/json"},
                                method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status == 204:
                return True
            print(f"[traffic-monitor] POST {url}: unexpected HTTP {resp.status}", file=sys.stderr)
    except urllib.error.HTTPError as error:
        print(f"[traffic-monitor] POST {url}: HTTP {error.code}: "
              f"{error.read(256).decode(errors='replace')}", file=sys.stderr)
    except OSError as error:
        print(f"[traffic-monitor] POST {url}: {error}", file=sys.stderr)
    return False


class PendingTraffic:
    """Retry immutable capture windows in capture order after a failed POST."""

    def __init__(self, domain_count):
        self.capacity = 8 * domain_count
        self.rows = []

    def publish(self, url, batch):
        self.rows.extend(batch)
        if not self.rows:
            return True
        if _post_stats(url, self.rows):
            self.rows.clear()
            return True
        overflow = len(self.rows) - self.capacity
        if overflow > 0:
            print(f"[traffic-monitor] resend buffer full: {overflow} unacknowledged "
                  f"windows expired through {self.rows[overflow - 1]['capture_timestamp']} ms",
                  file=sys.stderr)
            del self.rows[:overflow]
        return False


EMANE_MAC_COUNTERS = {
    "numDownstreamBytesUnicastTx0": "mac_tx_unicast_bytes",
    "numDownstreamBytesBroadcastTx0": "mac_tx_broadcast_bytes",
    "numDownstreamPacketsUnicastTx0": "mac_tx_unicast_packets",
    "numDownstreamPacketsBroadcastTx0": "mac_tx_broadcast_packets",
    "numDownstreamPacketsUnicastDrop0": "mac_tx_unicast_drops",
    "numDownstreamPacketsBroadcastDrop0": "mac_tx_broadcast_drops",
    "numUpstreamBytesUnicastRx0": "mac_rx_unicast_bytes",
    "numUpstreamBytesBroadcastRx0": "mac_rx_broadcast_bytes",
    "numUpstreamPacketsUnicastRx0": "mac_rx_unicast_packets",
    "numUpstreamPacketsBroadcastRx0": "mac_rx_broadcast_packets",
    "numUpstreamPacketsUnicastDrop0": "mac_rx_unicast_drops",
    "numUpstreamPacketsBroadcastDrop0": "mac_rx_broadcast_drops",
}


def read_emane_mac_counters(nem_id: int) -> Optional[Dict[str, int]]:
    """Query the local control port, without starting an emanesh process per window."""
    from emane.shell import remotecontrolportapi_pb2 as api
    from google.protobuf.message import DecodeError

    def query(sock, stream, request):
        body = request.SerializeToString()
        sock.sendall(struct.pack("!I", len(body)) + body)
        header = stream.read(4)
        if len(header) != 4:
            raise ValueError("truncated EMANE response header")
        length, = struct.unpack("!I", header)
        if not 0 < length <= 1024 * 1024:
            raise ValueError("invalid EMANE response length")
        body = stream.read(length)
        response = api.Response.FromString(body)
        if (len(body) != length or not response.IsInitialized() or
                response.reference != request.sequence or response.type != api.Response.TYPE_RESPONSE_QUERY
                or response.query.type != request.query.type):
            raise ValueError("unexpected EMANE control-port response")
        return response.query

    try:
        with socket.create_connection(("127.0.0.1", 47000), timeout=3) as sock, sock.makefile("rb") as stream:
            req = api.Request(sequence=1, type=api.Request.TYPE_REQUEST_QUERY)
            req.query.type = api.TYPE_QUERY_MANIFEST
            manifest = query(sock, stream, req).manifest
            mac, = [c.buildId for nem in manifest.nems if nem.id == nem_id for c in nem.components
                    if c.type == api.Response.Query.Manifest.NEM.Component.TYPE_COMPONENT_MAC]
            req.sequence = 2
            req.query.type = api.TYPE_QUERY_STATISTIC
            req.query.statistic.buildId = mac
            req.query.statistic.names.extend(EMANE_MAC_COUNTERS)
            stats = query(sock, stream, req).statistic
            if stats.buildId != mac:
                raise ValueError("EMANE statistic response belongs to a different layer")
            values = {e.name: e.value.u64Value for e in stats.elements
                      if e.value.type == api.Any.TYPE_ANY_UINT64 and e.value.HasField("u64Value")}
            return {field: values[name] for name, field in EMANE_MAC_COUNTERS.items()}
    except (OSError, ValueError, DecodeError, KeyError) as error:
        print(f"[traffic-monitor] EMANE NEM {nem_id} MAC query: {error}", file=sys.stderr)
        return None


def counter_delta(current: Dict[str, int], previous: Dict[str, int]) -> Dict[str, int]:
    """A reset invalidates the interval, not just the individual counter."""
    if any(value < previous[name] for name, value in current.items()):
        raise ValueError("EMANE counters reset; rebaseline required")
    return {name: value - previous[name] for name, value in current.items()}


class EmaneSampler:
    def __init__(self, nem_id, observer):
        self.nem_id = nem_id
        self.observer = observer
        self.previous = None
        self.previous_at = None

    def poll(self):
        start = time.monotonic()
        current = read_emane_mac_counters(self.nem_id)
        end = time.monotonic()
        sampled_at = (start + end) / 2
        if current is None:
            print("[traffic-monitor] EMANE read failed; rebaselining", file=sys.stderr)
            self.previous = self.previous_at = None
            return None
        result = None
        if self.previous is not None:
            try:
                delta = counter_delta(current, self.previous)
            except ValueError as exc:
                print(f"[traffic-monitor] {exc}", file=sys.stderr)
            else:
                result = {
                    "observer": self.observer, "nem_id": self.nem_id,
                    "capture_timestamp": round((time.time() - (end - start) / 2) * 1000),
                    "interval_ms": (sampled_at - self.previous_at) * 1000,
                    "measurement_layer": "emane_mac",
                    **delta,
                }
        self.previous, self.previous_at = current, sampled_at
        return result


def main():
    parser = argparse.ArgumentParser(
        description="DDS domain traffic monitor — captures RTPS on loopback, "
                    "POSTs stats to the mesh dashboard bridge.")
    parser.add_argument("--domains", default="200",
                        help="Comma-separated domain IDs to monitor (default: 200, WAN)")
    parser.add_argument("--dashboard-url", default="http://localhost:8080",
                        help="Base URL of the mesh dashboard bridge (default: http://localhost:8080)")
    parser.add_argument("--interval", type=float, default=0.1,
                        help="Stats publish interval in seconds (default: 0.1)")
    parser.add_argument("--interface", default="lo",
                        help="Network interface to capture on (default: lo)")
    parser.add_argument("--observer", default=None,
                        help="Observer name for published samples (default: hostname)")
    parser.add_argument("--emane-nem-id", type=int,
                        help="Poll this local EMANE NEM's RF Pipe MAC counters")
    parser.add_argument("--max-participants", type=int, default=32,
                        help="Deprecated compatibility option; captures the full domain port range")
    parser.add_argument("--topic-cache", type=Path, help="Local persistent SEDP topic cache")
    parser.add_argument("--wan-nodes", default=os.environ.get("WAN_DELIVERY_NODES", ""),
                        help="Comma-separated Node=IP mappings (IPv4 or IPv6) for wire delivery")
    parser.add_argument("--ready-file", type=Path, help="Write after tshark confirms capture startup")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help=f"JSONL traffic output (default: {DEFAULT_OUTPUT})")
    args = parser.parse_args()
    if args.interval <= 0:
        parser.error("--interval must be positive")

    domain_ids = [int(d.strip()) for d in args.domains.split(",")]
    observer = args.observer or os.uname().nodename
    run_id = os.environ.get("ACT_RUN_ID")
    pending = PendingTraffic(len(domain_ids))
    dashboard_url = args.dashboard_url.rstrip("/")
    post_url = dashboard_url + "/api/traffic_stats"
    emane_post_url = dashboard_url + "/api/emane_stats"
    args.output.parent.mkdir(parents=True, exist_ok=True)

    print(f"[traffic-monitor] Monitoring domains {domain_ids} on {args.interface}")
    print(f"[traffic-monitor] POSTing to {post_url}, interval {args.interval}s")

    # Compute port range for display
    for d in domain_ids:
        base = PB + DG * d
        print(f"  domain {d}: ports {base}..{min(65535, base + DG - 1)}")

    # ── Set up tshark capture thread ──
    accumulator = TrafficAccumulator(
        interval_ms=max(1, round(args.interval * 1000)), start_ms=int(time.time() * 1000))
    stop_event = threading.Event()
    bpf_filter = build_port_filter(domain_ids, args.max_participants)
    local_ips = interface_ip_addresses(args.interface)
    if not local_ips:
        raise RuntimeError(f"No IP address found on {args.interface}; cannot identify TX")
    print(f"[traffic-monitor] BPF: {bpf_filter[:120]}...")
    wire_capture = None
    if args.wan_nodes:
        nodes = {}
        for entry in args.wan_nodes.split(","):
            node, address = entry.split("=", 1)
            if address in nodes:
                raise ValueError(f"Duplicate WAN address: {address}")
            nodes[address] = node
        run_id = os.environ.get("ACT_RUN_ID") or args.output.with_name("run_id").read_text().strip()
        wire_capture = WireCapture(
            args.output.with_name("wan_events.jsonl"), observer, run_id, nodes, local_ips)

    def capture():
        try:
            _start_tshark_live(
                args.interface, bpf_filter, accumulator, stop_event, local_ips,
                domain_ids, args.topic_cache or Path("/tmp") /
                ("act-traffic-topics-" + re.sub(r"[^A-Za-z0-9_-]", "_", observer) + ".json"),
                args.ready_file, wire_capture)
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
            accumulator.capture_error = str(exc)
            accumulator.set_capture_status("failed", int(time.time() * 1000))
            print(f"[traffic-monitor] capture failed: {exc}", file=sys.stderr)
            stop_event.set()

    capture_thread = threading.Thread(
        target=capture,
        daemon=True, name="tshark-capture")
    capture_thread.start()

    # ── Graceful shutdown ──
    def _shutdown(signum, frame):
        print(f"\n[traffic-monitor] Caught signal {signum}, shutting down...")
        stop_event.set()
    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    # ── Periodic POST loop ──
    emane_sampler = EmaneSampler(args.emane_nem_id, observer)
    if args.emane_nem_id is not None:
        emane_sampler.poll()
    print("[traffic-monitor] Running (no DDS participant — pure tshark + HTTP). Ctrl+C to stop.")
    try:
        output = args.output.open("a", encoding="utf-8")
        while not stop_event.is_set():
            stop_event.wait(args.interval)
            now_ms = int(time.time() * 1000)

            # Build a batch of samples (one per monitored domain)
            batch = []
            for snapshot, metadata in accumulator.drain_ready(now_ms):
                for d in domain_ids:
                    batch.append({
                        **metadata,
                        "domain_id": d,
                        "observer": observer,
                        **({"run_id": run_id} if run_id else {}),
                        "wire_delivery_enabled": wire_capture is not None,
                        "wire_incomplete_fragments": wire_capture.incomplete_fragments if wire_capture else 0,
                        "wire_unknown_destinations": wire_capture.unknown_destinations if wire_capture else 0,
                        **snapshot.get(d, empty_counters()),
                    })

            posted = pending.publish(post_url, batch)
            emane_sample = None
            if args.emane_nem_id is not None:
                emane_sample = emane_sampler.poll()
                if emane_sample is not None:
                    if not _post_stats(emane_post_url, emane_sample):
                        print("  [warn] EMANE stats POST failed (bridge not ready?)")
            output.write(json.dumps({
                "capture_interface": args.interface,
                "dashboard_posted": posted,
                "pending_traffic_windows": len(pending.rows),
                "samples": batch,
                "emane_mac_tx": emane_sample,
            }, separators=(",", ":")) + "\n")
            output.flush()
            if not posted:
                print("  [warn] POST failed (bridge not ready?)")

    except KeyboardInterrupt:
        pass
    finally:
        if "output" in locals():
            output.close()
        stop_event.set()
        capture_thread.join()
        if wire_capture and not capture_thread.is_alive():
            wire_capture.close()
        print("[traffic-monitor] Done.")
    if accumulator.capture_error:
        raise RuntimeError(accumulator.capture_error)


if __name__ == "__main__":
    main()
