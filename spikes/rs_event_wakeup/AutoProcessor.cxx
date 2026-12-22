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

// One blocking waiter per reader for this small diagnostic. Destroy it
// before the owning route releases the reader. Never capture Route or Input.
class Waiter {
    dds::core::cond::GuardCondition stop;
    std::thread worker;
public:
    Waiter(Reader reader, std::function<void(Reader)> drain)
        : worker([this, reader, drain]() {
            try {
                dds::sub::cond::ReadCondition ready(
                    reader, dds::sub::status::DataState::any());
                dds::core::cond::WaitSet ws;
                ws += ready;
                ws += stop;
                while (!stop.trigger_value()) {
                    auto active = ws.wait(dds::core::Duration::infinite());
                    if (stop.trigger_value()) break;
                    for (auto &condition : active)
                        if (condition == ready) drain(reader);
                }
                ws -= ready;
                ws -= stop;
            } catch (const std::exception &e) {
                std::cerr << "WAITER_ERROR " << e.what() << std::endl;
            }
        }) {}
    ~Waiter() {
        stop.trigger_value(true);
        worker.join();
    }
};

struct Bus {
    std::mutex mutex;
    std::map<std::string, std::pair<Writer, Type>> outputs;
    Writer wan{dds::core::null};
    dds::core::optional<Type> type;
    dds::domain::DomainParticipant participant{dds::core::null};
    std::unique_ptr<Waiter> receiver;

    void bind(Writer w, Reader r, Type t) {
        Lock lock(mutex);
        auto p = w.publisher().participant();
        dds::pub::ignore(p, w.instance_handle());
        dds::sub::ignore(p, r.instance_handle());
        wan = w;
        type = t;
        std::cout << "WAN " << w.instance_handle() << " " << r.instance_handle() << std::endl;
    }

    void own() {
        dds::core::QosProvider qos("base.xml");
        participant = dds::domain::DomainParticipant(
            152, qos.participant_qos("SpikeQos::udpv4_only"));
        auto t = qos->type("WanEnvelope");
        dds::topic::Topic<Data> topic(participant, "WanEnvelope", t);
        Writer w(dds::pub::Publisher(participant), topic);
        Reader r(dds::sub::Subscriber(participant), topic);
        bind(w, r, t);
        receiver.reset(new Waiter(r, [this](Reader in) { receive(in); }));
    }

    void send(Reader reader, const std::string &name, const char *source) {
        Lock lock(mutex);
        std::cout << source << " " << name << std::endl;
        for (const auto &s : reader.take()) {
            if (!s.info().valid()) continue;
            if (wan == dds::core::null) {
                std::cerr << "UNBOUND " << name << std::endl;
                continue;
            }
            std::vector<char> bytes;
            rti::core::xtypes::to_cdr_buffer(bytes, s.data());
            Data frame(type.get());
            frame.value<std::string>("topic", name);
            frame.set_values<uint8_t>("payload", std::vector<uint8_t>(bytes.begin(), bytes.end()));
            wan.write(frame);
            std::cout << "TX " << name << " " << s.data().value<int32_t>("id")
                      << " peers " << wan.publication_matched_status().current_count() << std::endl;
        }
    }

    void receive(Reader reader) {
        Lock lock(mutex);
        for (const auto &s : reader.take()) {
            if (!s.info().valid()) continue;
            auto name = s.data().value<std::string>("topic");
            auto it = outputs.find(name);
            if (it == outputs.end()) {
                std::cerr << "NO_OUTPUT " << name << std::endl;
                continue;
            }
            auto bytes = s.data().get_values<uint8_t>("payload");
            Data local(it->second.second);
            rti::core::xtypes::from_cdr_buffer(local, std::vector<char>(bytes.begin(), bytes.end()));
            it->second.first.write(local);
            std::cout << "RX " << name << " " << local.value<int32_t>("id") << std::endl;
        }
    }
};

class Processor : public rti::routing::processor::NoOpProcessor {
    std::shared_ptr<Bus> bus;
    bool hub;
    std::string input, output;
    std::unique_ptr<Waiter> waiter;
public:
    Processor(std::shared_ptr<Bus> b, bool h) : bus(b), hub(h) {}
    void on_start(Route &r) override {
        if (!hub) return;
        auto out = r.output<Data>(0);
        bus->bind(out.dds_data_writer(), r.input<Data>(0).dds_data_reader(),
                  out.create_data().type());
    }
    void on_input_enabled(Route &, Input &i) override {
        if (hub) return;
        auto reader = i.get<Data>().dds_data_reader();
        input = reader.topic_description().name();
        std::cout << "INPUT " << input << " " << reader.instance_handle() << std::endl;
        if (!std::getenv("CALLBACK_ONLY"))
            waiter.reset(new Waiter(reader, [this](Reader in) { bus->send(in, input, "WAKE"); }));
    }
    void on_output_enabled(Route &, Output &o) override {
        if (hub) return;
        auto out = o.get<Data>();
        auto w = out.dds_data_writer();
        auto p = w.publisher().participant();
        dds::pub::ignore(p, w.instance_handle());
        Lock lock(bus->mutex);
        output = w.topic().name();
        bus->outputs.emplace(output, std::make_pair(w, out.create_data().type()));
        std::cout << "OUTPUT " << output << " " << w.instance_handle() << std::endl;
    }
    void on_data_available(Route &r) override {
        if (hub) bus->receive(r.input<Data>(0).dds_data_reader());
        else if (!waiter) bus->send(r.input<Data>(0).dds_data_reader(), input, "CALLBACK");
        else std::cout << "CALLBACK_ONLY_NOTICE " << input << std::endl;
    }
    void on_input_disabled(Route &, Input &) override {
        waiter.reset();
        std::cout << "DISABLE_INPUT " << input << std::endl;
    }
    void on_output_disabled(Route &, Output &) override {
        Lock lock(bus->mutex);
        if (hub) {
            bus->wan = dds::core::null;
            bus->type.reset();
        } else bus->outputs.erase(output);
        std::cout << "DISABLE_OUTPUT " << output << std::endl;
    }
};

class SpikeAutoPlugin : public rti::routing::processor::ProcessorPlugin {
    std::shared_ptr<Bus> bus = std::make_shared<Bus>();
public:
    explicit SpikeAutoPlugin(const Properties &) {
        if (std::getenv("OWN_WAN")) bus->own();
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
