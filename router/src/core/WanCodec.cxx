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
const char* const kUnkeyedSentinel = "__unkeyed__";
const uint8_t kBinaryMagic[4] = {'A', 'C', 'T', '5'};

uint32_t fnv1a_32(const std::string& text) {
    uint32_t h = 2166136261u;
    for (unsigned char c : text) {
        h ^= c;
        h *= 16777619u;
    }
    return h;
}

void require(bool condition, const std::string& message) {
    if (!condition) {
        throw std::runtime_error("WAN codec: " + message);
    }
}

uint64_t parse_strict_unsigned(const std::string& raw, uint64_t max_value, const char* label) {
    require(!raw.empty(), std::string("empty ") + label);
    uint64_t acc = 0;
    for (char c : raw) {
        require(c >= '0' && c <= '9', std::string("invalid ") + label);
        const uint64_t digit = static_cast<uint64_t>(c - '0');
        require(acc <= (max_value - digit) / 10, std::string("overflow in ") + label);
        acc = acc * 10 + digit;
    }
    return acc;
}

int64_t parse_strict_signed(const std::string& raw, int64_t min_value, int64_t max_value,
                            const char* label) {
    require(!raw.empty(), std::string("empty ") + label);
    const bool neg = raw[0] == '-';
    const size_t start = neg ? 1 : 0;
    require(start < raw.size(), std::string("invalid ") + label);
    const uint64_t limit = neg
            ? static_cast<uint64_t>(-(min_value + 1)) + 1ULL
            : static_cast<uint64_t>(max_value);
    const uint64_t mag = parse_strict_unsigned(raw.substr(start), limit, label);
    if (!neg) return static_cast<int64_t>(mag);
    if (mag == static_cast<uint64_t>(-(min_value + 1)) + 1ULL) return min_value;
    return -static_cast<int64_t>(mag);
}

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

template <typename Spec>
void collect_auto_keys(const Struct& stype, const std::string& prefix, bool inherit_key,
                       const std::string& skip_top_member, std::vector<Spec>& out) {
    for (const auto& member : stype.members()) {
        if (prefix.empty() && !skip_top_member.empty() && member.name() == skip_top_member) {
            continue;
        }
        const bool is_key = inherit_key || member.is_key();
        if (!is_key) continue;
        const std::string mname(member.name());
        const std::string path = prefix.empty() ? mname : (prefix + "." + mname);
        const auto& mtype = member.type();
        const auto kind = mtype.kind();
        if (kind == Kind::STRUCTURE_TYPE) {
            collect_auto_keys(static_cast<const Struct&>(mtype), path, true, "", out);
        } else if (kind == Kind::STRING_TYPE) {
            out.push_back({path, 's', kind});
        } else if (kind == Kind::INT_8_TYPE || kind == Kind::UINT_8_TYPE ||
                   kind == Kind::INT_16_TYPE || kind == Kind::UINT_16_TYPE ||
                   kind == Kind::INT_32_TYPE || kind == Kind::UINT_32_TYPE ||
                   kind == Kind::INT_64_TYPE || kind == Kind::UINT_64_TYPE) {
            out.push_back({path, 'i', kind});
        } else if (kind == Kind::ENUMERATION_TYPE) {
            out.push_back({path, 'e', kind});
        } else if (kind == Kind::BOOLEAN_TYPE) {
            out.push_back({path, 'b', kind});
        } else {
            throw std::runtime_error("WAN codec: unsupported @key member kind at " + path);
        }
    }
}

template <typename Spec>
std::vector<Spec> auto_key_specs(const dds::core::xtypes::DynamicType& type,
                                 const std::string& topic) {
    require(type.kind() == Kind::STRUCTURE_TYPE, "expected structure for " + type.name());
    std::vector<Spec> specs;
    // ContactReport.source is authoritatively restored from envelope.source_id on decode.
    const std::string skip = topic == "ContactReport" ? "source" : "";
    collect_auto_keys(static_cast<const Struct&>(type), "", false, skip, specs);
    return specs;
}

