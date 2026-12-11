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
// GatewayProcessor — RTI Routing Service C++11 Processor Plugin.
//
// Bridges local LAN application topics onto the 6 shared WAN channels
// (High/Low x Event/State/Periodic) using compressed binary WanFrame
// envelopes with typed outer routing headers.
//
// Execution model:
//   - "hub" route (IMMEDIATE): owns the 6 shared WAN endpoints, GatewayMonitor,
//     and the periodic pump() loop.
//   - "tx" / "rx" routes (ON_DOMAIN_MATCH): attach and detach local LAN
//     DataReaders/DataWriters dynamically into GatewayPorts as local apps
//     appear/disappear, inheriting any active LAN TX TimeBasedFilter rate cap.
// ---------------------------------------------------------------------------

#include "GatewayModel.hpp"
#include "GatewayMonitor.hpp"
#include "core/Log.hpp"
#include "core/WanStatsPoll.hpp"

#include <rti/routing/processor/ProcessorPlugin.hpp>

#include <algorithm>
#include <chrono>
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
        router::Log::error(
                "rs.gateway.endpoint_rejected",
                { { "error", "LAN participant/domain mismatch" },
                  { "port", port },
                  { "expected_identity", identity },
                  { "actual_identity", name.is_set() ? name.get() : "" },
                  { "actual_domain",
                    std::to_string(participant.domain_id()) } });
        throw std::runtime_error("LAN participant/domain mismatch: " + port);
    }
}
bool enabled(const std::vector<Binding> &bindings)
{
    return std::any_of(
            bindings.begin(),
            bindings.end(),
            [](const Binding &binding) { return binding.enabled; });
}

// Mirror a DDS invalid-data lifecycle sample (DISPOSED or UNREGISTERED) onto
// the destination DataWriter by looking up the instance handle from its key.
bool lifecycle(Writer writer, const Data &key, const dds::sub::SampleInfo &info)
{
    const auto handle = writer.lookup_instance(key);
    if (handle == dds::core::null) {
        router::Log::warn(
                "rs.lifecycle.unmaterialized",
                { { "type", key.type().name() } });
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

class GatewayProcessor : public rti::routing::processor::NoOpProcessor {
public:
    explicit GatewayProcessor(const Properties &properties)
            : model_(properties),
              types_(model_.config.types_xml_path),
              codec_(types_, model_.codec_mappings(), true)
    {
    }

    GatewayPorts ports;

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

    // Attach a dynamically activated (ON_DOMAIN_MATCH) LAN route to the shared
    // gateway hub. TX routes inherit any active TimeBasedFilter rate cap; RX
    // writers are ignored on the local participant to prevent self-loopback.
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
        router::Log::info(
                "rs.gateway.lan_active",
                { { "direction", role }, { "topic", topic } });
    }

    void detach(const std::string &role, const std::string &topic)
    {
        if (role == "tx")
            ports.inputs.erase(topic);
        else
            ports.outputs.erase(topic);
        if (monitor_)
            monitor_->policy_changed();
    }

    void on_start(Route &route) override
    {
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
            monitor_.reset(
                    new GatewayMonitor(route, model_, codec_, types_, &ports));
        }
        router::Log::info(
                "rs.gateway.started",
                { { "node", model_.config.node_name },
                  { "mode", monitor_ ? "mesh" : "data_plane_only" } });
    }

    void on_data_available(Route &route) override
    {
        pump(route);
    }
    void on_periodic_action(Route &route) override
    {
        pump(route);
    }
    void stop_hub()
    {
        monitor_.reset();
    }
    void on_stop(Route &) override
    {
        stop_hub();
    }

private:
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
                router::Log::error(
                        "rs.sample.error",
                        { { "topic", topic }, { "error", error.what() } });
            }
        }
        for (const auto &instance : instances) {
            const auto &info = instance.second;
            if (info.state().instance_state()
                == dds::sub::status::InstanceState::alive())
                continue;
            try {
                Data key(types_->type(reader.topic_description().type_name()));
                reader.key_value(key, info.instance_handle());
                forward(key, info, false);
            } catch (const std::exception &error) {
                router::Log::error(
                        "rs.lifecycle.error",
                        { { "topic", topic }, { "error", error.what() } });
            }
        }
    }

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
                router::Log::warn(
                        best_effort ? "rs.gateway.best_effort_loss"
                                    : "rs.gateway.latest_state_loss",
                        { { "family", family },
                          { "lost", std::to_string(lost) } });
                reported = now;
            }
            return;
        }
        const auto message = "native WAN history loss/rejection: rejected="
                + std::to_string(rejected) + " lost=" + std::to_string(lost)
                + " last_loss_reason="
                + std::to_string(lost_status->last_reason().to_ulong());
        router::Log::error(
                "rs.gateway.history_error",
                { { "family", family }, { "error", message } });
        if (monitor_)
            for (const auto &destination : model_.destinations) {
                if (family
                    == model_.transport_mapping(destination.first).family)
                    monitor_->failed(destination.first, false, message, false);
            }
    }

    void pump(Route &route)
    {
        const auto pump_start = std::chrono::steady_clock::now();
        if (monitor_) {
            try {
                monitor_->tick();
            } catch (const std::exception &error) {
                router::Log::error(
                        "rs.monitor.error",
                        { { "error", error.what() } });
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
                const auto frame = valid
                        ? codec_.pack(topic, data, metadata)
                        : codec_.key_frame(topic, data, metadata);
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
                record_write(decoded.topic, false, valid, [&] {
                    if (valid) {
                        writer.write(decoded.data);
                        return true;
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
                    // Observe any received status for presence even if its LAN
                    // destination is pending. Only this pass marks Status READ;
                    // forwarding selects READ samples, including lifecycle
                    // data.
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
                            router::Log::error(
                                    "rs.sample.error",
                                    { { "input", "wan_in_" + family },
                                      { "error", error.what() } });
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
    std::map<std::string, std::pair<int, int>> admission_;
    std::map<std::string, std::chrono::steady_clock::time_point>
            replaceable_loss_reported_;
};

class IndependentProcessor : public rti::routing::processor::NoOpProcessor {
public:
    IndependentProcessor(
            std::shared_ptr<GatewayProcessor> owner,
            const Properties &properties)
            : owner_(std::move(owner)),
              role_(properties.at("act.route_role")),
              topic_(role_ == "hub" ? "" : properties.at("act.route_topic"))
    {
    }
    ~IndependentProcessor() override
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (role_ == "hub")
            owner_->stop_hub();
        else if (active_)
            owner_->detach(role_, topic_);
    }
    std::string registration() const
    {
        return role_ + ":" + topic_;
    }
    void on_start(Route &route) override
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (role_ == "hub")
            owner_->on_start(route);
        else
            owner_->attach(route, role_, topic_);
        active_ = true;
    }
    void on_stop(Route &route) override
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (!active_)
            return;
        if (role_ == "hub")
            owner_->on_stop(route);
        else
            owner_->detach(role_, topic_);
        active_ = false;
    }
    void on_data_available(Route &route) override
    {
        pump(route);
    }
    void on_periodic_action(Route &route) override
    {
        pump(route);
    }

private:
    void pump(Route &route)
    {
        std::lock_guard<std::recursive_mutex> lock(owner_->ports.mutex);
        if (active_ && role_ == "hub")
            owner_->on_periodic_action(route);
    }
    std::shared_ptr<GatewayProcessor> owner_;
    std::string role_, topic_;
    bool active_ = false;
};

}}  // namespace act_rs

