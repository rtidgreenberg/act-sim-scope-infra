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

// ---------------------------------------------------------------------------
// GatewayMonitor — LAN-only control plane & health/link monitoring.
//
// Exposes two strictly local LAN interfaces (never forwarded over the WAN):
//   1. Control In:  Connext Request-Reply service "GatewayControl" (5 ops:
//      GW_SET_TEAMS, GW_SET_SUBSCRIPTIONS, GW_SET_PUBLICATIONS,
//      GW_SET_BANDWIDTH_BPS, GW_GET_TOPICS).
//   2. Status Out:  Single unified LAN topic "GwStatus" (active teams,
//      publications, subscriptions, bandwidth, local process health, peer
//      presence/RTT, and RTPS link stats). Compact process health is also
//      folded into the 5 s RouterHealth heartbeat on High_Periodic.
// ---------------------------------------------------------------------------

#include "GatewayModel.hpp"
#include "GatewayPorts.hpp"
#include "core/LinkStatsCollector.hpp"
#include "core/PresenceMonitor.hpp"

#include <rti/request/Replier.hpp>
#include <rti/routing/processor/Route.hpp>

namespace act_rs {

class GatewayMonitor : public router::WanPresenceTransport,
                       public router::IWanStatsSource {
public:
    using Data = dds::core::xtypes::DynamicData;
    using Route = rti::routing::processor::Route;

    GatewayMonitor(
            Route &route,
            GatewayModel &model,
            router::WanCodec &codec,
            dds::core::QosProvider types,
            GatewayPorts *ports = nullptr);
    ~GatewayMonitor();
    void tick();
    void record_dispatch_us(uint32_t elapsed_us);
    void received(
            const std::string &family,
            const Data &frame,
            const dds::sub::SampleInfo &info);
    void forwarded(const std::string &topic, bool source, bool valid);
    void failed(
            const std::string &topic,
            bool source,
            const std::string &error,
            bool timeout);
    static void apply_model(
            Route &route,
            GatewayModel &current,
            GatewayModel next);
    void policy_changed();
    void policy_applied();

    void bind_status(
            std::shared_ptr<router::WanStatusCallbacks> callbacks) override;
    void bind_config(
            std::shared_ptr<router::WanConfigCallbacks> callbacks) override;
    dds::pub::DataWriter<Data> status_writer() const override;
    dds::sub::DataReader<Data> status_reader() const override;
    void write_status(const Data &frame) override;
    void write_config(const Data &frame) override;
    bool config_is_transient_local() const override
    {
        return true;
    }
    std::vector<RouterWriterFilterObservation> writer_filter_observations()
            const override;
    void collect_wan_stats(router::LinkStatsSink &sink) override;

private:
    struct Counters {
        uint64_t samples = 0;
        uint64_t lifecycle = 0;
        uint64_t timeouts = 0;
        std::string error;
    };
    RouterStatus snapshot() const;
    void control_request(
            const GatewayControlRequest &request,
            const dds::sub::SampleInfo &request_info);
    void update_teams(const std::vector<std::string> &teams);
    void check_deadline();
    static std::string key(const std::string &topic, bool source);

    Route &route_;
    GatewayPorts *ports_;
    GatewayModel &model_;
    router::WanCodec &codec_;
    rti::core::cond::AsyncWaitSet waitset_;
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
