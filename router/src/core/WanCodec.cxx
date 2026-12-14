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

/// Validate that an envelope `DynamicType` (`WanFrame` / `WanEvent` / `WanStatus`) satisfies all key and header bounds.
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

// Return the static ACT topic catalog (`common_type = true` offsets `Status` union discriminators by +100).
const std::vector<WanMapping>& wan_mappings(bool common_type) {
    static const std::vector<WanMapping> mappings{
        {"Mission", "control_command", "Event", "command", 1, "source", "wan_event"},
        {"Team", "TeamAssignment", "Event", "team_assignment", 2,
         "platform_node", "wan_event"},
        {"ActPlatformStatusMode", "PlatformStatusMode", "Event", "status_mode", 3,
         "platform_node", "wan_event"},
        {"PlatformCommandAck", "control_command_ack", "Event", "command_ack", 4,
         "source", "wan_event"},
        {"ContactReport", "contact_report", "Event", "contact_report", 5, "contact_id", "wan_event"},
        {"RouterConfig", "RouterConfig", "Event", "router_config", 6, "router", "wan_event"},
        {"PlatformStatus", "platform_init_status", "Status", "navigation", 1,
         "source", "wan_periodic"},
        {"PlatformData", "platform_data", "Status", "data", 2, "source", "wan_periodic"},
        {"PlatformMissionStatus", "platform_mission_status", "Status", "mission", 3,
         "source", "wan_periodic"},
        {"PlatformWaypointStatus", "platform_waypoint_status", "Status", "waypoint", 4,
         "source", "wan_periodic"},
        {"PlatformDetailStatus", "platform_detail_status", "Status", "detail", 5,
         "source", "wan_periodic"},
        {"PlatformDebugStatus", "platform_debug_status", "Status", "debug", 6,
         "source", "wan_periodic"},
        {"PlatformThrusterStatus", "platform_thruster_status", "Status", "thruster", 7,
         "source", "wan_periodic"},
        {"PlatformPowerStatus", "platform_power_status", "Status", "power", 8,
         "source", "wan_periodic"},
        {"GwDiagnostics", "RouterDiagnostics", "Status", "diagnostics", 9,
         "router", "wan_periodic"},
        {"RouterHealth", "RouterHealth", "Status", "health", 10, "router", "wan_periodic"}
    };
    static const std::vector<WanMapping> common = [&] {
        auto result = mappings;
        for (auto& mapping : result) {
            if (mapping.family == "Status") mapping.discriminator += 100;
        }
        return result;
    }();
    return common_type ? common : mappings;
}

// Map a built-in topic onto `Event`, `State` (`ContactReport`), or `Telemetry`.
WanMapping wan_transport_mapping(const std::string& topic, bool separate_contacts) {
    auto mapping = wan_mapping(topic);
    if (separate_contacts && topic == "ContactReport") {
        mapping.family = "State";
        mapping.qos_profile = "wan_contacts";
    } else if (separate_contacts && std::string(mapping.family) == "Status") {
        mapping.family = "Telemetry";
    }
    return mapping;
}

// Resolve two-envelope split transport type name (`WanEvent` or `WanStatus`).
std::string wan_transport_type(const std::string& family) {
    if (family == "Event" || family == "State") return "WanEvent";
    if (family == "Status" || family == "Telemetry") return "WanStatus";
    throw std::runtime_error("WAN codec: unknown transport family " + family);
}

// Find `topic` in `wan_mappings(common_type)` or throw.
const WanMapping& wan_mapping(const std::string& topic, bool common_type) {
    for (const auto& mapping : wan_mappings(common_type)) {
        if (topic == mapping.topic) {
            return mapping;
        }
    }
    throw std::runtime_error("WAN codec: unmapped topic " + topic);
}

