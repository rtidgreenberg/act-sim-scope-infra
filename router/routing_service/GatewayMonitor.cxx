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
//   - rti::pub::find_flow_controller()       : live token-bucket
//   bandwidth/period
//   - DataReader::qos() + TimeBasedFilter    : live LAN TX per-topic rate cap
//   - rti::request::Replier                  : synchronous LAN RPC service
// ---------------------------------------------------------------------------

#include "GatewayMonitor.hpp"
#include "core/Log.hpp"
#include "core/WanWriterObservations.hpp"

#include <rti/pub/FlowController.hpp>

#include <algorithm>
#include <fstream>
#include <sstream>
#include <stdexcept>
#include <sys/resource.h>

namespace act_rs {
namespace {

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

int64_t unix_ns()
{
    return std::chrono::duration_cast<std::chrono::nanoseconds>(
                   std::chrono::system_clock::now().time_since_epoch())
            .count();
}

bool active(const std::vector<Binding> &bindings)
{
    return std::any_of(
            bindings.begin(),
            bindings.end(),
            [](const Binding &binding) { return binding.enabled; });
}

}  // namespace

GatewayMonitor::GatewayMonitor(
        Route &route,
        GatewayModel &model,
        router::WanCodec &codec,
        dds::core::QosProvider types,
        GatewayPorts *ports)
        : route_(route), ports_(ports), model_(model), codec_(codec)
{
    auto writer = status_writer();
    auto reader = status_reader();
    auto mesh = route_.output<Data>("monitor_mesh").dds_data_writer();
    auto diagnostics =
            route_.output<Data>("monitor_diagnostics").dds_data_writer();
    auto lan_participant = mesh.publisher().participant();
    presence_.reset(new router::PresenceMonitor(
            waitset_,
            writer.publisher().participant(),
            lan_participant,
            model_.config.node_name,
            model_.config.router_name,
            reader.qos(),
            writer.qos(),
            mesh.qos(),
            diagnostics.qos(),
            dds::core::null,
            writer.topic().name(),
            "GwMeshStatus",
            types,
            this,
            mesh,
            diagnostics,
            &codec_));
    links_.reset(new router::LinkStatsCollector(
            route_.output<Data>("monitor_links").dds_data_writer(),
            model_.config.node_name + "/" + model_.config.router_name,
            model_.wan.name,
            model_.config.link_stats_period_ms));
    links_->register_source(this);
    links_->register_source(presence_.get());
    rti::request::ReplierParams replier_params(lan_participant);
    replier_params.service_name("GatewayControl");
    control_replier_.reset(new rti::request::Replier<
                           GatewayControlRequest,
                           GatewayControlReply>(replier_params));
    policy_applied();
}

GatewayMonitor::~GatewayMonitor()
{
    control_replier_.reset();
    links_->shutdown();
    presence_->shutdown();
}

void GatewayMonitor::bind_status(
        std::shared_ptr<router::WanStatusCallbacks> callbacks)
{
    status_callbacks_ = std::move(callbacks);
}

void GatewayMonitor::bind_config(
        std::shared_ptr<router::WanConfigCallbacks> callbacks)
{
    config_callbacks_ = std::move(callbacks);
}

dds::pub::DataWriter<GatewayMonitor::Data> GatewayMonitor::status_writer() const
{
    return route_.output<Data>("wan_out_" + model_.health_family())
            .dds_data_writer();
}

dds::sub::DataReader<GatewayMonitor::Data> GatewayMonitor::status_reader() const
{
    return route_.input<Data>("wan_in_" + model_.health_family())
            .dds_data_reader();
}

void GatewayMonitor::write_status(const Data &frame)
{
    status_writer().write(frame);
}

void GatewayMonitor::write_config(const Data &frame)
{
    route_.output<Data>("wan_out_" + model_.config_family())
            .dds_data_writer()
            .write(frame);
}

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

std::string GatewayMonitor::key(const std::string &topic, bool source)
{
    return (source ? "tx:" : "rx:") + topic;
}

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
            const auto input_name = source ? model_.input_port(topic.name)
                                           : "wan_in_" + status.wan_family;
            const auto output_name = source ? "wan_out_" + status.wan_family
                                            : model_.output_port(topic.name);
            const bool internal_diagnostics = source && ports_
                    && model_.input_port(topic.name) == "monitor_diagnostics";
            const bool registered = internal_diagnostics || !ports_
                    || (source ? ports_->inputs.count(topic.name)
                               : ports_->outputs.count(topic.name));
            if (!ports_ || !source)
                status.input_matched = route_.input<Data>(input_name)
                                               .dds_data_reader()
                                               .subscription_matched_status()
                                               .current_count();
            else if (registered && !internal_diagnostics)
                status.input_matched = ports_->inputs.at(topic.name)
                                               .subscription_matched_status()
                                               .current_count();
            if (!ports_ || source)
                status.output_matched = route_.output<Data>(output_name)
                                                .dds_data_writer()
                                                .publication_matched_status()
                                                .current_count();
            else if (registered)
                status.output_matched = ports_->outputs.at(topic.name)
                                                .publication_matched_status()
                                                .current_count();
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
    for (const auto &entry : model_.active_subscriptions()) {
        GatewayTopicSubscription sub;
        sub.topic_name = entry.first;
        sub.all_sources = entry.second.all_sources;
        for (const auto &src : entry.second.source_nodes)
            sub.source_nodes.push_back(src);
        result.active_subscriptions.push_back(sub);
    }
    for (const auto &topic : model_.active_publications()) {
        result.active_publications.push_back(topic);
    }
    result.async_bandwidth_bps = model_.async_bandwidth_bps;
    return result;
}

