#pragma once

// Minimal shared types and transport seams for the standalone RTI Routing
// Service ACT WAN Gateway (replaces legacy custom_router headers).

#include "WanCodec.hpp"
#include "ActTypes.hpp"

#include <algorithm>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

namespace router {

constexpr std::size_t kMaxParticipantPartitionEntries = 16;

struct ParticipantState {
    std::string name;
    std::int32_t domain = 0;
    std::string role;
    std::vector<std::string> participant_partition;
    std::string qos_profile_alias;
    bool team_scoped = false;
    bool team_partitions_on_endpoints = false;
    std::vector<std::string> team_partition;
    bool on_wan = false;
    std::vector<std::string> protected_partition_entries;
};

inline bool is_protected_partition_name(const ParticipantState &ps,
                                        const std::string &node_name,
                                        const std::string &candidate) {
    return (ps.team_scoped && candidate == node_name) ||
           std::find(ps.protected_partition_entries.begin(),
                     ps.protected_partition_entries.end(),
                     candidate) != ps.protected_partition_entries.end();
}

struct RouteConfig {
    std::string node_name;
    std::string node_role;
    std::string router_name;
    std::string wan_contract = "six_channel";
    std::string config_hash;
    std::vector<ParticipantState> participants;
    std::vector<RouterRouteSpec> routes;
    std::string types_xml_path;
    std::vector<std::string> qos_library_paths;
    std::map<std::string, std::string> qos_profiles;
    std::string admin_participant;
    std::string presence_participant;
    int link_stats_period_ms = 1000;
};

struct WanReceiveFilter {
    std::string expression;
    std::vector<std::string> parameters;
};

struct WanStatusCallbacks {
    std::mutex mutex;
    std::function<void(const dds::core::xtypes::DynamicData &,
                       const dds::sub::SampleInfo &)> data;
    std::function<void(const dds::core::xtypes::DynamicData &)> health_missing;
};

struct WanConfigCallbacks {
    std::mutex mutex;
    std::function<void(const dds::core::xtypes::DynamicData &,
                       const dds::sub::SampleInfo &)> data;
};

class WanPresenceTransport {
public:
    virtual ~WanPresenceTransport() = default;
    virtual void bind_status(std::shared_ptr<WanStatusCallbacks> callbacks) = 0;
    virtual dds::pub::DataWriter<dds::core::xtypes::DynamicData> status_writer() const = 0;
    virtual dds::sub::DataReader<dds::core::xtypes::DynamicData> status_reader() const = 0;
    virtual void write_status(const dds::core::xtypes::DynamicData &frame) {
        status_writer().write(frame);
    }
    virtual void bind_config(std::shared_ptr<WanConfigCallbacks> callbacks) = 0;
    virtual void write_config(const dds::core::xtypes::DynamicData &frame) = 0;
    virtual bool config_is_transient_local() const { return false; }
    virtual std::vector<RouterWriterFilterObservation> writer_filter_observations() const = 0;
};

struct IPresencePublisher {
    virtual ~IPresencePublisher() = default;
    virtual void publish_heartbeat(const RouterHealth &hb) = 0;
    virtual void publish_diagnostics(const RouterDiagnostics &snapshot) = 0;
    virtual void publish_mesh_tick() = 0;
};

struct ILinkStatsTick {
    virtual ~ILinkStatsTick() = default;
    virtual void on_link_stats_tick() = 0;
};

} // namespace router