// Validate a custom static binding against `types` (binary struct check or union branch/label check).
WanMapping wan_full_type_mapping(dds::core::QosProvider types,
        const std::string& topic, const std::string& type, const std::string& family,
        const std::string& branch, const std::string& instance_field, bool common_type) {
    require(family == "Event" || family == "Status", "unsupported codec family " + family);
    const auto envelope = types->type(common_type ? "WanFrame" : "Wan" + family);
    require(envelope.kind() == dds::core::xtypes::TypeKind::STRUCTURE_TYPE,
            "expected envelope structure");
    if (is_binary_envelope_type(envelope)) {
        // Binary WanFrame needs no union branch; validate the local struct type exists.
        const auto local_type = types->type(type);
        require(local_type.kind() == Kind::STRUCTURE_TYPE, "expected structure for " + topic);
        return {topic, type, family, branch, 0, instance_field,
                family == "Event" ? "wan_event" : "wan_periodic"};
    }
    const auto& payload = static_cast<const Struct&>(envelope).member("payload").type();
    require(payload.kind() == dds::core::xtypes::TypeKind::UNION_TYPE,
            "expected payload union");
    const auto& member = static_cast<const dds::core::xtypes::UnionType&>(payload).member(branch);
    require(member.type() == types->type(type), "branch/type mismatch for " + topic);
    const auto labels = member.labels();
    require(labels.size() == 1 && labels.front() >= 0 &&
            labels.front() != dds::core::xtypes::UnionMember::DEFAULT_LABEL,
            "branch requires one nonnegative, non-default label: " + branch);
    std::set<int32_t> ids;
    std::set<int32_t> discriminators;
    for (const auto& item : static_cast<const dds::core::xtypes::UnionType&>(payload).members()) {
        require(!item.has_id() || ids.insert(item.get_id()).second,
                "duplicate union member ID in " + payload.name());
        for (const auto label : item.labels()) {
            require(discriminators.insert(label).second,
                    "duplicate union label in " + payload.name());
        }
    }
    return {topic, type, family, branch, static_cast<uint32_t>(labels.front()),
            instance_field, family == "Event" ? "wan_event" : "wan_periodic"};
}

// Delegate default construction to the built-in split-envelope catalog.
WanCodec::WanCodec(dds::core::QosProvider types)
    : WanCodec(std::move(types), wan_mappings()) {}

// Validate envelope structure, detect binary vs. union payload mode, and precompute
// per-topic `@key` specs (binary mode) or verify union discriminators (union mode).
WanCodec::WanCodec(dds::core::QosProvider types, std::vector<WanMapping> mappings, bool common_type)
    : types_(std::move(types)), mappings_(std::move(mappings)), common_type_(common_type) {
    if (common_type_) {
        binary_payload_ = is_binary_envelope_type(types_->type("WanFrame"), &payload_max_bytes_);
        if (binary_payload_) {
            require(payload_max_bytes_ >= 16, "WanFrame.payload capacity too small");
        }
    }
    require(binary_payload_ || !mappings_.empty(), "empty binding registry");
    std::set<std::string> topics;
    std::set<std::pair<std::string, std::string>> branches;
    for (const auto& mapping : mappings_) {
        require(!mapping.topic.empty() && !mapping.type.empty() &&
                (binary_payload_ || (!mapping.branch.empty() && !mapping.instance_field.empty())),
                "incomplete binding");
        require(mapping.topic.size() <= 255, "topic name exceeds 255-byte envelope capacity");
        require(mapping.family == "Event" || mapping.family == "Status",
                "unsupported codec family for " + mapping.topic);
        require(topics.insert(mapping.topic).second, "duplicate topic " + mapping.topic);
        if (!binary_payload_) {
            require(branches.emplace(envelope_type(mapping), mapping.branch).second,
                    "duplicate union branch " + mapping.branch);
            const auto prepared = wan_full_type_mapping(types_, mapping.topic, mapping.type,
                    mapping.family, mapping.branch, mapping.instance_field, common_type_);
            require(prepared.discriminator == mapping.discriminator,
                    "discriminator mismatch for " + mapping.topic);
        }
        for (const auto& builtin : wan_mappings(common_type_)) {
            if (mapping.topic != builtin.topic) continue;
            require(mapping.type == builtin.type && mapping.family == builtin.family &&
                    mapping.branch == builtin.branch &&
                    (binary_payload_ || mapping.discriminator == builtin.discriminator) &&
                    mapping.instance_field == builtin.instance_field,
                    "binding disagrees with fixed ACT catalog for " + mapping.topic);
        }
        const auto type = types_->type(mapping.type);
        Data frame(types_->type(envelope_type(mapping)));
        validate_envelope(frame.type());
        if (binary_payload_) {
            require(type.kind() == Kind::STRUCTURE_TYPE, "expected structure for " + mapping.topic);
        } else {
            validate_keys(type, std::string(mapping.topic) == "ContactReport"
                    ? std::vector<std::string>{"source", "contact_id"}
                    : std::vector<std::string>{mapping.instance_field});
            const auto& key_type = static_cast<const Struct&>(type).member(mapping.instance_field).type();
            require(key_type.kind() == Kind::STRING_TYPE,
                    "expected string instance key for " + mapping.topic);
            require(static_cast<const dds::core::xtypes::StringType&>(key_type).bounds() <= 512,
                    "instance key capacity exceeds 512-byte envelope limit for " + mapping.topic);
            Data local(type);
            local.value<std::string>(mapping.instance_field);
            auto payload = frame.loan_value("payload");
            payload.get().value<Data>(mapping.branch, local);
            require(payload.get().value<Data>(mapping.branch).type() == type,
                    "branch/type mismatch for " + std::string(mapping.topic));
            require(payload.get().discriminator_value() == mapping.discriminator,
                    "discriminator mismatch for " + std::string(mapping.topic));
        }
    }
}