void GatewayMonitor::publish_diagnostics(const RouterDiagnostics &diagnostics)
{
    presence_->publish_diagnostics(diagnostics);
    const std::string topic = "GwDiagnostics";
    const auto source = model_.sources.find(topic);
    if (!ports_ || source == model_.sources.end() || !active(source->second)
        || model_.input_port(topic) != "monitor_diagnostics")
        return;
    try {
        const auto data = rti::core::xtypes::convert(diagnostics);
        const auto frame =
                codec_.pack(topic, data, model_.metadata(topic, data));
        auto writer =
                route_.output<Data>(
                              "wan_out_"
                              + std::string(
                                      model_.transport_mapping(topic).family))
                        .dds_data_writer();
        writer.write(frame);
        forwarded(topic, true, true);
    } catch (const dds::core::TimeoutError &error) {
        failed(topic, true, error.what(), true);
        router::Log::error(
                "rs.diagnostics.error",
                { { "topic", topic },
                  { "error", error.what() },
                  { "timeout", "true" } });
    } catch (const std::exception &error) {
        failed(topic, true, error.what(), false);
        router::Log::error(
                "rs.diagnostics.error",
                { { "topic", topic },
                  { "error", error.what() },
                  { "timeout", "false" } });
    }
}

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

void GatewayMonitor::policy_changed()
{
    ++revision_;
    last_status_ = { };
    last_heartbeat_ = { };
}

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
    try {
        if (request.operation == GatewayControlOp::GW_SET_TEAMS) {
            if (!model_.wan.team_scoped) {
                throw std::runtime_error(
                        "GW_SET_TEAMS is only supported on team-scoped nodes");
            }
            std::vector<std::string> teams(
                    request.teams.begin(),
                    request.teams.end());
            update_teams(teams);
            reply.message = "teams updated";
        } else if (
                request.operation == GatewayControlOp::GW_SET_SUBSCRIPTIONS) {
            auto next = model_;
            if (!request.source_subscriptions.empty()) {
                std::map<std::string, SourceSubscription> subs;
                for (const auto &item : request.source_subscriptions) {
                    SourceSubscription sub;
                    sub.all_sources = item.all_sources;
                    for (const auto &src : item.source_nodes)
                        sub.source_nodes.insert(src);
                    subs[item.topic_name] = std::move(sub);
                }
                next.set_source_subscriptions(subs, true);
            } else {
                std::vector<std::string> topics(
                        request.topics.begin(),
                        request.topics.end());
                next.set_subscriptions(topics);
            }
            apply_model(route_, model_, std::move(next));
            policy_changed();
            policy_applied();
            reply.message = "subscriptions updated";
        } else if (
                request.operation == GatewayControlOp::GW_SET_TOPIC_PRIORITY) {
            auto next = model_;
            next.set_topic_priority(request.topic_name, request.priority);
            apply_model(route_, model_, std::move(next));
            policy_changed();
            policy_applied();
            reply.message = "topic priority updated";
        } else if (
                request.operation
                == GatewayControlOp::GW_SET_SOURCE_SUBSCRIPTIONS) {
            auto next = model_;
            if (!request.source_subscriptions.empty()) {
                std::map<std::string, SourceSubscription> subs;
                for (const auto &item : request.source_subscriptions) {
                    SourceSubscription sub;
                    sub.all_sources = item.all_sources;
                    for (const auto &src : item.source_nodes)
                        sub.source_nodes.insert(src);
                    subs[item.topic_name] = std::move(sub);
                }
                next.set_source_subscriptions(subs, false);
            } else {
                if (request.source_node.empty() || request.topic_name.empty()) {
                    throw std::runtime_error(
                            "GW_SET_SOURCE_SUBSCRIPTIONS requires "
                            "source_subscriptions or source_node and "
                            "topic_name");
                }
                next.set_source_subscription(
                        request.topic_name,
                        request.source_node,
                        request.enabled);
            }
            apply_model(route_, model_, std::move(next));
            policy_changed();
            policy_applied();
            reply.message = "source subscriptions updated";
        } else if (request.operation == GatewayControlOp::GW_SET_PUBLICATIONS) {
            std::vector<std::string> topics(
                    request.topics.begin(),
                    request.topics.end());
            auto next = model_;
            next.set_publications(topics);
            model_ = std::move(next);
            policy_changed();
            policy_applied();
            reply.message = "publications updated";
        } else if (
                request.operation == GatewayControlOp::GW_SET_BANDWIDTH_BPS) {
            auto next = model_;
            next.set_bandwidth_bps(request.bandwidth_bps);
            auto participant =
                    route_.output<Data>("wan_out_" + model_.health_family())
                            .dds_data_writer()
                            .publisher()
                            .participant();
            auto fc = rti::pub::find_flow_controller(
                    participant,
                    "dds.flow_controller.token_bucket.act_rs");
            if (fc != dds::core::null) {
                auto prop = fc.property();
                auto &tb = prop.token_bucket();
                // Connext requires bytes_per_token >= 1024. Keep 10ms period at
                // >= 819.2 kbps, and scale period dynamically at lower rates
                // (e.g. 32ms at 256 kbps).
                constexpr uint64_t kMinBytesPerToken = 1024;
                const uint64_t bps = next.async_bandwidth_bps;
                const uint64_t bytes_10ms = bps / 800;
                if (bytes_10ms >= kMinBytesPerToken) {
                    tb.bytes_per_token(static_cast<int32_t>(bytes_10ms));
                    tb.period(dds::core::Duration::from_millisecs(10));
                } else {
                    const uint64_t period_ns =
                            (kMinBytesPerToken * 8ULL * 1000000000ULL) / bps;
                    tb.bytes_per_token(static_cast<int32_t>(kMinBytesPerToken));
                    tb.period(
                            dds::core::Duration(
                                    static_cast<int32_t>(
                                            period_ns / 1000000000ULL),
                                    static_cast<uint32_t>(
                                            period_ns % 1000000000ULL)));
                }
                fc.property(prop);
            }
            model_ = std::move(next);
            policy_changed();
            reply.message = "bandwidth updated";
        } else if (
                request.operation
                == GatewayControlOp::GW_SET_TOPIC_MIN_SEPARATION) {
            if (request.topic_name.empty()) {
                throw std::runtime_error(
                        "GW_SET_TOPIC_MIN_SEPARATION requires topic_name");
            }
            auto next = model_;
            next.set_topic_min_separation_ms(
                    request.topic_name,
                    request.min_separation_ms);
            const auto filter_policy = dds::core::policy::TimeBasedFilter(
                    dds::core::Duration::from_millisecs(
                            request.min_separation_ms));
            if (ports_) {
                std::lock_guard<std::recursive_mutex> lock(ports_->mutex);
                auto found = ports_->inputs.find(request.topic_name);
                if (found != ports_->inputs.end()) {
                    auto qos = found->second.qos();
                    qos << filter_policy;
                    found->second.qos(qos);
                }
            } else {
                auto reader = route_.input<Data>(model_.input_port(
                                                         request.topic_name))
                                      .dds_data_reader();
                auto qos = reader.qos();
                qos << filter_policy;
                reader.qos(qos);
            }
            model_ = std::move(next);
            policy_changed();
            reply.message = "topic min_separation updated";
        } else if (
                request.operation
                == GatewayControlOp::GW_GET_AVAILABLE_TOPICS) {
            auto append_topic = [&](const std::string &name,
                                    const char *dir,
                                    bool is_enabled,
                                    bool is_matched) {
                GatewayTopicInfo entry;
                entry.topic_name = name;
                entry.direction = dir;
                entry.wan_channel = model_.transport_mapping(name).family;
                entry.audience_scope =
                        model_.audience_scope(name, std::string(dir) == "tx");
                entry.enabled = is_enabled;
                entry.lan_matched = is_matched;
                if (std::string(dir) == "rx") {
                    const auto sub = model_.subscription_state(name);
                    entry.all_sources = sub.all_sources;
                    for (const auto &src : sub.source_nodes)
                        entry.source_nodes.push_back(src);
                    entry.min_separation_ms = 0;
                } else {
                    entry.all_sources = true;
                    entry.min_separation_ms = model_.tx_min_separation_ms(name);
                }
                reply.available_topics.push_back(entry);
            };
            std::unique_lock<std::recursive_mutex> ports_lock;
            if (ports_)
                ports_lock =
                        std::unique_lock<std::recursive_mutex>(ports_->mutex);
            for (const auto &item : model_.sources) {
                const auto &name = item.first;
                const bool matched = ports_ && ports_->inputs.count(name) > 0
                        && ports_->inputs.at(name)
                                        .subscription_matched_status()
                                        .current_count()
                                > 0;
                append_topic(name, "tx", active(item.second), matched);
            }
            for (const auto &item : model_.destinations) {
                const auto &name = item.first;
                const bool matched = ports_ && ports_->outputs.count(name) > 0
                        && ports_->outputs.at(name)
                                        .publication_matched_status()
                                        .current_count()
                                > 0;
                append_topic(name, "rx", active(item.second), matched);
            }
            reply.accepted = true;
            reply.message = "available topics listed";
            reply.state_revision = revision_;
            populate_reply_state();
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
        model_.receive_filter_error = reply.message;
        policy_changed();
        router::Log::warn(
                "rs.control.rejected",
                { { "request_id", request.request_id },
                  { "error", error.what() } });
    }
    reply.state_revision = revision_;
    populate_reply_state();
    control_replier_->send_reply(reply, request_info);
}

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

