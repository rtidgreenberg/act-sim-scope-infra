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

#pragma once

/**
 * @file GatewayPorts.hpp
 * @brief Thread-safe registry of active local LAN `DynamicData` endpoints.
 *
 * In Routing Service's `<auto_topic_route>` (`ON_DOMAIN_MATCH`), each matched
 * local LAN topic instantiates its own `LanProcessor` and attaches or
 * detaches its underlying DDS `DataReader<DynamicData>` (TX) or
 * `DataWriter<DynamicData>` (RX) here as local applications appear/disappear.
 *
 * @note Only native Connext DDS value handles are stored here — never Routing
 * Service `Route&` references, which belong to an individual route's callback
 * scope. Writing directly to `dds_data_writer()` bypasses Routing Service's
 * `StreamWriter` wrapper (so native `<monitoring>` stream counters on
 * `lan_auto` do not increment; `GatewayMonitor` reports per-topic counts on
 * `GwStatus` instead).
 */

#include "GatewayModel.hpp"
#include <dds/dds.hpp>
#include <map>
#include <mutex>
#include <stdexcept>
#include <vector>

namespace act_rs {

enum class Direction { TX, RX };

struct DiscoveredTopic {
    Direction direction;
    std::string name;
    std::string type_name;
    dds::core::xtypes::DynamicType type;
    std::string family;
    uint32_t destination;
};

/**
 * @brief Shared table of currently attached LAN TX readers and RX writers,
 * serialized across `wan_hub` and `lan_auto` route callbacks via `mutex`.
 */
struct GatewayPorts {
    using Data = dds::core::xtypes::DynamicData;

    /// Recursive lock serializing attach/detach callbacks and `wan_hub` pumps.
    std::recursive_mutex mutex;

    /// Last complete native installation, independent of pending discovery changes.
    std::map<std::string, router::WanReceiveFilter> installed_filters;

    /// Active local LAN -> WAN (TX) `DynamicData` readers keyed by topic name.
    std::map<std::string, dds::sub::DataReader<Data>> inputs;

    /// Active WAN -> local LAN (RX) `DynamicData` writers keyed by topic name.
    std::map<std::string, dds::pub::DataWriter<Data>> outputs;

    /// Under the hub lock, stage live reader QoS before committing the model
    /// and WAN filters. Detached readers use the committed policy on attach.
    template <typename Reader, typename Commit>
    static void apply_rates(
            std::map<std::string, Reader> &readers,
            const std::map<std::string, uint32_t> &rates, Commit commit)
    {
        using Qos = dds::sub::qos::DataReaderQos;
        std::vector<std::pair<std::string, Qos>> saved;
        saved.reserve(rates.size());
        try {
            for (const auto &rate : rates) {
                auto reader = readers.find(rate.first);
                if (reader == readers.end())
                    continue;
                auto qos = reader->second.qos();
                saved.emplace_back(rate.first, qos);
                qos << dds::core::policy::TimeBasedFilter(
                        dds::core::Duration::from_millisecs(rate.second));
                reader->second.qos(qos);
            }
            commit();
        } catch (const std::exception &error) {
            std::string failed;
            for (const auto &entry : saved) {
                try {
                    readers.at(entry.first).qos(entry.second);
                } catch (const std::exception &) {
                    failed += " " + entry.first;
                }
            }
            if (!failed.empty())
                throw std::runtime_error("Reader QoS rollback failed for" + failed + ": " + error.what());
            throw;
        }
    }

    /// Called with mutex held. Allocate the port before changing native QoS.
    template <typename Endpoint, typename Configure>
    static void attach(
            std::map<std::string, Endpoint> &table, const Endpoint &endpoint,
            GatewayModel &model, router::WanCodec &codec,
            const DiscoveredTopic &topic, Configure configure)
    {
        const auto entry = table.emplace(topic.name, endpoint);
        if (!entry.second)
            throw std::runtime_error("duplicate LAN endpoint: " + topic.name);
        try {
            codec.register_dynamic_type(topic.name, topic.type_name, topic.type, [&] {
                model.register_discovered_topic(topic.name, topic.family,
                        topic.direction == Direction::TX, topic.destination, configure);
            });
        } catch (...) {
            table.erase(entry.first);
            throw;
        }
    }
};

}  // namespace act_rs