// Lookup `topic`'s `WanMapping` in `mappings_` or throw.
const WanMapping& WanCodec::mapping(const std::string& topic) const {
    for (const auto& mapping : mappings_) {
        if (mapping.topic == topic) return mapping;
    }
    throw std::runtime_error("WAN codec: unmapped topic " + topic);
}

// Return true if `topic` has been registered in `mappings_`.
bool WanCodec::has_mapping(const std::string& topic) const {
    for (const auto& entry : mappings_) {
        if (entry.topic == topic) return true;
    }
    return false;
}

// Check runtime-discovered `dynamic_types_` first, then XML `types_`.
dds::core::xtypes::DynamicType WanCodec::resolve_type(const std::string& type_name) const {
    const auto found = dynamic_types_.find(type_name);
    if (found != dynamic_types_.end()) return found->second;
    return types_->type(type_name);
}

// Cache a runtime-discovered `DynamicType` and precompute its `AutoKeySpec` list.
void WanCodec::register_dynamic_type(const std::string& topic,
                                     const std::string& type_name,
                                     const dds::core::xtypes::DynamicType& type) {
    require(binary_payload_, "dynamic type registration requires binary WanFrame");
    require(!topic.empty() && topic.size() <= 255, "invalid discovered topic name");
    require(!type_name.empty(), "empty discovered type name");
    if (has_mapping(topic)) {
        // Reject incompatible type re-registration on an already-mapped topic name
        // (mirrors Routing Service `<auto_topic_route>` single-type-per-topic semantics).
        require(mapping(topic).type == type_name,
                "conflicting type '" + type_name + "' registered for topic " + topic
                + " (expected '" + mapping(topic).type + "')");
        dynamic_types_.emplace(type_name, type);
        return;
    }
    require(type.kind() == Kind::STRUCTURE_TYPE, "expected structure for " + topic);
    dynamic_types_.emplace(type_name, type);
    mappings_.push_back(WanMapping{topic, type_name, "Status", topic, 0, "", ""});
}

// Select `"WanFrame"` (unified 6-channel mode) or `"WanEvent"` / `"WanStatus"`.
std::string WanCodec::envelope_type(const WanMapping& mapping) const {
    return common_type_ ? "WanFrame" : "Wan" + mapping.family;
}

// Ensure an incoming `frame`'s `DynamicType` matches `mapping`'s envelope type.
void WanCodec::validate_frame_type(const Data& frame, const WanMapping& mapping) const {
    require(frame.type() == types_->type(envelope_type(mapping)),
            "wrong envelope family/type for " + std::string(mapping.topic));
}

// Populate only the 3 `@key` fields (`source_id`, `original_topic`, `instance_id`)
// onto a fresh binary `WanFrame` directly from `metadata`.
Data WanCodec::key_frame(const std::string& topic, const WanMetadata& metadata) const {
    require(binary_payload_, "key_frame(topic, metadata) requires binary WanFrame");
    const auto& mapping = this->mapping(topic);
    require(!metadata.source_id.empty(), "empty source identity");
    require(!metadata.instance_id.empty(), "empty instance_id");
    require(metadata.instance_id.size() <= kMaxInstanceIdBytes,
            "instance_id exceeds 512-byte envelope bound");
    Data frame(types_->type(envelope_type(mapping)));
    frame.value<std::string>("source_id", metadata.source_id);
    frame.value<std::string>("original_topic", topic);
    frame.value<std::string>("instance_id", metadata.instance_id);
    return frame;
}

// Populate only the 3 `@key` fields (`source_id`, `original_topic`, `instance_id`)
// onto a fresh envelope `DynamicData` for lifecycle dispose/unregister or `pack()`.
Data WanCodec::key_frame(const std::string& topic, const Data& local,
                        const WanMetadata& metadata) const {
    const auto& mapping = this->mapping(topic);
    require(local.type() == resolve_type(mapping.type), "wrong input type for " + topic);
    if (binary_payload_) {
        return key_frame(topic, metadata);
    }
    require(!metadata.source_id.empty(), "empty source identity");
    Data frame(types_->type(envelope_type(mapping)));
    frame.value<std::string>("source_id", metadata.source_id);
    frame.value<std::string>("original_topic", topic);
    frame.value<std::string>("instance_id",
                            local.value<std::string>(mapping.instance_field));
    return frame;
}