template <typename Spec>
std::string encode_auto_key(const Data& sample, const std::vector<Spec>& specs) {
    if (specs.empty()) return kUnkeyedSentinel;
    std::string encoded = "v1";
    for (const auto& spec : specs) {
        std::string raw;
        if (spec.tag == 's') {
            raw = sample.value<std::string>(spec.path);
        } else if (spec.tag == 'b') {
            raw = sample.value<bool>(spec.path) ? "1" : "0";
        } else if (spec.kind == Kind::INT_8_TYPE) {
            raw = std::to_string(static_cast<int>(sample.value<int8_t>(spec.path)));
        } else if (spec.kind == Kind::UINT_8_TYPE) {
            raw = std::to_string(static_cast<unsigned>(sample.value<uint8_t>(spec.path)));
        } else if (spec.kind == Kind::INT_16_TYPE) {
            raw = std::to_string(sample.value<int16_t>(spec.path));
        } else if (spec.kind == Kind::UINT_16_TYPE) {
            raw = std::to_string(sample.value<uint16_t>(spec.path));
        } else if (spec.kind == Kind::INT_32_TYPE || spec.kind == Kind::ENUMERATION_TYPE) {
            raw = std::to_string(sample.value<int32_t>(spec.path));
        } else if (spec.kind == Kind::UINT_32_TYPE) {
            raw = std::to_string(sample.value<uint32_t>(spec.path));
        } else if (spec.kind == Kind::INT_64_TYPE) {
            raw = std::to_string(sample.value<int64_t>(spec.path));
        } else if (spec.kind == Kind::UINT_64_TYPE) {
            raw = std::to_string(sample.value<uint64_t>(spec.path));
        }
        encoded += "|";
        encoded += spec.tag;
        encoded += ":";
        encoded += std::to_string(raw.size());
        encoded += ":";
        encoded += raw;
    }
    require(encoded.size() <= kMaxInstanceIdBytes,
            "encoded instance_id exceeds 512-byte envelope bound");
    return encoded;
}

