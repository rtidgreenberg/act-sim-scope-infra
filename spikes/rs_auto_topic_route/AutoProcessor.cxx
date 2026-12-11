#include <dds/dds.hpp>
#include <rti/core/xtypes/DynamicDataImpl.hpp>
#include <rti/routing/processor/ProcessorPlugin.hpp>

#include <iostream>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

namespace {

using Data = dds::core::xtypes::DynamicData;
using Route = rti::routing::processor::Route;
using Input = rti::routing::processor::Input;
using Output = rti::routing::processor::Output;
using Properties = rti::routing::PropertySet;

struct SharedBus {
    std::mutex mutex;
    dds::pub::DataWriter<Data> wan_writer{dds::core::null};
    dds::core::optional<dds::core::xtypes::DynamicType> wan_type;
    std::map<std::string, dds::pub::DataWriter<Data>> lan_writers;
    std::map<std::string, dds::core::xtypes::DynamicType> lan_types;
};

class HubProcessor : public rti::routing::processor::NoOpProcessor {
public:
    explicit HubProcessor(std::shared_ptr<SharedBus> bus) : bus_(std::move(bus)) {}

    void on_start(Route &route) override {
        std::lock_guard<std::mutex> lk(bus_->mutex);
        auto out = route.output<Data>("wan_out");
        bus_->wan_writer = out.dds_data_writer();
        bus_->wan_type = out.create_data().type();
        std::cout << "[SPIKE] hub route started (wan_out ready)" << std::endl;
    }

    void on_data_available(Route &route) override {
        auto reader = route.input<Data>("wan_in").dds_data_reader();
        for (const auto &sample : reader.take()) {
            if (!sample.info().valid()) continue;
            const std::string topic = sample.data().value<std::string>("topic");
            const auto octets = sample.data().get_values<uint8_t>("payload");
            std::lock_guard<std::mutex> lk(bus_->mutex);
            auto wit = bus_->lan_writers.find(topic);
            auto tit = bus_->lan_types.find(topic);
            if (wit == bus_->lan_writers.end() || tit == bus_->lan_types.end()) continue;
            std::vector<char> cdr(octets.begin(), octets.end());
            Data local(tit->second);
            rti::core::xtypes::from_cdr_buffer(local, cdr);
            wit->second.write(local);
            std::cout << "[SPIKE] hub unpacked WAN -> LAN topic=" << topic
                      << " bytes=" << cdr.size() << std::endl;
        }
    }

    void on_stop(Route &) override {
        std::lock_guard<std::mutex> lk(bus_->mutex);
        bus_->wan_writer = dds::core::null;
        bus_->wan_type.reset();
        bus_->lan_writers.clear();
        bus_->lan_types.clear();
    }

private:
    std::shared_ptr<SharedBus> bus_;
};

class AutoTxProcessor : public rti::routing::processor::NoOpProcessor {
public:
    explicit AutoTxProcessor(std::shared_ptr<SharedBus> bus) : bus_(std::move(bus)) {}

    void on_input_enabled(Route &, Input &input) override {
        auto typed = input.get<Data>();
        auto reader = typed.dds_data_reader();
        topic_ = reader.topic_description().name();
        const auto type_name = reader.topic_description().type_name();
        std::cout << "[SPIKE] auto_tx on_input_enabled topic=" << topic_
                  << " type=" << type_name
                  << " reliability=" << reader.qos().policy<dds::core::policy::Reliability>().kind()
                  << std::endl;
    }

    void on_data_available(Route &route) override {
        auto reader = route.input<Data>(0).dds_data_reader();
        for (const auto &sample : reader.take()) {
            if (!sample.info().valid()) continue;
            std::vector<char> cdr;
            rti::core::xtypes::to_cdr_buffer(cdr, sample.data());
            std::lock_guard<std::mutex> lk(bus_->mutex);
            if (bus_->wan_writer == dds::core::null || !bus_->wan_type.is_set()) continue;
            Data frame(bus_->wan_type.get());
            frame.value<std::string>("topic", topic_);
            frame.set_values<uint8_t>(
                    "payload",
                    std::vector<uint8_t>(cdr.begin(), cdr.end()));
            bus_->wan_writer.write(frame);
            std::cout << "[SPIKE] auto_tx packed LAN -> WAN topic=" << topic_
                      << " bytes=" << cdr.size() << std::endl;
        }
    }

private:
    std::shared_ptr<SharedBus> bus_;
    std::string topic_;
};

class AutoRxProcessor : public rti::routing::processor::NoOpProcessor {
public:
    explicit AutoRxProcessor(std::shared_ptr<SharedBus> bus) : bus_(std::move(bus)) {}

    void on_output_enabled(Route &, Output &output) override {
        auto typed = output.get<Data>();
        auto writer = typed.dds_data_writer();
        const auto topic = writer.topic().name();
        const auto type_name = writer.topic().type_name();
        auto participant = writer.publisher().participant();
        dds::pub::ignore(participant, writer.instance_handle());
        {
            std::lock_guard<std::mutex> lk(bus_->mutex);
            bus_->lan_writers.emplace(topic, writer);
            bus_->lan_types.emplace(topic, typed.create_data().type());
        }
        std::cout << "[SPIKE] auto_rx on_output_enabled topic=" << topic
                  << " type=" << type_name << std::endl;
    }

private:
    std::shared_ptr<SharedBus> bus_;
};

class SpikeAutoPlugin : public rti::routing::processor::ProcessorPlugin {
public:
    explicit SpikeAutoPlugin(const Properties &) : bus_(std::make_shared<SharedBus>()) {}

    rti::routing::processor::Processor *create_processor(
            Route &,
            const Properties &properties) override {
        const auto role = properties.at("spike.role");
        if (role == "hub") return new HubProcessor(bus_);
        if (role == "auto_tx") return new AutoTxProcessor(bus_);
        if (role == "auto_rx") return new AutoRxProcessor(bus_);
        throw std::runtime_error("unknown spike.role: " + role);
    }

    void delete_processor(Route &, rti::routing::processor::Processor *p) override {
        delete p;
    }

private:
    std::shared_ptr<SharedBus> bus_;
};

} // namespace

using rti::routing::PropertySet;
RTI_PROCESSOR_PLUGIN_CREATE_FUNCTION_DECL(SpikeAutoPlugin)
RTI_PROCESSOR_PLUGIN_CREATE_FUNCTION_DEF(SpikeAutoPlugin)
