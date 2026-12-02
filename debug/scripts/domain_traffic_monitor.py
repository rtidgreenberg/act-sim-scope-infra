#!/usr/bin/env python3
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
    python3 debug/scripts/domain_traffic_monitor.py [--domains 200] [--interval 2]
    python3 debug/scripts/domain_traffic_monitor.py --help

When launched by the mesh harness, its log is written to debug/logs/mesh/traffic_monitor.log.
Traffic samples are also appended to debug/logs/network_monitor/traffic_stats.jsonl.
"""

import argparse
import json
import os
import re
import select
import signal
import struct
import subprocess
import sys
import threading
import time
import tempfile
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
DEFAULT_OUTPUT = (Path(__file__).resolve().parents[2] / "debug" / "logs"
                  / "network_monitor" / "traffic_stats.jsonl")
CAPTURE_BATCH_SECONDS = 1
CAPTURE_BATCH_PACKETS = 2048
CAPTURE_BATCH_BYTES = 2 * 1024 * 1024
CAPTURE_REPLAY_BYTES = 16 * 1024 * 1024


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
        self.closed_before = self.next_window
        self.windows = {}
        self.pending_fragments = {}
        self.gap_windows = set()
        self.gap_started = start_ms
        self.late_packets = 0
        self.previous_late_packets = 0
        self.invalid_windows = {}
        self.unassigned_invalid_rows = 0
        self.previous_unassigned_invalid_rows = 0
        self.previous_orphan_packets = 0
        self.capture_status = "starting"
        self.capture_error = None
        self.capture_restarts = 0
        self.capture_invalid_rows = 0
        self.capture_gap_at_ms = 0
        self.orphan_fragment_packets = 0
        self.orphan_fragment_bytes = 0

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
            self.pending_fragments.setdefault(key, timestamp_ms)

    def release_fragment(self, key):
        with self.lock:
            self.pending_fragments.pop(key, None)

    def note_invalid_row(self, timestamp_ms=None):
        with self.lock:
            self.capture_invalid_rows += 1
            if timestamp_ms is None:
                self.unassigned_invalid_rows += 1
                return
            window = int(timestamp_ms) // self.interval_ms * self.interval_ms
            if self.closed_before is not None and window < self.closed_before:
                self.late_packets += 1
            else:
                self.invalid_windows[window] = self.invalid_windows.get(window, 0) + 1

    def add_packet(self, domain_id: int, frame_len: int, traffic_class: str,
                   is_local_transmit: bool, tx_class: str, packet_count: int = 1,
                   incomplete: bool = False, *, timestamp_ms, breakdown=None):
        with self.lock:
            window = int(timestamp_ms) // self.interval_ms * self.interval_ms
            if self.next_window is None or (self.closed_before is None and window < self.next_window):
                self.next_window = window
            if self.closed_before is not None and window < self.closed_before:
                self.late_packets += packet_count
                print(f"[traffic-monitor] late frame for closed capture window {window}",
                      file=sys.stderr)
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
            cutoff = min([now_ms - self.settle_ms, *self.pending_fragments.values()])
            late = self.late_packets - self.previous_late_packets
            invalid = self.unassigned_invalid_rows - self.previous_unassigned_invalid_rows
            orphans = self.orphan_fragment_packets - self.previous_orphan_packets
            result = []
            while self.next_window is not None and self.next_window + self.interval_ms <= cutoff:
                start, end = self.next_window, self.next_window + self.interval_ms
                gap = start in self.gap_windows or (
                    self.gap_started is not None and end > self.gap_started)
                result.append((self.windows.pop(start, {}), {
                    "schema_version": 4, "capture_timestamp": end,
                    "capture_window_start_ms": start, "interval_ms": self.interval_ms,
                    "reported_at_ms": now_ms, "finalization_delay_ms": now_ms - end,
                    "timestamp_basis": "capture", "capture_timing_valid": late == 0,
                    "capture_status": self.capture_status, "capture_gap": gap,
                    "capture_restarts": self.capture_restarts,
                    "capture_invalid_rows": self.capture_invalid_rows,
                    "capture_invalid_rows_interval": invalid + self.invalid_windows.pop(start, 0),
                    "late_capture_packets": self.late_packets,
                    "late_capture_packets_interval": late,
                    "orphan_fragment_packets": self.orphan_fragment_packets,
                    "orphan_fragment_packets_interval": orphans,
                    "orphan_fragment_bytes": self.orphan_fragment_bytes,
                }))
                self.gap_windows.discard(start)
                self.next_window = end
                self.closed_before = end
            if result:
                self.previous_late_packets = self.late_packets
                self.previous_unassigned_invalid_rows = self.unassigned_invalid_rows
                self.previous_orphan_packets = self.orphan_fragment_packets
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


class CaptureBatches:
    """Replay only unfinished reassembly state into finite decoder sessions."""

    def __init__(self, header, accounting):
        self.header = header
        self.accounting = accounting
        self.ip_fragments = {}
        self.discovery_fragments = {}

    def prune(self):
        self.ip_fragments = {key: records for key, records in self.ip_fragments.items()
                             if key in self.accounting.fragments}
        now = time.time()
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
        self.accounting.expire(time.time())
        self.prune()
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
                try:
                    timestamp_ms = int(float(fields.split(b"|", 1)[0].strip(b'"')) * 1000)
                except (ValueError, OverflowError):
                    timestamp_ms = None
                self.accounting.accumulator.note_invalid_row(timestamp_ms)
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
        self.prune()
        self.replay()


def _start_tshark_live(interface: str, bpf_filter: str, accumulator: TrafficAccumulator,
                       stop_event: threading.Event, local_ips: set[str],
                       domain_ids: List[int], topic_cache: Path, ready_file: Optional[Path],
                       wire_capture=None):
    """Keep capture continuous while bounding each decoder's packet history."""
    capture_cmd = ["dumpcap", "-i", interface, "-P", "-q", "-f", bpf_filter, "-w", "-"]
    accounting = FrameAccounting(domain_ids, local_ips, accumulator, topic_cache, wire_capture)
    with tempfile.TemporaryFile(mode="w+t", dir="/tmp") as errors:
        capture = subprocess.Popen(capture_cmd, stdout=subprocess.PIPE,
                                   stderr=errors, bufsize=0)
        try:
            pending = bytearray()
            decoder = None
            endian = None
            packets, packet_bytes, sequence = [], 0, 0
            batch_started = time.monotonic()
            while not stop_event.is_set():
                diagnostic = os.pread(errors.fileno(), 16384, 0).decode("utf-8", errors="replace")
                if decoder and "Capturing on" in diagnostic:
                    accumulator.set_capture_status("live", int(time.time() * 1000))
                    if ready_file and not ready_file.exists():
                        ready_file.write_text("ready\n")
                accounting.expire(time.time())
                readable, _, _ = select.select([capture.stdout], [], [], 0.1)
                if readable:
                    chunk = os.read(capture.stdout.fileno(), 65536)
                    if not chunk:
                        if stop_event.is_set():
                            break
                        errors.seek(0)
                        raise RuntimeError(
                            f"dumpcap exited unexpectedly (status {capture.poll()}): "
                            f"{errors.read()[-4000:]}")
                    pending.extend(chunk)
                elif capture.poll() is not None:
                    raise RuntimeError(f"dumpcap exited unexpectedly (status {capture.returncode})")
                if decoder is None and len(pending) >= 24:
                    header = bytes(pending[:24])
                    endian = {b"\xd4\xc3\xb2\xa1": "<", b"\x4d\x3c\xb2\xa1": "<",
                              b"\xa1\xb2\xc3\xd4": ">", b"\xa1\xb2\x3c\x4d": ">"}.get(header[:4])
                    if endian is None or struct.unpack_from(endian + "HH", header, 4) != (2, 4):
                        raise ValueError("Unsupported dumpcap PCAP header")
                    decoder = CaptureBatches(header, accounting)
                    del pending[:24]
                while decoder and len(pending) >= 16:
                    size = struct.unpack_from(endian + "I", pending, 8)[0]
                    if size > 262144:
                        raise ValueError("Captured frame exceeds PCAP memory limit")
                    if len(pending) < 16 + size:
                        break
                    packets.append((sequence, bytes(pending[:16 + size])))
                    sequence += 1
                    packet_bytes += 16 + size
                    del pending[:16 + size]
                    if len(packets) >= CAPTURE_BATCH_PACKETS or packet_bytes >= CAPTURE_BATCH_BYTES:
                        decoder.decode(packets)
                        packets, packet_bytes = [], 0
                        batch_started = time.monotonic()
                if packets and time.monotonic() - batch_started >= CAPTURE_BATCH_SECONDS:
                    decoder.decode(packets)
                    packets, packet_bytes = [], 0
                    batch_started = time.monotonic()
        finally:
            if capture.poll() is None:
                capture.terminate()
            try:
                capture.wait(timeout=3)
            except subprocess.TimeoutExpired:
                capture.kill()
                capture.wait()
            capture.stdout.close()
            accounting.save_topics()


