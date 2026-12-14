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
 * @file GatewayTypes.hpp
 * @brief Shared configuration state and WAN presence/config transport seams for
 * the RTI Routing Service ACT WAN Gateway plugin.
 *
 * Keeps `GatewayModel`, `WanCodec`, `PresenceMonitor`, and `LinkStatsCollector`
 * decoupled from Routing Service's `Route` object so model/codec logic can be
 * unit-tested in-process without instantiating a Routing Service session.
 */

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

/// Maximum destination/team tags carried in `WanAudience.destination_ids` (`sequence<string, 16>`).
constexpr std::size_t kMaxParticipantPartitionEntries = 16;

/// Configuration and active team-tag state for one gateway `DomainParticipant` (`lan` or `wan`).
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

/// Return true if `candidate` is a protected identity partition (such as the platform's own `node_name`).
inline bool is_protected_partition_name(const ParticipantState &ps,
                                        const std::string &node_name,
                                        const std::string &candidate) {
    return (ps.team_scoped && candidate == node_name) ||
           std::find(ps.protected_partition_entries.begin(),
                     ps.protected_partition_entries.end(),
                     candidate) != ps.protected_partition_entries.end();
}

/// Top-level node identity, participant table, and route metadata for one gateway instance.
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

/// Synthesized Connext SQL Content-Filtered Topic expression and `%0..%N` parameter vector.
struct WanReceiveFilter {
    std::string expression;
    std::vector<std::string> parameters;
};

/// Mutex-guarded callbacks registered by `PresenceMonitor` for incoming `High_Periodic` frames & deadlines.
struct WanStatusCallbacks {
    std::mutex mutex;
    std::function<void(const dds::core::xtypes::DynamicData &,
                       const dds::sub::SampleInfo &)> data;
    std::function<void(const dds::core::xtypes::DynamicData &)> health_missing;
};

/// Mutex-guarded callback registered by `PresenceMonitor` for incoming `High_State` `RouterConfig` frames.
struct WanConfigCallbacks {
    std::mutex mutex;
    std::function<void(const dds::core::xtypes::DynamicData &,
                       const dds::sub::SampleInfo &)> data;
};

/**
 * @brief Transport seam implemented by `GatewayMonitor` so `PresenceMonitor`
 * can publish and receive `RouterHealth` (on `High_Periodic`) and
 * `RouterConfig` (on `High_State`) over the gateway's shared `WanFrame`
 * channels instead of creating dedicated WAN DDS topics.
 */
class WanPresenceTransport {
public:
    virtual ~WanPresenceTransport() = default;
    /// Bind `High_Periodic` sample and deadline-miss callbacks.
    virtual void bind_status(std::shared_ptr<WanStatusCallbacks> callbacks) = 0;
    /// Return the shared `High_Periodic` `DataWriter` carrying `RouterHealth`.
    virtual dds::pub::DataWriter<dds::core::xtypes::DynamicData> status_writer() const = 0;
    /// Return the shared `High_Periodic` `DataReader` carrying `RouterHealth`.
    virtual dds::sub::DataReader<dds::core::xtypes::DynamicData> status_reader() const = 0;
    /// Write a packed `RouterHealth` `WanFrame` onto `High_Periodic`.
    virtual void write_status(const dds::core::xtypes::DynamicData &frame) {
        status_writer().write(frame);
    }
    /// Bind the `High_State` `RouterConfig` receive callback.
    virtual void bind_config(std::shared_ptr<WanConfigCallbacks> callbacks) = 0;
    /// Write a packed `RouterConfig` `WanFrame` onto `High_State`.
    virtual void write_config(const dds::core::xtypes::DynamicData &frame) = 0;
    /// True if the `RouterConfig` channel uses `TRANSIENT_LOCAL` durability for late joiners.
    virtual bool config_is_transient_local() const { return false; }
    /// Snapshot remote reader CFTs currently matched on each WAN `DataWriter`.
    virtual std::vector<RouterWriterFilterObservation> writer_filter_observations() const = 0;
};

} // namespace router
