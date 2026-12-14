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

#pragma once

/**
 * @file GatewayMonitor.hpp
 * @brief LAN-only control plane (`GatewayControl` RPC) and health/link monitor
 * (`GwStatus` + WAN `RouterHealth` / `RouterConfig`).
 *
 * Exposes two strictly local LAN interfaces (never forwarded over the WAN):
 *   1. Control In:  Connext Request-Reply service `"GatewayControl"` (5 ops:
 *      `GW_SET_TEAMS`, `GW_SET_SUBSCRIPTIONS`, `GW_SET_PUBLICATIONS`,
 *      `GW_SET_BANDWIDTH_BPS`, `GW_GET_TOPICS`).
 *   2. Status Out:  Single unified LAN topic `"GwStatus"` (`RouterStatus`:
 *      active teams, publications, subscriptions, bandwidth, local process
 *      health, peer presence/RTT, and RTPS link stats). Compact process health
 *      is also folded into the 5 s `RouterHealth` heartbeat on `High_Periodic`.
 */

#include "GatewayModel.hpp"
#include "GatewayPorts.hpp"
#include "core/LinkStatsCollector.hpp"
#include "core/PresenceMonitor.hpp"

#include <rti/request/Replier.hpp>
#include <rti/routing/processor/Route.hpp>

