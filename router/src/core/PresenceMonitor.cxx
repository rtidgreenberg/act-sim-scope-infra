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

// PresenceMonitor.cxx — Peer presence, passive RTT, and CFT snapshot sync over
// the gateway's shared WanFrame channels (`High_Periodic` and `High_State`).

#include "PresenceMonitor.hpp"

#include <rti/config/Logger.hpp>
#include "WanPolicy.hpp"

#include <dds/sub/ddssub.hpp>
#include <rti/sub/discoveryImpl.hpp>
#include <cstdlib>
#include <fstream>
#include <random>
#include <set>
#include <sstream>

namespace router {

namespace {

/// Convert a `steady_clock::time_point` to integer microseconds for `HeartbeatRtt`.
std::int64_t monotonic_us(std::chrono::steady_clock::time_point time) {
    return std::chrono::duration_cast<std::chrono::microseconds>(
            time.time_since_epoch()).count();
}

/// Compare two `RouterConfig` payloads ignoring per-publication sequence and timestamp fields.
bool same_config_contents(RouterConfig a, RouterConfig b) {
    a.snapshot_seq = b.snapshot_seq = 0;
    a.send_timestamp = b.send_timestamp = 0;
    for (auto& writer : a.wan_writer_filters) writer.observed_at_ns = 0;
    for (auto& writer : b.wan_writer_filters) writer.observed_at_ns = 0;
    return a == b;
}

/// Generate a nonzero 64-bit random session token distinguishing process restarts.
std::uint64_t new_health_session() {
    std::random_device entropy;
    for (int attempt = 0; attempt < 8; ++attempt) {
        const auto token = (static_cast<std::uint64_t>(entropy()) << 32) | entropy();
        if (token) return token;
    }
    throw std::runtime_error("Unable to generate a nonzero RouterHealth session token");
}

/// Stringify a DDS `InstanceHandle` for map lookups and diagnostic logs.
std::string handle_string(const dds::core::InstanceHandle &handle) {
    std::ostringstream os;
    os << handle;
    return os.str();
}

/// Return concise log label (`ALIVE`, `STALE`, `DEAD`) for `RouterPresenceState`.
const char *presence_name(RouterPresenceState s) {
    switch (s) {
    case RouterPresenceState::PRESENCE_ALIVE: return "ALIVE";
    case RouterPresenceState::PRESENCE_STALE: return "STALE";
    case RouterPresenceState::PRESENCE_DEAD:  return "DEAD";
    }
    return "?";
}

/// Current wall-clock epoch time in nanoseconds for JSONL delivery-audit records.
std::int64_t now_unix_ns() {
    return static_cast<std::int64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::system_clock::now().time_since_epoch()).count());
}

/// Strip trailing `\r` / `\n` from a single-line file value.
std::string trim_newline(std::string value) {
    while (!value.empty() && (value.back() == '\n' || value.back() == '\r')) {
        value.pop_back();
    }
    return value;
}

/// Read the active test/mesh `run_id` from `ACT_RUN_ID` or `<debug_dir>/run_id`.
std::string read_run_id(const std::string &debug_dir) {
    const char *env = std::getenv("ACT_RUN_ID");
    if (env != nullptr && *env != '\0') {
        return env;
    }
    if (debug_dir.empty()) {
        return "";
    }
    std::ifstream input(debug_dir + "/run_id");
    std::string value;
    std::getline(input, value);
    return trim_newline(value);
}

/// Escape control characters, quotes, and backslashes for JSON string literals.
std::string json_escape(const std::string &value) {
    std::string out;
    out.reserve(value.size() + 8);
    for (char c : value) {
        switch (c) {
        case '\\': out += "\\\\"; break;
        case '"': out += "\\\""; break;
        case '\b': out += "\\b"; break;
        case '\f': out += "\\f"; break;
        case '\n': out += "\\n"; break;
        case '\r': out += "\\r"; break;
        case '\t': out += "\\t"; break;
        default: out.push_back(c); break;
        }
    }
    return out;
}

/// Extract the `<node>` prefix before `'/'` from a `"<node>/<router>"` identity string.
std::string node_from_router(const std::string &router) {
    const std::string::size_type slash = router.find('/');
    return slash == std::string::npos ? router : router.substr(0, slash);
}

} // namespace

