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
 * @file PresenceMonitor.hpp
 * @brief Peer gateway presence (`ALIVE` / `STALE` / `DEAD`), passive RTT, and
 * reliable `RouterConfig` CFT synchronization.
 *
 * Piggybacks gateway presence and diagnostics onto the shared 6-channel
 * `WanFrame` transport (via `WanPresenceTransport`) without creating extra WAN
 * DDS topics:
 *   - `RouterHealth` (periodic heartbeat on `High_Periodic`, 5 s cadence):
 *       Carries compact process/route health plus `peers_seen` acknowledgments
 *       used by `HeartbeatRtt` to compute passive round-trip time without
 *       dedicated ping/pong traffic.
 *   - `RouterConfig` (event-driven / `TRANSIENT_LOCAL` state on `High_State`):
 *       Carries per-writer Content-Filtered Topic observations
 *       (`WanWriterObservations.hpp`) and compact route summaries only when
 *       they change, keeping periodic heartbeats small.
 *
 * Peer presence state machine (`<node>/<router>` identity):
 *   - Valid `High_Periodic` sample received         -> `PRESENCE_ALIVE`
 *   - `Deadline` missed (or age >= reader deadline) -> `PRESENCE_STALE`
 *   - `STALE` and silent >= `act.presence.dead_timeout_sec` -> `PRESENCE_DEAD`
 *   - `DEAD` for `kDeadPeerRetentionMs` (60 s)      -> forgotten from roster
 */

#pragma once

#include "HeartbeatRtt.hpp"
#include "StatusDeadlineQueue.hpp"
#include "GatewayTypes.hpp"
#include "WanStatsPoll.hpp"

#include "ActTypes.hpp"

#include <dds/dds.hpp>

#include <atomic>
#include <chrono>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

namespace router {

const int kHeartbeatPeriodMs = 5000;          ///< Outbound `RouterHealth` cadence (5 s).
const int kMeshPublishPeriodMs = 500;         ///< Outbound LAN `GwStatus` cadence (0.5 s).
const int kRouterConfigSnapshotPeriodMs = 30000;  ///< Fallback refresh if `RouterConfig` is volatile.
const int kDeadPeerRetentionMs = 60000;       ///< Retention window for `DEAD` peers before pruning (60 s).

/**
 * @brief Maintains the peer gateway roster, passive heartbeat RTT, and remote
 * CFT configuration cache for `GatewayMonitor`.
 */
class PresenceMonitor : public IWanStatsSource {
public:
    /**
     * @brief Bind callbacks onto `shared_status` and read deadline/timeout
     * parameters (`Deadline` policy and `act.presence.dead_timeout_sec`
     * property) directly from `health_reader_qos`.
     */
    PresenceMonitor(const std::string &node_name,
                    const std::string &router_name,
                    const dds::sub::qos::DataReaderQos &health_reader_qos,
                    WanPresenceTransport &shared_status,
                    const WanCodec &shared_codec);

    ~PresenceMonitor();

    /**
     * @brief Stamp `peers_seen` + RTT acknowledgments onto `hb`, publish any
     * updated `RouterConfig` on `High_State`, and send `RouterHealth` on `High_Periodic`.
     */
    void publish_heartbeat(const RouterHealth &hb);

    /// Append a `receive_policy` JSONL delivery-audit record when `NODE_DEBUG_DIR` + `ACT_RUN_ID` are set.
    void log_receive_policy_audit(const std::string& profile,
                                  const std::vector<std::string>& members,
                                  const std::vector<std::string>& report_topics,
                                  const std::map<std::string, std::map<std::string, bool>>& overrides,
                                  const std::vector<std::string>& observed_sources);

    /// Apply pending deadline/timeout transitions, prune expired `DEAD` peers, and snapshot the mesh roster.
    RouterMeshStatus mesh_snapshot();

    /// `IWanStatsSource` override — folds passive `HeartbeatRtt` measurements into `sink`.
    void collect_wan_stats(LinkStatsSink &sink) override;

