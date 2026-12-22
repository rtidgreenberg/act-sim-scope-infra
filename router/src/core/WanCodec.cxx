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

#include "core/WanCodec.hpp"

#include <cstring>
#include <limits>
#include <set>
#include <stdexcept>
#include <utility>

namespace router {
namespace {

using Data = dds::core::xtypes::DynamicData;
using Struct = dds::core::xtypes::StructType;
using Kind = dds::core::xtypes::TypeKind;

constexpr size_t kMaxInstanceIdBytes = 512;
const uint8_t kBinaryMagic[4] = {'A', 'C', 'T', '5'};

/// Compute 32-bit FNV-1a hash of `text` to stamp/verify binary `WanFrame` payload type tags.
uint32_t fnv1a_32(const std::string& text) {
    uint32_t h = 2166136261u;
    for (unsigned char c : text) {
        h ^= c;
        h *= 16777619u;
    }
    return h;
}

/// Throw a prefixed `std::runtime_error("WAN codec: ...")` when `condition` is false.
void require(bool condition, const std::string& message) {
    if (!condition) {
        throw std::runtime_error("WAN codec: " + message);
    }
}

/// Return true if `type` is a struct whose `payload` member is `sequence<octet>` (schema 5).
bool is_binary_envelope_type(const dds::core::xtypes::DynamicType& type,
                             size_t* payload_bounds = nullptr) {
    if (type.kind() != Kind::STRUCTURE_TYPE) return false;
    const auto& structure = static_cast<const Struct&>(type);
    const auto index = structure.find_member_by_name("payload");
    if (index == dds::core::xtypes::StructType::INVALID_INDEX) return false;
    const auto& payload = structure.member(index).type();
    if (payload.kind() != Kind::SEQUENCE_TYPE) return false;
    const auto& seq = static_cast<const dds::core::xtypes::SequenceType&>(payload);
    if (seq.content_type().kind() != Kind::OCTET_TYPE) return false;
    if (payload_bounds) *payload_bounds = seq.bounds();
    return true;
}

/// Verify `type`'s top-level `@key` member names match `expected` in exact order.
void validate_keys(const dds::core::xtypes::DynamicType& type,
                   const std::vector<std::string>& expected) {
    require(type.kind() == dds::core::xtypes::TypeKind::STRUCTURE_TYPE,
            "expected structure for " + type.name());
    const auto& structure = static_cast<const Struct&>(type);
    std::vector<std::string> keys;
    for (const auto& member : structure.members()) {
        if (member.is_key()) {
            keys.push_back(member.name());
        }
    }
    require(keys == expected, "unexpected DDS keys for " + type.name());
}

/// Verify `type` is a `StringType` with `bounds() >= minimum`.
void validate_string_capacity(const dds::core::xtypes::DynamicType& type,
                              uint32_t minimum, const std::string& field) {
    require(type.kind() == Kind::STRING_TYPE, "expected string field " + field);
    require(static_cast<const dds::core::xtypes::StringType&>(type).bounds() >= minimum,
            field + " capacity must be at least " + std::to_string(minimum));
}

/// Validate that the `WanFrame` type satisfies all key and header bounds.
void validate_envelope(const dds::core::xtypes::DynamicType& type) {
    validate_keys(type, {"source_id", "original_topic", "instance_id"});
    const auto& structure = static_cast<const Struct&>(type);
    for (const auto& name : {"source_id", "original_topic", "instance_id", "source_role", "run_id"}) {
        validate_string_capacity(structure.member(name).type(),
                std::string(name) == "instance_id" ? 512 : 255, type.name() + "." + name);
    }
    for (const auto& name : {"session_id", "audit_sequence", "membership_revision"}) {
        require(structure.member(name).type().kind() == Kind::UINT_64_TYPE,
                "expected uint64 envelope field " + std::string(name));
    }
    require(structure.member("schema_version").type().kind() == Kind::UINT_32_TYPE,
            "expected uint32 schema_version");
    require(structure.member("sent_at_ns").type().kind() == Kind::INT_64_TYPE,
            "expected int64 sent_at_ns");
    const auto& audience = structure.member("audience").type();
    require(audience.kind() == Kind::STRUCTURE_TYPE, "expected audience structure");
    const auto& fields = static_cast<const Struct&>(audience);
    require(fields.member("control").type().kind() == Kind::BOOLEAN_TYPE &&
            fields.member("global").type().kind() == Kind::BOOLEAN_TYPE,
            "expected boolean audience flags");
    const auto& destinations = fields.member("destination_ids").type();
    require(destinations.kind() == Kind::SEQUENCE_TYPE &&
            static_cast<const dds::core::xtypes::SequenceType&>(destinations)
                .content_type().kind() == Kind::STRING_TYPE,
            "expected string destination sequence");
    const auto& sequence = static_cast<const dds::core::xtypes::SequenceType&>(destinations);
    require(sequence.bounds() >= 16, "audience.destination_ids capacity must be at least 16");
    validate_string_capacity(sequence.content_type(), 255, "audience.destination_ids element");
}

} // namespace

WanCodec::WanCodec(dds::core::QosProvider types, bool monitoring)
    : frame_type_(types->type("WanFrame")) {
    validate_envelope(frame_type_);
    require(is_binary_envelope_type(frame_type_, &payload_max_bytes_),
            "WanFrame.payload must be an octet sequence");
    require(payload_max_bytes_ >= 16, "WanFrame.payload capacity too small");
    if (monitoring) {
        for (const auto* name : {"RouterHealth", "RouterConfig"}) {
            register_dynamic_type(name, name, types->type(name));
        }
    }
}

void WanCodec::register_dynamic_type(const std::string& topic,
                                     const std::string& type_name,
                                     const dds::core::xtypes::DynamicType& type,
                                     const std::function<void()>& prepare) {
    require(!topic.empty() && topic.size() <= 255, "invalid discovered topic name");
    require(!type_name.empty(), "empty discovered type name");
    require(type.kind() == Kind::STRUCTURE_TYPE, "expected structure for " + topic);
    const auto entry = topics_.emplace(topic, TopicType{type_name, type, fnv1a_32(type_name)});
    require(entry.second || (entry.first->second.name == type_name &&
                             entry.first->second.type == type),
            "conflicting type registered for topic " + topic);
    if (prepare) {
        try {
            prepare();
        } catch (...) {
            if (entry.second)
                topics_.erase(topic);
            throw;
        }
    }
}

// Populate only the 3 `@key` fields (`source_id`, `original_topic`, `instance_id`)
// onto a fresh binary `WanFrame` directly from `metadata`.
Data WanCodec::key_frame(const std::string& topic, const WanMetadata& metadata) const {
    require(topics_.count(topic), "unmapped topic " + topic);
    require(!metadata.source_id.empty(), "empty source identity");
    require(!metadata.instance_id.empty(), "empty instance_id");
    require(metadata.instance_id.size() <= kMaxInstanceIdBytes,
            "instance_id exceeds 512-byte envelope bound");
    Data frame(frame_type_);
    frame.value<std::string>("source_id", metadata.source_id);
    frame.value<std::string>("original_topic", topic);
    frame.value<std::string>("instance_id", metadata.instance_id);
    return frame;
}

// Stamp the outer routing metadata and serialize the LAN sample as ACT5 + type tag + CDR.
Data WanCodec::pack(const std::string& topic, const Data& local,
                   const WanMetadata& metadata) const {
    require(metadata.destination_ids.size() <= 16, "destination set exceeds 16-entry limit");
    auto frame = key_frame(topic, metadata);
    const auto& registered = topics_.at(topic);
    require(local.type() == registered.type, "wrong input type for " + topic);
    frame.value<uint32_t>("schema_version", 5u);
    frame.value<std::string>("source_role", metadata.source_role);
    frame.value<uint64_t>("session_id", metadata.session_id);
    frame.value<uint64_t>("audit_sequence", metadata.audit_sequence);
    frame.value<int64_t>("sent_at_ns", metadata.sent_at_ns);
    frame.value<uint64_t>("membership_revision", metadata.membership_revision);
    {
        // Connext `DynamicData` sequences use 1-based element indices (`index + 1`).
        auto audience = frame.loan_value("audience");
        audience.get().value<bool>("control", metadata.control);
        audience.get().value<bool>("global", metadata.global);
        auto destinations = audience.get().loan_value("destination_ids");
        for (size_t index = 0; index < metadata.destination_ids.size(); ++index) {
            destinations.get().value<std::string>(static_cast<uint32_t>(index + 1),
                                                 metadata.destination_ids[index]);
        }
    }
    // Tunnel arbitrary DynamicData as XCDR bytes inside `WanFrame.payload` so the
    // WAN participant never needs application schemas registered in XML.
    std::vector<char> cdr;
    rti::core::xtypes::to_cdr_buffer(cdr, local);
    require(cdr.size() <= payload_max_bytes_ - 8,
            "serialized CDR payload exceeds WanFrame.payload envelope limit");
    const uint32_t type_tag = registered.tag;
    std::vector<uint8_t> octets(8 + cdr.size());
    std::memcpy(octets.data(), kBinaryMagic, 4);
    octets[4] = static_cast<uint8_t>((type_tag >> 24) & 0xffu);
    octets[5] = static_cast<uint8_t>((type_tag >> 16) & 0xffu);
    octets[6] = static_cast<uint8_t>((type_tag >> 8) & 0xffu);
    octets[7] = static_cast<uint8_t>(type_tag & 0xffu);
    if (!cdr.empty()) std::memcpy(octets.data() + 8, cdr.data(), cdr.size());
    frame.set_values<uint8_t>("payload", octets);
    return frame;
}

WanDecoded WanCodec::unpack_key(const Data& frame) const {
    require(frame.type() == frame_type_, "unsupported envelope type");
    const auto topic = frame.value<std::string>("original_topic");
    require(topics_.count(topic), "unmapped topic " + topic);
    const auto source_id = frame.value<std::string>("source_id");
    const auto instance_id = frame.value<std::string>("instance_id");
    require(!source_id.empty(), "empty source identity");
    require(!instance_id.empty(), "empty instance_id");
    return {topic, Data(topics_.at(topic).type), source_id, instance_id};
}

WanDecoded WanCodec::unpack(const Data& frame) const {
    auto decoded = unpack_key(frame);
    const auto& registered = topics_.at(decoded.topic);
    require(frame.value<uint32_t>("schema_version") == 5u, "unsupported schema version");
    const auto octets = frame.get_values<uint8_t>("payload");
    require(octets.size() > 8 && std::memcmp(octets.data(), kBinaryMagic, 4) == 0,
            "invalid or empty binary CDR payload for " + decoded.topic);
    const uint32_t got_tag =
            (static_cast<uint32_t>(octets[4]) << 24) |
            (static_cast<uint32_t>(octets[5]) << 16) |
            (static_cast<uint32_t>(octets[6]) << 8) |
            static_cast<uint32_t>(octets[7]);
    require(got_tag == registered.tag,
            "binary payload type tag disagrees with original_topic " + decoded.topic);
    std::vector<char> cdr(octets.size() - 8);
    std::memcpy(cdr.data(), octets.data() + 8, cdr.size());
    rti::core::xtypes::from_cdr_buffer(decoded.data, cdr);
    return decoded;
}

} // namespace router