// Validate `act.presence.dead_timeout_sec` > reader `Deadline` and register status/config callbacks.
PresenceMonitor::PresenceMonitor(const std::string &node_name,
                                 const std::string &router_name,
                                 const dds::sub::qos::DataReaderQos &health_reader_qos,
                                 WanPresenceTransport &shared_status,
                                 const WanCodec &shared_codec)
        : node_name_(node_name),
          router_name_(router_name),
          identity_(node_name + "/" + router_name),
          health_session_(new_health_session()),
          rtt_(health_session_),
          shared_status_(shared_status),
          status_codec_(shared_codec),
          health_writer_(shared_status.status_writer()),
          health_reader_(shared_status.status_reader()),
          shut_down_(false) {
    const char *debug_dir = std::getenv("NODE_DEBUG_DIR");
    if (debug_dir != nullptr && *debug_dir != '\0') {
        audit_run_id_ = read_run_id(debug_dir);
        if (!audit_run_id_.empty()) {
            audit_path_ = std::string(debug_dir) + "/events.jsonl";
        }
    }
    const auto text = health_reader_qos.policy<rti::core::policy::Property>().get(
            "act.presence.dead_timeout_sec");
    dead_timeout_ = std::chrono::seconds(
            WanPolicy::positive_integer(text, "act.presence.dead_timeout_sec"));
    const auto deadline_period =
            health_reader_qos.policy<dds::core::policy::Deadline>().period();
    if (deadline_period >= dds::core::Duration(dead_timeout_.count())) {
        throw std::runtime_error("Presence timeout must exceed the health reader deadline");
    }
    health_deadline_ = std::chrono::seconds(deadline_period.sec())
            + std::chrono::nanoseconds(deadline_period.nanosec());

    status_callbacks_ = std::make_shared<WanStatusCallbacks>();
    status_callbacks_->data = [this](const dds::core::xtypes::DynamicData& frame,
                                     const dds::sub::SampleInfo& info) {
        on_status_data(frame, info);
    };
    const std::weak_ptr<StatusDeadlineQueue> pending = status_deadlines_;
    status_callbacks_->health_missing = [pending](const dds::core::xtypes::DynamicData& key) {
        auto queue = pending.lock();
        if (!queue) return;
        const auto source = key.value<std::string>("source_id");
        if (!queue->missed(source)) {
            rti::config::Logger::instance().warning(
                    ("presence_deadline_queue_full source_id=" + source).c_str());
        }
    };
    shared_status_.bind_status(status_callbacks_);

    config_callbacks_ = std::make_shared<WanConfigCallbacks>();
    config_callbacks_->data = [this](const dds::core::xtypes::DynamicData& frame,
                                     const dds::sub::SampleInfo& info) {
        on_router_config_data(frame, info);
    };
    shared_status_.bind_config(config_callbacks_);
    rti::config::Logger::instance().informational(
            ("presence_monitor_ready health_topic=" + health_writer_.topic().name()
             + " identity=" + identity_ + " dead_timeout_sec=" + text).c_str());
}

// Unbind callbacks on destruction.
PresenceMonitor::~PresenceMonitor() {
    shutdown();
}

// Clear `WanStatusCallbacks` and `WanConfigCallbacks` under their respective mutexes.
void PresenceMonitor::shutdown() {
    if (shut_down_.exchange(true)) return;
    if (status_callbacks_) {
        std::lock_guard<std::mutex> lock(status_callbacks_->mutex);
        status_callbacks_->data = {};
        status_callbacks_->health_missing = {};
    }
    if (config_callbacks_) {
        std::lock_guard<std::mutex> lock(config_callbacks_->mutex);
        config_callbacks_->data = {};
    }
}