void GatewayMonitor::record_dispatch_us(uint32_t elapsed_us)
{
    ++dispatch_count_;
    dispatch_sum_us_ += elapsed_us;
    if (elapsed_us > dispatch_max_us_)
        dispatch_max_us_ = elapsed_us;
}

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
    if (now - last_status_
        >= std::chrono::milliseconds(router::kMeshPublishPeriodMs)) {
        const auto state = snapshot();
        route_.output<Data>("monitor_status")
                .dds_data_writer()
                .write(rti::core::xtypes::convert(state));
        presence_->publish_mesh_tick();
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
        health.overall_state = health.n_error ? RouterOverallState::ROUTER_ERROR
                : health.n_degraded ? RouterOverallState::ROUTER_DEGRADED
                                    : RouterOverallState::ROUTER_OK;
        presence_->publish_heartbeat(health);
        RouterDiagnostics diagnostics;
        diagnostics.router = health.router;
        diagnostics.config_hash = health.config_hash;
        diagnostics.snapshot_seq = ++diagnostics_;
        diagnostics.send_timestamp = health.send_timestamp;
        diagnostics.state_revision = revision_;
        diagnostics.routes = state.routes;
        const uint64_t cpu_us = process_cpu_us();
        if (last_cpu_wall_.time_since_epoch().count() > 0
            && cpu_us >= last_cpu_us_) {
            const auto wall_us =
                    std::chrono::duration_cast<std::chrono::microseconds>(
                            now - last_cpu_wall_)
                            .count();
            if (wall_us > 0) {
                diagnostics.process_cpu_pct = 100.0
                        * static_cast<double>(cpu_us - last_cpu_us_)
                        / static_cast<double>(wall_us);
            }
        }
        last_cpu_us_ = cpu_us;
        last_cpu_wall_ = now;
        diagnostics.process_rss_kib = process_rss_kib();
        diagnostics.dispatch_avg_us = dispatch_count_
                ? static_cast<uint32_t>(dispatch_sum_us_ / dispatch_count_)
                : 0;
        diagnostics.dispatch_max_us = dispatch_max_us_;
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
        diagnostics.wan_writer_queue_depth = writer_q;
        diagnostics.wan_reader_queue_depth = reader_q;
        publish_diagnostics(diagnostics);
        last_heartbeat_ = now;
    }
    if (now - last_links_
        >= std::chrono::milliseconds(model_.config.link_stats_period_ms)) {
        links_->on_link_stats_tick();
        last_links_ = now;
    }
}

}  // namespace act_rs
