#pragma once

// ---------------------------------------------------------------------------
// GatewayPorts — Thread-safe registry of active local LAN DDS endpoints.
//
// In independent route mode (ON_DOMAIN_MATCH), each local LAN topic attaches
// and detaches dynamically as local applications appear or disappear. Only
// native DDS handles (DataReader / DataWriter) are stored here — never
// Routing Service Route references — and all accesses serialize on `mutex`.
// ---------------------------------------------------------------------------

#include <dds/dds.hpp>
#include <map>
#include <mutex>

namespace act_rs {

struct GatewayPorts {
    using Data = dds::core::xtypes::DynamicData;
    std::recursive_mutex mutex;
    std::map<std::string, dds::sub::DataReader<Data>> inputs;   // LAN -> WAN (TX)
    std::map<std::string, dds::pub::DataWriter<Data>> outputs;  // WAN -> LAN (RX)
};

} // namespace act_rs