// Populate `peers_seen` + passive RTT acks, publish `RouterConfig` if changed,
// and write `RouterHealth` onto `High_Periodic`.
void PresenceMonitor::publish_heartbeat(const RouterHealth &hb) {
    // Embed this gateway's peer roster (`peers_seen`) into each heartbeat so
    // transitive reachability is observable from C2 and passive RTT acks piggyback
    // on periodic health frames.
    RouterHealth out = hb;
    {
        std::lock_guard<std::mutex> lk(roster_mutex_);
        std::vector<std::string> eligible;
        for (const auto &entry : roster_) {
            if (entry.second.presence != RouterPresenceState::PRESENCE_DEAD)
                eligible.push_back(entry.first);
        }
        for (const auto &entry : roster_) {
            if (entry.second.presence == RouterPresenceState::PRESENCE_DEAD)
                eligible.push_back(entry.first);
        }
        // Rotate live peers first if roster exceeds the IDL bounded_sequence cap (100).
        const auto live_end = std::find_if(eligible.begin(), eligible.end(),
                [&](const std::string &name) {
                    return roster_.at(name).presence == RouterPresenceState::PRESENCE_DEAD;
                });
        const auto live_count = static_cast<std::size_t>(live_end - eligible.begin());
        HeartbeatRtt::rotate_live_coverage(eligible, live_count,
                                          out.peers_seen.max_size(), heartbeat_peer_cursor_);
        const auto now = std::chrono::steady_clock::now();
        out.session_id = health_session_;
        out.peers_seen.clear();
        for (const auto &name : eligible) {
            const auto &entry = *roster_.find(name);
            if (out.peers_seen.size() == out.peers_seen.max_size()) {
                if (!heartbeat_peers_truncated_) {
                    heartbeat_peers_truncated_ = true;
                    rti::config::Logger::instance().warning(
                            ("heartbeat_peers_seen_truncated roster=" + std::to_string(roster_.size())
                             + " cap=" + std::to_string(out.peers_seen.max_size())).c_str());
                }
                break;
            }
            RouterPeerRef ref;
            ref.router = entry.first;
            ref.presence = entry.second.presence;
            ref.last_seen_delta_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                    now - entry.second.last_status_received).count();
            out.peers_seen.push_back(ref);
        }
        if (out.peers_seen.size() < out.peers_seen.max_size()) {
            heartbeat_peers_truncated_ = false;
        }
    }
    publish_router_config(out);
    bool success = false;
    try {
        // Filter observations and route summaries travel reliably on `RouterConfig`
        // (`High_State`), so omit them from periodic `RouterHealth` frames.
        out.wan_writer_filters.reset();
        out.routes.clear();
        auto local = rti::core::xtypes::convert(out);
        WanMetadata metadata;
        metadata.source_id = node_name_;
        metadata.instance_id = identity_;
        metadata.source_role = out.role;
        metadata.run_id = audit_run_id_;
        metadata.session_id = out.session_id;
        metadata.audit_sequence = out.heartbeat_seq;
        metadata.sent_at_ns = out.send_timestamp;
        metadata.membership_revision = out.state_revision;
        metadata.global = true;

        // Stamp RTT acknowledgments right at serialization boundary for accurate age_us.
        // Note: Connext `DynamicData::loan_value` uses 1-based sequence element indices.
        const auto stamp = [&](dds::core::xtypes::DynamicData &health) {
            auto peers = health.loan_value("peers_seen");
            std::lock_guard<std::mutex> lk(roster_mutex_);
            const auto boundary = monotonic_us(std::chrono::steady_clock::now());
            for (size_t index = 0; index < out.peers_seen.size(); ++index) {
                auto &peer = out.peers_seen[index];
                const auto ack = rtt_.acknowledgment(peer.router, boundary);
                peer.ack_session_id = ack.session;
                peer.ack_heartbeat_seq = ack.sequence;
                peer.ack_age_at_send_us = ack.age_us;
                auto ref = peers.get().loan_value(static_cast<uint32_t>(index + 1));
                ref.get().value<uint64_t>("ack_session_id", peer.ack_session_id);
                ref.get().value<uint64_t>("ack_heartbeat_seq", peer.ack_heartbeat_seq);
                ref.get().value<uint64_t>("ack_age_at_send_us", peer.ack_age_at_send_us);
            }
            rtt_.reserve(out.heartbeat_seq, boundary);
        };
        if (status_codec_.is_binary()) {
            stamp(local);
        }
        auto sample = status_codec_.pack("RouterHealth", local, metadata);
        if (!status_codec_.is_binary()) {
            auto payload = sample.loan_value("payload");
            auto health = payload.get().loan_value("health");
            stamp(health.get());
        }
        shared_status_.write_status(sample);
        success = true;
        log_router_health_audit("sent", out);
    } catch (const dds::core::NotEnabledError &) {
        rti::config::Logger::instance().debug("heartbeat_skipped_not_enabled");
    } catch (const std::exception &e) {
        rti::config::Logger::instance().warning(
                ("heartbeat_publish_failed error=" + std::string(e.what())).c_str());
    }
    {
        std::lock_guard<std::mutex> lk(roster_mutex_);
        rtt_.finalize(out.heartbeat_seq, success);
        if (success) {
            const auto cached_filters = last_published_health_.wan_writer_filters;
            const auto cached_routes = last_published_health_.routes;
            last_published_health_ = out;
            last_health_published_at_ = std::chrono::steady_clock::now();
            last_published_health_.wan_writer_filters = cached_filters;
            last_published_health_.routes = cached_routes;
        }
    }
}

// Publish `RouterConfig` on `High_State` only when CFT observations or compact
// route health actually changed (or every 30 s if `High_State` is volatile).
void PresenceMonitor::publish_router_config(const RouterHealth& hb) {
    try {
        RouterConfig snapshot;
        snapshot.router = identity_;
        snapshot.config_hash = hb.config_hash;
        snapshot.session_id = health_session_;
        snapshot.snapshot_seq = last_published_config_.snapshot_seq + 1;
        snapshot.send_timestamp = hb.send_timestamp;
        snapshot.state_revision = hb.state_revision;
        for (auto& observation : shared_status_.writer_filter_observations()) {
            snapshot.wan_writer_filters.push_back(std::move(observation));
        }
        snapshot.routes = hb.routes;
        {
            std::lock_guard<std::mutex> lock(roster_mutex_);
            const bool already_published =
                    last_filters_published_at_ != std::chrono::steady_clock::time_point();
            const bool needs_periodic_refresh =
                    !shared_status_.config_is_transient_local()
                    && std::chrono::steady_clock::now() - last_filters_published_at_
                            >= std::chrono::milliseconds(kRouterConfigSnapshotPeriodMs);
            if (already_published && !needs_periodic_refresh
                && same_config_contents(snapshot, last_published_config_)) return;
        }
        WanMetadata metadata;
        metadata.source_id = node_name_;
        metadata.instance_id = identity_;
        metadata.source_role = hb.role;
        metadata.run_id = audit_run_id_;
        metadata.session_id = snapshot.session_id;
        metadata.audit_sequence = snapshot.snapshot_seq;
        metadata.sent_at_ns = snapshot.send_timestamp;
        metadata.membership_revision = snapshot.state_revision;
        metadata.global = true;
        shared_status_.write_config(status_codec_.pack(
                "RouterConfig", rti::core::xtypes::convert(snapshot), metadata));
        std::lock_guard<std::mutex> lock(roster_mutex_);
        last_published_config_ = snapshot;
        last_filters_published_at_ = std::chrono::steady_clock::now();
        last_published_health_.wan_writer_filters.set(snapshot.wan_writer_filters);
        last_published_health_.routes = snapshot.routes;
    } catch (const std::exception& error) {
        rti::config::Logger::instance().warning(
                ("router_config_publish_failed error=" + std::string(error.what())).c_str());
    }
}

