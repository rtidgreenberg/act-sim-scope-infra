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
 * @file GatewayProcessor.cxx
 * @brief RTI Routing Service C++11 Processor Plugin Reference Implementation.
 *
 * Bridges local LAN application topics onto 6 shared WAN channels
 * (`High`/`Low` x `Event`/`State`/`Periodic`) using binary `WanFrame`
 * envelopes (ZLIB-compressed on the wire via Connext `DataRepresentation` QoS
 * in `act_qos_profiles.xml`) and sender-side Content-Filtered Topics (CFTs).
 *
 * Plugin & Class Roles (read bottom-up from `ActGatewayPlugin`):
 *   1. `ActGatewayPlugin` (`rti::routing::processor::ProcessorPlugin`):
 *        Entry point loaded by `rtiroutingservice` (`<processor_plugin>`).
 *        Creates one `GatewayRouteProcessor` per Routing Service route and
 *        shares a single `GatewayHub` instance across them.
 *   2. `GatewayRouteProcessor` (`rti::routing::processor::NoOpProcessor`):
 *        Lightweight per-route adapter attached to:
 *          - `wan_hub` (`act.route_role=hub`, `IMMEDIATE`): starts/stops the
 *            shared WAN hub and drives `GatewayHub::pump()` on `wan_hub` data
 *            arrival and the session's 50 ms `<periodic_action>`.
 *          - `lan_auto` (`act.route_role=auto_lan`, `ON_DOMAIN_MATCH` via
 *            native `<auto_topic_route>`): receives Routing Service's
 *            `on_input_enabled` / `on_output_enabled` callbacks as local LAN
 *            topics appear via TypeLookup, registering their `DynamicData`
 *            readers/writers in `GatewayPorts`.
 *          - Optional static `tx` / `rx` routes (`act.binding.<id>.*`).
 *   3. `GatewayHub` (plain C++ class, NOT a `Processor`):
 *        Owns `GatewayModel`, `WanCodec`, `GatewayMonitor`, and `GatewayPorts`,
 *        and executes the LAN <-> WAN pack/unpack `pump()`.
 *
 * @note Why this plugin unwraps `.dds_data_reader()` / `.dds_data_writer()`:
 *   Standard 1:1 `Processor` plugins read/write via `Route::input` / `output`.
 *   Because this gateway multiplexes N dynamically discovered LAN routes onto
 *   6 shared `wan_hub` channels, it unwraps the underlying Connext DDS handles
 *   for: (a) `dds::pub::ignore` / `dds::sub::ignore` self-loopback suppression,
 *   (b) live `ContentFilteredTopic::filter()` updates, (c) live LAN reader
 *   `TimeBasedFilter` rate caps, and (d) per-instance `Query` + `key_value()`
 *   WAN demultiplexing. Writing directly to `dds_data_writer()` bypasses
 *   Routing Service's `StreamWriter` wrapper (so native `<monitoring>` route
 *   counters do not count those writes; `GwStatus` reports them instead).
 */

#include "GatewayModel.hpp"
#include "GatewayMonitor.hpp"
#include "core/WanStatsPoll.hpp"

#include <rti/config/Logger.hpp>
#include <rti/routing/Logger.hpp>
#include <rti/routing/processor/ProcessorPlugin.hpp>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <map>
#include <set>
#include <limits>
#include <stdexcept>

