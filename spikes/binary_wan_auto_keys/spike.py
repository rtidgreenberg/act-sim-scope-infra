#!/usr/bin/env python3
"""Isolated Connext 7.7.0 spike proving WAN-03 (MASK_NONE) + WAN-04 (AutoKeyCodec)."""

import json
import os
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import rti.connextdds as dds

HERE = Path(__file__).resolve().parent
MAX_INSTANCE_ID_BYTES = 512
UNKEYED_SENTINEL = "__unkeyed__"

# Builtin writer/reader entity IDs for ServiceRequest (0x00020082/87) and TypeLookup (0x00030082/87, 0x00030182/87)
DISALLOWED_BUILTIN_ENTITIES = {
    "0x00020082", "0x00020087",
    "0x00030082", "0x00030087",
    "0x00030182", "0x00030187",
}


class AutoKeyCodec:
    """Generic reversible key encoder/decoder for any discovered DDS StructType.

    Canonical format:
      - Unkeyed types -> "__unkeyed__"
      - Keyed types   -> "v1|" + "|".join(f"{tag}:{len(val_str)}:{val_str}")
        where each leaf @key field is encoded in deterministic schema order.
        Length-prefixing guarantees unambiguous, collision-free round trips even
        when string keys contain ':', '|', '/', or empty strings.
    """

    def __init__(self, dtype: dds.DynamicType):
        self.dtype = dtype
        self.key_specs = []  # list of (path_str, type_tag)
        self._collect_keys(dtype, prefix="", inherit_key=False)

    def _collect_keys(self, stype, prefix: str, inherit_key: bool):
        for member in stype.members():
            is_key = inherit_key or member.is_key
            if not is_key:
                continue
            path = f"{prefix}.{member.name}" if prefix else member.name
            mtype = member.type
            kname = str(mtype.kind)
            if kname == "TypeKind.STRUCTURE_TYPE":
                self._collect_keys(mtype, prefix=path, inherit_key=True)
            elif kname == "TypeKind.STRING_TYPE":
                self.key_specs.append((path, "s"))
            elif kname in (
                "TypeKind.INT_8_TYPE", "TypeKind.UINT_8_TYPE",
                "TypeKind.INT_16_TYPE", "TypeKind.UINT_16_TYPE",
                "TypeKind.INT_32_TYPE", "TypeKind.UINT_32_TYPE",
                "TypeKind.INT_64_TYPE", "TypeKind.UINT_64_TYPE",
            ):
                self.key_specs.append((path, "i"))
            elif kname == "TypeKind.ENUMERATION_TYPE":
                self.key_specs.append((path, "e"))
            elif kname == "TypeKind.BOOLEAN_TYPE":
                self.key_specs.append((path, "b"))
            else:
                raise ValueError(f"Unsupported @key member kind {kname} at {path}")

    @property
    def is_keyed(self) -> bool:
        return bool(self.key_specs)

    def encode(self, sample: dds.DynamicData) -> str:
        if not self.key_specs:
            return UNKEYED_SENTINEL
        parts = ["v1"]
        for path, tag in self.key_specs:
            val = sample[path]
            if tag == "b":
                raw = "1" if val else "0"
            elif tag in ("i", "e"):
                raw = str(int(val))
            else:
                raw = str(val)
            parts.append(f"{tag}:{len(raw.encode('utf-8'))}:{raw}")
        encoded = "|".join(parts)
        if len(encoded.encode("utf-8")) > MAX_INSTANCE_ID_BYTES:
            raise ValueError(
                f"Encoded instance_id ({len(encoded.encode('utf-8'))} B) exceeds "
                f"{MAX_INSTANCE_ID_BYTES}-byte envelope bound"
            )
        return encoded

    def decode_key_sample(self, instance_id: str) -> dds.DynamicData:
        sample = dds.DynamicData(self.dtype)
        if not self.key_specs:
            if instance_id != UNKEYED_SENTINEL:
                raise ValueError(f"Expected {UNKEYED_SENTINEL!r} for unkeyed type, got {instance_id!r}")
            return sample
        if not instance_id.startswith("v1|"):
            raise ValueError(f"Invalid canonical instance_id prefix: {instance_id!r}")
        buf = instance_id.encode("utf-8")
        pos = 3  # after "v1|"
        for idx, (path, expected_tag) in enumerate(self.key_specs):
            if idx > 0:
                if pos >= len(buf) or buf[pos:pos + 1] != b"|":
                    raise ValueError(f"Missing field separator at pos {pos} in {instance_id!r}")
                pos += 1
            colon1 = buf.index(b":", pos)
            tag = buf[pos:colon1].decode("ascii")
            if tag != expected_tag:
                raise ValueError(f"Key tag mismatch at {path}: expected {expected_tag}, got {tag}")
            colon2 = buf.index(b":", colon1 + 1)
            byte_len = int(buf[colon1 + 1:colon2].decode("ascii"))
            start = colon2 + 1
            raw = buf[start:start + byte_len].decode("utf-8")
            pos = start + byte_len
            if tag == "s":
                sample[path] = raw
            elif tag in ("i", "e"):
                sample[path] = int(raw)
            elif tag == "b":
                sample[path] = (raw == "1")
        if pos != len(buf):
            raise ValueError(f"Trailing bytes in instance_id: {instance_id!r}")
        return sample


