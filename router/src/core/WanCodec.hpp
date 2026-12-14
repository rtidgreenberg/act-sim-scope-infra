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
 * @file WanCodec.hpp
 * @brief Entity-free `DynamicData` <-> `WanFrame` envelope codec.
 *
 * Multiplexes arbitrary local LAN `DynamicData` topics onto a fixed WAN
 * envelope (`WanFrame` in `gateway.xml`) with three outer `@key` fields:
 *   (`source_id`, `original_topic`, `instance_id`)
 *
 * Payload modes:
 *   - Binary `WanFrame` (`schema_version = 5`, production `gateway.xml`):
 *       Serializes any discovered `StructType` to CDR bytes via
 *       `rti::core::xtypes::to_cdr_buffer` / `from_cdr_buffer` prefixed with
 *       `'ACT5'` + 32-bit FNV-1a type-name tag (`<= 65,528` CDR bytes inside
 *       `sequence<octet, 65536> payload`). Uses the LAN sample's DDS
 *       `InstanceHandle` key hash (`wan_handle_key(info.instance_handle())`)
 *       directly as `WanFrame.instance_id` (or router identity for built-in
 *       `RouterHealth` / `RouterConfig`), supporting any DDS `@key` type or
 *       unkeyed struct with zero custom key serialization.
 *       Wire-level ZLIB compression is applied by Connext's
 *       `DataRepresentation` QoS (`act_qos_profiles.xml`), not in `WanCodec`.
 *   - Prepared union envelope (`schema_version = 3` or `4`, static binding tests):
 *       Embeds typed `DynamicData` into a `WanFrame` / `WanEvent` / `WanStatus`
 *       union branch verified against the loaded XML type catalog.
 */

#include <dds/dds.hpp>

#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>

namespace router {

/**
 * @brief Mapping between a logical LAN topic and its WAN envelope metadata.
 */
struct WanMapping {
    std::string topic;           ///< Logical LAN topic name (`original_topic`).
    std::string type;            ///< Registered local DDS struct type name.
    std::string family;          ///< Codec/transport family (`Event`, `State`, `Status`, `Periodic`).
    std::string branch;          ///< Union member name in union envelope modes.
    uint32_t discriminator;      ///< Union case discriminator in union envelope modes (`0` in binary mode).
    std::string instance_field;  ///< Key field name in union modes (unused in binary AutoKey mode).
    std::string qos_profile;     ///< Default WAN QoS alias.
};

/// Return the built-in ACT topic catalog (`common_type = true` offsets `Status` discriminators by +100).
const std::vector<WanMapping>& wan_mappings(bool common_type = false);

/// Lookup a single built-in `WanMapping` by `topic`, throwing if unmapped.
const WanMapping& wan_mapping(const std::string& topic, bool common_type = false);

/// Map a built-in topic to its physical WAN transport family (`Event`, `State`, `Telemetry`).
WanMapping wan_transport_mapping(const std::string& topic, bool separate_contacts);

/// Return the split union envelope type (`WanEvent` or `WanStatus`) for `family`.
std::string wan_transport_type(const std::string& family);

/**
 * @brief Validate a custom static topic binding against the loaded `types`
 * registry (verifying union branch/label invariants in union mode or struct
 * existence in binary `WanFrame` mode).
 */
WanMapping wan_full_type_mapping(dds::core::QosProvider types,
        const std::string& topic, const std::string& type, const std::string& family,
        const std::string& branch, const std::string& instance_field, bool common_type = false);

/**
 * @brief Outer routing and delivery-audit header fields stamped onto an
 * outbound `WanFrame` envelope.
 */
struct WanMetadata {
    std::string source_id;                 ///< Sending node identity (`<node_name>`).
    std::string instance_id;               ///< DDS instance key hash from LAN `SampleInfo::instance_handle()` (or router identity for built-in presence).
    std::string source_role;               ///< Sending node role (`control` or `platform`).
    std::string run_id;                    ///< Optional test/delivery-audit run identifier.
    uint64_t session_id = 0;               ///< Sender session token (`RouterHealth` / `RouterConfig`).
    uint64_t audit_sequence = 0;           ///< Monotonic per-topic sample sequence for delivery auditing.
    int64_t sent_at_ns = 0;                ///< Sender wall-clock timestamp (nanoseconds).
    uint64_t membership_revision = 0;      ///< Sender state revision at send time.
    bool control = false;                  ///< True when addressed to `control` audience.
    bool global = false;                   ///< True when broadcast to all gateways (`global`).
    std::vector<std::string> destination_ids;  ///< Explicit team or node destination tags (`<= 16`).
};

/// Result of unpacking a received `WanFrame` back into its original LAN topic and `DynamicData`.
struct WanDecoded {
    std::string topic;                        ///< Original LAN topic name (`original_topic`).
    dds::core::xtypes::DynamicData data;      ///< Reconstructed local LAN `DynamicData` sample or key.
    std::string source_id;                    ///< Sending node identity (`WanFrame.source_id`).
    std::string instance_id;                  ///< Outer `WanFrame.instance_id` (LAN DDS `InstanceHandle` key hash).
};

/**
 * @brief Stateless/type-cached converter between local LAN `DynamicData`
 * samples and `WanFrame` envelopes.
 *
 * @throws std::runtime_error on schema mismatches, conflicting dynamic types,
 * oversized payloads/keys, or tampered envelope headers.
 */
class WanCodec {
public:
    /// Construct using the built-in two-envelope (`WanEvent` / `WanStatus`) catalog.
    explicit WanCodec(dds::core::QosProvider types);