namespace act_rs { namespace {

using Data = dds::core::xtypes::DynamicData;
using Route = rti::routing::processor::Route;
using Reader = dds::sub::DataReader<Data>;
using Writer = dds::pub::DataWriter<Data>;
using Properties = rti::routing::PropertySet;

/**
 * @brief Map a discovered LAN endpoint's Reliability + Durability QoS onto one
 * of the three WAN delivery patterns (`Periodic`, `State`, or `Event`).
 */
std::string classify_lan_qos(
        const dds::core::policy::Reliability &reliability,
        const dds::core::policy::Durability &durability)
{
    if (reliability.kind()
        == dds::core::policy::ReliabilityKind::BEST_EFFORT) {
        return "Periodic";
    }
    if (durability.kind() != dds::core::policy::DurabilityKind::VOLATILE) {
        return "State";
    }
    return "Event";
}

/**
 * @brief Verify that a static LAN route's `DomainParticipant` matches the
 * expected LAN domain ID and `EntityName` (`<node>/<router>/<participant>`).
 * @throws std::runtime_error on domain or participant-name mismatch.
 */
void validate_lan_participant(
        const dds::domain::DomainParticipant &participant,
        const GatewayModel &model,
        const std::string &port)
{
    const auto found = std::find_if(
            model.config.participants.begin(),
            model.config.participants.end(),
            [&](const router::ParticipantState &candidate) {
                return candidate.name == model.config.admin_participant;
            });
    const auto identity = lan_participant_identity(
            model.config.node_name,
            model.config.router_name,
            model.config.admin_participant);
    const auto name =
            participant.qos().policy<rti::core::policy::EntityName>().name();
    if (found == model.config.participants.end()
        || participant.domain_id() != found->domain || !name.is_set()
        || name.get() != identity) {
        rti::config::Logger::instance().error(
                ("rs.gateway.endpoint_rejected port=" + port
                 + " expected_identity=" + identity
                 + " actual_identity=" + (name.is_set() ? name.get() : "")
                 + " actual_domain=" + std::to_string(participant.domain_id()))
                        .c_str());
        throw std::runtime_error("LAN participant/domain mismatch: " + port);
    }
}

/// Return true if at least one `Binding` for a topic is currently enabled.
rti::config::Verbosity parse_log_verbosity(const std::string &v)
{
    if (v == "SILENT")
        return rti::config::Verbosity::SILENT;
    if (v == "EXCEPTION" || v == "ERROR")
        return rti::config::Verbosity::EXCEPTION;
    if (v == "WARNING" || v == "WARN")
        return rti::config::Verbosity::WARNING;
    if (v == "STATUS_LOCAL" || v == "LOCAL" || v == "INFO")
        return rti::config::Verbosity::STATUS_LOCAL;
    if (v == "STATUS_REMOTE" || v == "REMOTE")
        return rti::config::Verbosity::STATUS_REMOTE;
    if (v == "STATUS_ALL" || v == "ALL" || v == "DEBUG")
        return rti::config::Verbosity::STATUS_ALL;
    throw std::runtime_error("unsupported Connext log verbosity: " + v);
}

rti::config::LogCategory parse_log_category(const std::string &c)
{
    if (c == "platform")
        return rti::config::LogCategory::platform;
    if (c == "communication")
        return rti::config::LogCategory::communication;
    if (c == "database")
        return rti::config::LogCategory::database;
    if (c == "entities")
        return rti::config::LogCategory::entities;
    if (c == "api")
        return rti::config::LogCategory::api;
    if (c == "discovery")
        return rti::config::LogCategory::discovery;
    if (c == "security")
        return rti::config::LogCategory::security;
    if (c == "user")
        return rti::config::LogCategory::user;
    if (c == "all_categories" || c == "all")
        return rti::config::LogCategory::all_categories;
    throw std::runtime_error("unsupported Connext log category: " + c);
}

rti::config::PrintFormat parse_log_print_format(const std::string &f)
{
    if (f == "DEFAULT")
        return rti::config::PrintFormat::DEFAULT;
    if (f == "TIMESTAMPED")
        return rti::config::PrintFormat::TIMESTAMPED;
    if (f == "VERBOSE")
        return rti::config::PrintFormat::VERBOSE;
    if (f == "VERBOSE_TIMESTAMPED")
        return rti::config::PrintFormat::VERBOSE_TIMESTAMPED;
    if (f == "DEBUG")
        return rti::config::PrintFormat::DEBUG;
    if (f == "MINIMAL")
        return rti::config::PrintFormat::MINIMAL;
    if (f == "MAXIMAL")
        return rti::config::PrintFormat::MAXIMAL;
    throw std::runtime_error("unsupported Connext log print_format: " + f);
}

void apply_logging_config(const GatewayModel::LoggingConfig &cfg)
{
    auto &logger = rti::config::Logger::instance();
    if (!cfg.file.empty()) {
        if (cfg.max_bytes > 0) {
            logger.output_file_set(
                    cfg.file.c_str(),
                    cfg.file_suffix.c_str(),
                    static_cast<int32_t>(cfg.max_bytes),
                    static_cast<int32_t>(cfg.max_files));
        } else {
            logger.output_file(cfg.file.c_str());
        }
    } else {
        // Line-buffer stdout so redirected log files flush immediately.
        std::setvbuf(stdout, nullptr, _IOLBF, 0);
    }
    if (!cfg.print_format.empty()) {
        logger.print_format(parse_log_print_format(cfg.print_format));
    }
    if (!cfg.service_verbosity.empty()) {
        rti::routing::Logger::instance().service_verbosity(
                parse_log_verbosity(cfg.service_verbosity));
    }
    if (!cfg.dds_verbosity.empty()) {
        logger.verbosity(parse_log_verbosity(cfg.dds_verbosity));
    }
    if (cfg.categories.empty()) {
        logger.verbosity_by_category(
                rti::config::LogCategory::user,
                rti::config::Verbosity::STATUS_LOCAL);
    } else {
        for (const auto &kv : cfg.categories) {
            logger.verbosity_by_category(
                    parse_log_category(kv.first),
                    parse_log_verbosity(kv.second));
        }
    }
}

bool enabled(const std::vector<Binding> &bindings)
{
    return std::any_of(
            bindings.begin(),
            bindings.end(),
            [](const Binding &binding) { return binding.enabled; });
}

/**
 * @brief Mirror a DDS invalid-data lifecycle notification (`NOT_ALIVE_DISPOSED`
 * or `NOT_ALIVE_NO_WRITERS`) onto `writer` by looking up the destination
 * instance handle from `key`.
 * @return True if the instance existed on `writer` and was disposed/unregistered;
 * false if the instance had never been materialized locally.
 */
bool lifecycle_handle(
        Writer writer,
        const dds::core::InstanceHandle &handle,
        const std::string &type_name,
        const dds::sub::SampleInfo &info)
{
    if (handle == dds::core::null) {
        rti::config::Logger::instance().warning(
                ("rs.lifecycle.unmaterialized type=" + type_name).c_str());
        return false;
    }
    using State = dds::sub::status::InstanceState;
    if (info.state().instance_state() == State::not_alive_disposed()) {
        writer.dispose_instance(handle);
    } else if (info.state().instance_state() == State::not_alive_no_writers()) {
        writer.unregister_instance(handle);
    } else {
        throw std::runtime_error("unsupported invalid-data lifecycle state");
    }
    return true;
}

bool lifecycle(Writer writer, const Data &key, const dds::sub::SampleInfo &info)
{
    return lifecycle_handle(
            writer, writer.lookup_instance(key), key.type().name(), info);
}

/**
 * @brief Shared per-process gateway engine owned by `ActGatewayPlugin` and
 * driven by the `wan_hub` route's `GatewayRouteProcessor`.
 */
class GatewayHub {
public:
    /// Construct the shared model, XML `QosProvider`, and `WanFrame` codec.
    explicit GatewayHub(const Properties &properties)
            : model_(properties),
              types_(model_.config.types_xml_path),
              codec_(types_, model_.codec_mappings(), true)
    {
    }

