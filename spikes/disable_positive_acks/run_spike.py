#!/usr/bin/env python3
"""A/B spike: measure disable_positive_acks (NACK-only) vs baseline positive-ACK reliability."""

import json
from pathlib import Path
import time

import rti.connextdds as dds

HERE = Path(__file__).resolve().parent
QOS_XML = HERE / "qos.xml"
DOMAIN_BASE = 188


def run_fanout(profile_name, domain_id, n_readers=6, n_samples=160, rate_hz=20.0):
    qp = dds.QosProvider(str(QOS_XML))
    pqos = qp.participant_qos_from_profile("SPIKE_POS_ACK_LIB::loopback_participant")
    wqos = qp.datawriter_qos_from_profile(f"SPIKE_POS_ACK_LIB::{profile_name}")
    rqos = qp.datareader_qos_from_profile(f"SPIKE_POS_ACK_LIB::{profile_name}")
    msg_type = qp.type("SpikeMsg")

    pub_p = dds.DomainParticipant(domain_id, pqos)
    sub_ps = [dds.DomainParticipant(domain_id, pqos) for _ in range(n_readers)]
    try:
        pub_topic = dds.DynamicData.Topic(pub_p, "SpikeTopic", msg_type)
        writer = dds.DynamicData.DataWriter(dds.Publisher(pub_p), pub_topic, wqos)
        readers = []
        for sp in sub_ps:
            t = dds.DynamicData.Topic(sp, "SpikeTopic", msg_type)
            readers.append(dds.DynamicData.DataReader(dds.Subscriber(sp), t, rqos))

        deadline = time.monotonic() + 10
        while writer.publication_matched_status.current_count < n_readers and time.monotonic() < deadline:
            time.sleep(0.05)
        assert writer.publication_matched_status.current_count == n_readers, "readers did not match"

        payload = bytes(range(256))
        sample = dds.DynamicData(msg_type)
        sample["payload"] = list(payload)

        received = [0] * n_readers
        peak_unacked = 0
        interval = 1.0 / rate_hz
        t0 = time.monotonic()
        for seq in range(1, n_samples + 1):
            sample["id"] = f"item-{seq % 8}"
            sample["seq"] = seq
            writer.write(sample)
            for idx, r in enumerate(readers):
                for s in r.take():
                    if s.info.valid:
                        received[idx] += 1
            unacked = writer.reliable_writer_cache_changed_status.unacknowledged_sample_count
            if unacked > peak_unacked:
                peak_unacked = unacked
            next_t = t0 + seq * interval
            sleep_s = next_t - time.monotonic()
            if sleep_s > 0:
                time.sleep(sleep_s)

        drain_end = time.monotonic() + 2.0
        while time.monotonic() < drain_end:
            for idx, r in enumerate(readers):
                for s in r.take():
                    if s.info.valid:
                        received[idx] += 1
            if all(c == n_samples for c in received):
                break
            time.sleep(0.05)

        elapsed = time.monotonic() - t0
        wst = writer.datawriter_protocol_status
        end_unacked = writer.reliable_writer_cache_changed_status.unacknowledged_sample_count
        reader_acks = sum(r.datareader_protocol_status.sent_ack_count.total for r in readers)
        reader_ack_bytes = sum(r.datareader_protocol_status.sent_ack_bytes.total for r in readers)
        reader_nacks = sum(r.datareader_protocol_status.sent_nack_count.total for r in readers)

        return {
            "profile": profile_name,
            "elapsed_s": round(elapsed, 2),
            "delivered_total": sum(received),
            "expected_total": n_samples * n_readers,
            "writer_pushed_samples": int(wst.pushed_sample_count.total),
            "writer_pushed_bytes": int(wst.pushed_sample_bytes.total),
            "writer_pulled_samples": int(wst.pulled_sample_count.total),
            "writer_sent_hb_count": int(wst.sent_heartbeat_count.total),
            "writer_sent_hb_bytes": int(wst.sent_heartbeat_bytes.total),
            "writer_rcvd_ack_count": int(wst.received_ack_count.total),
            "writer_rcvd_ack_bytes": int(wst.received_ack_bytes.total),
            "writer_rcvd_nack_count": int(wst.received_nack_count.total),
            "readers_sent_ack_count": int(reader_acks),
            "readers_sent_ack_bytes": int(reader_ack_bytes),
            "readers_sent_nack_count": int(reader_nacks),
            "peak_unacked_samples": int(peak_unacked),
            "end_unacked_samples": int(end_unacked),
        }
    finally:
        pub_p.close()
        for sp in sub_ps:
            sp.close()


def run_cft_check(profile_name, domain_id):
    qp = dds.QosProvider(str(QOS_XML))
    pqos = qp.participant_qos_from_profile("SPIKE_POS_ACK_LIB::loopback_participant")
    wqos = qp.datawriter_qos_from_profile(f"SPIKE_POS_ACK_LIB::{profile_name}")
    rqos = qp.datareader_qos_from_profile(f"SPIKE_POS_ACK_LIB::{profile_name}")
    msg_type = qp.type("SpikeMsg")

    pub_p = dds.DomainParticipant(domain_id, pqos)
    sub_p = dds.DomainParticipant(domain_id, pqos)
    try:
        pub_topic = dds.DynamicData.Topic(pub_p, "SpikeCftTopic", msg_type)
        writer = dds.DynamicData.DataWriter(dds.Publisher(pub_p), pub_topic, wqos)
        sub_topic = dds.DynamicData.Topic(sub_p, "SpikeCftTopic", msg_type)
        cft = dds.DynamicData.ContentFilteredTopic(
            sub_topic, "MatchOnly", dds.Filter("id = 'MATCH'"))
        reader = dds.DynamicData.DataReader(dds.Subscriber(sub_p), cft, rqos)

        deadline = time.monotonic() + 10
        while writer.publication_matched_status.current_count < 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)

        before = int(writer.datawriter_protocol_status.pushed_sample_count.total)
        sample = dds.DynamicData(msg_type)
        sample["payload"] = [1, 2, 3, 4]
        for i in range(20):
            sample["id"] = "SKIP"
            sample["seq"] = i + 1
            writer.write(sample)
        for i in range(10):
            sample["id"] = "MATCH"
            sample["seq"] = 100 + i
            writer.write(sample)
        time.sleep(1.0)
        got = [s.data["id"] for s in reader.take() if s.info.valid]
        pushed = int(writer.datawriter_protocol_status.pushed_sample_count.total) - before
        return {
            "profile": profile_name,
            "written_total": 30,
            "written_matching": 10,
            "writer_pushed": pushed,
            "reader_received": len(got),
            "writer_side_cft_active": pushed == 10 and len(got) == 10,
        }
    finally:
        pub_p.close()
        sub_p.close()


def main():
    results = {"fanout": [], "cft": []}
    for offset, profile in enumerate(("baseline_pos_ack", "nack_only_2s", "nack_only_15s")):
        results["fanout"].append(run_fanout(profile, DOMAIN_BASE + offset))
    results["cft"].append(run_cft_check("baseline_pos_ack", DOMAIN_BASE + 10))
    results["cft"].append(run_cft_check("nack_only_2s", DOMAIN_BASE + 11))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