// Attach any cached `RouterConfig` matching `(peer.router, peer.session_id)` onto `peer`.
void PresenceMonitor::apply_router_config_locked(PeerEntry& peer) {
    const auto router = configurations_.find(peer.last_summary.router);
    if (router == configurations_.end()) return;
    const auto config = router->second.find(peer.last_summary.session_id);
    if (config == router->second.end()) return;
    peer.last_summary.wan_writer_filters.set(config->second.snapshot.wan_writer_filters);
    peer.last_summary.routes = config->second.snapshot.routes;
    peer.last_filters_received = config->second.received;
}

// Decode, authenticate, and cache a peer's `RouterConfig` snapshot (retaining at
// most 2 sessions per peer so early config frames arriving ahead of a restarted
// peer's first `RouterHealth` heartbeat are preserved).
void PresenceMonitor::on_router_config_data(const dds::core::xtypes::DynamicData& frame,
                                           const dds::sub::SampleInfo& info) {
    if (!info.valid()) return;
    RouterConfig snapshot;
    try {
        const auto local = status_codec_.unpack(frame).data;
        if (!rti::core::xtypes::can_convert<RouterConfig>(local)) {
            throw std::runtime_error("RouterConfig event has the wrong payload type");
        }
        snapshot = rti::core::xtypes::convert<RouterConfig>(local);
        if (snapshot.router.empty() || !snapshot.session_id || !snapshot.snapshot_seq
            || frame.value<std::string>("source_id") != node_from_router(snapshot.router)
            || frame.value<uint64_t>("session_id") != snapshot.session_id
            || frame.value<uint64_t>("audit_sequence") != snapshot.snapshot_seq
            || frame.value<int64_t>("sent_at_ns") != snapshot.send_timestamp
            || frame.value<uint64_t>("membership_revision") != snapshot.state_revision) {
            throw std::runtime_error("RouterConfig envelope does not match identity/audit");
        }
    } catch (const std::exception& error) {
        rti::config::Logger::instance().warning(
                ("router_config_invalid_sample error=" + std::string(error.what())).c_str());
        return;
    }
    {
        std::lock_guard<std::mutex> lock(roster_mutex_);
        const auto peer = roster_.find(snapshot.router);
        if (!configurations_.count(snapshot.router)
            && configurations_.size() >= HeartbeatRtt::peer_cap) {
            auto oldest = configurations_.end();
            std::chrono::steady_clock::time_point oldest_received;
            for (auto entry = configurations_.begin(); entry != configurations_.end(); ++entry) {
                if (roster_.count(entry->first)) continue;
                std::chrono::steady_clock::time_point received;
                for (const auto& session : entry->second) {
                    received = std::max(received, session.second.received);
                }
                if (oldest == configurations_.end() || received < oldest_received) {
                    oldest = entry;
                    oldest_received = received;
                }
            }
            if (oldest == configurations_.end()) {
                rti::config::Logger::instance().warning(
                        ("router_config_cache_full router=" + snapshot.router).c_str());
                return;
            }
            rti::config::Logger::instance().warning(
                    ("router_config_cache_evicted router=" + oldest->first
                     + " reason=unseen_peer_at_capacity").c_str());
            configurations_.erase(oldest);
        }
        auto& sessions = configurations_[snapshot.router];
        auto found = sessions.find(snapshot.session_id);
        if (found != sessions.end() && snapshot.snapshot_seq <= found->second.snapshot.snapshot_seq) {
            rti::config::Logger::instance().debug(
                    ("router_config_old_snapshot router=" + snapshot.router).c_str());
            return;
        }
        // Event and Status have independent ordering: retain an early new-session config.
        if (found == sessions.end() && sessions.size() == 2) {
            const auto active_session = peer == roster_.end() ? 0 : peer->second.last_summary.session_id;
            using Session = std::map<std::uint64_t, ConfigEntry>::value_type;
            auto oldest = std::min_element(sessions.begin(), sessions.end(),
                    [active_session](const Session& a, const Session& b) {
                        if (a.first == active_session) return false;
                        if (b.first == active_session) return true;
                        return a.second.received < b.second.received;
                    });
            sessions.erase(oldest);
        }
        sessions[snapshot.session_id] = {snapshot, std::chrono::steady_clock::now()};
        if (peer != roster_.end()) apply_router_config_locked(peer->second);
        ++mesh_revision_;
    }
}