def _post_stats(url: str, payload: List[dict]) -> bool:
    """POST a JSON array of stats samples to the bridge. Returns True on success."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                headers={"Content-Type": "application/json"},
                                method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 204
    except Exception:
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
    """Read cumulative RF Pipe MAC transmit counters from the local EMANE daemon."""
    try:
        result = subprocess.run(
            ["emanesh", "localhost", f"get stat {nem_id} mac"],
            text=True, capture_output=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError):
        return None

    counters = {}
    for emane_name, output_name in EMANE_MAC_COUNTERS.items():
        match = re.search(rf"\b{re.escape(emane_name)}\s*=\s*(\d+)", result.stdout)
        if match is None:
            return None
        counters[output_name] = int(match.group(1))
    return counters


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
                        "kernel_drop_count": None,
                        "wire_delivery_enabled": wire_capture is not None,
                        "wire_incomplete_fragments": wire_capture.incomplete_fragments if wire_capture else 0,
                        "wire_unknown_destinations": wire_capture.unknown_destinations if wire_capture else 0,
                        **snapshot.get(d, empty_counters()),
                    })

            posted = _post_stats(post_url, batch)
            emane_sample = None
            if args.emane_nem_id is not None:
                emane_sample = emane_sampler.poll()
                if emane_sample is not None:
                    if not _post_stats(emane_post_url, emane_sample):
                        print("  [warn] EMANE stats POST failed (bridge not ready?)")
            output.write(json.dumps({
                "capture_interface": args.interface,
                "dashboard_posted": posted,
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