    /// Thread-safe registry of currently active LAN TX readers and RX writers.
    GatewayPorts ports;

    /// Validate `role` (`hub`, `tx`, `rx`) and `topic` at `create_processor` time.
    void validate_registration(
            const std::string &role,
            const std::string &topic) const
    {
        if (role == "hub" && topic.empty())
            return;
        if ((role == "tx" && model_.sources.count(topic))
            || (role == "rx" && model_.destinations.count(topic)))
            return;
        throw std::runtime_error(
                "undeclared or invalid gateway route role/topic: " + role + ":"
                + topic);
    }

    /**
     * @brief Attach a statically configured (`ON_DOMAIN_MATCH`) `tx` or `rx`
     * LAN route to `ports`, applying any active TX `TimeBasedFilter` rate cap
     * and ignoring RX writers locally to prevent loopback.
     */
    void attach(Route &route, const std::string &role, const std::string &topic)
    {
        if (role == "tx") {
            if (!model_.sources.count(topic))
                throw std::runtime_error("undeclared LAN input: " + topic);
            auto input = route.input<Data>(model_.input_port(topic));
            auto reader = input.dds_data_reader();
            validate_lan_participant(
                    reader.subscriber().participant(),
                    model_,
                    input.name());
            if (input.create_data().type()
                != types_->type(codec_.mapping(topic).type))
                throw std::runtime_error("LAN input type mismatch: " + topic);
            if (!ports.inputs.emplace(topic, reader).second)
                throw std::runtime_error(
                        "duplicate active LAN input: " + topic);
            const uint32_t sep_ms = model_.tx_min_separation_ms(topic);
            if (sep_ms > 0) {
                auto qos = reader.qos();
                qos << dds::core::policy::TimeBasedFilter(
                        dds::core::Duration::from_millisecs(sep_ms));
                reader.qos(qos);
            }
        } else {
            if (!model_.destinations.count(topic))
                throw std::runtime_error("undeclared LAN output: " + topic);
            auto output = route.output<Data>(model_.output_port(topic));
            auto writer = output.dds_data_writer();
            validate_lan_participant(
                    writer.publisher().participant(),
                    model_,
                    output.name());
            if (output.create_data().type()
                != types_->type(codec_.mapping(topic).type))
                throw std::runtime_error("LAN output type mismatch: " + topic);
            auto participant = writer.publisher().participant();
            dds::pub::ignore(participant, writer.instance_handle());
            if (!ports.outputs.emplace(topic, writer).second)
                throw std::runtime_error(
                        "duplicate active LAN output: " + topic);
        }
        if (monitor_)
            monitor_->policy_changed();
        rti::config::Logger::instance().informational(
                ("rs.gateway.lan_active direction=" + role + " topic=" + topic)
                        .c_str());
    }

    /// Remove a deactivated LAN TX reader or RX writer from `ports`.
    void detach(const std::string &role, const std::string &topic)
    {
        if (role == "tx") {
            ports.inputs.erase(topic);
        } else {
            ports.outputs.erase(topic);
            rx_handles_.erase(topic);
        }
        if (monitor_)
            monitor_->policy_changed();
    }

    /**
     * @brief Initialize the `wan_hub` route: ignore local WAN endpoints on the
     * WAN participant to prevent loopback and start `GatewayMonitor` if enabled.
     */
    void start_hub(Route &route)
    {
        // Suppress local loopback on the WAN participant so our own `WanFrame`
        // publications are never matched or read back by our local WAN inputs.
        for (const auto &family : model_.families()) {
            auto writer =
                    route.output<Data>("wan_out_" + family).dds_data_writer();
            auto reader =
                    route.input<Data>("wan_in_" + family).dds_data_reader();
            auto participant = writer.publisher().participant();
            dds::pub::ignore(participant, writer.instance_handle());
            dds::sub::ignore(participant, reader.instance_handle());
        }
        if (!model_.config.presence_participant.empty()) {
            monitor_.reset(new GatewayMonitor(route, model_, codec_, &ports));
        }
        apply_logging_config(model_.logging);
        rti::config::Logger::instance().informational(
                ("event=rs.gateway.started node=" + model_.config.node_name
                 + " mode=" + std::string(monitor_ ? "mesh" : "data_plane_only")
                 + " auto_discover="
                 + std::string(
                         model_.auto_discover ? "auto_topic_route" : "static"))
                        .c_str());
    }

