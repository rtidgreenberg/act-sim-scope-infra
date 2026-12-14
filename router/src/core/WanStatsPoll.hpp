/*
 * (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
 * RTI grants Licensee a license to use, modify, compile, and create derivative
 * works of the software solely for use with RTI Connext DDS. Licensee may
 * redistribute copies of the software provided that all such copies are subject
 * to this license. The software is provided "as is", with no warranty of any
 * type, including any warranty for fitness for any purpose. RTI is under no
 * obligation to maintain or support the software. RTI shall not be liable for
 * any incidental or consequential damages arising out of the use or inability
 * to use the software.
 */

/**
 * @file WanStatsPoll.hpp
 * @brief Per-matched-endpoint Connext RTPS protocol-status polling helpers.
 *
 * Connext 7.7 reference APIs demonstrated here:
 *   - `dds::pub::matched_subscriptions` / `dds::sub::matched_publications`
 *       Enumerate currently matched remote endpoints on a WAN DataWriter/Reader.
 *   - `rti::pub::matched_subscription_participant_data` /
 *     `rti::sub::matched_publication_participant_data`
 *       Resolve the remote DomainParticipant's `EntityName` (`participant_name`)
 *       directly from Connext's discovery cache so RTPS counters can be grouped
 *       by peer gateway (`<node>/<router>`).
 *   - `writer->matched_subscription_datawriter_protocol_status(handle)` /
 *     `reader->matched_publication_datareader_protocol_status(handle)`
 *       Read per-peer RTPS push/pull sample & byte totals, heartbeats, ACKs,
 *       NACKs, NACK-fragments, and dropped fragments. Note `operator->` to
 *       access RTI's C++11 extension methods on typed `DataWriter<T>` /
 *       `DataReader<T>` handles (non-const because Connext updates internal
 *       change counters on read).
 */

#pragma once

#include "LinkStatsSink.hpp"
#include "WanLinkDeltas.hpp"

#include <dds/dds.hpp>
#include <dds/sub/discovery.hpp>
#include <dds/pub/discovery.hpp>

#include <cstdint>
#include <map>
#include <sstream>
#include <string>