    /**
     * @brief Construct from an explicit `mappings` catalog (`common_type = true`
     * selects the unified `WanFrame` envelope, automatically enabling binary
     * CDR mode when `WanFrame.payload` is `sequence<octet>`).
     */
    WanCodec(dds::core::QosProvider types, std::vector<WanMapping> mappings,
             bool common_type = false);

    /// Lookup `topic`'s registered `WanMapping`, throwing if unknown.
    const WanMapping& mapping(const std::string& topic) const;

    /// Return true if `topic` is already registered in this codec.
    bool has_mapping(const std::string& topic) const;

    /**
     * @brief Register a LAN-discovered `DynamicType` at runtime for binary
     * `WanFrame` pack/unpack and precompute its `@key` extraction spec.
     * @throws std::runtime_error if `topic` was already registered with a
     * different `type_name` or contains unsupported `@key` member types.
     */
    void register_dynamic_type(const std::string& topic,
                               const std::string& type_name,
                               const dds::core::xtypes::DynamicType& type);

    /// Pack a valid local `DynamicData` sample and `metadata` into a `WanFrame`.
    dds::core::xtypes::DynamicData pack(
            const std::string& topic,
            const dds::core::xtypes::DynamicData& local,
            const WanMetadata& metadata) const;

    /// Build a key-only `WanFrame` (`source_id`, `original_topic`, `instance_id`) for dispose/unregister.
    dds::core::xtypes::DynamicData key_frame(
            const std::string& topic,
            const dds::core::xtypes::DynamicData& local_key,
            const WanMetadata& metadata) const;

    /// Build a key-only binary `WanFrame` directly from `metadata.source_id` and `metadata.instance_id`.
    dds::core::xtypes::DynamicData key_frame(
            const std::string& topic,
            const WanMetadata& metadata) const;

    /// Unpack a valid `WanFrame` and verify its schema version and FNV-1a type tag.
    WanDecoded unpack(const dds::core::xtypes::DynamicData& frame) const;

    /// Extract outer key metadata (and union-mode key `DynamicData`) from a key-only `WanFrame`.
    WanDecoded unpack_key(const dds::core::xtypes::DynamicData& frame) const;

    /// True when `WanFrame.payload` uses schema-5 binary CDR (`ACT5` + FNV-1a header).
    bool is_binary() const { return binary_payload_; }

private:
    dds::core::QosProvider types_;
    std::vector<WanMapping> mappings_;
    bool common_type_;
    bool binary_payload_ = false;
    size_t payload_max_bytes_ = 0;
    std::unordered_map<std::string, dds::core::xtypes::DynamicType> dynamic_types_;

    /// Resolve `type_name` from `dynamic_types_` first, then fall back to the XML `QosProvider`.
    dds::core::xtypes::DynamicType resolve_type(const std::string& type_name) const;

    /// Return `"WanFrame"` (when `common_type_`) or `"WanEvent"` / `"WanStatus"`.
    std::string envelope_type(const WanMapping& mapping) const;

    /// Verify `frame.type()` matches the expected envelope `DynamicType` for `mapping`.
    void validate_frame_type(const dds::core::xtypes::DynamicData& frame,
                             const WanMapping& mapping) const;
};

} // namespace router