    /**
     * @brief Register an auto-discovered LAN TX `Input` created by
     * `<auto_topic_route>`: learn its `DynamicType`, classify its QoS onto a
     * WAN channel, apply any pre-staged `TimeBasedFilter`, and schedule a CFT refresh.
     * @return Registered topic name, or `""` if already active.
     */
    std::string attach_auto_tx(rti::routing::processor::Input &input)
    {
        auto typed = input.get<Data>();
        auto reader = typed.dds_data_reader();
        const std::string topic = reader.topic_description().name();
        const std::string type_name = reader.topic_description().type_name();
        if (ports.inputs.count(topic))
            return "";
        const auto dyn_type = typed.create_data().type();
        const auto qos = reader.qos();
        const auto base_family = classify_lan_qos(
                qos.policy<dds::core::policy::Reliability>(),
                qos.policy<dds::core::policy::Durability>());
        codec_.register_dynamic_type(topic, type_name, dyn_type);
        model_.register_discovered_topic(
                topic,
                type_name,
                base_family,
                "normal",
                true,
                "global",
                true);
        lan_types_.emplace(topic, dyn_type);
        const uint32_t sep_ms = model_.tx_min_separation_ms(topic);
        if (sep_ms > 0) {
            auto rqos = reader.qos();
            rqos << dds::core::policy::TimeBasedFilter(
                    dds::core::Duration::from_millisecs(sep_ms));
            reader.qos(rqos);
        }
        ports.inputs.emplace(topic, reader);
        needs_filter_refresh_ = true;
        rti::config::Logger::instance().informational(
                ("rs.gateway.auto_discover.tx node=" + model_.config.node_name
                 + " topic=" + topic + " type=" + type_name
                 + " channel=" + std::string(model_.transport_mapping(topic).family))
                        .c_str());
        return topic;
    }

    /**
     * @brief Register an auto-discovered LAN RX `Output` created by
     * `<auto_topic_route>`: ignore the writer locally so `lan_auto` does not
     * self-discover it as a TX source, register its `DynamicType`, and schedule
     * a WAN RX CFT refresh so remote peers start sending `topic`.
     * @return Registered topic name, or `""` if already active.
     */
    std::string attach_auto_rx(rti::routing::processor::Output &output)
    {
        auto typed = output.get<Data>();
        auto writer = typed.dds_data_writer();
        const std::string topic = writer.topic().name();
        const std::string type_name = writer.topic().type_name();
        if (ports.outputs.count(topic))
            return "";
        const auto dyn_type = typed.create_data().type();
        const auto qos = writer.qos();
        const auto base_family = classify_lan_qos(
                qos.policy<dds::core::policy::Reliability>(),
                qos.policy<dds::core::policy::Durability>());
        // Ignore our own LAN output writer on the local LAN participant so
        // `lan_auto` never discovers our RX writer as a new TX publication.
        auto participant = writer.publisher().participant();
        dds::pub::ignore(participant, writer.instance_handle());
        codec_.register_dynamic_type(topic, type_name, dyn_type);
        model_.register_discovered_topic(
                topic,
                type_name,
                base_family,
                "normal",
                false,
                "global",
                true);
        lan_types_.emplace(topic, dyn_type);
        ports.outputs.emplace(topic, writer);
        needs_filter_refresh_ = true;
        rti::config::Logger::instance().informational(
                ("rs.gateway.auto_discover.rx node=" + model_.config.node_name
                 + " topic=" + topic + " type=" + type_name
                 + " channel=" + std::string(model_.transport_mapping(topic).family))
                        .c_str());
        return topic;
    }

    /// Tear down `GatewayMonitor` and release all cached LAN reader/writer handles.
    void stop_hub()
    {
        monitor_.reset();
        ports.inputs.clear();
        ports.outputs.clear();
        lan_types_.clear();
        rx_handles_.clear();
    }

private:
    /**
     * @brief Forward valid samples in `samples` via `forward(data, info, true)`
     * and synthesize key-only samples via `reader.key_value()` for any instance
     * whose final state in the batch is `NOT_ALIVE_*` (`forward(key, info, false)`).
     */
    template <typename Samples, typename Forward>
    void process_native(
            Reader reader,
            const std::string &topic,
            const Samples &samples,
            Forward forward)
    {
        std::map<std::string, dds::sub::SampleInfo> instances;
        for (const auto &sample : samples) {
            try {
                instances[router::wan_handle_key(
                        sample.info().instance_handle())] = sample.info();
                if (sample.info().valid())
                    forward(sample.data(), sample.info(), true);
            } catch (const std::exception &error) {
                rti::config::Logger::instance().error(
                        ("rs.sample.error topic=" + topic
                         + " error=" + error.what())
                                .c_str());
            }
        }
        for (const auto &instance : instances) {
            const auto &info = instance.second;
            if (info.state().instance_state()
                == dds::sub::status::InstanceState::alive())
                continue;
            try {
                const auto known =
                        lan_types_.find(reader.topic_description().name());
                Data key(
                        known != lan_types_.end()
                                ? known->second
                                : types_->type(
                                        reader.topic_description()
                                                .type_name()));
                if (!codec_.is_binary() || !topic.empty()) {
                    reader.key_value(key, info.instance_handle());
                }
                forward(key, info, false);
            } catch (const std::exception &error) {
                rti::config::Logger::instance().error(
                        ("rs.lifecycle.error topic=" + topic
                         + " error=" + error.what())
                                .c_str());
            }
        }
    }

    /// Unpack a valid or key-only `WanFrame` and verify it arrived on the expected WAN channel.
    router::WanDecoded decode(
            const std::string &family,
            const Data &frame,
            bool valid)
    {
        auto decoded = valid ? codec_.unpack(frame) : codec_.unpack_key(frame);
        if (family != model_.transport_mapping(decoded.topic).family) {
            throw std::runtime_error("wrong WAN family for " + decoded.topic);
        }
        return decoded;
    }