namespace router {

/// Baseline cumulative RTPS counters per matched remote reader handle (`wan_handle_key`).
struct WriterTotals {
    bool reliable_match = false;
    std::uint64_t pushed = 0, pushed_bytes = 0, pulled = 0, pulled_bytes = 0;
    std::uint64_t nacks = 0, nack_frags = 0, heartbeats = 0, rejected = 0;
};

/// Baseline cumulative RTPS counters per matched remote writer handle (`wan_handle_key`).
struct ReaderTotals {
    std::uint64_t fragments_received = 0, fragments_dropped = 0, nack_frags_sent = 0;
    std::uint64_t received = 0, duplicates = 0, heartbeats = 0, nacks = 0;
    std::uint64_t out_of_range = 0, rejected = 0;
};

/// Format a DDS `InstanceHandle` into a deterministic map/sort key string.
inline std::string wan_handle_key(const dds::core::InstanceHandle &h) {
    std::ostringstream os;
    os << h;
    return os.str();
}

/**
 * @brief Poll `writer`'s matched remote readers, attribute each handle to its
 * peer router via `matched_subscription_participant_data`, compute interval
 * deltas against `prev` (marking new handles or counter resets as `rematch`),
 * and fold into `sink`.
 */
template <typename T>
void poll_writer_wan_stats(dds::pub::DataWriter<T> &writer,
                           std::map<std::string, WriterTotals> &prev,
                           LinkStatsSink &sink,
                           const std::string &route_name = std::string(),
                           const std::string &topic_name = std::string()) {
    dds::core::InstanceHandleSeq subs = dds::pub::matched_subscriptions(writer);
    std::map<std::string, WriterTotals> next;
    for (auto it = subs.begin(); it != subs.end(); ++it) {
        std::string peer;
        try {
            dds::topic::ParticipantBuiltinTopicData pd =
                    rti::pub::matched_subscription_participant_data(writer, *it);
            rti::core::optional_value<std::string> name = pd->participant_name().name();
            if (name.is_set()) {
                peer = name.get();
            }
        } catch (const std::exception &) {
            continue; // handle raced away between enumerate and lookup
        }
        if (peer.empty()) {
            continue; // unattributable — never happens between ACT routers (D74)
        }
        rti::core::status::DataWriterProtocolStatus st;
        try {
            st = writer->matched_subscription_datawriter_protocol_status(*it);
        } catch (const std::exception &) {
            continue;
        }
        WriterTotals tot;
        tot.pushed = static_cast<std::uint64_t>(st.pushed_sample_count().total());
        tot.pushed_bytes = static_cast<std::uint64_t>(st.pushed_fragment_bytes());
        tot.pulled = static_cast<std::uint64_t>(st.pulled_sample_count().total());
        tot.pulled_bytes = static_cast<std::uint64_t>(st.pulled_fragment_bytes());
        tot.nacks = static_cast<std::uint64_t>(st.received_nack_count().total());
        tot.nack_frags = static_cast<std::uint64_t>(st.received_nack_fragment_count());
        tot.heartbeats = static_cast<std::uint64_t>(st.sent_heartbeat_count().total());
        tot.rejected = static_cast<std::uint64_t>(st.rejected_sample_count().total());

        const std::string key = wan_handle_key(*it);
        std::map<std::string, WriterTotals>::iterator p = prev.find(key);
        if (p == prev.end()) {
            try {
                tot.reliable_match = dds::pub::matched_subscription_data(writer, *it)
                    .reliability().kind() == dds::core::policy::ReliabilityKind::RELIABLE;
            } catch (const dds::core::Exception &) {
                continue; // Subscription disappeared during discovery lookup.
            }
        } else {
            tot.reliable_match = p->second.reliable_match;
        }
        WriterLinkDeltas d;
        d.protocol.pushed_sample_count = st.pushed_sample_count().total();
        d.protocol.pushed_sample_count_change = st.pushed_sample_count().change();
        d.protocol.pushed_sample_bytes = st.pushed_sample_bytes().total();
        d.protocol.pushed_sample_bytes_change = st.pushed_sample_bytes().change();
        d.protocol.filtered_sample_count = st.filtered_sample_count().total();
        d.protocol.filtered_sample_count_change = st.filtered_sample_count().change();
        d.protocol.filtered_sample_bytes = st.filtered_sample_bytes().total();
        d.protocol.filtered_sample_bytes_change = st.filtered_sample_bytes().change();
        d.protocol.sent_heartbeat_count = st.sent_heartbeat_count().total();
        d.protocol.sent_heartbeat_count_change = st.sent_heartbeat_count().change();
        d.protocol.sent_heartbeat_bytes = st.sent_heartbeat_bytes().total();
        d.protocol.sent_heartbeat_bytes_change = st.sent_heartbeat_bytes().change();
        d.protocol.pulled_sample_count = st.pulled_sample_count().total();
        d.protocol.pulled_sample_count_change = st.pulled_sample_count().change();
        d.protocol.pulled_sample_bytes = st.pulled_sample_bytes().total();
        d.protocol.pulled_sample_bytes_change = st.pulled_sample_bytes().change();
        d.protocol.received_ack_count = st.received_ack_count().total();
        d.protocol.received_ack_count_change = st.received_ack_count().change();
        d.protocol.received_ack_bytes = st.received_ack_bytes().total();
        d.protocol.received_ack_bytes_change = st.received_ack_bytes().change();
        d.protocol.received_nack_count = st.received_nack_count().total();
        d.protocol.received_nack_count_change = st.received_nack_count().change();
        d.protocol.received_nack_bytes = st.received_nack_bytes().total();
        d.protocol.received_nack_bytes_change = st.received_nack_bytes().change();
        d.protocol.sent_gap_count = st.sent_gap_count().total();
        d.protocol.sent_gap_count_change = st.sent_gap_count().change();
        d.protocol.sent_gap_bytes = st.sent_gap_bytes().total();
        d.protocol.sent_gap_bytes_change = st.sent_gap_bytes().change();
        d.protocol.rejected_sample_count = st.rejected_sample_count().total();
        d.protocol.rejected_sample_count_change = st.rejected_sample_count().change();
        d.protocol.send_window_size = st.send_window_size();
        d.protocol.first_available_sample_sequence_number = st.first_available_sample_sequence_number().value();
        d.protocol.last_available_sample_sequence_number = st.last_available_sample_sequence_number().value();
        d.protocol.first_unacknowledged_sample_sequence_number = st.first_unacknowledged_sample_sequence_number().value();
        d.protocol.first_available_sample_virtual_sequence_number = st.first_available_sample_virtual_sequence_number().value();
        d.protocol.last_available_sample_virtual_sequence_number = st.last_available_sample_virtual_sequence_number().value();
        d.protocol.first_unacknowledged_sample_virtual_sequence_number = st.first_unacknowledged_sample_virtual_sequence_number().value();
        d.protocol.first_unacknowledged_sample_subscription_handle = wan_handle_key(st.first_unacknowledged_sample_subscription_handle());
        d.protocol.first_unelapsed_keep_duration_sample_sequence_number = st.first_unelapsed_keep_duration_sample_sequence_number().value();
        d.protocol.pushed_fragment_count = st.pushed_fragment_count();
        d.protocol.pushed_fragment_bytes = st.pushed_fragment_bytes();
        d.protocol.pulled_fragment_count = st.pulled_fragment_count();
        d.protocol.pulled_fragment_bytes = st.pulled_fragment_bytes();
        d.protocol.received_nack_fragment_count = st.received_nack_fragment_count();
        d.protocol.received_nack_fragment_bytes = st.received_nack_fragment_bytes();
        d.reliable_match = tot.reliable_match;
        bool rematch = false;
        if (p == prev.end() || tot.pushed < p->second.pushed) {
            rematch = true; // first sight or counter reset — re-baseline, deltas stay 0
        } else {
            const WriterTotals &b = p->second;
            d.pushed_samples = tot.pushed - b.pushed;
            d.pushed_fragment_bytes = tot.pushed_bytes - b.pushed_bytes;
            d.pulled_samples = tot.pulled - b.pulled;
            d.pulled_fragment_bytes = tot.pulled_bytes - b.pulled_bytes;
            d.nacks_received = tot.nacks - b.nacks;
            d.nack_frags_received = tot.nack_frags - b.nack_frags;
            d.heartbeats_sent = tot.heartbeats - b.heartbeats;
            d.samples_rejected_remote = tot.rejected - b.rejected;
        }
        next[key] = tot;
        sink.add_writer(peer, d, rematch);
        if (!route_name.empty() || !topic_name.empty()) {
            sink.add_writer_topic(peer, route_name, topic_name, d, rematch);
        }
    }
    prev.swap(next);
}

/**
 * @brief Symmetric reader-side RTPS poll: enumerate `reader`'s matched remote
 * writers, resolve each peer router via `matched_publication_participant_data`,
 * compute interval deltas against `prev`, and fold into `sink`.
 */
template <typename T>
void poll_reader_wan_stats(dds::sub::DataReader<T> &reader,
                           std::map<std::string, ReaderTotals> &prev,
                           LinkStatsSink &sink,
                           const std::string &route_name = std::string(),
                           const std::string &topic_name = std::string()) {
    dds::core::InstanceHandleSeq pubs = dds::sub::matched_publications(reader);
    const auto reader_lost = reader.sample_lost_status().total_count();
    const bool reliable = !pubs.empty() && reader.qos().template policy<dds::core::policy::Reliability>()
        .kind() == dds::core::policy::ReliabilityKind::RELIABLE;
    std::map<std::string, ReaderTotals> next;
    for (auto it = pubs.begin(); it != pubs.end(); ++it) {
        std::string peer;
        try {
            dds::topic::ParticipantBuiltinTopicData pd =
                    rti::sub::matched_publication_participant_data(reader, *it);
            rti::core::optional_value<std::string> name = pd->participant_name().name();
            if (name.is_set()) {
                peer = name.get();
            }
        } catch (const std::exception &) {
            continue;
        }
        if (peer.empty()) {
            continue;
        }
        rti::core::status::DataReaderProtocolStatus st;
        try {
            st = reader->matched_publication_datareader_protocol_status(*it);
        } catch (const std::exception &) {
            continue;
        }
        ReaderTotals tot;
        tot.fragments_received = st.received_fragment_count();
        tot.fragments_dropped = st.dropped_fragment_count();
        tot.nack_frags_sent = st.sent_nack_fragment_count();
        tot.received = static_cast<std::uint64_t>(st.received_sample_count().total());
        tot.duplicates = static_cast<std::uint64_t>(st.duplicate_sample_count().total());
        tot.heartbeats = static_cast<std::uint64_t>(st.received_heartbeat_count().total());
        tot.nacks = static_cast<std::uint64_t>(st.sent_nack_count().total());
        tot.out_of_range =
                static_cast<std::uint64_t>(st.out_of_range_rejected_sample_count());
        tot.rejected = static_cast<std::uint64_t>(st.rejected_sample_count().total());

        const std::string key = wan_handle_key(*it);
        std::map<std::string, ReaderTotals>::iterator p = prev.find(key);
        ReaderLinkDeltas d;
        d.protocol.received_sample_count = st.received_sample_count().total();
        d.protocol.received_sample_count_change = st.received_sample_count().change();
        d.protocol.received_sample_bytes = st.received_sample_bytes().total();
        d.protocol.received_sample_bytes_change = st.received_sample_bytes().change();
        d.protocol.duplicate_sample_count = st.duplicate_sample_count().total();
        d.protocol.duplicate_sample_count_change = st.duplicate_sample_count().change();
        d.protocol.duplicate_sample_bytes = st.duplicate_sample_bytes().total();
        d.protocol.duplicate_sample_bytes_change = st.duplicate_sample_bytes().change();
        d.protocol.filtered_sample_count = st.filtered_sample_count().total();
        d.protocol.filtered_sample_count_change = st.filtered_sample_count().change();
        d.protocol.filtered_sample_bytes = st.filtered_sample_bytes().total();
        d.protocol.filtered_sample_bytes_change = st.filtered_sample_bytes().change();
        d.protocol.received_heartbeat_count = st.received_heartbeat_count().total();
        d.protocol.received_heartbeat_count_change = st.received_heartbeat_count().change();
        d.protocol.received_heartbeat_bytes = st.received_heartbeat_bytes().total();
        d.protocol.received_heartbeat_bytes_change = st.received_heartbeat_bytes().change();
        d.protocol.sent_ack_count = st.sent_ack_count().total();
        d.protocol.sent_ack_count_change = st.sent_ack_count().change();
        d.protocol.sent_ack_bytes = st.sent_ack_bytes().total();
        d.protocol.sent_ack_bytes_change = st.sent_ack_bytes().change();
        d.protocol.sent_nack_count = st.sent_nack_count().total();
        d.protocol.sent_nack_count_change = st.sent_nack_count().change();
        d.protocol.sent_nack_bytes = st.sent_nack_bytes().total();
        d.protocol.sent_nack_bytes_change = st.sent_nack_bytes().change();
        d.protocol.received_gap_count = st.received_gap_count().total();
        d.protocol.received_gap_count_change = st.received_gap_count().change();
        d.protocol.received_gap_bytes = st.received_gap_bytes().total();
        d.protocol.received_gap_bytes_change = st.received_gap_bytes().change();
        d.protocol.rejected_sample_count = st.rejected_sample_count().total();
        d.protocol.rejected_sample_count_change = st.rejected_sample_count().change();
        d.protocol.first_available_sample_sequence_number = st.first_available_sample_sequence_number().value();
        d.protocol.last_available_sample_sequence_number = st.last_available_sample_sequence_number().value();
        d.protocol.last_committed_sample_sequence_number = st.last_committed_sample_sequence_number().value();
        d.protocol.uncommitted_sample_count = st.uncommitted_sample_count();
        d.protocol.received_fragment_count = st.received_fragment_count();
        d.protocol.dropped_fragment_count = st.dropped_fragment_count();
        d.protocol.reassembled_sample_count = st.reassembled_sample_count();
        d.protocol.sent_nack_fragment_count = st.sent_nack_fragment_count();
        d.protocol.sent_nack_fragment_bytes = st.sent_nack_fragment_bytes();
        d.protocol.out_of_range_rejected_sample_count = st.out_of_range_rejected_sample_count();
        d.reader_samples_lost_total = reader_lost;
        bool rematch = false;
        if (p == prev.end() || tot.received < p->second.received ||
                tot.fragments_received < p->second.fragments_received ||
                tot.fragments_dropped < p->second.fragments_dropped ||
                tot.nack_frags_sent < p->second.nack_frags_sent) {
            rematch = true;
        } else {
            const ReaderTotals &b = p->second;
            d.fragments_received = tot.fragments_received - b.fragments_received;
            d.fragments_dropped = tot.fragments_dropped - b.fragments_dropped;
            d.nack_frags_sent = tot.nack_frags_sent - b.nack_frags_sent;
            d.samples_received = tot.received - b.received;
            d.duplicates_received = tot.duplicates - b.duplicates;
            d.heartbeats_received = tot.heartbeats - b.heartbeats;
            d.nacks_sent = tot.nacks - b.nacks;
            d.out_of_range_rejected = tot.out_of_range - b.out_of_range;
            d.samples_rejected_local = tot.rejected - b.rejected;
        }
        d.uncommitted_samples =
                static_cast<std::uint32_t>(st.uncommitted_sample_count()); // gauge
        d.reliable_match = reliable;
        next[key] = tot;
        sink.add_reader(peer, d, rematch);
        if (!route_name.empty() || !topic_name.empty()) {
            sink.add_reader_topic(peer, route_name, topic_name, d, rematch);
        }
    }
    prev.swap(next);
}

} // namespace router