// Flush passive `HeartbeatRtt` peer measurements into `sink` and warn on anomalies.
void PresenceMonitor::collect_wan_stats(LinkStatsSink &sink) {
    // WAN RTPS writer/reader counters are polled across all 6 channels by
    // `GatewayMonitor::collect_wan_stats`; `PresenceMonitor` contributes the
    // passive `RouterHealth` round-trip times computed by `HeartbeatRtt`.
    std::lock_guard<std::mutex> lk(roster_mutex_);
    rtt_.collect(sink, monotonic_us(std::chrono::steady_clock::now()));
    const auto rejected = rtt_.take_rejections();
    if (rejected) {
        rti::config::Logger::instance().warning(
                ("heartbeat_rtt_rejected count=" + std::to_string(rejected)).c_str());
    }
}

// Unpack `sample` into `RouterHealth` and verify outer `WanFrame` metadata matches payload fields.
RouterHealth PresenceMonitor::decode_health(
        const dds::core::xtypes::DynamicData &sample) const {
    const auto local = status_codec_.unpack(sample).data;
    if (!rti::core::xtypes::can_convert<RouterHealth>(local)) {
        throw std::runtime_error("presence sample is not RouterHealth");
    }
    const auto health = rti::core::xtypes::convert<RouterHealth>(local);
    if (sample.value<std::string>("source_id") != node_from_router(health.router) ||
        sample.value<uint64_t>("session_id") != health.session_id ||
        sample.value<uint64_t>("audit_sequence") != health.heartbeat_seq ||
        sample.value<int64_t>("sent_at_ns") != health.send_timestamp) {
        throw std::runtime_error("presence envelope does not match RouterHealth identity/audit");
    }
    return health;
}

// Handle any valid incoming `High_Periodic` sample: delegate `RouterHealth` to
// `on_health_sample`, or mark the sending peer `PRESENCE_ALIVE` on app telemetry.
void PresenceMonitor::on_status_data(const dds::core::xtypes::DynamicData& frame,
                                     const dds::sub::SampleInfo& info) {
    if (!info.valid()) return;
    if (frame.value<std::string>("original_topic") == "RouterHealth") {
        on_health_sample(frame, info);
        return;
    }
    // Any valid `High_Periodic` sample from a peer proves reachability even
    // between 5 s `RouterHealth` heartbeats.
    const auto source = frame.value<std::string>("source_id");
    std::string identity;
    {
        std::lock_guard<std::mutex> lock(roster_mutex_);
        for (const auto& peer : roster_) {
            if (node_from_router(peer.first) == source) {
                identity = peer.first;
                break;
            }
        }
    }
    if (identity.empty()) {
        try {
            const auto participant = rti::sub::matched_publication_participant_data(
                    health_reader_, info.publication_handle());
            const auto name = participant->participant_name().name();
            if (name.is_set()) identity = name.get();
            if (identity.empty() || node_from_router(identity) != source) {
                rti::config::Logger::instance().warning(
                        ("presence_status_source_mismatch source_id=" + source).c_str());
                return;
            }
        } catch (const std::exception& error) {
            rti::config::Logger::instance().warning(
                    ("presence_status_source_unresolved source_id=" + source
                     + " error=" + error.what()).c_str());
            return;
        }
    }
    std::lock_guard<std::mutex> lock(roster_mutex_);
    auto found = roster_.find(identity);
    if (found == roster_.end()) {
        if (roster_.size() >= HeartbeatRtt::peer_cap) {
            rti::config::Logger::instance().warning(
                    ("presence_roster_full router=" + identity).c_str());
            return;
        }
        found = roster_.emplace(identity, PeerEntry{}).first;
        found->second.last_summary.router = identity;
        found->second.last_summary.role = frame.value<std::string>("source_role");
        ++mesh_revision_;
    } else if (found->second.presence != RouterPresenceState::PRESENCE_ALIVE) {
        ++mesh_revision_;
    }
    auto& peer = found->second;
    peer.presence = RouterPresenceState::PRESENCE_ALIVE;
    peer.last_status_received = status_deadlines_->received(source);
    peer.stale_since = {};
    peer.dead_since = {};
}