    /**
     * @brief Drain up to 32 samples from `reader` and pass them to `process_native`.
     *
     * - `topic.empty()` (LAN TX input): straight `take()` — WAN writers use
     *   asynchronous publishing + QoS writer caches (`act_qos_profiles.xml`)
     *   to absorb transient WAN backpressure.
     * - `!topic.empty()` (shared WAN RX input): two-step per-instance `Query`
     *   (`read()` one sample via `next_instance`, verify `key_value()`, then
     *   `take()` that instance). Connext `Query` selection can otherwise
     *   return invalid-data (`NOT_ALIVE_*`) notifications belonging to other
     *   `original_topic` instances multiplexed on the same `WanFrame` reader.
     */
    template <typename Forward>
    void consume_native(
            Reader reader,
            const std::string &topic,
            Forward forward,
            bool observed_only = false)
    {
        if (topic.empty()) {
            const auto samples = reader.select().max_samples(32).take();
            process_native(reader, topic, samples, forward);
        } else {
            dds::sub::Query query(
                    reader,
                    "original_topic = %0",
                    { "'" + topic + "'" });
            const auto state = observed_only
                    ? dds::sub::status::DataState(
                              dds::sub::status::SampleState::read())
                    : dds::sub::status::DataState::any();
            dds::core::InstanceHandle previous = dds::core::null;
            int remaining = 32;
            while (remaining > 0) {
                const auto matching = reader.select()
                                              .state(state)
                                              .content(query)
                                              .next_instance(previous)
                                              .max_samples(1)
                                              .read();
                auto handle = dds::core::InstanceHandle(dds::core::null);
                for (const auto &sample : matching) {
                    handle = sample.info().instance_handle();
                    break;
                }
                if (handle == dds::core::null)
                    break;
                previous = handle;
                Data key(types_->type(reader.topic_description().type_name()));
                reader.key_value(key, handle);
                // Native Query selection also admits unrelated invalid-data
                // notifications. Check their authoritative key before taking.
                if (key.value<std::string>("original_topic") != topic)
                    continue;
                const auto samples = reader.select()
                                             .state(state)
                                             .instance(handle)
                                             .max_samples(remaining)
                                             .take();
                remaining -= static_cast<int>(samples.length());
                process_native(reader, topic, samples, forward);
            }
        }
    }

    /**
     * @brief Poll `sample_rejected_status` and `sample_lost_status` on a WAN
     * input reader. Expected writer-side replacement on `BEST_EFFORT` Periodic
     * or `KEEP_LAST(1)` State channels is rate-limited to a 1 Hz warning;
     * unexpected resource rejection or reliable sample loss is surfaced as a
     * route error on `GwStatus`.
     *
     * @note `lost_status->last_reason()` uses RTI's `operator->` extension on
     * `dds::core::status::SampleLostStatus`.
     */
    void observe_admission(Reader reader, const std::string &family)
    {
        const auto rejected = reader.sample_rejected_status().total_count();
        const auto lost_status = reader.sample_lost_status();
        const auto lost = lost_status.total_count();
        auto &previous = admission_[family];
        if (rejected == previous.first && lost == previous.second)
            return;
        const bool rejected_changed = rejected != previous.first;
        previous = { rejected, lost };
        const bool best_effort =
                reader.qos().policy<dds::core::policy::Reliability>().kind()
                == dds::core::policy::ReliabilityKind::BEST_EFFORT;
        const bool latest_state = model_.is_state_family(family);
        if (!rejected_changed && (best_effort || latest_state)
            && lost_status->last_reason()
                    == rti::core::status::SampleLostState::lost_by_writer()) {
            const auto now = std::chrono::steady_clock::now();
            auto &reported = replaceable_loss_reported_[family];
            if (now - reported >= std::chrono::seconds(1)) {
                rti::config::Logger::instance().warning(
                        (std::string(
                                 best_effort ? "rs.gateway.best_effort_loss"
                                             : "rs.gateway.latest_state_loss")
                         + " family=" + family
                         + " lost=" + std::to_string(lost))
                                .c_str());
                reported = now;
            }
            return;
        }
        const auto message = "native WAN history loss/rejection: rejected="
                + std::to_string(rejected) + " lost=" + std::to_string(lost)
                + " last_loss_reason="
                + std::to_string(lost_status->last_reason().to_ulong());
        rti::config::Logger::instance().error(
                ("rs.gateway.history_error family=" + family
                 + " error=" + message)
                        .c_str());
        if (monitor_)
            for (const auto &destination : model_.destinations) {
                if (family
                    == model_.transport_mapping(destination.first).family)
                    monitor_->failed(destination.first, false, message, false);
            }
    }