// Stamp outer routing/audit metadata and serialize `local` into `WanFrame.payload`
// (`ACT5` + FNV-1a + XCDR octets in binary mode, or union branch in union mode).
Data WanCodec::pack(const std::string& topic, const Data& local,
                   const WanMetadata& metadata) const {
    require(metadata.destination_ids.size() <= 16, "destination set exceeds 16-entry limit");
    const auto& mapping = this->mapping(topic);
    auto frame = key_frame(topic, local, metadata);
    frame.value<uint32_t>("schema_version", binary_payload_ ? 5u : (common_type_ ? 4u : 3u));
    frame.value<std::string>("source_role", metadata.source_role);
    frame.value<std::string>("run_id", metadata.run_id);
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
    if (binary_payload_) {
        // Tunnel arbitrary DynamicData as XCDR bytes inside `WanFrame.payload` so the
        // WAN participant never needs application schemas registered in XML.
        std::vector<char> cdr;
        rti::core::xtypes::to_cdr_buffer(cdr, local);
        require(cdr.size() <= payload_max_bytes_ - 8,
                "serialized CDR payload exceeds WanFrame.payload envelope limit");
        const uint32_t type_tag = fnv1a_32(mapping.type);
        std::vector<uint8_t> octets(8 + cdr.size());
        std::memcpy(octets.data(), kBinaryMagic, 4);
        octets[4] = static_cast<uint8_t>((type_tag >> 24) & 0xffu);
        octets[5] = static_cast<uint8_t>((type_tag >> 16) & 0xffu);
        octets[6] = static_cast<uint8_t>((type_tag >> 8) & 0xffu);
        octets[7] = static_cast<uint8_t>(type_tag & 0xffu);
        if (!cdr.empty()) std::memcpy(octets.data() + 8, cdr.data(), cdr.size());
        frame.set_values<uint8_t>("payload", octets);
    } else {
        auto payload = frame.loan_value("payload");
        payload.get().value<Data>(mapping.branch, local);
    }
    return frame;
}

// Extract outer key fields (`original_topic`, `source_id`, `instance_id`) and,
// in union mode, populate the local key `DynamicData` sample.
WanDecoded WanCodec::unpack_key(const Data& frame) const {
    require(common_type_ ? frame.type() == types_->type("WanFrame")
                         : frame.type() == types_->type("WanEvent") ||
                           frame.type() == types_->type("WanStatus"),
            "unsupported envelope type");
    const auto topic = frame.value<std::string>("original_topic");
    const auto& mapping = this->mapping(topic);
    validate_frame_type(frame, mapping);
    const auto source_id = frame.value<std::string>("source_id");
    const auto instance_id = frame.value<std::string>("instance_id");
    require(!source_id.empty(), "empty source identity");
    require(!instance_id.empty(), "empty instance_id");
    const auto local_type = resolve_type(mapping.type);
    Data local(local_type);
    if (!binary_payload_) {
        local.value<std::string>(mapping.instance_field, instance_id);
        if (topic == "ContactReport") {
            require(source_id.size() <= 100, "ContactReport source identity exceeds LAN source bound");
            local.value<std::string>("source", source_id);
        }
    }
    return {topic, local, source_id, instance_id};
}

// Decode a full `WanFrame` sample, verifying `schema_version` and `'ACT5'` + FNV-1a
// type tag (or union discriminator).
WanDecoded WanCodec::unpack(const Data& frame) const {
    auto decoded = unpack_key(frame);
    const auto& mapping = this->mapping(decoded.topic);
    const uint32_t expected_schema = binary_payload_ ? 5u : (common_type_ ? 4u : 3u);
    require(frame.value<uint32_t>("schema_version") == expected_schema,
            "unsupported schema version");
    if (binary_payload_) {
        const auto octets = frame.get_values<uint8_t>("payload");
        require(octets.size() > 8 && std::memcmp(octets.data(), kBinaryMagic, 4) == 0,
                "invalid or empty binary CDR payload for " + decoded.topic);
        const uint32_t got_tag =
                (static_cast<uint32_t>(octets[4]) << 24) |
                (static_cast<uint32_t>(octets[5]) << 16) |
                (static_cast<uint32_t>(octets[6]) << 8) |
                static_cast<uint32_t>(octets[7]);
        require(got_tag == fnv1a_32(mapping.type),
                "binary payload type tag disagrees with original_topic " + decoded.topic);
        std::vector<char> cdr(octets.size() - 8);
        std::memcpy(cdr.data(), octets.data() + 8, cdr.size());
        Data local(decoded.data.type());
        rti::core::xtypes::from_cdr_buffer(local, cdr);
        decoded.data = local;
    } else {
        const auto payload = frame.value<Data>("payload");
        require(payload.discriminator_value() == mapping.discriminator,
                "inactive or unknown branch for " + decoded.topic);
        const auto local = payload.value<Data>(mapping.branch);
        require(local.type() == decoded.data.type(), "decoded type mismatch");
        require(local.value<std::string>(mapping.instance_field)
                    == decoded.data.value<std::string>(mapping.instance_field),
                "payload instance ID disagrees with envelope key");
        decoded.data = local;
    }
    if (decoded.topic == "ContactReport") {
        decoded.data.value<std::string>("source", decoded.source_id);
    }
    return decoded;
}

} // namespace router