// Advance `ALIVE -> STALE` (queued deadline miss or overdue age) and `STALE -> DEAD` (`dead_timeout_`).
void PresenceMonitor::apply_status_deadlines() {
    const auto events = status_deadlines_->take();
    const auto now = std::chrono::steady_clock::now();
    std::lock_guard<std::mutex> lock(roster_mutex_);
    bool changed = false;
    for (auto& item : roster_) {
        auto& peer = item.second;
        const auto event = events.find(node_from_router(item.first));
        // Connext's `RequestedDeadlineMissedStatus` carries only `last_instance_handle()`,
        // which coalesces simultaneous misses inside one poll window. Check both the
        // queued instance-miss event AND `now - last_status_received >= health_deadline_`
        // so every overdue peer transitions `ALIVE -> STALE`.
        const bool missed_event =
                event != events.end() && event->second >= peer.last_status_received;
        const bool overdue =
                peer.last_status_received != std::chrono::steady_clock::time_point()
                && health_deadline_.count() > 0
                && now - peer.last_status_received >= health_deadline_;
        if (peer.presence == RouterPresenceState::PRESENCE_ALIVE
            && (missed_event || overdue)) {
            peer.presence = RouterPresenceState::PRESENCE_STALE;
            peer.stale_since = missed_event ? event->second : now;
            changed = true;
            rti::config::Logger::instance().informational(
                    ("presence_peer_stale router=" + item.first).c_str());
        }
        if (peer.presence == RouterPresenceState::PRESENCE_STALE &&
            status_timeout_expired(peer.last_status_received, now, dead_timeout_)) {
            peer.presence = RouterPresenceState::PRESENCE_DEAD;
            peer.dead_since = now;
            rtt_.disconnect(item.first);
            changed = true;
            rti::config::Logger::instance().informational(
                    ("presence_peer_dead router=" + item.first
                     + " reason=system_timeout_since_last_received_Status").c_str());
        }
    }
    if (changed) ++mesh_revision_;
}

// Process a peer `RouterHealth` frame: detect duplicate identities, update
// `HeartbeatRtt` acks, refresh `roster_` summary, and overlay cached `RouterConfig`.
void PresenceMonitor::on_health_sample(const dds::core::xtypes::DynamicData& frame,
                                       const dds::sub::SampleInfo& info) {
    // Decode and query matched publications outside `roster_mutex_` so DDS discovery
    // lookups never hold the roster lock.
    const auto received = std::chrono::steady_clock::now();
    const auto writer_key = handle_string(info.publication_handle());
    RouterHealth hb;
    try {
        hb = decode_health(frame);
    } catch (const std::exception &error) {
        rti::config::Logger::instance().warning(
                ("presence_invalid_sample error=" + std::string(error.what())).c_str());
        return;
    }
    if (hb.router == identity_) {
        if (info.publication_handle() == health_writer_.instance_handle()) {
            return;
        }
        std::lock_guard<std::mutex> lk(roster_mutex_);
        if (!duplicate_identity_warned_) {
            duplicate_identity_warned_ = true;
            rti::config::Logger::instance().warning(
                    ("presence_duplicate_identity identity=" + identity_
                     + " reason=another router is heartbeating under this exact <node>/<router> name").c_str());
        }
        return;
    }
    if (hb.router.empty()) {
        rti::config::Logger::instance().warning("presence_invalid_identity");
        return;
    }

    std::set<std::string> alive_writers;
    for (const auto &handle : dds::sub::matched_publications(health_reader_)) {
        try {
            if (rti::sub::is_matched_publication_alive(health_reader_, handle)) {
                alive_writers.insert(handle_string(handle));
            }
        } catch (const dds::core::InvalidArgumentError &ex) {
            rti::config::Logger::instance().warning(
                    ("presence_publication_unmatched writer=" + handle_string(handle)
                     + " error=" + ex.what()).c_str());
        }
    }

    std::lock_guard<std::mutex> lk(roster_mutex_);
    if (roster_.find(hb.router) == roster_.end()
        && roster_.size() >= HeartbeatRtt::peer_cap) {
        rti::config::Logger::instance().warning(
                ("presence_roster_full router=" + hb.router).c_str());
        return;
    }
    const auto previous = rtt_.writer_for(hb.router);
    const bool direct = alive_writers.count(writer_key)
        && rtt_.observe(hb.router, writer_key, hb.session_id,
                        hb.heartbeat_seq, monotonic_us(received),
                        alive_writers.count(previous) != 0);
    if (direct) {
        const auto count = std::count_if(hb.peers_seen.begin(),
                hb.peers_seen.end(), [&](const RouterPeerRef &ref) {
                    return ref.router == identity_;
                });
        if (count == 1) {
            for (const auto &ref : hb.peers_seen) {
                if (ref.router != identity_) continue;
                if (!ref.ack_session_id && !ref.ack_heartbeat_seq
                    && !ref.ack_age_at_send_us) continue;
                HeartbeatRtt::Ack ack;
                ack.session = ref.ack_session_id;
                ack.sequence = ref.ack_heartbeat_seq;
                ack.age_us = ref.ack_age_at_send_us;
                rtt_.measure(hb.router, hb.session_id, ack, monotonic_us(received));
            }
        } else if (count > 1) {
            rtt_.note_rejection();
        }
    }
    PeerEntry &e = roster_[hb.router];
    const bool was_alive =
            e.presence == RouterPresenceState::PRESENCE_ALIVE
            && e.last_status_received != std::chrono::steady_clock::time_point();
    if (!was_alive || e.last_summary.state_revision != hb.state_revision) {
        ++mesh_revision_;
    }
    if (!was_alive) {
        rti::config::Logger::instance().informational(
                ("presence_peer_alive router=" + hb.router).c_str());
    }
    e.presence = RouterPresenceState::PRESENCE_ALIVE;
    e.stale_since = {};
    e.dead_since = {};
    const bool same_session = e.last_summary.session_id == hb.session_id;
    const auto cached_filters = e.last_summary.wan_writer_filters;
    const auto cached_routes = e.last_summary.routes;
    e.last_summary = hb;
    e.last_summary.wan_writer_filters.reset();
    if (same_session) {
        e.last_summary.wan_writer_filters = cached_filters;
        if (e.last_summary.routes.empty()) e.last_summary.routes = cached_routes;
    } else {
        e.last_filters_received = {};
    }
    apply_router_config_locked(e);
    e.last_status_received = status_deadlines_->received(node_from_router(hb.router));
    e.last_health_received = e.last_status_received;
    log_router_health_audit("received", hb);
}