template <typename Spec>
Data decode_auto_key(const std::string& instance_id,
                     const dds::core::xtypes::DynamicType& type,
                     const std::vector<Spec>& specs) {
    Data local(type);
    if (specs.empty()) {
        require(instance_id == kUnkeyedSentinel, "unexpected instance_id for unkeyed type");
        return local;
    }
    require(instance_id.rfind("v1|", 0) == 0, "invalid canonical instance_id prefix");
    size_t pos = 3;
    for (size_t i = 0; i < specs.size(); ++i) {
        if (i > 0) {
            require(pos < instance_id.size() && instance_id[pos] == '|',
                    "missing key separator in instance_id");
            ++pos;
        }
        const size_t c1 = instance_id.find(':', pos);
        require(c1 != std::string::npos && c1 == pos + 1, "malformed key tag in instance_id");
        const char tag = instance_id[pos];
        require(tag == specs[i].tag, "key tag mismatch at " + specs[i].path);
        const size_t c2 = instance_id.find(':', c1 + 1);
        require(c2 != std::string::npos, "malformed key length in instance_id");
        const size_t start = c2 + 1;
        require(start <= instance_id.size(), "truncated key value in instance_id");
        const size_t remaining = instance_id.size() - start;
        const size_t byte_len = static_cast<size_t>(
                parse_strict_unsigned(instance_id.substr(c1 + 1, c2 - (c1 + 1)),
                                      remaining, "instance_id length"));
        const std::string raw = instance_id.substr(start, byte_len);
        pos = start + byte_len;
        if (specs[i].tag == 's') {
            local.value<std::string>(specs[i].path, raw);
        } else if (specs[i].tag == 'b') {
            require(raw == "0" || raw == "1", "invalid boolean key value");
            local.value<bool>(specs[i].path, raw == "1");
        } else if (specs[i].kind == Kind::INT_8_TYPE) {
            local.value<int8_t>(specs[i].path, static_cast<int8_t>(parse_strict_signed(
                    raw, std::numeric_limits<int8_t>::min(), std::numeric_limits<int8_t>::max(), "int8 key")));
        } else if (specs[i].kind == Kind::UINT_8_TYPE) {
            local.value<uint8_t>(specs[i].path, static_cast<uint8_t>(parse_strict_unsigned(
                    raw, std::numeric_limits<uint8_t>::max(), "uint8 key")));
        } else if (specs[i].kind == Kind::INT_16_TYPE) {
            local.value<int16_t>(specs[i].path, static_cast<int16_t>(parse_strict_signed(
                    raw, std::numeric_limits<int16_t>::min(), std::numeric_limits<int16_t>::max(), "int16 key")));
        } else if (specs[i].kind == Kind::UINT_16_TYPE) {
            local.value<uint16_t>(specs[i].path, static_cast<uint16_t>(parse_strict_unsigned(
                    raw, std::numeric_limits<uint16_t>::max(), "uint16 key")));
        } else if (specs[i].kind == Kind::INT_32_TYPE || specs[i].kind == Kind::ENUMERATION_TYPE) {
            local.value<int32_t>(specs[i].path, static_cast<int32_t>(parse_strict_signed(
                    raw, std::numeric_limits<int32_t>::min(), std::numeric_limits<int32_t>::max(), "int32 key")));
        } else if (specs[i].kind == Kind::UINT_32_TYPE) {
            local.value<uint32_t>(specs[i].path, static_cast<uint32_t>(parse_strict_unsigned(
                    raw, std::numeric_limits<uint32_t>::max(), "uint32 key")));
        } else if (specs[i].kind == Kind::INT_64_TYPE) {
            local.value<int64_t>(specs[i].path, parse_strict_signed(
                    raw, std::numeric_limits<int64_t>::min(), std::numeric_limits<int64_t>::max(), "int64 key"));
        } else if (specs[i].kind == Kind::UINT_64_TYPE) {
            local.value<uint64_t>(specs[i].path, parse_strict_unsigned(
                    raw, std::numeric_limits<uint64_t>::max(), "uint64 key"));
        }
    }
    require(pos == instance_id.size(), "trailing bytes in instance_id");
    return local;
}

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

void validate_string_capacity(const dds::core::xtypes::DynamicType& type,
                              uint32_t minimum, const std::string& field) {
    require(type.kind() == Kind::STRING_TYPE, "expected string field " + field);
    require(static_cast<const dds::core::xtypes::StringType&>(type).bounds() >= minimum,
            field + " capacity must be at least " + std::to_string(minimum));
}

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

std::string wan_transport_type(const std::string& family) {
    if (family == "Event" || family == "State") return "WanEvent";
    if (family == "Status" || family == "Telemetry") return "WanStatus";
    throw std::runtime_error("WAN codec: unknown transport family " + family);
}

const WanMapping& wan_mapping(const std::string& topic, bool common_type) {
    for (const auto& mapping : wan_mappings(common_type)) {
        if (topic == mapping.topic) {
            return mapping;
        }
    }
    throw std::runtime_error("WAN codec: unmapped topic " + topic);
}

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

WanCodec::WanCodec(dds::core::QosProvider types)
    : WanCodec(std::move(types), wan_mappings()) {}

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
                !mapping.branch.empty() && !mapping.instance_field.empty(),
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
            // Precompute and cache AutoKeyCodec key specs once per topic.
            auto specs = auto_key_specs<AutoKeySpec>(type, mapping.topic);
            Data local(type);
            (void)encode_auto_key(local, specs);
            key_specs_.emplace(mapping.topic, std::move(specs));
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

