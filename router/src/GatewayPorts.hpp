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
 * local LAN topic instantiates its own `GatewayRouteProcessor` and attaches or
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

#include <dds/dds.hpp>
#include <map>
#include <mutex>

namespace act_rs {

/**
 * @brief Shared table of currently attached LAN TX readers and RX writers,
 * serialized across `wan_hub` and `lan_auto` route callbacks via `mutex`.
 */
struct GatewayPorts {
    using Data = dds::core::xtypes::DynamicData;

    /// Recursive lock serializing attach/detach callbacks and `wan_hub` pumps.
    std::recursive_mutex mutex;

    /// Active local LAN -> WAN (TX) `DynamicData` readers keyed by topic name.
    std::map<std::string, dds::sub::DataReader<Data>> inputs;

    /// Active WAN -> local LAN (RX) `DynamicData` writers keyed by topic name.
    std::map<std::string, dds::pub::DataWriter<Data>> outputs;
};

}  // namespace act_rs