// Append a JSONL `receive_policy` record to `<NODE_DEBUG_DIR>/events.jsonl` for delivery auditing.
void PresenceMonitor::log_receive_policy_audit(const std::string& profile,
                                              const std::vector<std::string>& members,
                                              const std::vector<std::string>& report_topics,
                                              const std::map<std::string, std::map<std::string, bool>>& overrides,
                                              const std::vector<std::string>& observed_sources) {
    if (audit_path_.empty() || audit_run_id_.empty()) return;
    const auto now = now_unix_ns();
    std::lock_guard<std::mutex> lock(audit_mutex_);
    std::ofstream output(audit_path_, std::ios::app);
    output << "{\"event\":\"receive_policy\",\"run_id\":\"" << json_escape(audit_run_id_)
           << "\",\"node\":\"" << json_escape(node_name_)
           << "\",\"topic\":\"PlatformStatus\",\"source_node\":\"" << json_escape(node_name_)
           << "\",\"sequence\":" << ++policy_audit_sequence_
           << ",\"sent_at_ns\":" << now << ",\"recorded_at_ns\":" << now
           << ",\"receive_profile\":\"" << json_escape(profile) << "\",\""
           << (profile == "PerPlatformMission" ? "detail_sources" : "teams") << "\":[";
    for (size_t i = 0; i < members.size(); ++i) {
        if (i) output << ',';
        output << '"' << json_escape(members[i]) << '"';
    }
    output << "]";
    if (profile == "PerPlatformMission" || profile == "dynamic") {
        output << ",\"observed_sources\":[";
        for (size_t i = 0; i < observed_sources.size(); ++i) {
            if (i) output << ',';
            output << '"' << json_escape(observed_sources[i]) << '"';
        }
        output << "],\"report_topics\":[";
        for (size_t i = 0; i < report_topics.size(); ++i) {
            if (i) output << ',';
            output << '"' << json_escape(report_topics[i]) << '"';
        }
        output << "],\"report_overrides\":{";
        for (auto peer = overrides.begin(); peer != overrides.end(); ++peer) {
            if (peer != overrides.begin()) output << ',';
            output << '"' << json_escape(peer->first) << "\":{";
            for (auto it = peer->second.begin(); it != peer->second.end(); ++it) {
                if (it != peer->second.begin()) output << ',';
                output << '"' << json_escape(it->first) << "\":" << (it->second ? "true" : "false");
            }
            output << '}';
        }
        output << '}';
    }
    output << "}\n";
    output.flush();
    if (!output) {
        rti::config::Logger::instance().error(
                ("rs.receive_policy.audit_failed path=" + audit_path_).c_str());
    }
}

// Append a `"sent"` or `"received"` `RouterHealth` sequence record to `<NODE_DEBUG_DIR>/events.jsonl`.
void PresenceMonitor::log_router_health_audit(const std::string &event,
                                              const RouterHealth &hb) {
    if (audit_path_.empty() || audit_run_id_.empty()) {
        return;
    }
    const std::string source_node = node_from_router(hb.router);
    if (source_node.empty() || hb.heartbeat_seq == 0 || hb.send_timestamp == 0) {
        return;
    }
    std::lock_guard<std::mutex> lk(audit_mutex_);
    std::ofstream output(audit_path_, std::ios::app);
    if (!output) {
        return;
    }
    output << "{\"event\":\"" << json_escape(event)
           << "\",\"node\":\"" << json_escape(node_name_)
           << "\",\"recorded_at_ns\":" << now_unix_ns()
           << ",\"run_id\":\"" << json_escape(audit_run_id_)
           << "\",\"sent_at_ns\":" << hb.send_timestamp
           << ",\"sequence\":" << hb.heartbeat_seq
           << ",\"source\":\"" << json_escape(hb.router)
           << "\",\"source_node\":\"" << json_escape(source_node)
           << "\",\"topic\":\"RouterHealth\"}\n";
}