    public:
    /**
     * @brief Execute one hub forwarding & control cycle on the session thread:
     *   1. Push any pending auto-discovery WAN CFT updates (`needs_filter_refresh_`),
     *   2. Run `GatewayMonitor::tick()` (RPC requests, deadlines, `GwStatus`, `RouterHealth`),
     *   3. Pack & forward active LAN TX inputs onto `wan_out_<family>`,
     *   4. Unpack & demux incoming WAN RX frames onto matched LAN RX writers.
     */
    void pump(Route &route)
    {
        const auto pump_start = std::chrono::steady_clock::now();
        if (needs_filter_refresh_) {
            try {
                GatewayMonitor::apply_model(route, model_, model_);
                needs_filter_refresh_ = false;
                if (monitor_)
                    monitor_->policy_changed();
            } catch (const std::exception &error) {
                rti::config::Logger::instance().error(
                        ("rs.gateway.auto_discover.apply_error error="
                         + std::string(error.what()))
                                .c_str());
            }
        }
        if (monitor_) {
            try {
                monitor_->tick();
            } catch (const std::exception &error) {
                rti::config::Logger::instance().error(
                        ("rs.monitor.error error=" + std::string(error.what()))
                                .c_str());
            }
        }
        std::vector<std::string> source_topics;
        for (const auto &source : model_.sources)
            source_topics.push_back(source.first);
        for (const auto &topic : source_topics) {
            if (!ports.inputs.count(topic))
                continue;
            const auto forward = [&](const Data &data,
                                     const dds::sub::SampleInfo &info,
                                     bool valid) {
                if (!enabled(model_.sources.at(topic)))
                    return;
                router::WanMetadata metadata;
                metadata.source_id = model_.config.node_name;
                if (valid)
                    metadata = model_.metadata(topic, data);
                metadata.instance_id =
                        router::wan_handle_key(info.instance_handle());
                const auto frame = valid
                        ? codec_.pack(topic, data, metadata)
                        : (codec_.is_binary()
                                   ? codec_.key_frame(topic, metadata)
                                   : codec_.key_frame(topic, data, metadata));
                auto writer =
                        route.output<Data>(
                                     "wan_out_"
                                     + std::string(
                                             model_.transport_mapping(topic)
                                                     .family))
                                .dds_data_writer();
                record_write(topic, true, valid, [&] {
                    if (valid) {
                        writer.write(frame);
                        return true;
                    }
                    return lifecycle(writer, frame, info);
                });
            };
            consume_native(ports.inputs.at(topic), "", forward);
        }
        for (const auto &family : model_.families()) {
            const auto forward = [&](const Data &frame,
                                     const dds::sub::SampleInfo &info,
                                     bool valid) {
                if (frame.value<std::string>("source_id")
                    == model_.config.node_name)
                    return;
                auto decoded = decode(family, frame, valid);
                if (monitor_
                    && (model_.is_event_family(family)
                        || model_.is_state_family(family) || !valid))
                    monitor_->received(family, frame, info);
                if (decoded.topic == "RouterHealth"
                    || decoded.topic == "RouterConfig")
                    return;
                const auto found = model_.destinations.find(decoded.topic);
                if (found == model_.destinations.end()
                    || !enabled(found->second))
                    return;
                auto writer = ports.outputs.at(decoded.topic);
                const std::string rx_key =
                        decoded.source_id + "|" + decoded.instance_id;
                record_write(decoded.topic, false, valid, [&] {
                    if (valid) {
                        writer.write(decoded.data);
                        if (codec_.is_binary()) {
                            const auto h = writer.lookup_instance(decoded.data);
                            if (h != dds::core::null)
                                rx_handles_[decoded.topic][rx_key] = h;
                        }
                        return true;
                    }
                    if (codec_.is_binary()) {
                        auto &topic_handles = rx_handles_[decoded.topic];
                        const auto hit = topic_handles.find(rx_key);
                        const auto h = hit != topic_handles.end()
                                ? hit->second
                                : dds::core::InstanceHandle(dds::core::null);
                        const bool ok = lifecycle_handle(
                                writer, h, decoded.data.type().name(), info);
                        if (ok && hit != topic_handles.end()) {
                            topic_handles.erase(hit);
                        }
                        return ok;
                    }
                    return lifecycle(writer, decoded.data, info);
                });
            };
            {
                auto reader =
                        route.input<Data>("wan_in_" + family).dds_data_reader();
                observe_admission(reader, family);
                const bool observe_status =
                        monitor_ && family == model_.health_family();
                if (observe_status) {
                    // Two-pass Connext SampleState pattern on `High_Periodic`:
                    //   Pass 1 (`not_read()` + `.read()`): non-destructively
                    //     observes every newly arrived sample for peer presence
                    //     even if no local LAN subscriber has matched yet,
                    //     transitioning those samples from `not_read` -> `read`.
                    //   Pass 2 (`consume_native(..., observed_only=true)`):
                    //     selects only `SampleState::read()` when calling
                    //     `.take()` for matched LAN destinations so no sample
                    //     is taken before Pass 1 has credited peer reachability.
                    const auto samples =
                            reader.select()
                                    .state(dds::sub::status::SampleState::
                                                   not_read())
                                    .max_samples(32)
                                    .read();
                    for (const auto &sample : samples) {
                        try {
                            if (sample.info().valid()
                                && sample.data().value<std::string>("source_id")
                                        != model_.config.node_name) {
                                monitor_->received(
                                        family,
                                        sample.data(),
                                        sample.info());
                            }
                        } catch (const std::exception &error) {
                            rti::config::Logger::instance().error(
                                    ("rs.sample.error input=wan_in_" + family
                                     + " error=" + error.what())
                                            .c_str());
                        }
                    }
                }
                for (const auto &destination : model_.destinations) {
                    const auto output = ports.outputs.find(destination.first);
                    if (output != ports.outputs.end()
                        && output->second.publication_matched_status()
                                        .current_count()
                                > 0
                        && family
                                == model_.transport_mapping(destination.first)
                                           .family)
                        consume_native(
                                reader,
                                destination.first,
                                forward,
                                observe_status);
                }
                if (family == model_.config_family())
                    consume_native(reader, "RouterConfig", forward);
                if (family == model_.health_family())
                    consume_native(
                            reader,
                            "RouterHealth",
                            forward,
                            observe_status);
            }
        }
        if (monitor_) {
            const auto elapsed_us =
                    std::chrono::duration_cast<std::chrono::microseconds>(
                            std::chrono::steady_clock::now() - pump_start)
                            .count();
            monitor_->record_dispatch_us(
                    elapsed_us > 0 ? static_cast<uint32_t>(elapsed_us) : 0);
        }
    }

