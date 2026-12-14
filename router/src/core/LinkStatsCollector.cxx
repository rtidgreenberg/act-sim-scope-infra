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

// LinkStatsCollector.cxx — Aggregates per-peer RTPS protocol deltas and passive
// heartbeat RTT across registered `IWanStatsSource` instances.

#include "LinkStatsCollector.hpp"
#include "WanLinkDeltas.hpp"

#include <algorithm>
#include <limits>

namespace router {

namespace {

/// Current wall-clock epoch timestamp in nanoseconds for `capture_timestamp`.
std::int64_t now_unix_ns() {
    return static_cast<std::int64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(
                    std::chrono::system_clock::now().time_since_epoch())
                    .count());
}

/**
 * @brief In-memory `LinkStatsSink` folding writer/reader RTPS deltas and
 * passive RTT from multiple WAN channels into one `RouterLinkStats` per peer.
 */
class Accumulator : public LinkStatsSink {
public:
    std::map<std::string, RouterLinkStats> records;

    /// Lookup or zero-initialize the `RouterLinkStats` entry for `peer`.
    RouterLinkStats &record_for(const std::string &peer) {
        std::map<std::string, RouterLinkStats>::iterator it = records.find(peer);
        if (it != records.end()) {
            return it->second;
        }

        RouterLinkStats r; // value-initialized: all counters zero, flag false
        r.peer_router = peer;
        return records.emplace(peer, r).first->second;
    }

    /// Record passive `HeartbeatRtt` min/max/mean/last RTT metrics for `peer`.
    void add_rtt(const std::string &peer, const RttLinkStats &d) override {
        RouterLinkStats &r = record_for(peer);
        r.rtt_count = d.count;
        if (d.count) {
            r.rtt_min_us = d.min_us;
            r.rtt_max_us = d.max_us;
            r.rtt_mean_us = static_cast<std::uint32_t>(d.sum_us / d.count);
        }
        r.rtt_valid = d.valid;
        r.rtt_last_us = d.last_rtt_us;
        r.rtt_last_sample_age_ms = d.last_sample_age_ms;
        r.rtt_last_ack_age_us = d.last_ack_age_us;
    }

    /// Sum writer-side RTPS interval deltas across all WAN channels matched with `peer`.
    void add_writer(const std::string &peer, const WriterLinkDeltas &d,
                    bool rematch) override {
        RouterLinkStats &r = record_for(peer);
        r.pushed_samples = r.pushed_samples + d.pushed_samples;
        r.pushed_fragment_bytes = r.pushed_fragment_bytes + d.pushed_fragment_bytes;
        r.pulled_samples = r.pulled_samples + d.pulled_samples;
        r.pulled_fragment_bytes = r.pulled_fragment_bytes + d.pulled_fragment_bytes;
        r.nacks_received = r.nacks_received + d.nacks_received;
        r.nack_frags_received = r.nack_frags_received + d.nack_frags_received;
        r.heartbeats_sent = r.heartbeats_sent + d.heartbeats_sent;
        r.samples_rejected_remote = r.samples_rejected_remote + d.samples_rejected_remote;
        if (rematch) {
            r.rediscovery_in_interval = true;
        }
    }

    /// Sum reader-side RTPS interval deltas (and max `uncommitted_samples` gauge) for `peer`.
    void add_reader(const std::string &peer, const ReaderLinkDeltas &d,
                    bool rematch) override {
        RouterLinkStats &r = record_for(peer);
        r.samples_received = r.samples_received + d.samples_received;
        r.fragments_received += d.fragments_received;
        r.fragments_dropped += d.fragments_dropped;
        r.nack_frags_sent += d.nack_frags_sent;
        r.duplicates_received = r.duplicates_received + d.duplicates_received;
        r.heartbeats_received = r.heartbeats_received + d.heartbeats_received;
        r.nacks_sent = r.nacks_sent + d.nacks_sent;
        r.out_of_range_rejected = r.out_of_range_rejected + d.out_of_range_rejected;
        r.samples_rejected_local = r.samples_rejected_local + d.samples_rejected_local;
        r.uncommitted_samples = std::max(r.uncommitted_samples, d.uncommitted_samples);
        if (rematch) {
            r.rediscovery_in_interval = true;
        }
    }

