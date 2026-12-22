#include <sstream>
#include <fcntl.h>
#include <unistd.h>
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
using Clock = std::chrono::steady_clock;
static std::mutex logging;
#define TRACE(msg) do { Lock guard(logging); std::ostringstream line; line << "CAP " << std::chrono::duration_cast<std::chrono::microseconds>(Clock::now().time_since_epoch()).count() << " " << msg << "\n"; std::cout << line.str() << std::flush; } while (0)

#include "Watch.hpp"

struct Bus {
    std::mutex mutex;
    std::map<std::string, Reader> readers;
    std::map<std::string, Writer> writers;
};

class Processor : public rti::routing::processor::NoOpProcessor {
    std::shared_ptr<Bus> bus;
    bool hub;
    std::string input, output;
    int ticks = 0, period = 50;
    Clock::time_point last = Clock::now();
    bool observed = false;
    std::unique_ptr<Watch> watch;

    void scan(Route &r) {
        Lock lock(bus->mutex);
        auto out = r.output<Data>(0);
        auto wan = out.dds_data_writer();
        auto frame = out.create_data();
        int count = 0;
        for (auto &entry : bus->readers) {
            auto &reader = entry.second;
            if (std::getenv("OBSERVE")) {
                if (!observed) {
                    dds::sub::cond::ReadCondition cond(reader, dds::sub::status::DataState::any());
                    if (cond.trigger_value()) {
                        TRACE("OBSERVE read=1 status=" <<
                            ((reader.status_changes() & dds::core::status::StatusMask::data_available()).any()));
                        observed = true;
                    }
                }
                continue;
            }
            for (auto &s : reader.take()) {
                if (!s.info().valid()) {
                    TRACE("INVALID " << entry.first << " " <<
                        (s.info().state().instance_state() == dds::sub::status::InstanceState::not_alive_disposed()));
                    continue;
                }
                int id = s.data().value<int32_t>("id");
                frame.value<int32_t>("id", id);
                try {
                    wan.write(frame);
                } catch (const std::exception &e) {
                    TRACE("BLOCK " << id << " " << e.what());
                }
                auto w = bus->writers.find(entry.first);
                if (w != bus->writers.end()) w->second.write(s.data());
                ++count;
            }
        }
        auto now = Clock::now();
        if (count) last = now;
        if (std::getenv("ADAPT")) {
            int target = now-last < std::chrono::milliseconds(200) ? 5 : 50;
            if (period != target) {
                period = target;
                r.period(dds::core::Duration(0, period*1000000));
                TRACE("PERIOD " << period);
            }
        }
        if (++ticks % 100 == 0 || count) TRACE("SCAN " << ticks << " " << bus->readers.size() << " " << count);
    }
public:
    Processor(std::shared_ptr<Bus> b, bool h) : bus(b), hub(h) {}
    void on_start(Route &r) override {
        TRACE("START " << (hub ? "hub" : input + "/" + output));
        if (hub) {
            auto w = r.output<Data>(0).dds_data_writer();
            auto p = w.publisher().participant();
            dds::pub::ignore(p, w.instance_handle());
            TRACE("WAN " << w.instance_handle());
        }
    }
    void on_input_enabled(Route &, Input &i) override {
        if (hub) return;
        auto reader = i.get<Data>().dds_data_reader();
        input = reader.topic_description().name();
        Lock lock(bus->mutex);
        bus->readers.emplace(input,reader);
        TRACE("IN " << input << " " << reader.instance_handle());
        if (std::getenv("HISTORY")) {
            auto h=reader.qos().policy<dds::core::policy::History>();
            TRACE("HISTORY " << (h.kind()==dds::core::policy::HistoryKind::KEEP_ALL ? "ALL" : "LAST") << " " << h.depth());
        }
        if (std::getenv("WATCH")) watch.reset(new Watch(reader));
    }
    void on_output_enabled(Route &, Output &o) override {
        if (hub) return;
        auto w = o.get<Data>().dds_data_writer();
        auto p = w.publisher().participant();
        dds::pub::ignore(p, w.instance_handle());
        output = w.topic().name();
        Lock lock(bus->mutex);
        bus->writers.emplace(output,w);
        TRACE("OUT " << output << " " << w.instance_handle());
    }
    void on_input_disabled(Route &, Input &) override {
        if (hub) return;
        watch.reset();
        Lock lock(bus->mutex);
        bus->readers.erase(input);
        TRACE("DROP_IN " << input);
    }
    void on_output_disabled(Route &, Output &port) override {
        if (hub) return;
        Lock lock(bus->mutex);
        const auto name = port.get<Data>().dds_data_writer().topic().name();
        bus->writers.erase(name);
        TRACE("DROP_OUT " << name);
    }
    void on_periodic_action(Route &r) override {
        if (hub) scan(r);
    }
    void on_data_available(Route &r) override {
        if (hub) {
            TRACE("SIGNAL hub");
            if (std::getenv("SIGNAL")) scan(r);
        } else if (std::getenv("DRAIN")) {
            auto samples = r.input<Data>(0).dds_data_reader().take();
            TRACE("DATA " << input << " " << samples.length());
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