    private:
    /// Execute `write()` and update `GatewayMonitor` forwarded/timeout/error counters.
    template <typename Write>
    void record_write(
            const std::string &topic,
            bool source,
            bool valid,
            Write write)
    {
        try {
            if (write() && monitor_)
                monitor_->forwarded(topic, source, valid);
        } catch (const dds::core::TimeoutError &error) {
            if (monitor_)
                monitor_->failed(topic, source, error.what(), true);
            throw;
        } catch (const std::exception &error) {
            if (monitor_)
                monitor_->failed(topic, source, error.what(), false);
            throw;
        }
    }

    GatewayModel model_;
    dds::core::QosProvider types_;
    router::WanCodec codec_;
    std::unique_ptr<GatewayMonitor> monitor_;
    std::map<std::string, dds::core::xtypes::DynamicType> lan_types_;
    std::map<std::string, std::map<std::string, dds::core::InstanceHandle>>
            rx_handles_;
    bool needs_filter_refresh_ = false;
    std::map<std::string, std::pair<int, int>> admission_;
    std::map<std::string, std::chrono::steady_clock::time_point>
            replaceable_loss_reported_;
};

/**
 * @brief Lightweight per-route `Processor` returned to Routing Service:
 *   - `role == "hub"`: owns the `wan_hub` lifecycle and runs `GatewayHub::pump`.
 *   - `role == "auto_lan"`: created per discovered LAN topic by `<auto_topic_route>`;
 *     registers/unregisters its `DynamicData` reader/writer on `GatewayHub::ports`.
 *   - `role == "tx" | "rx"`: optional static per-topic route mode.
 */
class GatewayRouteProcessor : public rti::routing::processor::NoOpProcessor {
public:
    /// Bind this route processor to the shared `GatewayHub` and its configured role.
    GatewayRouteProcessor(
            std::shared_ptr<GatewayHub> owner,
            const Properties &properties,
            std::string registration_key = "")
            : owner_(std::move(owner)),
              role_(properties.at("act.route_role")),
              topic_((role_ == "hub" || role_ == "auto_lan")
                             ? ""
                             : properties.at("act.route_topic")),
              registration_(
                      registration_key.empty() ? (role_ + ":" + topic_)
                                               : std::move(registration_key))
    {
    }
    /// Ensure any still-attached endpoints or hub state are detached on route deletion.
    ~GatewayRouteProcessor() override
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (role_ == "hub") {
            owner_->stop_hub();
        } else if (role_ == "auto_lan") {
            if (tx_active_ && !tx_topic_.empty())
                owner_->detach("tx", tx_topic_);
            if (rx_active_ && !rx_topic_.empty())
                owner_->detach("rx", rx_topic_);
        } else if (active_) {
            owner_->detach(role_, topic_);
        }
    }
    /// Unique registration key tracked by `ActGatewayPlugin::registrations_`.
    std::string registration() const
    {
        return registration_;
    }
    /// Start `wan_hub` or attach a static `tx`/`rx` route (`auto_lan` uses `on_*_enabled`).
    void on_start(Route &route) override
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (role_ == "hub") {
            owner_->start_hub(route);
            active_ = true;
        } else if (role_ == "tx" || role_ == "rx") {
            owner_->attach(route, role_, topic_);
            active_ = true;
        }
    }
    /// Stop `wan_hub` or detach LAN endpoints when Routing Service stops this route.
    void on_stop(Route &) override
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (role_ == "hub") {
            if (!active_)
                return;
            owner_->stop_hub();
            active_ = false;
        } else if (role_ == "auto_lan") {
            if (tx_active_ && !tx_topic_.empty()) {
                owner_->detach("tx", tx_topic_);
                tx_active_ = false;
            }
            if (rx_active_ && !rx_topic_.empty()) {
                owner_->detach("rx", rx_topic_);
                rx_active_ = false;
            }
        } else if (active_) {
            owner_->detach(role_, topic_);
            active_ = false;
        }
    }
    /// Attach a newly discovered LAN TX `DataReader` created by `<auto_topic_route>`.
    void on_input_enabled(
            Route &,
            rti::routing::processor::Input &input) override
    {
        if (role_ != "auto_lan")
            return;
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        try {
            tx_topic_ = owner_->attach_auto_tx(input);
            tx_active_ = !tx_topic_.empty();
        } catch (const std::exception &error) {
            rti::config::Logger::instance().warning(
                    ("rs.gateway.auto_discover.tx_error error="
                     + std::string(error.what()))
                            .c_str());
        }
    }
    /// Detach a LAN TX `DataReader` when its local publishers disappear.
    void on_input_disabled(Route &, rti::routing::processor::Input &) override
    {
        if (role_ != "auto_lan")
            return;
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (tx_active_ && !tx_topic_.empty()) {
            owner_->detach("tx", tx_topic_);
            tx_active_ = false;
        }
    }
    /// Attach a newly discovered LAN RX `DataWriter` created by `<auto_topic_route>`.
    void on_output_enabled(
            Route &,
            rti::routing::processor::Output &output) override
    {
        if (role_ != "auto_lan")
            return;
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        try {
            rx_topic_ = owner_->attach_auto_rx(output);
            rx_active_ = !rx_topic_.empty();
        } catch (const std::exception &error) {
            rti::config::Logger::instance().warning(
                    ("rs.gateway.auto_discover.rx_error error="
                     + std::string(error.what()))
                            .c_str());
        }
    }
    /// Detach a LAN RX `DataWriter` when its local subscribers disappear.
    void on_output_disabled(
            Route &,
            rti::routing::processor::Output &) override
    {
        if (role_ != "auto_lan")
            return;
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (rx_active_ && !rx_topic_.empty()) {
            owner_->detach("rx", rx_topic_);
            rx_active_ = false;
        }
    }
    /// Run a hub pump immediately when new WAN data arrives on `wan_hub`.
    void on_data_available(Route &route) override
    {
        pump(route);
    }
    /// Run a scheduled hub pump on the session's 50 ms `<periodic_action>`.
    void on_periodic_action(Route &route) override
    {
        pump(route);
    }