    /// Unbind `shared_status` callbacks so no late frames invoke `this` during teardown.
    void shutdown();

private:
    /// Cached summary and monotonic timing state for one discovered peer gateway.
    struct PeerEntry {
        RouterHealth last_summary;
        RouterPresenceState presence = RouterPresenceState::PRESENCE_ALIVE;
        std::chrono::steady_clock::time_point last_status_received;
        std::chrono::steady_clock::time_point last_health_received;
        std::chrono::steady_clock::time_point last_filters_received;
        std::chrono::steady_clock::time_point stale_since;
        std::chrono::steady_clock::time_point dead_since;
    };

    /// Cached `RouterConfig` snapshot received on `High_State` for one `(router, session_id)`.
    struct ConfigEntry {
        RouterConfig snapshot;
        std::chrono::steady_clock::time_point received;
    };

    /// Publish `RouterConfig` onto `High_State` whenever local CFT observations or route summaries change.
    void publish_router_config(const RouterHealth& hb);
    /// Validate and cache an incoming `RouterConfig` frame from `High_State`.
    void on_router_config_data(const dds::core::xtypes::DynamicData& frame,
                               const dds::sub::SampleInfo& info);
    /// Overlay cached `RouterConfig` (`wan_writer_filters` + `routes`) onto `peer` (`roster_mutex_` held).
    void apply_router_config_locked(PeerEntry& peer);
    /// Decode a `RouterHealth` frame, feed `HeartbeatRtt`, and update `roster_`.
    void on_health_sample(const dds::core::xtypes::DynamicData& frame,
                          const dds::sub::SampleInfo& info);
    /// Credit peer reachability on any valid `High_Periodic` frame, delegating `RouterHealth` to `on_health_sample`.
    void on_status_data(const dds::core::xtypes::DynamicData& frame,
                        const dds::sub::SampleInfo& info);
    /// Transition overdue `ALIVE` peers to `STALE` and expired `STALE` peers to `DEAD`.
    void apply_status_deadlines();
    /// Unpack `sample` into `RouterHealth` and verify envelope/payload identity & audit consistency.
    RouterHealth decode_health(const dds::core::xtypes::DynamicData &sample) const;
    /// Append a `"sent"` or `"received"` `RouterHealth` audit record to `events.jsonl` if enabled.
    void log_router_health_audit(const std::string &event, const RouterHealth &hb);
    /// Erase `DEAD` peers retained longer than `kDeadPeerRetentionMs` (`roster_mutex_` held).
    bool prune_dead_locked();
    /// Assemble a read-only `RouterMeshStatus` view of `roster_` (`roster_mutex_` held).
    RouterMeshStatus build_mesh_locked();

    std::string node_name_;
    std::string router_name_;
    std::string identity_; // "<node>/<router>"
    const std::uint64_t health_session_;
    HeartbeatRtt rtt_;
    std::size_t heartbeat_peer_cursor_ = 0;
    WanPresenceTransport &shared_status_;
    WanCodec status_codec_;
    std::shared_ptr<WanStatusCallbacks> status_callbacks_;
    std::shared_ptr<WanConfigCallbacks> config_callbacks_;
    std::shared_ptr<StatusDeadlineQueue> status_deadlines_ =
            std::make_shared<StatusDeadlineQueue>(std::size_t{HeartbeatRtt::peer_cap});
    std::chrono::nanoseconds health_deadline_{0};
    std::chrono::seconds dead_timeout_{0};

    dds::pub::DataWriter<dds::core::xtypes::DynamicData> health_writer_;
    dds::sub::DataReader<dds::core::xtypes::DynamicData> health_reader_;

    std::mutex audit_mutex_;
    std::string audit_path_;
    std::string audit_run_id_;
    uint64_t policy_audit_sequence_ = 0;

    mutable std::mutex roster_mutex_;
    RouterHealth last_published_health_;
    std::chrono::steady_clock::time_point last_health_published_at_;
    std::chrono::steady_clock::time_point last_filters_published_at_;
    RouterConfig last_published_config_;
    std::map<std::string, std::map<std::uint64_t, ConfigEntry>> configurations_;
    std::map<std::string, PeerEntry> roster_;
    std::uint64_t mesh_revision_ = 0;
    bool duplicate_identity_warned_ = false;
    bool heartbeat_peers_truncated_ = false;
    bool mesh_peers_truncated_ = false;
    std::atomic<bool> shut_down_;
};

} // namespace router