class ActGatewayPlugin : public rti::routing::processor::ProcessorPlugin {
public:
    explicit ActGatewayPlugin(const rti::routing::PropertySet &)
    {
    }
    rti::routing::processor::Processor *create_processor(
            rti::routing::processor::Route &,
            const rti::routing::PropertySet &properties) override
    {
        if (!properties.count("act.runtime_mode")) {
            throw std::runtime_error(
                    "act.runtime_mode=independent is required");
        }
        auto common = properties;
        common.erase("act.route_role");
        common.erase("act.route_topic");
        std::lock_guard<std::mutex> lock(mutex_);
        if (!owner_) {
            owner_.reset(new act_rs::GatewayProcessor(properties));
            common_ = common;
        } else if (common != common_) {
            throw std::runtime_error(
                    "independent routes must declare the identical gateway "
                    "model");
        }
        const auto role = properties.at("act.route_role");
        const auto topic =
                role == "hub" ? "" : properties.at("act.route_topic");
        owner_->validate_registration(role, topic);
        if (!registrations_.insert(role + ":" + topic).second)
            throw std::runtime_error("duplicate gateway route role/topic");
        return new act_rs::IndependentProcessor(owner_, properties);
    }
    void delete_processor(
            rti::routing::processor::Route &,
            rti::routing::processor::Processor *processor) override
    {
        std::lock_guard<std::mutex> lock(mutex_);
        auto independent =
                dynamic_cast<act_rs::IndependentProcessor *>(processor);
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
    std::shared_ptr<act_rs::GatewayProcessor> owner_;
    rti::routing::PropertySet common_;
    std::set<std::string> registrations_;
};

using rti::routing::PropertySet;
RTI_PROCESSOR_PLUGIN_CREATE_FUNCTION_DECL(ActGatewayPlugin)
RTI_PROCESSOR_PLUGIN_CREATE_FUNCTION_DEF(ActGatewayPlugin)