private:
    /// Forward pump notifications exclusively for `wan_hub` under `GatewayPorts::mutex`.
    void pump(Route &route)
    {
        // Only `wan_hub` owns the 6 shared WAN outputs/inputs; callbacks on
        // child `auto_lan` routes pass the child's `Route&`, so LAN TX draining
        // runs on `wan_hub`'s 50 ms `<periodic_action>` (and WAN RX wakeups).
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (active_ && role_ == "hub")
            owner_->pump(route);
    }
    std::shared_ptr<GatewayHub> owner_;
    std::string role_, topic_, tx_topic_, rx_topic_, registration_;
    bool active_ = false;
    bool tx_active_ = false;
    bool rx_active_ = false;
};

}}  // namespace act_rs

/**
 * @brief Routing Service `ProcessorPlugin` factory exported as
 * `ActGatewayPlugin_create_processor_plugin` (declared in `<plugin_library>`).
 *
 * Lazily constructs one shared `GatewayHub` when `wan_hub` is created and hands
 * out per-route `GatewayRouteProcessor` adapters for `wan_hub` and every
 * dynamically spawned `lan_auto` route.
 */
class ActGatewayPlugin : public rti::routing::processor::ProcessorPlugin {
public:
    /// Plugin-level properties are unused; per-route properties are passed to `create_processor`.
    explicit ActGatewayPlugin(const rti::routing::PropertySet &)
    {
    }
    /// Instantiate a `GatewayRouteProcessor` for `wan_hub`, `lan_auto`, or static `tx`/`rx`.
    rti::routing::processor::Processor *create_processor(
            rti::routing::processor::Route &,
            const rti::routing::PropertySet &properties) override
    {
        if (!properties.count("act.runtime_mode")) {
            throw std::runtime_error(
                    "act.runtime_mode=independent is required");
        }
        const auto role = properties.at("act.route_role");
        std::lock_guard<std::mutex> lock(mutex_);
        if (role == "auto_lan") {
            if (!owner_) {
                throw std::runtime_error(
                        "wan_hub route must be started before auto_topic_route");
            }
            const auto key = role + "#" + std::to_string(++auto_seq_);
            registrations_.insert(key);
            return new act_rs::GatewayRouteProcessor(owner_, properties, key);
        }
        auto common = properties;
        common.erase("act.route_role");
        common.erase("act.route_topic");
        if (!owner_) {
            owner_.reset(new act_rs::GatewayHub(properties));
            common_ = common;
        } else if (common != common_) {
            throw std::runtime_error(
                    "independent routes must declare the identical gateway "
                    "model");
        }
        const auto topic =
                role == "hub" ? "" : properties.at("act.route_topic");
        owner_->validate_registration(role, topic);
        if (!registrations_.insert(role + ":" + topic).second)
            throw std::runtime_error("duplicate gateway route role/topic");
        return new act_rs::GatewayRouteProcessor(owner_, properties);
    }
    /// Destroy a route's `GatewayRouteProcessor` and release `GatewayHub` once all routes close.
    void delete_processor(
            rti::routing::processor::Route &,
            rti::routing::processor::Processor *processor) override
    {
        std::lock_guard<std::mutex> lock(mutex_);
        auto independent =
                dynamic_cast<act_rs::GatewayRouteProcessor *>(processor);
        if (independent)
            registrations_.erase(independent->registration());
        delete processor;
        if (registrations_.empty()) {
            owner_.reset();
            common_.clear();
        }
    }

private:
    std::mutex mutex_;
    std::shared_ptr<act_rs::GatewayHub> owner_;
    rti::routing::PropertySet common_;
    std::set<std::string> registrations_;
    uint64_t auto_seq_ = 0;
};

using rti::routing::PropertySet;
RTI_PROCESSOR_PLUGIN_CREATE_FUNCTION_DECL(ActGatewayPlugin)
RTI_PROCESSOR_PLUGIN_CREATE_FUNCTION_DEF(ActGatewayPlugin)
