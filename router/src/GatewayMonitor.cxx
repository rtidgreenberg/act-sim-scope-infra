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

// ---------------------------------------------------------------------------
// GatewayMonitor implementation — LAN Request-Reply control + monitoring.
//
// Key Connext 7.7 runtime APIs demonstrated here:
//   - ContentFilteredTopic::filter()         : live sender-side CFT updates
//   - DDS_DomainParticipant_lookup_flowcontroller() : live token-bucket bandwidth/period
//   - DataReader::qos() + TimeBasedFilter    : live LAN TX per-topic rate cap
//   - rti::request::Replier                  : synchronous LAN RPC service
// ---------------------------------------------------------------------------

#include "GatewayMonitor.hpp"

#include <rti/config/Logger.hpp>
#include "core/WanWriterObservations.hpp"

#include <dds_c/dds_c_domain.h>
#include <dds_c/dds_c_flowcontroller.h>

#include <algorithm>
#include <fstream>
#include <sstream>
#include <stdexcept>
#include <sys/resource.h>

namespace act_rs {
namespace {

/// Read cumulative user + system CPU time (microseconds) of the current process via `getrusage`.
uint64_t process_cpu_us()
{
    struct rusage ru { };
    if (getrusage(RUSAGE_SELF, &ru) != 0)
        return 0;
    const uint64_t user = static_cast<uint64_t>(ru.ru_utime.tv_sec) * 1000000ULL
            + static_cast<uint64_t>(ru.ru_utime.tv_usec);
    const uint64_t sys = static_cast<uint64_t>(ru.ru_stime.tv_sec) * 1000000ULL
            + static_cast<uint64_t>(ru.ru_stime.tv_usec);
    return user + sys;
}

/// Read current resident set size (KiB) from `/proc/self/status` (`VmRSS:`), falling back to `ru_maxrss`.
uint64_t process_rss_kib()
{
    std::ifstream status("/proc/self/status");
    std::string line;
    while (std::getline(status, line)) {
        if (line.compare(0, 6, "VmRSS:") == 0) {
            std::istringstream in(line.substr(6));
            uint64_t kib = 0;
            if (in >> kib)
                return kib;
        }
    }
    struct rusage ru { };
    return getrusage(RUSAGE_SELF, &ru) == 0
            ? static_cast<uint64_t>(ru.ru_maxrss)
            : 0;
}

/// Return wall-clock epoch timestamp in nanoseconds for status/heartbeat headers.
int64_t unix_ns()
{
    return std::chrono::duration_cast<std::chrono::nanoseconds>(
                   std::chrono::system_clock::now().time_since_epoch())
            .count();
}

/// Return true if any binding in `bindings` is currently enabled.
bool active(const std::vector<Binding> &bindings)
{
    return std::any_of(
            bindings.begin(),
            bindings.end(),
            [](const Binding &binding) { return binding.enabled; });
}

}  // namespace

// Wire up `PresenceMonitor`, `LinkStatsCollector`, and the LAN `GatewayControl` replier.
GatewayMonitor::GatewayMonitor(
        Route &route,
        GatewayModel &model,
        router::WanCodec &codec,
        GatewayPorts *ports)
        : route_(route), ports_(ports), model_(model), codec_(codec)
{
    auto status_out = route_.output<Data>("monitor_status").dds_data_writer();
    auto lan_participant = status_out.publisher().participant();
    presence_.reset(new router::PresenceMonitor(
            model_.config.node_name,
            model_.config.router_name,
            status_reader().qos(),
            *this,
            codec_));
    links_.reset(new router::LinkStatsCollector(
            model_.config.node_name + "/" + model_.config.router_name,
            model_.wan.name,
            model_.config.link_stats_period_ms));
    links_->register_source(this);
    links_->register_source(presence_.get());
    // Polling-driven Connext Request-Reply replier on the LAN participant:
    // requests are drained synchronously in `tick()` on the Routing Service
    // session thread so all model/CFT/QoS mutations stay single-threaded.
    rti::request::ReplierParams replier_params(lan_participant);
    replier_params.service_name("GatewayControl");
    control_replier_.reset(new rti::request::Replier<
                           GatewayControlRequest,
                           GatewayControlReply>(replier_params));
    policy_applied();
}

// Stop the `GatewayControl` replier before shutting down link stats and presence callbacks.
GatewayMonitor::~GatewayMonitor()
{
    control_replier_.reset();
    links_->shutdown();
    presence_->shutdown();
}

// Store `PresenceMonitor`'s `High_Periodic` data/deadline callbacks.
void GatewayMonitor::bind_status(
        std::shared_ptr<router::WanStatusCallbacks> callbacks)
{
    status_callbacks_ = std::move(callbacks);
}

// Store `PresenceMonitor`'s `High_State` `RouterConfig` callback.
void GatewayMonitor::bind_config(
        std::shared_ptr<router::WanConfigCallbacks> callbacks)
{
    config_callbacks_ = std::move(callbacks);
}

// Return the shared `wan_out_High_Periodic` `DataWriter`.
dds::pub::DataWriter<GatewayMonitor::Data> GatewayMonitor::status_writer() const
{
    return route_.output<Data>("wan_out_" + model_.health_family())
            .dds_data_writer();
}

// Return the shared `wan_in_High_Periodic` `DataReader`.
dds::sub::DataReader<GatewayMonitor::Data> GatewayMonitor::status_reader() const
{
    return route_.input<Data>("wan_in_" + model_.health_family())
            .dds_data_reader();
}

// Write a packed `RouterHealth` frame onto `wan_out_High_Periodic`.
void GatewayMonitor::write_status(const Data &frame)
{
    status_writer().write(frame);
}

// Write a packed `RouterConfig` frame onto `wan_out_High_State` (`TRANSIENT_LOCAL`).
void GatewayMonitor::write_config(const Data &frame)
{
    route_.output<Data>("wan_out_" + model_.config_family())
            .dds_data_writer()
            .write(frame);
}

// Introspect matched remote reader CFTs on each of the 6 `wan_out_<family>` writers.
std::vector<RouterWriterFilterObservation> GatewayMonitor::
        writer_filter_observations() const
{
    std::vector<RouterWriterFilterObservation> observations;
    for (const auto &family : model_.families()) {
        observations.push_back(
                router::observe_wan_writer(
                        route_.output<Data>("wan_out_" + family)
                                .dds_data_writer()));
    }
    return observations;
}

// Poll RTPS writer and reader protocol deltas across all 6 WAN channels into `sink`.
void GatewayMonitor::collect_wan_stats(router::LinkStatsSink &sink)
{
    for (const auto &family : model_.families()) {
        auto writer =
                route_.output<Data>("wan_out_" + family).dds_data_writer();
        auto reader = route_.input<Data>("wan_in_" + family).dds_data_reader();
        router::poll_writer_wan_stats(
                writer,
                writer_previous_[family],
                sink,
                "gateway",
                family);
        router::poll_reader_wan_stats(
                reader,
                reader_previous_[family],
                sink,
                "gateway",
                family);
    }
}

// Build `tx:<topic>` or `rx:<topic>` counter lookup key.
std::string GatewayMonitor::key(const std::string &topic, bool source)
{
    return (source ? "tx:" : "rx:") + topic;
}

// Increment forwarded data-sample or lifecycle-event counter for `topic`.
void GatewayMonitor::forwarded(
        const std::string &topic,
        bool source,
        bool valid)
{
    auto &count = counters_[key(topic, source)];
    if (valid)
        ++count.samples;
    else
        ++count.lifecycle;
}

// Record a `DataWriter` timeout or error message on `topic`.
void GatewayMonitor::failed(
        const std::string &topic,
        bool source,
        const std::string &error,
        bool timeout)
{
    auto &count = counters_[key(topic, source)];
    if (!timeout)
        count.error = diagnostic_message(error);
    if (timeout)
        ++count.timeouts;
}

// Build `GatewayPublication` and `GatewaySubscription` summaries from `model_`
// and optionally query live LAN reader/writer match counts under `ports_->mutex`.
template <typename PubSeq, typename SubSeq>
void GatewayMonitor::populate_endpoint_summaries(
        bool query_matched,
        PubSeq &publications,
        SubSeq &subscriptions) const
{
    publications.clear();
    subscriptions.clear();
    std::unique_lock<std::recursive_mutex> ports_lock;
    if (ports_) {
        ports_lock = std::unique_lock<std::recursive_mutex>(ports_->mutex);
    }
    for (const auto &item : model_.sources) {
        const auto &name = item.first;
        GatewayPublication pub;
        pub.topic_name = name;
        pub.enabled = active(item.second);
        pub.wan_channel = model_.transport_mapping(name).family;
        pub.min_separation_ms =
                static_cast<int32_t>(model_.tx_min_separation_ms(name));
        pub.audience_scope = model_.audience_scope(name, true);
        pub.lan_matched = query_matched && ports_
                && ports_->inputs.count(name) > 0
                && ports_->inputs.at(name)
                                .subscription_matched_status()
                                .current_count()
                        > 0;
        publications.push_back(pub);
    }
    for (const auto &item : model_.destinations) {
        const auto &name = item.first;
        const auto sub_state = model_.subscription_state(name);
        GatewaySubscription sub;
        sub.topic_name = name;
        sub.enabled = active(item.second);
        sub.all_sources = sub_state.all_sources;
        for (const auto &src : sub_state.source_nodes) {
            sub.source_nodes.push_back(src);
        }
        sub.wan_channel = model_.transport_mapping(name).family;
        sub.audience_scope = model_.audience_scope(name, false);
        sub.lan_matched = query_matched && ports_
                && ports_->outputs.count(name) > 0
                && ports_->outputs.at(name)
                                .publication_matched_status()
                                .current_count()
                        > 0;
        subscriptions.push_back(sub);
    }
}

// Assemble the unified `RouterStatus` payload published on LAN `GwStatus`:
// participants, per-route/topic forwarding & match status, active teams,
// publications/subscriptions, process resource gauges, peer presence, and link stats.
RouterStatus GatewayMonitor::snapshot() const
{
    RouterStatus result;
    result.target_node = model_.config.node_name;
    result.target_router = model_.config.router_name;
    result.status_id = std::to_string(revision_);
    result.state_revision = revision_;
    result.caused_by_command_id = command_id_;
    for (const auto &participant : model_.config.participants) {
        RouterParticipantStatus status;
        status.name = participant.name;
        status.domain = participant.domain;
        status.qos_profile_alias = participant.qos_profile_alias;
        const auto &state =
                participant.name == model_.wan.name ? model_.wan : participant;
        for (const auto &name : state.participant_partition)
            status.participant_partition.push_back(name);
        for (const auto &name : state.team_partition)
            status.team_partition.push_back(name);
        result.participants.push_back(status);
    }
    std::unique_lock<std::recursive_mutex> ports_lock;
    if (ports_) {
        ports_lock = std::unique_lock<std::recursive_mutex>(ports_->mutex);
    }
    for (const auto &spec : model_.config.routes) {
        RouterRouteStatus route;
        route.route_name = spec.route_name;
        route.desired = spec;
        route.state_revision = revision_;
        route.caused_by_command_id = command_id_;
        route.discovery_state = RouterRouteDiscoveryState::DISCOVERY_READY;
        route.state = RouterRouteOperationalState::ROUTE_ENABLED;
        bool any_enabled = false;
        const bool source = spec.output.participant == model_.wan.name;
        const auto &bindings = source ? model_.sources : model_.destinations;
        for (const auto &topic : spec.topics) {
            const auto found = bindings.find(topic.name);
            if (found == bindings.end())
                continue;
            const bool enabled = active(found->second);
            any_enabled = any_enabled || enabled;
            RouterRouteTopicStatus status;
            status.name = topic.name;
            status.wan_family = model_.transport_mapping(topic.name).family;
            status.publication_priority =
                    model_.publication_priority(topic.name);
            status.type_resolved = true;
            status.discovery_state = RouterRouteDiscoveryState::DISCOVERY_READY;
            status.topic_state = enabled
                    ? RouterRouteTopicState::TOPIC_FORWARDING
                    : RouterRouteTopicState::TOPIC_IDLE;
            const auto count = counters_.find(key(topic.name, source));
            if (count != counters_.end()) {
                status.samples_forwarded = count->second.samples;
                status.lifecycle_events_forwarded = count->second.lifecycle;
                status.output_write_timeouts = count->second.timeouts;
                status.last_error = count->second.error;
            }
            const bool internal_diagnostics = source && ports_
                    && model_.input_port(topic.name) == "monitor_diagnostics";
            const bool registered = internal_diagnostics || !ports_
                    || (source ? ports_->inputs.count(topic.name)
                               : ports_->outputs.count(topic.name));
            if (source) {
                if (!ports_) {
                    status.input_matched =
                            route_.input<Data>(model_.input_port(topic.name))
                                    .dds_data_reader()
                                    .subscription_matched_status()
                                    .current_count();
                } else if (registered && !internal_diagnostics) {
                    status.input_matched =
                            ports_->inputs.at(topic.name)
                                    .subscription_matched_status()
                                    .current_count();
                }
                status.output_matched =
                        route_.output<Data>("wan_out_" + status.wan_family)
                                .dds_data_writer()
                                .publication_matched_status()
                                .current_count();
            } else {
                status.input_matched =
                        route_.input<Data>("wan_in_" + status.wan_family)
                                .dds_data_reader()
                                .subscription_matched_status()
                                .current_count();
                if (!ports_) {
                    status.output_matched =
                            route_.output<Data>(model_.output_port(topic.name))
                                    .dds_data_writer()
                                    .publication_matched_status()
                                    .current_count();
                } else if (registered) {
                    status.output_matched =
                            ports_->outputs.at(topic.name)
                                    .publication_matched_status()
                                    .current_count();
                }
            }
            status.reader_qos_summary =
                    source ? found->second.front().qos : status.wan_family;
            status.writer_qos_summary =
                    source ? status.wan_family : found->second.front().qos;
            status.match_reason = source
                    ? "WAN matches are shared-family connectivity"
                    : "Native LAN output";
            if (internal_diagnostics)
                status.match_reason =
                        "Internal diagnostics producer; shared WAN output";
            const bool available = registered
                    && (internal_diagnostics || !ports_
                        || (source ? status.input_matched > 0
                                   : status.output_matched > 0));
            if (!available) {
                status.topic_state = RouterRouteTopicState::TOPIC_IDLE;
                status.type_resolved = false;
                status.discovery_state =
                        RouterRouteDiscoveryState::DISCOVERY_PARTIAL;
                status.match_reason =
                        "Waiting for native LAN domain match; WAN history "
                        "retained";
                route.discovery_state = status.discovery_state;
                route.state = RouterRouteOperationalState::ROUTE_DEGRADED;
            }
            if (!status.last_error.empty()) {
                status.topic_state = RouterRouteTopicState::TOPIC_ERROR;
                route.state = RouterRouteOperationalState::ROUTE_ERROR;
                route.last_error = status.last_error;
            }
            route.samples_forwarded += status.samples_forwarded;
            route.lifecycle_events_forwarded +=
                    status.lifecycle_events_forwarded;
            route.topic_status.push_back(status);
        }
        route.desired.desired_enabled = any_enabled;
        if (!any_enabled)
            route.state = RouterRouteOperationalState::ROUTE_DISABLED;
        result.routes.push_back(route);
    }
    for (const auto &team : model_.active_teams()) {
        result.active_teams.push_back(team);
    }
    populate_endpoint_summaries(true, result.publications, result.subscriptions);
    result.async_bandwidth_bps = model_.async_bandwidth_bps;
    result.process_cpu_pct = last_cpu_pct_;
    result.process_rss_kib = last_rss_kib_;
    result.dispatch_avg_us = last_dispatch_avg_us_;
    result.dispatch_max_us = last_dispatch_max_us_;
    result.wan_writer_queue_depth = last_wan_writer_q_;
    result.wan_reader_queue_depth = last_wan_reader_q_;
    if (presence_) {
        const auto mesh = presence_->mesh_snapshot();
        result.observer_health = mesh.observer_health;
        result.observer_health_age_ms = mesh.observer_health_age_ms;
        result.observer_wan_writer_filters_age_ms =
                mesh.observer_wan_writer_filters_age_ms;
        result.peers = mesh.peers;
    }
    for (const auto &entry : last_link_stats_) {
        result.link_stats.push_back(entry);
    }
    return result;
}

// Apply a `GW_SET_TEAMS` update and push refreshed WAN CFTs if team membership changed.
void GatewayMonitor::update_teams(const std::vector<std::string> &teams)
{
    auto next = model_;
    next.update_teams(teams);
    if (next.wan.team_partition != model_.wan.team_partition
        || !model_.receive_filter_error.empty()) {
        apply_model(route_, model_, std::move(next));
        policy_changed();
        policy_applied();
    }
}

// Apply updated WAN ContentFilteredTopic expressions/parameters in-place.
// Updating filter_parameters / filter propagates via SEDP so remote WAN
// writers suppress excluded topics and non-member teams at the sender.
void GatewayMonitor::apply_model(
        Route &route,
        GatewayModel &current,
        GatewayModel next)
{
    current.apply_filters(
            std::move(next),
            [&](const std::string &family,
                const router::WanReceiveFilter &filter) {
                auto description = route.input<Data>("wan_in_" + family)
                                           .dds_data_reader()
                                           .topic_description();
                auto cft = dds::core::polymorphic_cast<
                        dds::topic::ContentFilteredTopic<Data>>(description);
                cft->filter(
                        dds::topic::Filter(
                                filter.expression,
                                filter.parameters));
            });
}

// Bump `revision_` and reset publish timestamps so `tick()` emits `GwStatus` and
// `RouterHealth` immediately without waiting for their periodic timers.
void GatewayMonitor::policy_changed()
{
    ++revision_;
    last_status_ = { };
    last_heartbeat_ = { };
}

// Write a deduplicated `receive_policy` JSONL audit event when policy state changes.
void GatewayMonitor::policy_applied()
{
    auto teams = model_.active_teams();
    auto subs = model_.active_subscriptions();
    auto pubs = model_.active_publications();
    if (policy_audited_ && audited_profile_ == model_.receive_profile()
        && audited_teams_ == teams && audited_subscriptions_ == subs
        && audited_publications_ == pubs)
        return;
    std::vector<std::string> subscribed_topics;
    std::map<std::string, std::map<std::string, bool>> source_map;
    std::set<std::string> all_sources_seen;
    for (const auto &entry : subs) {
        subscribed_topics.push_back(entry.first);
        if (!entry.second.all_sources) {
            for (const auto &src : entry.second.source_nodes) {
                source_map[src][entry.first] = true;
                all_sources_seen.insert(src);
            }
        }
    }
    std::vector<std::string> observed_sources(
            all_sources_seen.begin(),
            all_sources_seen.end());
    presence_->log_receive_policy_audit(
            model_.receive_profile(),
            teams,
            subscribed_topics,
            source_map,
            observed_sources);
    policy_audited_ = true;
    audited_profile_ = model_.receive_profile();
    audited_teams_ = std::move(teams);
    audited_subscriptions_ = std::move(subs);
    audited_publications_ = std::move(pubs);
}

// Dispatch one LAN `GatewayControlRequest` (`GW_SET_TEAMS`, `GW_SET_SUBSCRIPTIONS`,
// `GW_SET_PUBLICATIONS`, `GW_SET_BANDWIDTH_BPS`, `GW_GET_TOPICS`) and send its
// correlated `GatewayControlReply` with the post-operation gateway state.
void GatewayMonitor::control_request(
        const GatewayControlRequest &request,
        const dds::sub::SampleInfo &request_info)
{
    if (!request.target_node.empty()
        && request.target_node != model_.config.node_name)
        return;
    GatewayControlReply reply;
    reply.request_id = request.request_id;
    reply.source_node = model_.config.node_name;
    reply.accepted = false;
    auto populate_reply_state = [&]() {
        reply.active_teams.clear();
        for (const auto &team : model_.active_teams())
            reply.active_teams.push_back(team);
        reply.async_bandwidth_bps = model_.async_bandwidth_bps;
    };
    bool include_matched = true;
    try {
        const auto op = request.body._d();
        if (op == GatewayControlOp::GW_SET_TEAMS) {
            if (!model_.wan.team_scoped) {
                throw std::runtime_error(
                        "GW_SET_TEAMS is only supported on team-scoped nodes");
            }
            const auto &req_teams = request.body.teams();
            std::vector<std::string> teams(req_teams.begin(), req_teams.end());
            update_teams(teams);
            reply.message = "teams updated";
        } else if (op == GatewayControlOp::GW_SET_SUBSCRIPTIONS) {
            const auto &update = request.body.subscriptions();
            std::vector<GatewaySubscription> subs(
                    update.subscriptions.begin(),
                    update.subscriptions.end());
            auto next = model_;
            next.apply_subscriptions(subs, update.replace_all);
            apply_model(route_, model_, std::move(next));
            policy_changed();
            policy_applied();
            reply.message = "subscriptions updated";
        } else if (op == GatewayControlOp::GW_SET_PUBLICATIONS) {
            const auto &update = request.body.publications();
            std::vector<GatewayPublication> pubs(
                    update.publications.begin(),
                    update.publications.end());
            auto next = model_;
            const auto rate_changes =
                    next.apply_publications(pubs, update.replace_all);
            apply_model(route_, model_, std::move(next));
            if (!rate_changes.empty() && ports_) {
                std::lock_guard<std::recursive_mutex> lock(ports_->mutex);
                for (const auto &entry : rate_changes) {
                    auto found = ports_->inputs.find(entry.first);
                    if (found != ports_->inputs.end()) {
                        auto qos = found->second.qos();
                        qos << dds::core::policy::TimeBasedFilter(
                                dds::core::Duration::from_millisecs(
                                        entry.second));
                        found->second.qos(qos);
                    }
                }
            }
            policy_changed();
            policy_applied();
            reply.message = "publications updated";
        } else if (op == GatewayControlOp::GW_SET_BANDWIDTH_BPS) {
            auto next = model_;
            next.set_bandwidth_bps(request.body.bandwidth_bps());
            auto participant =
                    route_.output<Data>("wan_out_" + model_.health_family())
                            .dds_data_writer()
                            .publisher()
                            .participant();
            // Use the non-owning C lookup API for the XML-created FlowController
            // so updating its token bucket never triggers a C++ RAII delete attempt
            // while active WAN DataWriters still reference it.
            DDS_FlowController *fc = DDS_DomainParticipant_lookup_flowcontroller(
                    participant->native_participant(),
                    "dds.flow_controller.token_bucket.act_rs");
            if (fc == nullptr) {
                throw std::runtime_error(
                        "WAN flow controller not found: "
                        "dds.flow_controller.token_bucket.act_rs");
            }
            DDS_FlowControllerProperty_t prop = DDS_FlowControllerProperty_t_INITIALIZER;
            if (DDS_FlowController_get_property(fc, &prop) != DDS_RETCODE_OK) {
                throw std::runtime_error("failed to read WAN flow controller property");
            }
            // Connext 7.7 enforces `bytes_per_token >= 1024`. Keep a 10 ms
            // token period at >= 819.2 kbps, and scale `period` longer at
            // lower link budgets (e.g. 32 ms at 256 kbps).
            constexpr uint64_t kMinBytesPerToken = 1024;
            const uint64_t bps = next.async_bandwidth_bps;
            const uint64_t bytes_10ms = bps / 800;
            if (bytes_10ms >= kMinBytesPerToken) {
                prop.token_bucket.bytes_per_token = static_cast<DDS_Long>(bytes_10ms);
                prop.token_bucket.period.sec = 0;
                prop.token_bucket.period.nanosec = 10000000U;
            } else {
                const uint64_t period_ns =
                        (kMinBytesPerToken * 8ULL * 1000000000ULL) / bps;
                prop.token_bucket.bytes_per_token =
                        static_cast<DDS_Long>(kMinBytesPerToken);
                prop.token_bucket.period.sec =
                        static_cast<DDS_Long>(period_ns / 1000000000ULL);
                prop.token_bucket.period.nanosec =
                        static_cast<DDS_UnsignedLong>(period_ns % 1000000000ULL);
            }
            if (DDS_FlowController_set_property(fc, &prop) != DDS_RETCODE_OK) {
                throw std::runtime_error("failed to update WAN flow controller property");
            }
            model_ = std::move(next);
            policy_changed();
            reply.message = "bandwidth updated";
        } else if (op == GatewayControlOp::GW_GET_TOPICS) {
            include_matched = request.body.include_matched();
            reply.accepted = true;
            reply.message = "topics listed";
            reply.state_revision = revision_;
            populate_reply_state();
            populate_endpoint_summaries(
                    include_matched,
                    reply.publications,
                    reply.subscriptions);
            control_replier_->send_reply(reply, request_info);
            return;
        } else {
            throw std::runtime_error("unsupported gateway control operation");
        }
        command_id_ = request.request_id;
        last_status_ = { };
        last_heartbeat_ = { };
        reply.accepted = true;
    } catch (const std::exception &error) {
        reply.message = diagnostic_message(error.what());
        rti::config::Logger::instance().warning(
                ("rs.control.rejected request_id=" + request.request_id
                 + " error=" + error.what())
                        .c_str());
    }
    reply.state_revision = revision_;
    populate_reply_state();
    populate_endpoint_summaries(
            include_matched,
            reply.publications,
            reply.subscriptions);
    control_replier_->send_reply(reply, request_info);
}

// Forward incoming `High_Periodic` status/lifecycle frames and `High_State`
// `RouterConfig` frames to `PresenceMonitor`'s registered callbacks.
void GatewayMonitor::received(
        const std::string &family,
        const Data &frame,
        const dds::sub::SampleInfo &info)
{
    if (frame.value<std::string>("source_id") == model_.config.node_name)
        return;
    if (family == model_.health_family() && status_callbacks_) {
        std::lock_guard<std::mutex> lock(status_callbacks_->mutex);
        if (info.valid() && status_callbacks_->data)
            status_callbacks_->data(frame, info);
        if (!info.valid()
            && frame.value<std::string>("original_topic") == "RouterHealth"
            && status_callbacks_->health_missing) {
            status_callbacks_->health_missing(frame);
        }
    } else if (
            family == model_.config_family()
            && frame.value<std::string>("original_topic") == "RouterConfig"
            && config_callbacks_) {
        std::lock_guard<std::mutex> lock(config_callbacks_->mutex);
        if (config_callbacks_->data)
            config_callbacks_->data(frame, info);
    }
}

// Check `requested_deadline_missed_status()` on `wan_in_High_Periodic` and pass
// the triggering `RouterHealth` instance key to `PresenceMonitor` (`apply_status_deadlines`
// also sweeps all overdue peers so coalesced deadline misses are never lost).
void GatewayMonitor::check_deadline()
{
    auto reader = status_reader();
    const auto status = reader.requested_deadline_missed_status();
    if (status.total_count() == deadline_total_)
        return;
    deadline_total_ = status.total_count();
    Data key = route_.input<Data>("wan_in_" + model_.health_family())
                       .create_data();
    reader.key_value(key, status.last_instance_handle());
    if (key.value<std::string>("original_topic") != "RouterHealth"
        || !status_callbacks_)
        return;
    std::lock_guard<std::mutex> lock(status_callbacks_->mutex);
    if (status_callbacks_->health_missing)
        status_callbacks_->health_missing(key);
}

// Record `GatewayHub::pump()` elapsed microseconds for avg/max dispatch telemetry.
void GatewayMonitor::record_dispatch_us(uint32_t elapsed_us)
{
    ++dispatch_count_;
    dispatch_sum_us_ += elapsed_us;
    if (elapsed_us > dispatch_max_us_)
        dispatch_max_us_ = elapsed_us;
}

// Run control-plane work on each `wan_hub` pump:
//   1. Drain pending `GatewayControl` RPC requests,
//   2. Check `High_Periodic` deadline misses,
//   3. Collect RTPS link stats (`1 s`), publish LAN `GwStatus` (`0.5 s`), and
//      publish WAN `RouterHealth` + `RouterConfig` (`5 s`) with CPU/RAM/queue gauges.
void GatewayMonitor::tick()
{
    const auto requests = control_replier_->take_requests();
    for (const auto &sample : requests) {
        if (sample.info().valid()) {
            control_request(sample.data(), sample.info());
        }
    }
    check_deadline();
    const auto now = std::chrono::steady_clock::now();
    if (now - last_links_
        >= std::chrono::milliseconds(model_.config.link_stats_period_ms)) {
        last_link_stats_ = links_->collect_snapshots();
        last_links_ = now;
    }
    if (now - last_status_
        >= std::chrono::milliseconds(router::kMeshPublishPeriodMs)) {
        const auto state = snapshot();
        route_.output<Data>("monitor_status")
                .dds_data_writer()
                .write(rti::core::xtypes::convert(state));
        last_status_ = now;
    }
    if (now - last_heartbeat_
        >= std::chrono::milliseconds(router::kHeartbeatPeriodMs)) {
        const auto state = snapshot();
        RouterHealth health;
        health.router =
                model_.config.node_name + "/" + model_.config.router_name;
        health.role = model_.config.node_role;
        health.router_backend = "routing_service";
        health.reporting_policy = "always_on";
        health.receive_profile = model_.receive_profile();
        health.receive_state = "";
        health.receive_filter_error =
                diagnostic_message(model_.receive_filter_error);
        health.config_hash = model_.config.config_hash;
        health.state_revision = revision_;
        health.heartbeat_seq = ++heartbeat_;
        health.send_timestamp = unix_ns();
        health.n_routes = state.routes.size();
        for (const auto &team : model_.wan.team_partition)
            health.team_partition.push_back(team);
        for (const auto &status : state.routes) {
            RouterCompactRouteHealth route;
            route.route_name = status.route_name;
            route.state = status.state;
            route.discovery_state = status.discovery_state;
            route.samples_forwarded = status.samples_forwarded;
            health.routes.push_back(route);
            if (status.state == RouterRouteOperationalState::ROUTE_ERROR)
                ++health.n_error;
            if (status.state == RouterRouteOperationalState::ROUTE_DEGRADED)
                ++health.n_degraded;
        }
        const uint64_t cpu_us = process_cpu_us();
        double cpu_pct = 0.0;
        if (last_cpu_wall_.time_since_epoch().count() > 0
            && cpu_us >= last_cpu_us_) {
            const auto wall_us =
                    std::chrono::duration_cast<std::chrono::microseconds>(
                            now - last_cpu_wall_)
                            .count();
            if (wall_us > 0) {
                cpu_pct = 100.0 * static_cast<double>(cpu_us - last_cpu_us_)
                        / static_cast<double>(wall_us);
            }
        }
        last_cpu_us_ = cpu_us;
        last_cpu_wall_ = now;
        const uint64_t rss_kib = process_rss_kib();
        const uint32_t avg_us = dispatch_count_
                ? static_cast<uint32_t>(dispatch_sum_us_ / dispatch_count_)
                : 0;
        const uint32_t max_us = dispatch_max_us_;
        dispatch_count_ = 0;
        dispatch_sum_us_ = 0;
        dispatch_max_us_ = 0;
        uint32_t writer_q = 0;
        uint32_t reader_q = 0;
        for (const auto &family : model_.families()) {
            try {
                auto w = route_.output<Data>("wan_out_" + family)
                                 .dds_data_writer();
                const auto wst =
                        w.extensions().reliable_writer_cache_changed_status();
                if (wst.unacknowledged_sample_count() > 0) {
                    writer_q += static_cast<uint32_t>(
                            wst.unacknowledged_sample_count());
                }
            } catch (const std::exception &) {
            }
            try {
                auto r = route_.input<Data>("wan_in_" + family)
                                 .dds_data_reader();
                const auto rst = r.extensions().datareader_cache_status();
                if (rst.sample_count() > 0) {
                    reader_q += static_cast<uint32_t>(rst.sample_count());
                }
            } catch (const std::exception &) {
            }
        }
        last_cpu_pct_ = cpu_pct;
        last_rss_kib_ = rss_kib;
        last_dispatch_avg_us_ = avg_us;
        last_dispatch_max_us_ = max_us;
        last_wan_writer_q_ = writer_q;
        last_wan_reader_q_ = reader_q;

        health.overall_state = health.n_error ? RouterOverallState::ROUTER_ERROR
                : health.n_degraded ? RouterOverallState::ROUTER_DEGRADED
                                    : RouterOverallState::ROUTER_OK;
        health.process_cpu_pct = cpu_pct;
        health.process_rss_kib = rss_kib;
        health.dispatch_avg_us = avg_us;
        health.dispatch_max_us = max_us;
        health.wan_writer_queue_depth = writer_q;
        health.wan_reader_queue_depth = reader_q;
        presence_->publish_heartbeat(health);
        last_heartbeat_ = now;
    }
}

}  // namespace act_rs
