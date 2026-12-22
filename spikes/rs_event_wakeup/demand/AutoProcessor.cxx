#include <thread>
#include <cstdlib>
#include <functional>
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

using Reader = dds::sub::DataReader<Data>;
using Writer = dds::pub::DataWriter<Data>;
using Type = dds::core::xtypes::DynamicType;
using Lock = std::lock_guard<std::mutex>;

// Single session thread. Only one application topic, two gateways.
struct Bus {
    Writer wan{dds::core::null}, out{dds::core::null};
    dds::core::optional<Type> envelope, local;
    std::map<int, Data> cache;
    std::map<int, dds::core::InstanceHandle> delivered;
    int matches = -1, retry = 0;

    void send(const std::string &name, const Data *sample = nullptr) {
        Data frame(envelope.get());
        frame.value<std::string>("topic", name);
        if (sample) {
            std::vector<char> bytes;
            rti::core::xtypes::to_cdr_buffer(bytes, *sample);
            frame.set_values<uint8_t>("payload", std::vector<uint8_t>(bytes.begin(), bytes.end()));
        }
        wan.write(frame);
        std::cout << "TX " << name << " peers "
                  << wan.publication_matched_status().current_count() << std::endl;
    }

    void tick(Reader in) {
        auto cft = dds::core::polymorphic_cast<dds::topic::ContentFilteredTopic<Data>>(
                in.topic_description());
        int n = out == dds::core::null ? 0 : out.publication_matched_status().current_count();
        if (n != matches) {
            if ((n > 0) != (matches > 0)) {
                std::string sql = "topic = 'Request'";
                if (n) sql += " OR topic = 'ProbeState' OR topic = 'Done'";
                cft->filter(dds::topic::Filter(sql));
                retry = n && !std::getenv("NO_REQUEST") ? 1 : 0;
                if (!n && !std::getenv("KEEP_STALE")) {
                    for (auto &kv : delivered) out.dispose_instance(kv.second);
                    std::cout << "PURGE " << delivered.size() << std::endl;
                    delivered.clear();
                }
            }
            matches = n;
            std::cout << "MATCH " << n << " FILTER " << cft.filter_expression() << std::endl;
        }
        if (retry && --retry == 0) {
            send("Request");
            retry = 10;
        }
    }

    void publish(Reader reader, Type type) {
        for (auto &s : reader.take()) {
            if (!s.info().valid()) {
                Data key(type);
                reader.key_value(key, s.info().instance_handle());
                int id = key.value<int32_t>("id");
                cache.erase(id);
                std::cout << "ERASE " << id << std::endl;
                continue;
            }
            int id = s.data().value<int32_t>("id");
            if (!cache.count(id) && cache.size() >= 8) throw std::runtime_error("cache full");
            cache.erase(id);
            cache.emplace(id, s.data());
            std::cout << "CACHE " << id << " " << s.data().value<int32_t>("version") << std::endl;
            send("ProbeState", &s.data());
        }
    }

    void receive(Reader in) {
        for (auto &s : in.take()) {
            if (!s.info().valid()) continue;
            auto name = s.data().value<std::string>("topic");
            std::cout << "RX " << name << std::endl;
            if (name == "Request") {
                for (auto &kv : cache) send("ProbeState", &kv.second);
                send("Done");
            } else if (name == "Done") {
                retry = 0;
            } else if (matches > 0) {
                auto bytes = s.data().get_values<uint8_t>("payload");
                Data data(local.get());
                rti::core::xtypes::from_cdr_buffer(data, std::vector<char>(bytes.begin(), bytes.end()));
                int id = data.value<int32_t>("id");
                delivered.emplace(id, out.register_instance(data));
                out.write(data);
                std::cout << "WRITE " << id << " " << data.value<int32_t>("version") << std::endl;
            }
        }
    }
};

class Processor : public rti::routing::processor::NoOpProcessor {
    std::shared_ptr<Bus> bus;
    bool hub;
public:
    Processor(std::shared_ptr<Bus> b, bool h) : bus(b), hub(h) {}
    void on_start(Route &r) override {
        std::cout << "START " << (hub ? "hub" : "LAN") << std::endl;
        if (!hub) return;
        auto out = r.output<Data>(0);
        bus->wan = out.dds_data_writer();
        bus->envelope = out.create_data().type();
        auto reader = r.input<Data>(0).dds_data_reader();
        auto p = bus->wan.publisher().participant();
        dds::pub::ignore(p, bus->wan.instance_handle());
        dds::sub::ignore(p, reader.instance_handle());
        std::cout << "WAN " << bus->wan.instance_handle() << " " << reader.instance_handle() << std::endl;
    }
    void on_output_enabled(Route &, Output &o) override {
        if (hub) return;
        auto out = o.get<Data>();
        auto w = out.dds_data_writer();
        auto p = w.publisher().participant();
        dds::pub::ignore(p, w.instance_handle());
        bus->out = w;
        bus->local = out.create_data().type();
        std::cout << "OUTPUT " << w.instance_handle() << std::endl;
    }
    void on_periodic_action(Route &r) override {
        if (hub) bus->tick(r.input<Data>(0).dds_data_reader());
    }
    void on_data_available(Route &r) override {
        auto in = r.input<Data>(0);
        if (hub) bus->receive(in.dds_data_reader());
        else bus->publish(in.dds_data_reader(), in.create_data().type());
    }
    void on_output_disabled(Route &, Output &) override {
        if (hub) bus->wan = dds::core::null;
        else {
            bus->out = dds::core::null;
            bus->delivered.clear();
        }
    }
};

class SpikeAutoPlugin : public rti::routing::processor::ProcessorPlugin {
    std::shared_ptr<Bus> bus = std::make_shared<Bus>();
public:
    explicit SpikeAutoPlugin(const Properties &) {
    }
    rti::routing::processor::Processor *create_processor(Route &, const Properties &p) override {
        return new Processor(bus, p.at("spike.role") == "hub");
    }
    void delete_processor(Route &, rti::routing::processor::Processor *p) override {
        delete p;
    }
};
} // namespace

using rti::routing::PropertySet;
RTI_PROCESSOR_PLUGIN_CREATE_FUNCTION_DECL(SpikeAutoPlugin)
RTI_PROCESSOR_PLUGIN_CREATE_FUNCTION_DEF(SpikeAutoPlugin)
