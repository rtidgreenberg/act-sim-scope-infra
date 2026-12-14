# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Layer-specific, interval-normalized traffic aggregates."""

import math
import time


TRAFFIC_PREFIXES = (
    "discovery", "data", "reliability", "mixed", "unknown",
    "application_tx", "infrastructure_tx", "discovery_tx", "reliability_tx",
    "mixed_tx", "unknown_tx", "data_tx", "tx", "rx", "total", "incomplete_fragment",
)
MAC_PREFIXES = tuple(f"mac_{direction}_{kind}" for direction in ("tx", "rx")
                     for kind in ("unicast", "broadcast"))
BREAKDOWN_FIELDS = ("discovery_payload_tx_bytes", "overhead_tx_bytes",
                    "application_payload_tx_bytes", "unclassified_tx_bytes")
CHART_FIELDS = (
    "domain_id", "scope", "measurement_layer", "run_id", "schema_version", "timestamp_basis",
    "capture_timestamp", "capture_window_start_ms", "reported_at_ms", "interval_ms",
    "aggregated_at_ms", "fresh_until_ms", "stale", "windows_aligned", "complete",
    "capture_complete", "tx_capture_complete", "capture_timing_valid", "capture_restarts", "classification_complete",
    "observer_count", "expected_observer_count", "kernel_drop_count", "capture_loss_status",
    *(f"{field}_per_second" for field in ("tx_bytes", *BREAKDOWN_FIELDS)),
)


def chart_record(record):
    valid = (record["complete"] and record.get("tx_capture_complete", record["capture_complete"])
             and record.get("capture_timing_valid", True) and not record["stale"])
    return {key: None if key.endswith("_per_second") and not valid else record[key]
            for key in CHART_FIELDS if key in record or (not valid and key.endswith("_per_second"))}


def counter_fields(mac=False):
    return tuple(f"{prefix}_{unit}" for prefix in (MAC_PREFIXES if mac else TRAFFIC_PREFIXES)
                 for unit in (("bytes", "packets", "drops") if mac else ("bytes", "packets")))