// Forget `DEAD` peers quiet for >= `kDeadPeerRetentionMs` so bounded sequences never fill with ghosts.
bool PresenceMonitor::prune_dead_locked() {
    const auto now = std::chrono::steady_clock::now();
    const auto retention = std::chrono::milliseconds(kDeadPeerRetentionMs);
    bool pruned = false;
    for (auto it = roster_.begin(); it != roster_.end();) {
        if (it->second.presence != RouterPresenceState::PRESENCE_DEAD
            || now - it->second.dead_since < retention) {
            ++it;
            continue;
        }
        rti::config::Logger::instance().informational(
                ("presence_peer_forgotten router=" + it->first + " dead_for_ms="
                 + std::to_string(
                         std::chrono::duration_cast<std::chrono::milliseconds>(
                                 now - it->second.last_status_received).count())).c_str());
        rtt_.forget(it->first);
        configurations_.erase(it->first);
        it = roster_.erase(it);
        pruned = true;
    }
    return pruned;
}

// Snapshot observer health and all known peers (aging transitive `peers_seen` deltas).
RouterMeshStatus PresenceMonitor::build_mesh_locked() {
    RouterMeshStatus mesh;
    mesh.observer_node = node_name_;
    mesh.observer_router = router_name_;
    mesh.state_revision = mesh_revision_;
    const auto now = std::chrono::steady_clock::now();
    mesh.observer_health = last_published_health_;
    mesh.observer_health_age_ms = last_health_published_at_ == std::chrono::steady_clock::time_point()
            ? -1 : std::chrono::duration_cast<std::chrono::milliseconds>(
                    now - last_health_published_at_).count();
    mesh.observer_wan_writer_filters_age_ms =
            last_filters_published_at_ == std::chrono::steady_clock::time_point()
            ? -1 : std::chrono::duration_cast<std::chrono::milliseconds>(
                    now - last_filters_published_at_).count();
    for (const auto &entry : roster_) {
        if (mesh.peers.size() == mesh.peers.max_size()) {
            if (!mesh_peers_truncated_) {
                mesh_peers_truncated_ = true;
                rti::config::Logger::instance().warning(
                        ("mesh_peers_truncated roster=" + std::to_string(roster_.size())
                         + " cap=" + std::to_string(mesh.peers.max_size())).c_str());
            }
            break;
        }
        RouterMeshPeer peer;
        peer.health = entry.second.last_summary;
        peer.presence = entry.second.presence;
        peer.last_seen_delta_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                now - entry.second.last_status_received).count();
        peer.health_age_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                now - entry.second.last_health_received).count();
        peer.wan_writer_filters_age_ms =
                entry.second.last_filters_received == std::chrono::steady_clock::time_point()
                ? -1 : std::chrono::duration_cast<std::chrono::milliseconds>(
                        now - entry.second.last_filters_received).count();
        // Age each peer's transitive `peers_seen` edges forward by the time elapsed
        // since we received that peer's heartbeat.
        {
            const auto reported = peer.health.peers_seen;
            const auto health_age_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                    now - entry.second.last_health_received).count();
            peer.health.peers_seen.clear();
            for (const auto &sub : reported) {
                if (sub.presence != RouterPresenceState::PRESENCE_ALIVE
                    && !(sub.presence == RouterPresenceState::PRESENCE_DEAD
                         && peer.presence == RouterPresenceState::PRESENCE_ALIVE)) {
                    continue;
                }
                RouterPeerRef aged = sub;
                aged.last_seen_delta_ms += health_age_ms;
                peer.health.peers_seen.push_back(aged);
            }
        }
        mesh.peers.push_back(peer);
        rti::config::Logger::instance().debug(
                ("presence_mesh_peer router=" + entry.first
                 + " presence=" + presence_name(entry.second.presence)).c_str());
    }
    if (mesh.peers.size() < mesh.peers.max_size()) {
        mesh_peers_truncated_ = false;
    }
    return mesh;
}

// Sweep deadlines, prune expired `DEAD` peers, and return a fresh `RouterMeshStatus`.
RouterMeshStatus PresenceMonitor::mesh_snapshot() {
    apply_status_deadlines();
    std::lock_guard<std::mutex> lk(roster_mutex_);
    if (prune_dead_locked()) {
        ++mesh_revision_;
    }
    return build_mesh_locked();
}

} // namespace router