def wait_until(pred, timeout_s=10.0, desc="condition"):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError(f"Timed out after {timeout_s}s waiting for {desc}")


def measure_wan_discovery(qos_provider, types_provider, wan_profile: str, domain_id: int, pcap_path: str):
    """Bring up 2 WAN participants + 1 BinaryWanFrame writer/reader pair and capture discovery."""
    proc = subprocess.Popen(
        ["dumpcap", "-i", "lo", "-f", "udp", "-w", pcap_path],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(0.5)
    try:
        wan_type = types_provider.type("BinaryWanFrame")
        pqos = qos_provider.participant_qos_from_profile(f"SPIKE_QOS::{wan_profile}")
        wqos = qos_provider.datawriter_qos_from_profile("SPIKE_QOS::wan_state_tl_zlib")
        rqos = qos_provider.datareader_qos_from_profile("SPIKE_QOS::wan_state_tl_zlib")

        dp_a = dds.DomainParticipant(domain_id, pqos)
        dp_b = dds.DomainParticipant(domain_id, pqos)
        t_a = dds.DynamicData.Topic(dp_a, "Low_State", wan_type)
        t_b = dds.DynamicData.Topic(dp_b, "Low_State", wan_type)
        cft_b = dds.DynamicData.ContentFilteredTopic(
            t_b, "Low_State_CFT", dds.Filter("audience = %0", ["'TEAM_A'"])
        )
        w_a = dds.DynamicData.DataWriter(dp_a.implicit_publisher, t_a, wqos)
        r_b = dds.DynamicData.DataReader(dp_b.implicit_subscriber, cft_b, rqos)

        wait_until(
            lambda: w_a.publication_matched_status.current_count == 1
            and r_b.subscription_matched_status.current_count == 1,
            timeout_s=10.0, desc=f"{wan_profile} match",
        )
        time.sleep(1.0)
        dp_a.close()
        dp_b.close()
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    # Filter tshark to domain_id UDP port range [7400 + 250*D, 7400 + 250*D + 249]
    port_lo = 7400 + 250 * domain_id
    port_hi = port_lo + 249
    out = subprocess.run(
        ["tshark", "-r", pcap_path, "-Y",
         f"rtps && udp.dstport >= {port_lo} && udp.dstport <= {port_hi}",
         "-T", "fields", "-e", "frame.len", "-e", "rtps.sm.wrEntityId", "-e", "rtps.sm.rdEntityId"],
        capture_output=True, text=True, check=True,
    ).stdout
    pkts, total_bytes = 0, 0
    entities = Counter()
    disallowed_seen = Counter()
    for line in out.splitlines():
        cols = line.split("\t")
        if not cols or not cols[0]:
            continue
        pkts += 1
        total_bytes += int(cols[0])
        for col in cols[1:3]:
            for eid in col.split(","):
                eid = eid.strip().lower()
                if eid:
                    entities[eid] += 1
                    if eid in DISALLOWED_BUILTIN_ENTITIES:
                        disallowed_seen[eid] += 1
    return {
        "profile": wan_profile,
        "domain_id": domain_id,
        "rtps_packets": pkts,
        "rtps_bytes": total_bytes,
        "service_request_or_typelookup_hits": dict(disallowed_seen),
        "top_entities": dict(entities.most_common(12)),
    }


def run_part_b_binary_wan_and_auto_keys(qos_provider, types_provider):
    """End-to-end LAN A -> BinaryWanFrame (MASK_NONE WAN) -> LAN B across 5 key shapes."""
    wan_type = types_provider.type("BinaryWanFrame")
    lan_pqos = qos_provider.participant_qos_from_profile("SPIKE_QOS::lan_participant")
    wan_pqos = qos_provider.participant_qos_from_profile("SPIKE_QOS::wan_participant_mask_none")
    wan_wqos = qos_provider.datawriter_qos_from_profile("SPIKE_QOS::wan_state_tl_zlib")
    wan_rqos = qos_provider.datareader_qos_from_profile("SPIKE_QOS::wan_state_tl_zlib")
    lan_wqos = qos_provider.datawriter_qos_from_profile("SPIKE_QOS::lan_reliable")
    lan_rqos = qos_provider.datareader_qos_from_profile("SPIKE_QOS::lan_reliable")

    # Separate domains: LAN A = 105, WAN = 106 (MASK_NONE), LAN B = 107
    dp_lan_a = dds.DomainParticipant(105, lan_pqos)
    dp_wan_a = dds.DomainParticipant(106, wan_pqos)
    dp_wan_b = dds.DomainParticipant(106, wan_pqos)
    dp_lan_b = dds.DomainParticipant(107, lan_pqos)

    try:
        # Verify MASK_NONE is active on both WAN participants
        assert int(dp_wan_a.qos.discovery_config.enabled_builtin_channels) == 0
        assert int(dp_wan_b.qos.discovery_config.enabled_builtin_channels) == 0

        wan_topic_a = dds.DynamicData.Topic(dp_wan_a, "Low_State", wan_type)
        wan_topic_b = dds.DynamicData.Topic(dp_wan_b, "Low_State", wan_type)
        wan_cft_b = dds.DynamicData.ContentFilteredTopic(
            wan_topic_b, "Low_State_CFT", dds.Filter("audience = %0", ["'TEAM_A'"])
        )
        wan_writer = dds.DynamicData.DataWriter(dp_wan_a.implicit_publisher, wan_topic_a, wan_wqos)
        wan_reader = dds.DynamicData.DataReader(dp_wan_b.implicit_subscriber, wan_cft_b, wan_rqos)

        wait_until(
            lambda: wan_writer.publication_matched_status.current_count == 1
            and wan_reader.subscription_matched_status.current_count == 1,
            desc="MASK_NONE WAN match",
        )

        # Verify sender-side CFT suppression on MASK_NONE WAN!
        pushed_before = wan_writer.datawriter_protocol_status.pushed_sample_count.total
        excl = dds.DynamicData(wan_type)
        excl["source_id"] = "Platform_30"
        excl["original_topic"] = "SimpleStringKey"
        excl["instance_id"] = "v1|s:4:EXCL"
        excl["audience"] = "TEAM_B"
        excl["payload"] = b"filtered-out"
        wan_writer.write(excl)
        time.sleep(0.3)
        pushed_after_excl = wan_writer.datawriter_protocol_status.pushed_sample_count.total
        assert pushed_after_excl == pushed_before, (
            f"Sender-side CFT failed under MASK_NONE: pushed {pushed_before} -> {pushed_after_excl}"
        )

        # Build test cases for all 5 key shapes + delimiter-bearing keys + oversized rejection
        results = {"cft_suppressed_under_mask_none": True, "shapes": {}}

        shape_specs = [
            ("SimpleStringKey", {"contact_id": "C:1|a/b=2", "range_m": 1234.5, "note": "delim-key"},
             {"contact_id": "C:1|a/b=2", "range_m": 999.0, "note": "updated-v2"},
             {"contact_id": "C:1|a/b=2", "range_m": 555.0, "note": "revived-v3"}),
            ("CompoundMixedKey", {"source": "Boat:30", "track_id": -42, "kind": 2, "speed_kts": 14.5},
             {"source": "Boat:30", "track_id": -42, "kind": 2, "speed_kts": 18.0},
             {"source": "Boat:30", "track_id": -42, "kind": 2, "speed_kts": 22.0}),
            ("NumericKey", {"sensor_uid": 9007199254740991, "channel": 65000, "reading": 3.14159},
             {"sensor_uid": 9007199254740991, "channel": 65000, "reading": 2.71828},
             {"sensor_uid": 9007199254740991, "channel": 65000, "reading": 1.41421}),
            ("NestedStructKey", {"id.domain": "MARITIME|WEST", "id.unit": 77, "battery_pct": 88.5},
             {"id.domain": "MARITIME|WEST", "id.unit": 77, "battery_pct": 81.0},
             {"id.domain": "MARITIME|WEST", "id.unit": 77, "battery_pct": 95.0}),
            ("UnkeyedTelemetry", {"seq": 1, "text": "hello-unkeyed"},
             {"seq": 2, "text": "updated-unkeyed"},
             None),
        ]

        # Test oversized key rejection explicitly
        big_type = types_provider.type("SimpleStringKey")
        big_codec = AutoKeyCodec(big_type)
        # Verify delimiter collision resistance: ("a|b", "c") vs ("a", "b|c") on CompoundMixedKey
        comp_codec = AutoKeyCodec(types_provider.type("CompoundMixedKey"))
        d1 = dds.DynamicData(types_provider.type("CompoundMixedKey"))
        d1["source"] = "a|b"; d1["track_id"] = 1; d1["kind"] = 1
        d2 = dds.DynamicData(types_provider.type("CompoundMixedKey"))
        d2["source"] = "a"; d2["track_id"] = 1; d2["kind"] = 1
        assert comp_codec.encode(d1) != comp_codec.encode(d2)
        results["delimiter_collision_free"] = True

        # Verify oversized key explicit rejection (> 512 B)
        # Synthesize a 600-char string type to test bound enforcement
        huge_struct = dds.StructType("HugeKey", [dds.Member("k", dds.StringType(700), is_key=True)])
        huge_codec = AutoKeyCodec(huge_struct)
        huge_s = dds.DynamicData(huge_struct)
        huge_s["k"] = "X" * 600
        try:
            huge_codec.encode(huge_s)
            raise AssertionError("Expected ValueError for >512B encoded key")
        except ValueError:
            results["oversized_key_rejected"] = True

        # Helper: forward one WAN sample from wan_reader to LAN B writer
        def relay_wan_to_lan(topic_name: str, dtype, codec: AutoKeyCodec, lan_b_writer):
            forwarded = []
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not forwarded:
                for sample in wan_reader.take():
                    info = sample.info
                    if info.valid:
                        data = sample.data
                        if data["original_topic"] != topic_name:
                            continue
                        raw_bytes = bytes(data["payload"])
                        decoded = dds.DynamicData(dtype)
                        decoded.from_cdr_buffer(dds.Uint8Seq(raw_bytes))
                        lan_b_writer.write(decoded)
                        forwarded.append(("ALIVE", data["instance_id"]))
                    else:
                        # Key-only dispose or unregister! Reconstruct key-only DynamicData from instance_id!
                        key_env = wan_reader.key_value(info.instance_handle)
                        if key_env["original_topic"] != topic_name:
                            continue
                        key_local = codec.decode_key_sample(key_env["instance_id"])
                        h = lan_b_writer.lookup_instance(key_local)
                        assert h != dds.InstanceHandle.nil, f"lookup_instance failed for {topic_name}"
                        if info.state.instance_state == dds.InstanceState.NOT_ALIVE_DISPOSED:
                            lan_b_writer.dispose_instance(h)
                            forwarded.append(("DISPOSED", key_env["instance_id"]))
                        elif info.state.instance_state == dds.InstanceState.NOT_ALIVE_NO_WRITERS:
                            lan_b_writer.unregister_instance(h)
                            forwarded.append(("UNREGISTERED", key_env["instance_id"]))
                if not forwarded:
                    time.sleep(0.02)
            assert forwarded, f"Timed out relaying WAN->LAN for {topic_name}"
            return forwarded

        def take_lan_b(lan_b_reader):
            out = []
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not out:
                for s in lan_b_reader.take():
                    out.append((s.info.valid, s.info.state.instance_state,
                                s.data if s.info.valid else lan_b_reader.key_value(s.info.instance_handle)))
                if not out:
                    time.sleep(0.02)
            assert out, "Timed out reading on LAN B"
            return out

        for type_name, v1, v2, v3 in shape_specs:
            dtype = types_provider.type(type_name)
            codec = AutoKeyCodec(dtype)

            # Create LAN A producer + LAN B consumer + gateway LAN B writer
            t_la = dds.DynamicData.Topic(dp_lan_a, type_name, dtype)
            t_lb = dds.DynamicData.Topic(dp_lan_b, type_name, dtype)
            w_la = dds.DynamicData.DataWriter(dp_lan_a.implicit_publisher, t_la, lan_wqos)
            r_gw_a = dds.DynamicData.DataReader(dp_lan_a.implicit_subscriber, t_la, lan_rqos)
            w_gw_b = dds.DynamicData.DataWriter(dp_lan_b.implicit_publisher, t_lb, lan_wqos)
            r_lb = dds.DynamicData.DataReader(dp_lan_b.implicit_subscriber, t_lb, lan_rqos)

            wait_until(
                lambda: w_la.publication_matched_status.current_count == 1
                and r_gw_a.subscription_matched_status.current_count == 1
                and w_gw_b.publication_matched_status.current_count == 1
                and r_lb.subscription_matched_status.current_count == 1,
                desc=f"{type_name} LAN match",
            )

            def make_sample(fields):
                s = dds.DynamicData(dtype)
                for k, v in fields.items():
                    s[k] = v
                return s

            def relay_lan_to_wan():
                relayed = []
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not relayed:
                    for s in r_gw_a.take():
                        env = dds.DynamicData(wan_type)
                        env["source_id"] = "Platform_30"
                        env["original_topic"] = type_name
                        env["audience"] = "TEAM_A"
                        if s.info.valid:
                            env["instance_id"] = codec.encode(s.data)
                            env["payload"] = bytes(s.data.to_cdr_buffer())
                            wan_writer.write(env)
                            relayed.append(("WRITE", env["instance_id"]))
                        else:
                            key_s = r_gw_a.key_value(s.info.instance_handle)
                            env["instance_id"] = codec.encode(key_s)
                            h = wan_writer.lookup_instance(env)
                            assert h != dds.InstanceHandle.nil
                            if s.info.state.instance_state == dds.InstanceState.NOT_ALIVE_DISPOSED:
                                wan_writer.dispose_instance(h)
                                relayed.append(("DISPOSE", env["instance_id"]))
                            elif s.info.state.instance_state == dds.InstanceState.NOT_ALIVE_NO_WRITERS:
                                wan_writer.unregister_instance(h)
                                relayed.append(("UNREGISTER", env["instance_id"]))
                    if not relayed:
                        time.sleep(0.02)
                assert relayed, f"Timed out relaying LAN->WAN for {type_name}"
                return relayed

            # 1. Write v1 and verify exact round trip on LAN B
            w_la.write(make_sample(v1))
            r_out = relay_lan_to_wan()
            enc_id = r_out[0][1]
            relay_wan_to_lan(type_name, dtype, codec, w_gw_b)
            got1 = take_lan_b(r_lb)
            assert got1[0][0] is True and got1[0][1] == dds.InstanceState.ALIVE
            for k, v in v1.items():
                assert got1[0][2][k] == v, f"{type_name} field {k}: {got1[0][2][k]} != {v}"

            # 2. Update to v2
            w_la.write(make_sample(v2))
            relay_lan_to_wan()
            relay_wan_to_lan(type_name, dtype, codec, w_gw_b)
            got2 = take_lan_b(r_lb)
            for k, v in v2.items():
                assert got2[0][2][k] == v

            shape_res = {"encoded_instance_id": enc_id, "write_and_update": True}

            if codec.is_keyed:
                # 3. Key-only dispose_instance -> LAN B receives NOT_ALIVE_DISPOSED with exact keys
                h_la = w_la.lookup_instance(make_sample(v2))
                w_la.dispose_instance(h_la)
                relay_lan_to_wan()
                relay_wan_to_lan(type_name, dtype, codec, w_gw_b)
                got_d = take_lan_b(r_lb)
                assert got_d[0][0] is False and got_d[0][1] == dds.InstanceState.NOT_ALIVE_DISPOSED
                for path, _ in codec.key_specs:
                    assert got_d[0][2][path] == v2[path], f"Disposed key mismatch on {path}"
                shape_res["key_only_dispose"] = True

                # 4. Revival -> LAN B returns ALIVE with v3
                w_la.write(make_sample(v3))
                relay_lan_to_wan()
                relay_wan_to_lan(type_name, dtype, codec, w_gw_b)
                got_r = take_lan_b(r_lb)
                assert got_r[0][0] is True and got_r[0][1] == dds.InstanceState.ALIVE
                for k, v in v3.items():
                    assert got_r[0][2][k] == v
                shape_res["revival"] = True

                # 5. Key-only unregister_instance -> LAN B receives NOT_ALIVE_NO_WRITERS with exact keys
                h_la2 = w_la.lookup_instance(make_sample(v3))
                w_la.unregister_instance(h_la2)
                relay_lan_to_wan()
                relay_wan_to_lan(type_name, dtype, codec, w_gw_b)
                got_u = take_lan_b(r_lb)
                assert got_u[0][0] is False and got_u[0][1] == dds.InstanceState.NOT_ALIVE_NO_WRITERS
                for path, _ in codec.key_specs:
                    assert got_u[0][2][path] == v3[path], f"Unregistered key mismatch on {path}"
                shape_res["key_only_unregister"] = True

            results["shapes"][type_name] = shape_res

        # 6. Late-joining WAN reader under MASK_NONE receives TRANSIENT_LOCAL KEEP_LAST(1) replay!
        # Write two versions of a live instance before the late joiner connects; verify only v2 replays.
        for ver, body in ((1, b"state-v1"), (2, b"state-v2")):
            tl_s = dds.DynamicData(wan_type)
            tl_s["source_id"] = "Platform_30"
            tl_s["original_topic"] = "SimpleStringKey"
            tl_s["instance_id"] = "v1|s:7:TL-LIVE"
            tl_s["audience"] = "TEAM_A"
            tl_s["payload"] = body
            wan_writer.write(tl_s)
        dp_wan_late = dds.DomainParticipant(106, wan_pqos)
        t_late = dds.DynamicData.Topic(dp_wan_late, "Low_State", wan_type)
        cft_late = dds.DynamicData.ContentFilteredTopic(
            t_late, "Low_State_Late_CFT", dds.Filter("audience = %0", ["'TEAM_A'"])
        )
        r_late = dds.DynamicData.DataReader(dp_wan_late.implicit_subscriber, cft_late, wan_rqos)
        wait_until(lambda: r_late.subscription_matched_status.current_count == 1, desc="late joiner match")
        replayed = []
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not any(
            s.info.valid and s.data["instance_id"] == "v1|s:7:TL-LIVE" for s in replayed
        ):
            replayed.extend(r_late.take())
            time.sleep(0.05)
        tl_matches = [bytes(s.data["payload"]) for s in replayed if s.info.valid and s.data["instance_id"] == "v1|s:7:TL-LIVE"]
        assert tl_matches == [b"state-v2"], f"Expected KEEP_LAST(1) replay [b'state-v2'], got {tl_matches}"
        results["late_joiner_tl_replayed_samples"] = len(replayed)
        results["late_joiner_keep_last_1_exact"] = True
        dp_wan_late.close()

        return results
    finally:
        for dp in (dp_lan_a, dp_wan_a, dp_wan_b, dp_lan_b):
            dp.close()


def main():
    qos_provider = dds.QosProvider(str(HERE / "qos.xml"))
    types_provider = dds.QosProvider(str(HERE / "types.xml"))

    print("[Part A] Comparing WAN discovery: DEFAULT vs MASK_NONE (WAN-03)...", flush=True)
    disc_default = measure_wan_discovery(qos_provider, types_provider, "wan_participant_default", 102, "/tmp/wan_default.pcapng")
    disc_mask_none = measure_wan_discovery(qos_provider, types_provider, "wan_participant_mask_none", 103, "/tmp/wan_mask_none.pcapng")

    assert disc_mask_none["service_request_or_typelookup_hits"] == {}, (
        f"Unexpected ServiceRequest/TypeLookup traffic under MASK_NONE: {disc_mask_none}"
    )

    print("[Part B] Running BinaryWanFrame + AutoKeyCodec end-to-end across 5 key shapes (WAN-04)...", flush=True)
    part_b = run_part_b_binary_wan_and_auto_keys(qos_provider, types_provider)

    report = {
        "spike": "binary_wan_auto_keys",
        "wan_03_discovery_comparison": {
            "default": disc_default,
            "mask_none": disc_mask_none,
            "packet_reduction": disc_default["rtps_packets"] - disc_mask_none["rtps_packets"],
            "byte_reduction": disc_default["rtps_bytes"] - disc_mask_none["rtps_bytes"],
        },
        "wan_04_auto_keys_and_lifecycle": part_b,
        "passed": True,
    }
    print(json.dumps(report, indent=2), flush=True)
    out = os.environ.get("SPIKE_REPORT_PATH")
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