const WanMapping& WanCodec::mapping(const std::string& topic) const {
    for (const auto& mapping : mappings_) {
        if (mapping.topic == topic) return mapping;
    }
    throw std::runtime_error("WAN codec: unmapped topic " + topic);
}

bool WanCodec::has_mapping(const std::string& topic) const {
    for (const auto& entry : mappings_) {
        if (entry.topic == topic) return true;
    }
    return false;
}

dds::core::xtypes::DynamicType WanCodec::resolve_type(const std::string& type_name) const {
    const auto found = dynamic_types_.find(type_name);
    if (found != dynamic_types_.end()) return found->second;
    return types_->type(type_name);
}

void WanCodec::register_dynamic_type(const std::string& topic,
                                     const std::string& type_name,
                                     const dds::core::xtypes::DynamicType& type) {
    require(binary_payload_, "dynamic type registration requires binary WanFrame");
    require(!topic.empty() && topic.size() <= 255, "invalid discovered topic name");
    require(!type_name.empty(), "empty discovered type name");
    dynamic_types_.emplace(type_name, type);
    if (has_mapping(topic)) return;
    auto specs = auto_key_specs<AutoKeySpec>(type, topic);
    Data local(type);
    (void)encode_auto_key(local, specs);
    key_specs_.emplace(topic, std::move(specs));
    mappings_.push_back(WanMapping{topic, type_name, "Status", topic, 0, "", ""});
}

std::string WanCodec::envelope_type(const WanMapping& mapping) const {
    return common_type_ ? "WanFrame" : "Wan" + mapping.family;
}

void WanCodec::validate_frame_type(const Data& frame, const WanMapping& mapping) const {
    require(frame.type() == types_->type(envelope_type(mapping)),
            "wrong envelope family/type for " + std::string(mapping.topic));
}

Data WanCodec::key_frame(const std::string& topic, const Data& local,
                        const WanMetadata& metadata) const {
    const auto& mapping = this->mapping(topic);
    require(local.type() == resolve_type(mapping.type), "wrong input type for " + topic);
    require(!metadata.source_id.empty(), "empty source identity");
    Data frame(types_->type(envelope_type(mapping)));
    frame.value<std::string>("source_id", metadata.source_id);
    frame.value<std::string>("original_topic", topic);
    if (binary_payload_) {
        frame.value<std::string>("instance_id", encode_auto_key(local, key_specs_.at(topic)));
    } else {
        frame.value<std::string>("instance_id",
                                local.value<std::string>(mapping.instance_field));
    }
    return frame;
}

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

WanDecoded WanCodec::unpack_key(const Data& frame) const {
    require(common_type_ ? frame.type() == types_->type("WanFrame")
                         : frame.type() == types_->type("WanEvent") ||
                           frame.type() == types_->type("WanStatus"),
            "unsupported envelope type");
    const auto topic = frame.value<std::string>("original_topic");
    const auto& mapping = this->mapping(topic);
    validate_frame_type(frame, mapping);
    require(!frame.value<std::string>("source_id").empty(), "empty source identity");
    const auto local_type = resolve_type(mapping.type);
    Data local = binary_payload_
        ? decode_auto_key(frame.value<std::string>("instance_id"), local_type,
                          key_specs_.at(topic))
        : [&] {
              Data d(local_type);
              d.value<std::string>(mapping.instance_field,
                                   frame.value<std::string>("instance_id"));
              return d;
          }();
    if (topic == "ContactReport") {
        const auto source = frame.value<std::string>("source_id");
        require(source.size() <= 100, "ContactReport source identity exceeds LAN source bound");
        local.value<std::string>("source", source);
    }
    return {topic, local};
}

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
        require(encode_auto_key(local, key_specs_.at(decoded.topic))
                == frame.value<std::string>("instance_id"),
                "payload key disagrees with envelope instance_id");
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
        decoded.data.value<std::string>("source", frame.value<std::string>("source_id"));
    }
    return decoded;
}

} // namespace router