    /// Append per-channel writer protocol detail row for `peer`.
    void add_writer_topic(const std::string &peer, const std::string &route_name,
                          const std::string &topic_name, const WriterLinkDeltas &d,
                          bool rematch) override {
        RouterLinkTopicStats stats;
        stats.route_name = route_name;
        stats.topic_name = topic_name;
        stats.direction = "writer";
        stats.writer_protocol.push_back(d.protocol);
        stats.reliable_match = d.reliable_match;
        stats.rediscovery_in_interval = rematch;
        stats.pushed_samples = d.pushed_samples;
        stats.pushed_fragment_bytes = d.pushed_fragment_bytes;
        stats.pulled_samples = d.pulled_samples;
        stats.pulled_fragment_bytes = d.pulled_fragment_bytes;
        stats.nacks_received = d.nacks_received;
        stats.nack_frags_received = d.nack_frags_received;
        stats.heartbeats_sent = d.heartbeats_sent;
        stats.samples_rejected_remote = d.samples_rejected_remote;
        record_for(peer).topic_stats.push_back(stats);
    }

    /// Append per-channel reader protocol detail row for `peer`.
    void add_reader_topic(const std::string &peer, const std::string &route_name,
                          const std::string &topic_name, const ReaderLinkDeltas &d,
                          bool rematch) override {
        RouterLinkTopicStats stats;
        stats.route_name = route_name;
        stats.topic_name = topic_name;
        stats.direction = "reader";
        stats.reader_protocol.push_back(d.protocol);
        stats.reliable_match = d.reliable_match;
        stats.reader_samples_lost_total = d.reader_samples_lost_total;
        stats.fragments_received = d.fragments_received;
        stats.fragments_dropped = d.fragments_dropped;
        stats.nack_frags_sent = d.nack_frags_sent;
        stats.rediscovery_in_interval = rematch;
        stats.samples_received = d.samples_received;
        stats.duplicates_received = d.duplicates_received;
        stats.heartbeats_received = d.heartbeats_received;
        stats.nacks_sent = d.nacks_sent;
        stats.out_of_range_rejected = d.out_of_range_rejected;
        stats.samples_rejected_local = d.samples_rejected_local;
        stats.uncommitted_samples = d.uncommitted_samples;
        record_for(peer).topic_stats.push_back(stats);
    }
};

} // namespace

// Initialize observer identity and nominal polling interval.
LinkStatsCollector::LinkStatsCollector(
        const std::string &observer_router,
        const std::string &network,
        int period_ms)
        : observer_router_(observer_router),
          network_(network),
          period_ms_(period_ms > 0 ? period_ms : kLinkStatsPeriodMs),
          shut_down_(false) {}

// Ensure registered sources are cleared on destruction.
LinkStatsCollector::~LinkStatsCollector() {
    shutdown();
}

// Clear all registered `IWanStatsSource` pointers and mark collector shut down.
void LinkStatsCollector::shutdown() {
    if (shut_down_.exchange(true)) {
        return;
    }
    sources_.clear();
}

// Append `source` if non-null and not already registered.
void LinkStatsCollector::register_source(IWanStatsSource *source) {
    if (source == nullptr) {
        return;
    }
    if (std::find(sources_.begin(), sources_.end(), source) == sources_.end()) {
        sources_.push_back(source);
    }
}

// Remove `source` from `sources_`.
void LinkStatsCollector::unregister_source(IWanStatsSource *source) {
    sources_.erase(std::remove(sources_.begin(), sources_.end(), source),
                   sources_.end());
}

// Poll every registered `IWanStatsSource` into `Accumulator` and stamp `capture_seq` / `interval_ms`.
std::vector<RouterLinkStats> LinkStatsCollector::collect_snapshots() {
    std::vector<RouterLinkStats> out;
    if (shut_down_.load()) {
        return out;
    }
    const auto now = std::chrono::steady_clock::now();
    std::uint32_t interval_ms = static_cast<std::uint32_t>(period_ms_);
    if (have_last_tick_) {
        interval_ms = static_cast<std::uint32_t>(
                std::chrono::duration_cast<std::chrono::milliseconds>(now - last_tick_)
                        .count());
    }
    last_tick_ = now;
    have_last_tick_ = true;

    Accumulator acc;
    for (IWanStatsSource *source : sources_) {
        source->collect_wan_stats(acc);
    }

    const std::int64_t capture_ts = now_unix_ns();
    ++capture_seq_;
    out.reserve(acc.records.size());
    for (std::map<std::string, RouterLinkStats>::iterator it = acc.records.begin();
         it != acc.records.end(); ++it) {
        RouterLinkStats &s = it->second;
        s.observer_router = observer_router_;
        s.network = network_;
        s.capture_seq = capture_seq_;
        s.capture_timestamp = capture_ts;
        s.interval_ms = interval_ms;
        out.push_back(s);
    }
    return out;
}

} // namespace router
