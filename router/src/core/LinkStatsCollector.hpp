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
 * @file LinkStatsCollector.hpp
 * @brief Entity-free per-peer aggregator of WAN RTPS link counters and passive
 * heartbeat RTT for inclusion in LAN `GwStatus`.
 */
#pragma once

#include "GatewayTypes.hpp"
#include "LinkStatsSink.hpp"

#include <atomic>
#include <chrono>
#include <string>
#include <vector>

namespace router {

const int kLinkStatsPeriodMs = 1000;  ///< Default RTPS link-stats sampling interval (1 s).

/**
 * @brief Polls registered `IWanStatsSource` instances (`GatewayMonitor` +
 * `PresenceMonitor`) and rolls up per-peer `RouterLinkStats` snapshots.
 */
class LinkStatsCollector : public IWanStatsRegistry {
public:
    /// Construct collector tagged with `observer_router` (`<node>/<router>`) and `network` (`wan`).
    LinkStatsCollector(const std::string &observer_router,
                       const std::string &network,
                       int period_ms = kLinkStatsPeriodMs);
    ~LinkStatsCollector();

    /// Register a stats source (idempotent; session-thread only).
    void register_source(IWanStatsSource *source) override;

    /// Unregister a stats source (session-thread only).
    void unregister_source(IWanStatsSource *source) override;

    /// Poll all registered sources and return one `RouterLinkStats` snapshot per matched peer.
    std::vector<RouterLinkStats> collect_snapshots();

    /// Clear registered sources and disable further polling during teardown.
    void shutdown();

private:
    std::string observer_router_;
    std::string network_;
    int period_ms_;
    std::vector<IWanStatsSource *> sources_;
    std::uint64_t capture_seq_ = 0;
    std::chrono::steady_clock::time_point last_tick_;
    bool have_last_tick_ = false;
    std::atomic<bool> shut_down_;
};

} // namespace router
