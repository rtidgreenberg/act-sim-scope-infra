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
 * @file LinkStatsSink.hpp
 * @brief Per-peer RTPS protocol counter delta and passive RTT sink interfaces.
 *
 * Connext's per-matched-endpoint RTPS protocol status getters
 * (`matched_subscription_datawriter_protocol_status` and
 * `matched_publication_datareader_protocol_status`) live on typed
 * `DataWriter<T>` / `DataReader<T>` handles (`DynamicData` in the gateway).
 * Each stats source (`GatewayMonitor` for the 6 WAN channels and
 * `PresenceMonitor` for passive heartbeat RTT) implements `IWanStatsSource`
 * and folds interval deltas into `LinkStatsSink`, which `LinkStatsCollector`
 * aggregates by peer router name (`<node>/<router>`) for `GwStatus`.
 */

#pragma once

#include <cstdint>
#include <limits>
#include <string>

namespace router {

struct WriterLinkDeltas;
struct ReaderLinkDeltas;

/// Interval min/max/sum and latest sample metadata from `HeartbeatRtt`.
struct RttLinkStats {
    std::uint32_t count = 0;
    std::uint32_t min_us = std::numeric_limits<std::uint32_t>::max();
    std::uint32_t max_us = 0;
    std::uint64_t sum_us = 0;
    bool valid = false;
    std::uint32_t last_sample_age_ms = 0;
    std::uint32_t last_rtt_us = 0;
    std::uint64_t last_ack_age_us = 0;
};

/**
 * @brief Accumulator interface receiving per-peer interval deltas.
 * `rematch = true` marks a newly discovered matched handle or an RTPS counter
 * reset so downstream consumers can distinguish steady-state traffic from
 * `TRANSIENT_LOCAL` replay bursts.
 */
class LinkStatsSink {
public:
    virtual ~LinkStatsSink() {}
    /// Fold writer-side RTPS interval deltas for `peer`.
    virtual void add_writer(const std::string &peer, const WriterLinkDeltas &d,
                            bool rematch) = 0;
    /// Fold reader-side RTPS interval deltas for `peer`.
    virtual void add_reader(const std::string &peer, const ReaderLinkDeltas &d,
                            bool rematch) = 0;
    /// Fold passive heartbeat RTT statistics for `peer`.
    virtual void add_rtt(const std::string &, const RttLinkStats &) {}
    /// Record per-channel writer protocol detail for `peer`.
    virtual void add_writer_topic(const std::string &, const std::string &, const std::string &,
                                  const WriterLinkDeltas &, bool) {}
    /// Record per-channel reader protocol detail for `peer`.
    virtual void add_reader_topic(const std::string &, const std::string &, const std::string &,
                                  const ReaderLinkDeltas &, bool) {}
};

/// Polled once per link-stats interval on the Routing Service session thread.
struct IWanStatsSource {
    virtual ~IWanStatsSource() {}
    /// Poll WAN endpoint statuses and fold interval deltas into `sink`.
    virtual void collect_wan_stats(LinkStatsSink &sink) = 0;
};

/// Registration interface implemented by `LinkStatsCollector`.
struct IWanStatsRegistry {
    virtual ~IWanStatsRegistry() {}
    /// Register an `IWanStatsSource` to be polled on each link-stats tick.
    virtual void register_source(IWanStatsSource *source) = 0;
    /// Remove a previously registered `IWanStatsSource`.
    virtual void unregister_source(IWanStatsSource *source) = 0;
};

} // namespace router