def validate_sample(sample, mac=False):
    if not isinstance(sample, dict) or not isinstance(sample.get("observer"), str) or not sample["observer"]:
        raise ValueError("observer must be a nonempty string")
    for field in ("interval_ms", "capture_timestamp"):
        value = sample.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{field} must be finite and positive")
    if not mac:
        if "tx_fragment_error" in sample and not isinstance(sample["tx_fragment_error"], bool):
            raise ValueError("tx_fragment_error must be boolean")
        if "run_id" in sample and (not isinstance(sample["run_id"], str) or not sample["run_id"]):
            raise ValueError("run_id must be a nonempty string")
        drops = sample.get("kernel_drop_count")
        if drops is not None and (type(drops) is not int or drops < 0):
            raise ValueError("kernel_drop_count must be a nonnegative integer or null")
        if "capture_loss_status" in sample and sample["capture_loss_status"] not in ("unknown", "none", "detected"):
            raise ValueError("capture_loss_status must be unknown, none or detected")
        schema = sample.get("schema_version", 1)
        if isinstance(schema, bool) or not isinstance(schema, int) or schema < 1:
            raise ValueError("schema_version must be a positive integer")
        domain = sample.get("domain_id")
        if isinstance(domain, bool) or not isinstance(domain, int) or not 0 <= domain <= 232:
            raise ValueError("domain_id must be between 0 and 232")
    for field in counter_fields(mac) + (() if mac else ("capture_invalid_rows", "capture_restarts")):
        value = sample.get(field, None if mac else 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{field} must be a nonnegative integer")
    if not mac and sample.get("schema_version", 1) >= 4:
        for field in ("tx_bytes", *BREAKDOWN_FIELDS):
            value = sample.get(field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{field} must be a nonnegative integer")
        if sum(sample[field] for field in BREAKDOWN_FIELDS) != sample["tx_bytes"]:
            raise ValueError("TX breakdown must equal total TX bytes")
    if not mac and sample.get("schema_version", 1) >= 3:
        for field in ("reported_at_ms", "capture_window_start_ms"):
            value = sample.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{field} must be finite")
        if (sample["reported_at_ms"] < sample["capture_timestamp"]
                or sample["capture_window_start_ms"] != sample["capture_timestamp"] - sample["interval_ms"]
                or sample.get("timestamp_basis") != "capture"
                or not isinstance(sample.get("capture_timing_valid"), bool)):
            raise ValueError("Invalid capture-time window metadata")
        for field in ("capture_invalid_rows_interval", "late_capture_packets_interval",
                      "orphan_fragment_packets_interval"):
            value = sample.get(field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{field} must be a nonnegative integer")


def fresh_until_ms(sample):
    end = sample["capture_timestamp"]
    reported = sample.get("reported_at_ms", end)
    grace = max(5000, sample["interval_ms"] * 3)
    # Allow normal capture settling and file rotation, not arbitrary decoder lag.
    return min(reported, end + 3000) + grace


def capture_valid(sample, *, tx_only=False):
    fragments_ok = (sample.get("orphan_fragment_packets_interval", sample.get("orphan_fragment_packets", 0)) == 0
                    and sample.get("incomplete_fragment_packets", 0) == 0)
    if tx_only and "tx_fragment_error" in sample:
        fragments_ok = not sample["tx_fragment_error"]
    return (sample.get("capture_status") == "live"
            and sample.get("capture_invalid_rows_interval", sample.get("capture_invalid_rows", 0)) == 0
            and not sample.get("capture_gap", False) and sample.get("capture_timing_valid", True)
            and sample.get("late_capture_packets_interval", 0) == 0
            and fragments_ok
            and not sample.get("kernel_drop_count") and sample.get("capture_loss_status") != "detected")


def aggregate(samples, expected, mac=False, now_ms=None, historical=False):
    if not samples:
        return None
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    expected = set(expected or samples)
    selected = {name: sample for name, sample in samples.items() if name in expected
                and (historical or sample.get("reported_at_ms", sample["capture_timestamp"]) - 1000
                     <= now_ms <= fresh_until_ms(sample))}
    result = {
        "scope": "network", "observer": "network",
        "measurement_layer": "emane_mac" if mac else "ethernet",
        "aggregated_at_ms": now_ms,
        "capture_timestamp": max(sample["capture_timestamp"]
                                 for sample in (selected or samples).values()),
        "interval_ms": max(sample["interval_ms"] for sample in (selected or samples).values()),
        "contributors": sorted(selected),
        "missing_contributors": sorted(expected - selected.keys()),
        "observer_count": len(selected),
        "expected_observer_count": len(expected),
        "complete": expected == selected.keys(),
        "stale": not selected,
        "source_intervals_ms": {name: sample["interval_ms"] for name, sample in selected.items()},
        "fresh_until_ms": min(map(fresh_until_ms, selected.values()), default=now_ms),
    }
    for field in counter_fields(mac):
        result[field] = sum(sample.get(field, 0) for sample in selected.values())
        result[f"{field}_per_second"] = sum(
            sample.get(field, 0) * 1000 / sample["interval_ms"] for sample in selected.values())
        if not mac:
            result[f"mean_{field}"] = result[field] / len(selected) if selected else 0
    if not mac and selected and all(s.get("schema_version", 1) >= 4 for s in selected.values()):
        for field in BREAKDOWN_FIELDS:
            result[field] = sum(s[field] for s in selected.values())
            result[f"{field}_per_second"] = sum(
                s[field] * 1000 / s["interval_ms"] for s in selected.values())
    if mac:
        for direction in ("tx", "rx"):
            for unit in ("bytes", "packets", "drops"):
                name = f"mac_{direction}_{unit}"
                for suffix in ("", "_per_second"):
                    result[name + suffix] = sum(
                        result[f"mac_{direction}_{kind}_{unit}{suffix}"]
                        for kind in ("unicast", "broadcast"))
    else:
        timing = selected or {None: max(samples.values(), key=lambda s: s["capture_timestamp"])}
        result["schema_version"] = min(s.get("schema_version", 1) for s in timing.values())
        result["windows_aligned"] = len({
            (s.get("capture_window_start_ms"), s["capture_timestamp"])
            for s in selected.values()}) == 1
        if result["schema_version"] >= 3:
            result["timestamp_basis"] = "capture"
            result["reported_at_ms"] = max(s["reported_at_ms"] for s in timing.values())
            result["capture_window_start_ms"] = min(s["capture_window_start_ms"] for s in timing.values())
            if not selected:
                result["interval_ms"] = result["capture_timestamp"] - result["capture_window_start_ms"]
            result["capture_timing_valid"] = all(s["capture_timing_valid"] for s in timing.values())
            result["complete"] = result["complete"] and result["windows_aligned"]
        result["capture_complete"] = bool(selected) and all(map(capture_valid, selected.values()))
        result["tx_capture_complete"] = bool(selected) and all(
            capture_valid(s, tx_only=True) for s in selected.values())
        result["classification_complete"] = (bool(selected) and result["schema_version"] >= 2
                                              and result["unknown_tx_bytes"] == 0
                                              and result["mixed_tx_bytes"] == 0)
        if selected and result["schema_version"] >= 4:
            result["classification_complete"] = result["unclassified_tx_bytes"] == 0
        result["capture_restarts"] = sum(s.get("capture_restarts", 0) for s in selected.values())
        result["wire_delivery_enabled"] = bool(selected) and all(
            sample.get("wire_delivery_enabled", False) for sample in selected.values())
        for field in ("wire_incomplete_fragments", "wire_unknown_destinations"):
            result[field] = sum(sample.get(field, 0) for sample in selected.values())
        drops = [sample.get("kernel_drop_count") for sample in selected.values()]
        result["kernel_drop_count"] = (sum(drops) if result["complete"] and drops
                                       and None not in drops else None)
        if any(drops) or any(s.get("capture_loss_status") == "detected" for s in selected.values()):
            result["capture_loss_status"] = "detected"
        elif result["complete"] and all(s.get("capture_loss_status") == "none"
                                        or ("capture_loss_status" not in s and s.get("kernel_drop_count") == 0)
                                        for s in selected.values()):
            result["capture_loss_status"] = "none"
        else:
            result["capture_loss_status"] = "unknown"
    return result
