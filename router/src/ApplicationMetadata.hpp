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

#include "core/GatewayTypes.hpp"

#include <algorithm>
#include <stdexcept>

namespace act_rs { namespace application {

using Data = dds::core::xtypes::DynamicData;
using Struct = dds::core::xtypes::StructType;
using Kind = dds::core::xtypes::TypeKind;

inline uint32_t destination_index(
        const dds::core::xtypes::DynamicType &type, const std::string &field)
{
    if (type.kind() != Kind::STRUCTURE_TYPE)
        throw std::runtime_error("expected a discovered LAN structure");
    const auto &structure = static_cast<const Struct &>(type);
    const auto index = structure.find_member_by_name(field);
    if (index == Struct::INVALID_INDEX)
        return 0;
    if (structure.member(index).type().kind() != Kind::STRING_TYPE)
        throw std::runtime_error("destination field must be a string: " + field);
    return index + 1; // DynamicData indexes start at one, unlike StructType.
}

inline void add_destination(
        const Data &sample, uint32_t index, router::WanMetadata &metadata)
{
    if (!sample.member_exists(index))
        return;
    const auto id = sample.value<std::string>(index);
    auto &ids = metadata.destination_ids;
    if (id.empty() || std::find(ids.begin(), ids.end(), id) != ids.end())
        return;
    if (ids.size() >= router::kMaxDestinationIds)
        throw std::runtime_error("too many destination IDs");
    ids.push_back(id);
}

inline void add_sample_metadata(
        const Data &sample, uint32_t destination, router::WanMetadata &metadata)
{
    if (destination)
        add_destination(sample, destination, metadata);
}

} }  // namespace act_rs::application