namespace act_rs {

/**
 * @brief Coordinates runtime `GatewayControl` RPC handling, live Connext CFT &
 * FlowController updates, RTPS link-stats polling, and `PresenceMonitor` I/O.
 */
class GatewayMonitor : public router::WanPresenceTransport,
                       public router::IWanStatsSource {
public:
    using Data = dds::core::xtypes::DynamicData;
    using Route = rti::routing::processor::Route;

    /// Initialize `PresenceMonitor`, `LinkStatsCollector`, and the LAN `GatewayControl` replier.
    GatewayMonitor(
            Route &route,
            GatewayModel &model,
            router::WanCodec &codec,
            GatewayPorts *ports = nullptr);
    ~GatewayMonitor();

    /// Periodic control-plane tick: drain RPC requests, check deadlines, publish `GwStatus` & `RouterHealth`.
    void tick();

    /// Accumulate duration (microseconds) of one `GatewayHub::pump()` execution for health telemetry.
    void record_dispatch_us(uint32_t elapsed_us);

    /// Route an incoming `RouterHealth` / `High_Periodic` or `RouterConfig` frame to `PresenceMonitor`.
    void received(
            const std::string &family,
            const Data &frame,
            const dds::sub::SampleInfo &info);

    /// Increment per-topic forwarded sample (`valid=true`) or lifecycle (`valid=false`) counters.
    void forwarded(const std::string &topic, bool source, bool valid);

    /// Record a write timeout (`timeout=true`) or error message (`timeout=false`) on `topic`.
    void failed(
            const std::string &topic,
            bool source,
            const std::string &error,
            bool timeout);

    /**
     * @brief Push `next`'s synthesized Content-Filtered Topic expressions and
     * parameters onto all 6 `wan_in_<family>` `ContentFilteredTopic` handles,
     * rolling back all 6 channels if any update throws.
     */
    static void apply_model(
            Route &route,
            GatewayModel &current,
            GatewayModel next);

    /// Bump `revision_` and force immediate `GwStatus` and `RouterHealth` publication on the next `tick()`.
    void policy_changed();

    /// Emit a `receive_policy` audit record when active teams, publications, or subscriptions change.
    void policy_applied();

    // -- router::WanPresenceTransport overrides ----------------------------

    /// Register `PresenceMonitor`'s `High_Periodic` data and deadline callbacks.
    void bind_status(
            std::shared_ptr<router::WanStatusCallbacks> callbacks) override;

    /// Register `PresenceMonitor`'s `High_State` `RouterConfig` callback.
    void bind_config(
            std::shared_ptr<router::WanConfigCallbacks> callbacks) override;

    /// Return the shared `wan_out_High_Periodic` `DataWriter` carrying `RouterHealth`.
    dds::pub::DataWriter<Data> status_writer() const override;

    /// Return the shared `wan_in_High_Periodic` `DataReader` carrying `RouterHealth`.
    dds::sub::DataReader<Data> status_reader() const override;

    /// Publish a packed `RouterHealth` `WanFrame` onto `High_Periodic`.
    void write_status(const Data &frame) override;

    /// Publish a packed `RouterConfig` `WanFrame` onto `High_State`.
    void write_config(const Data &frame) override;

    /// `High_State` uses `TRANSIENT_LOCAL` durability, so late joiners receive `RouterConfig` automatically.
    bool config_is_transient_local() const override
    {
        return true;
    }

    /// Snapshot matched remote reader CFTs across all 6 `wan_out_<family>` writers.
    std::vector<RouterWriterFilterObservation> writer_filter_observations()
            const override;

    // -- router::IWanStatsSource override ----------------------------------

    /// Poll per-peer RTPS writer/reader protocol deltas across all 6 WAN channels.
    void collect_wan_stats(router::LinkStatsSink &sink) override;

private:
    /// Per-direction (`tx:<topic>` / `rx:<topic>`) forwarding counters and last error.
    struct Counters {
        uint64_t samples = 0;
        uint64_t lifecycle = 0;
        uint64_t timeouts = 0;
        std::string error;
    };

    /// Build a complete `RouterStatus` snapshot for `GwStatus` and `RouterHealth` rollups.
    RouterStatus snapshot() const;

    /// Populate `GatewayPublication` and `GatewaySubscription` lists (shared by `snapshot()` and RPC replies).
    template <typename PubSeq, typename SubSeq>
    void populate_endpoint_summaries(
            bool query_matched,
            PubSeq &publications,
            SubSeq &subscriptions) const;

    /// Execute one `GatewayControlRequest` RPC and send its correlated `GatewayControlReply`.
    void control_request(
            const GatewayControlRequest &request,
            const dds::sub::SampleInfo &request_info);

    /// Apply `GW_SET_TEAMS` when team membership changes or a prior filter error is present.
    void update_teams(const std::vector<std::string> &teams);

    /// Poll `requested_deadline_missed_status` on `wan_in_High_Periodic` for missed `RouterHealth` instances.
    void check_deadline();

    /// Format counter map key (`tx:<topic>` or `rx:<topic>`).
    static std::string key(const std::string &topic, bool source);

    Route &route_;
    GatewayPorts *ports_;
    GatewayModel &model_;
    router::WanCodec &codec_;
    std::shared_ptr<router::WanStatusCallbacks> status_callbacks_;
    std::shared_ptr<router::WanConfigCallbacks> config_callbacks_;
    bool policy_audited_ = false;
    std::string audited_profile_;
    std::vector<std::string> audited_teams_;
    std::map<std::string, SourceSubscription> audited_subscriptions_;
    std::vector<std::string> audited_publications_;
    std::unique_ptr<router::PresenceMonitor> presence_;
    std::unique_ptr<router::LinkStatsCollector> links_;
    std::unique_ptr<
            rti::request::Replier<GatewayControlRequest, GatewayControlReply>>
            control_replier_;
    std::map<std::string, Counters> counters_;
    std::map<std::string, std::map<std::string, router::WriterTotals>>
            writer_previous_;
    std::map<std::string, std::map<std::string, router::ReaderTotals>>
            reader_previous_;
    std::chrono::steady_clock::time_point last_status_ { };
    std::chrono::steady_clock::time_point last_heartbeat_ { };
    std::chrono::steady_clock::time_point last_links_ { };
    std::chrono::steady_clock::time_point last_cpu_wall_ { };
    uint64_t last_cpu_us_ = 0;
    uint64_t dispatch_count_ = 0;
    uint64_t dispatch_sum_us_ = 0;
    uint32_t dispatch_max_us_ = 0;
    double last_cpu_pct_ = 0.0;
    uint64_t last_rss_kib_ = 0;
    uint32_t last_dispatch_avg_us_ = 0;
    uint32_t last_dispatch_max_us_ = 0;
    uint32_t last_wan_writer_q_ = 0;
    uint32_t last_wan_reader_q_ = 0;
    std::vector<RouterLinkStats> last_link_stats_;
    uint64_t revision_ = 1;
    uint64_t heartbeat_ = 0;
    int deadline_total_ = 0;
    std::string command_id_;
};

}  // namespace act_rs
