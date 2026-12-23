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
 *        Creates the hub and LAN processors for Routing Service and
 *        shares a single `GatewayHub` instance across them.
 *   2. `HubProcessor` and `LanProcessor` (both derive from `NoOpProcessor`):
 *        Lightweight per-route adapter attached to:
 *          - `wan_hub` (`route_role=hub`, `IMMEDIATE`): starts/stops the
 *            shared WAN hub and drives `GatewayHub::pump()` on `wan_hub` data
 *            arrival and the session's 50 ms `<periodic_action>`.
 *          - `lan_auto` (`route_role=auto_lan`, `ON_DOMAIN_MATCH` via
 *            native `<auto_topic_route>`): receives Routing Service's
 *            `on_input_enabled` / `on_output_enabled` callbacks as local LAN
 *            topics appear via TypeLookup, registering their `DynamicData`
 *            readers/writers in `GatewayPorts`.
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

#include "ApplicationMetadata.hpp"
#include "GatewayModel.hpp"
#include "GatewayMonitor.hpp"
#include "core/WanStatsPoll.hpp"

#include <rti/routing/Logger.hpp>
#include <rti/routing/processor/ProcessorPlugin.hpp>

#include <chrono>
#include <cstdio>
#include <map>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <utility>
#include <vector>

namespace act_rs { namespace {

using Data = dds::core::xtypes::DynamicData;
using Route = rti::routing::processor::Route;
using Reader = dds::sub::DataReader<Data>;
using Writer = dds::pub::DataWriter<Data>;
using Properties = rti::routing::PropertySet;
using SampleInfo = dds::sub::SampleInfo;
constexpr int batch_size = 32;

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

std::string participant_name(const dds::domain::DomainParticipant &participant)
{
    if (participant.domain_id() < 0 || participant.domain_id() > 232)
        throw std::runtime_error("gateway DDS domain outside 0..232");
    const auto name =
            participant.qos().policy<rti::core::policy::EntityName>().name();
    if (!name.is_set() || name.get().empty())
        throw std::runtime_error("gateway participant_name QoS is required");
    return name.get();
}

/**
 * @brief Mirror a DDS invalid-data lifecycle notification (`NOT_ALIVE_DISPOSED`
 * or `NOT_ALIVE_NO_WRITERS`) onto the destination writer's instance.
 * @return True if the instance existed on `writer` and was disposed/unregistered;
 * false if the instance had never been materialized locally.
 */
bool relay_lifecycle(
        Writer writer,
        const dds::core::InstanceHandle &handle,
        const std::string &type_name,
        const dds::sub::SampleInfo &info)
{
    if (handle == dds::core::null) {
        rti::routing::Logger::instance().warn(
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

/**
 * @brief Shared per-process gateway engine owned by `ActGatewayPlugin` and
 * driven by the `wan_hub` route's `HubProcessor`.
 */
class GatewayHub {
public:
    /// Construct the shared model, XML `QosProvider`, and `WanFrame` codec.
    explicit GatewayHub(const Properties &properties)
            : model_(properties),
              types_(model_.config.types_xml_path),
              codec_(types_, model_.config.monitoring)
    {
    }

    /// Thread-safe registry of currently active LAN TX readers and RX writers.
    GatewayPorts ports;

    /// Drop only the native endpoint. Discovered policy and WAN interest
    /// survive a reader gap. Instance handles belong to the departing writer.
    void detach(Direction direction, std::string &topic)
    {
        if (topic.empty())
            return;
        if (direction == Direction::TX) {
            ports.inputs.erase(topic);
        } else {
            ports.outputs.erase(topic);
            rx_handles_.erase(topic);
        }
        topic.clear();
        if (monitor_)
            monitor_->policy_changed();
    }

    /**
     * @brief Initialize the `wan_hub` route: ignore local WAN endpoints on the
     * WAN participant to prevent loopback and start `GatewayMonitor` if enabled.
     */
    void start_hub(Route &route)
    {
        const auto lan = route.output<Data>("monitor_status")
                                 .dds_data_writer().publisher().participant();
        const auto wan = route.output<Data>("wan_out_" + model_.health_channel())
                                 .dds_data_writer().publisher().participant();
        const auto lan_name = participant_name(lan);
        const auto wan_name = participant_name(wan);
        if (lan == wan)
            throw std::runtime_error("LAN and WAN participants must differ");
        if (wan_name != model_.config.router_name)
            throw std::runtime_error("WAN participant_name must match ROUTER_NAME: " + wan_name);
        check_lan(lan, "monitor_status");
        lan_handle_ = lan.instance_handle();
        ports.installed_filters.clear();
        // Suppress local loopback on the WAN participant so our own `WanFrame`
        // publications are never matched or read back by our local WAN inputs.
        for (const auto &family : model_.wan_channels()) {
            auto writer =
                    route.output<Data>("wan_out_" + family).dds_data_writer();
            auto reader =
                    route.input<Data>("wan_in_" + family).dds_data_reader();
            auto participant = writer.publisher().participant();
            if (participant != wan || reader.subscriber().participant() != wan)
                throw std::runtime_error("WAN participant mismatch: " + family);
            const auto cft = dds::core::polymorphic_cast<dds::topic::ContentFilteredTopic<Data>>(
                    reader.topic_description());
            ports.installed_filters.emplace(family, router::WanReceiveFilter {
                    cft.filter_expression(), cft.filter_parameters() });
            dds::pub::ignore(participant, writer.instance_handle());
            dds::sub::ignore(participant, reader.instance_handle());
        }
        if (model_.config.monitoring) {
            monitor_.reset(new GatewayMonitor(route, model_, codec_, ports));
        }
        rti::routing::Logger::instance().warn(
                ("event=rs.gateway.started node=" + model_.config.router_name
                 + " lan=" + lan_name + " wan=" + wan_name
                 + " mode=" + std::string(monitor_ ? "mesh" : "data_plane_only")
                  + " auto_discover=auto_topic_route")
                        .c_str());
        // The mesh launcher waits for this line in the redirected router log.
        std::fflush(stdout);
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
        const auto participant = reader.subscriber().participant();
        check_lan(participant, input.name());
        if (ports.inputs.count(topic))
            return "";
        auto qos = reader.qos();
        const auto spec = describe(Direction::TX, topic, type_name, typed.create_data().type(), qos);
        GatewayPorts::attach(ports.inputs, reader, model_, codec_, spec,
                [&](const GatewayModel &candidate) {
                    const auto ms = candidate.tx_min_separation_ms(topic);
                    if (ms > 0) {
                        qos << dds::core::policy::TimeBasedFilter(
                                dds::core::Duration::from_millisecs(ms));
                        reader.qos(qos);
                    }
                });
        lan_handle_ = participant.instance_handle();
        attached(spec);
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
        auto participant = writer.publisher().participant();
        check_lan(participant, output.name());
        if (ports.outputs.count(topic))
            return "";
        // Ignore our own LAN output writer on the local LAN participant so
        // `lan_auto` never discovers our RX writer as a new TX publication.
        const auto spec = describe(Direction::RX, topic, type_name, typed.create_data().type(), writer.qos());
        GatewayPorts::attach(ports.outputs, writer, model_, codec_, spec,
                [&](const GatewayModel &) {
                    dds::pub::ignore(participant, writer.instance_handle());
                });
        lan_handle_ = participant.instance_handle();
        attached(spec);
        return topic;
    }

    /// STOP belongs to the hub. A surviving LAN route may never see another
    /// enable callback, so only its own detach can release its endpoints and keys.
    void stop_hub()
    {
        monitor_.reset();
        ports.installed_filters.clear();
        admission_.clear();
        replaceable_loss_reported_.clear();
        needs_filter_refresh_ = true;
    }

private:
    template <typename Qos>
    DiscoveredTopic describe(
            Direction direction, const std::string &topic, const std::string &type_name,
            const dds::core::xtypes::DynamicType &type, const Qos &qos) const
    {
        const auto family = classify_lan_qos(
                qos.template policy<dds::core::policy::Reliability>(),
                qos.template policy<dds::core::policy::Durability>());
        const auto destination = application::destination_index(type, model_.destination_field);
        return { direction, topic, type_name, type, family, destination };
    }

    void attached(const DiscoveredTopic &topic)
    {
        needs_filter_refresh_ = true;
        rti::routing::Logger::instance().local(
                (std::string("rs.gateway.auto_discover.")
                 + (topic.direction == Direction::TX ? "tx" : "rx")
                 + " node=" + model_.config.router_name + " topic=" + topic.name
                 + " type=" + topic.type_name + " channel=" + model_.channel(topic.name)).c_str());
    }

    // LAN enable callbacks can precede hub start. All must share the status writer's participant.
    void check_lan(const dds::domain::DomainParticipant &participant, const std::string &port) const
    {
        if ((!ports.installed_filters.empty() || !ports.inputs.empty() || !ports.outputs.empty())
            && participant.instance_handle() != lan_handle_)
            throw std::runtime_error("LAN participant mismatch: " + port);
    }

    /// Forward data first, then each final non-alive state without a payload.
    template <typename Samples, typename Forward>
    void process_native(
            const std::string &topic,
            const Samples &samples,
            Forward forward)
    {
        std::map<std::string, SampleInfo> instances;
        for (const auto &sample : samples) {
            try {
                const auto key = router::wan_handle_key(sample.info().instance_handle());
                instances[key] = sample.info();
                if (sample.info().valid()) {
                    const Data &data = sample.data();
                    forward(&data, sample.info(), key);
                }
            } catch (const std::exception &error) {
                rti::routing::Logger::instance().error(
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
                forward(nullptr, info, instance.first);
            } catch (const std::exception &error) {
                rti::routing::Logger::instance().error(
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
        if (family != model_.channel(decoded.topic)) {
            throw std::runtime_error("wrong WAN family for " + decoded.topic);
        }
        return decoded;
    }

    void consume_wan(
            Reader reader,
            const std::string &channel,
            const std::string &topic,
            bool observed_only = false)
    {
        dds::sub::Query query(reader, "original_topic = %0", { "'" + topic + "'" });
        const auto state = observed_only
                ? dds::sub::status::DataState(dds::sub::status::SampleState::read())
                : dds::sub::status::DataState::any();
        dds::core::InstanceHandle previous = dds::core::null;
        int remaining = batch_size;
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
            // A query can admit unrelated invalid-data notifications. Check
            // the envelope key before taking only this instance.
            Data key(types_->type(reader.topic_description().type_name()));
            reader.key_value(key, handle);
            if (key.value<std::string>("original_topic") != topic)
                continue;
            const auto samples = reader.select()
                                         .state(state)
                                         .instance(handle)
                                         .max_samples(remaining)
                                         .take();
            remaining -= static_cast<int>(samples.length());
            process_native(topic, samples, [&](const Data *frame, const SampleInfo &info, const std::string &) {
                forward_wan_sample(channel, frame ? *frame : key, info, frame != nullptr);
            });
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
        const bool latest_state = model_.is_state_channel(family);
        if (!rejected_changed && (best_effort || latest_state)
            && lost_status->last_reason()
                    == rti::core::status::SampleLostState::lost_by_writer()) {
            const auto now = std::chrono::steady_clock::now();
            auto &reported = replaceable_loss_reported_[family];
            if (now - reported >= std::chrono::seconds(1)) {
                rti::routing::Logger::instance().warn(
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
        rti::routing::Logger::instance().error(
                ("rs.gateway.history_error family=" + family
                 + " error=" + message)
                        .c_str());
        if (monitor_)
            for (const auto &destination : model_.subscriptions()) {
                if (family
                    == model_.channel(destination.first))
                    monitor_->failed(destination.first, false, message, false);
            }
    }

public:
    void pump(Route &route)
    {
        const auto pump_start = std::chrono::steady_clock::now();
        refresh_filters(route);
        process_control();
        forward_lan_to_wan(route);
        forward_wan_to_lan(route);
        record_dispatch_time(pump_start);
    }

private:
    void refresh_filters(Route &route)
    {
        if (needs_filter_refresh_) {
            try {
                GatewayMonitor::apply_model(route, ports, model_, model_);
                needs_filter_refresh_ = false;
                if (monitor_)
                    monitor_->policy_changed();
            } catch (const std::exception &error) {
                rti::routing::Logger::instance().error(
                        ("rs.gateway.auto_discover.apply_error error="
                         + std::string(error.what()))
                                .c_str());
            }
        }
    }

    void process_control()
    {
        if (monitor_) {
            try {
                monitor_->tick();
            } catch (const std::exception &error) {
                rti::routing::Logger::instance().error(
                        ("rs.monitor.error error=" + std::string(error.what()))
                                .c_str());
            }
        }
    }

    void forward_lan_to_wan(Route &route)
    {
        std::vector<std::string> source_topics;
        for (const auto &source : model_.publications())
            source_topics.push_back(source.first);
        for (const auto &topic : source_topics) {
            const auto input = ports.inputs.find(topic);
            if (input == ports.inputs.end())
                continue;
            auto reader = input->second;
            const auto samples = reader.select().max_samples(batch_size).take();
            process_native(topic, samples, [&](const Data *data, const SampleInfo &info, const std::string &instance_id) {
                const auto &policy = model_.publications().at(topic);
                if (!policy.enabled)
                    return;
                router::WanMetadata metadata;
                if (data) {
                    metadata = model_.metadata(topic);
                    application::add_sample_metadata(
                            *data, policy.interest.addressed ? policy.destination_index : 0, metadata);
                    if (policy.interest.addressed && metadata.destination_ids.empty()
                        && !metadata.global && !metadata.control)
                        return;
                } else {
                    metadata.source_id = model_.config.router_name;
                }
                metadata.instance_id = instance_id;
                const auto frame = data
                        ? codec_.pack(topic, *data, metadata)
                        : codec_.key_frame(topic, metadata);
                auto writer = route.output<Data>("wan_out_" + model_.channel(topic))
                                      .dds_data_writer();
                record_write(topic, true, data != nullptr, [&] {
                    if (data) {
                        writer.write(frame);
                        return true;
                    }
                    return relay_lifecycle(
                            writer, writer.lookup_instance(frame), frame.type().name(), info);
                });
            });
        }
    }

    void forward_wan_sample(
            const std::string &family, const Data &frame, const SampleInfo &info, bool valid)
    {
        if (frame.value<std::string>("source_id")
            == model_.config.router_name)
            return;
        auto decoded = decode(family, frame, valid);
        if (monitor_
            && (model_.is_event_channel(family)
                || model_.is_state_channel(family) || !valid))
            monitor_->received(family, frame, info);
        if (decoded.topic == "RouterHealth"
            || decoded.topic == "RouterConfig")
            return;
        const auto found = model_.subscriptions().find(decoded.topic);
        if (found == model_.subscriptions().end()
            || !found->second.enabled)
            return;
        auto writer = ports.outputs.at(decoded.topic);
        const std::string rx_key =
                decoded.source_id + "|" + decoded.instance_id;
        record_write(decoded.topic, false, valid, [&] {
            if (valid) {
                writer.write(decoded.data);
                const auto h = writer.lookup_instance(decoded.data);
                if (h != dds::core::null)
                    rx_handles_[decoded.topic][rx_key] = h;
                return true;
            }
            auto &topic_handles = rx_handles_[decoded.topic];
            const auto hit = topic_handles.find(rx_key);
            const auto h = hit != topic_handles.end()
                    ? hit->second
                    : dds::core::InstanceHandle(dds::core::null);
            const bool ok = relay_lifecycle(
                    writer, h, decoded.data.type().name(), info);
            if (ok && hit != topic_handles.end()) {
                topic_handles.erase(hit);
            }
            return ok;
        });
    }

    void observe_presence(Reader reader, const std::string &channel)
    {
        const auto samples = reader.select()
                                     .state(dds::sub::status::SampleState::not_read())
                                     .max_samples(batch_size)
                                     .read();
        for (const auto &sample : samples) {
            try {
                if (sample.info().valid()
                    && sample.data().value<std::string>("source_id") != model_.config.router_name)
                    monitor_->received(channel, sample.data(), sample.info());
            } catch (const std::exception &error) {
                rti::routing::Logger::instance().error(
                        ("rs.sample.error input=wan_in_" + channel + " error=" + error.what()).c_str());
            }
        }
    }

    void forward_wan_to_lan(Route &route)
    {
        for (const auto &channel : model_.wan_channels()) {
            auto reader = route.input<Data>("wan_in_" + channel).dds_data_reader();
            observe_admission(reader, channel);
            // Credit presence even without LAN subscribers. Only take samples
            // already marked read by this pass on the shared health channel.
            const bool observed_only = monitor_ && channel == model_.health_channel();
            if (observed_only)
                observe_presence(reader, channel);
            for (const auto &destination : model_.subscriptions()) {
                const auto &topic = destination.first;
                if (model_.channel(topic) != channel)
                    continue;
                const auto output = ports.outputs.find(topic);
                if (output != ports.outputs.end()
                    && output->second.publication_matched_status().current_count() > 0)
                    consume_wan(reader, channel, topic, observed_only);
            }
            if (channel == model_.config_channel())
                consume_wan(reader, channel, "RouterConfig");
            if (channel == model_.health_channel())
                consume_wan(reader, channel, "RouterHealth", observed_only);
        }
    }

    void record_dispatch_time(std::chrono::steady_clock::time_point pump_start)
    {
        if (monitor_) {
            const auto elapsed_us =
                    std::chrono::duration_cast<std::chrono::microseconds>(
                            std::chrono::steady_clock::now() - pump_start)
                            .count();
            monitor_->record_dispatch_us(
                    elapsed_us > 0 ? static_cast<uint32_t>(elapsed_us) : 0);
        }
    }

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
    dds::core::InstanceHandle lan_handle_ = dds::core::InstanceHandle::nil();
    dds::core::QosProvider types_;
    router::WanCodec codec_;
    std::unique_ptr<GatewayMonitor> monitor_;
    std::map<std::string, std::map<std::string, dds::core::InstanceHandle>>
            rx_handles_;
    bool needs_filter_refresh_ = false;
    std::map<std::string, std::pair<int, int>> admission_;
    std::map<std::string, std::chrono::steady_clock::time_point>
            replaceable_loss_reported_;
};

/// Only the hub can drain LAN readers into the shared WAN outputs.
class HubProcessor : public rti::routing::processor::NoOpProcessor {
public:
    explicit HubProcessor(std::shared_ptr<GatewayHub> owner) : owner_(std::move(owner)) {}

    ~HubProcessor() override { stop(); }

    void on_start(Route &route) override
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        owner_->start_hub(route);
        active_ = true;
    }

    void on_stop(Route &) override { stop(); }
    void on_data_available(Route &route) override { pump(route); }
    void on_periodic_action(Route &route) override { pump(route); }

private:
    void stop()
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (active_) {
            owner_->stop_hub();
            active_ = false;
        }
    }

    void pump(Route &route)
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (active_)
            owner_->pump(route);
    }

    std::shared_ptr<GatewayHub> owner_;
    bool active_ = false;
};

/// A combined LAN route stops when either port disables. The other port
/// may still be enabled and polled by the hub, even before the next START.
/// Detach only on that port's disable callback or final route deletion.
class LanProcessor : public rti::routing::processor::NoOpProcessor {
public:
    explicit LanProcessor(std::shared_ptr<GatewayHub> owner) : owner_(std::move(owner)) {}

    ~LanProcessor() override
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        owner_->detach(Direction::TX, tx_topic_);
        owner_->detach(Direction::RX, rx_topic_);
    }

    /// Attach a newly discovered LAN TX `DataReader` created by `<auto_topic_route>`.
    void on_input_enabled(
            Route &,
            rti::routing::processor::Input &input) override
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (!tx_topic_.empty())
            return;
        try {
            tx_topic_ = owner_->attach_auto_tx(input);
        } catch (const std::exception &error) {
            rti::routing::Logger::instance().warn(
                    ("rs.gateway.auto_discover.tx_error error="
                     + std::string(error.what()))
                            .c_str());
        }
    }
    /// Detach a LAN TX `DataReader` when its local publishers disappear.
    void on_input_disabled(Route &, rti::routing::processor::Input &) override
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        owner_->detach(Direction::TX, tx_topic_);
    }
    /// Attach a newly discovered LAN RX `DataWriter` created by `<auto_topic_route>`.
    void on_output_enabled(
            Route &,
            rti::routing::processor::Output &output) override
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (!rx_topic_.empty())
            return;
        try {
            rx_topic_ = owner_->attach_auto_rx(output);
        } catch (const std::exception &error) {
            rti::routing::Logger::instance().warn(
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
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        owner_->detach(Direction::RX, rx_topic_);
    }

private:
    std::shared_ptr<GatewayHub> owner_;
    std::string tx_topic_, rx_topic_;
};

}}  // namespace act_rs

/**
 * @brief Routing Service `ProcessorPlugin` factory exported as
 * `ActGatewayPlugin_create_processor_plugin` (declared in `<plugin_library>`).
 *
 * Lazily constructs one shared `GatewayHub` when `wan_hub` is created and hands
 * out dedicated processors for `wan_hub` and every
 * dynamically spawned `lan_auto` route.
 */
class ActGatewayPlugin : public rti::routing::processor::ProcessorPlugin {
public:
    /// Plugin-level properties are unused; per-route properties are passed to `create_processor`.
    explicit ActGatewayPlugin(const rti::routing::PropertySet &)
    {
    }
    /// The hub owns the configuration; automatic routes share its lifetime.
    rti::routing::processor::Processor *create_processor(
            rti::routing::processor::Route &,
            const rti::routing::PropertySet &properties) override
    {
        const auto role = properties.at("route_role");
        std::lock_guard<std::mutex> lock(mutex_);
        if (role == "hub") {
            if (!owner_.expired())
                throw std::runtime_error("duplicate WAN hub");
            auto hub = std::make_shared<act_rs::GatewayHub>(properties);
            owner_ = hub;
            return new act_rs::HubProcessor(hub);
        }
        if (role != "auto_lan" || properties.size() != 1)
            throw std::runtime_error("expected only route_role=auto_lan on LAN routes");
        auto hub = owner_.lock();
        if (!hub)
            throw std::runtime_error("wan_hub must precede lan_auto");
        return new act_rs::LanProcessor(hub);
    }
    /// Destroy a route's `HubProcessor` and release `GatewayHub` once all routes close.
    void delete_processor(
            rti::routing::processor::Route &,
            rti::routing::processor::Processor *processor) override
    {
        delete processor;
    }

private:
    std::mutex mutex_;
    std::weak_ptr<act_rs::GatewayHub> owner_;
};

using rti::routing::PropertySet;
RTI_PROCESSOR_PLUGIN_CREATE_FUNCTION_DECL(ActGatewayPlugin)
RTI_PROCESSOR_PLUGIN_CREATE_FUNCTION_DEF(ActGatewayPlugin)
