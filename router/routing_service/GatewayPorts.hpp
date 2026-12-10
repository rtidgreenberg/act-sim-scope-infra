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
    std::map<std::string, dds::sub::DataReader<Data>> inputs;   // LAN -> WAN
                                                                // (TX)
    std::map<std::string, dds::pub::DataWriter<Data>> outputs;  // WAN -> LAN
                                                                // (RX)
};

}  // namespace act_rs
