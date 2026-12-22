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
 * Binary `WanFrame` (`schema_version = 5`, production `gateway.xml`):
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
 */

#include <dds/dds.hpp>
#include <functional>

#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>

namespace router {

/**
 * @brief Outer routing and operational header fields stamped onto an
 * outbound `WanFrame` envelope.
 */
struct WanMetadata {
    std::string source_id;                 ///< Sending node identity (`ROUTER_NAME`).
    std::string instance_id;               ///< DDS instance key hash from LAN `SampleInfo::instance_handle()` (or router identity for built-in presence).
    std::string source_role;               ///< Sending node role (`control` or `platform`).
    uint64_t session_id = 0;               ///< Sender session token (`RouterHealth` / `RouterConfig`).
    uint64_t audit_sequence = 0;           ///< Internal heartbeat or configuration sequence.
    int64_t sent_at_ns = 0;                ///< Sender wall-clock timestamp (nanoseconds).
    uint64_t membership_revision = 0;      ///< Sender state revision at send time.
    bool control = false;                  ///< True when addressed to `control` audience.
    bool global = false;                   ///< True when broadcast to all gateways (`global`).
    std::vector<std::string> destination_ids;  ///< Explicit team or node destination tags (`<= 16`).
};

/// Result of unpacking a received `WanFrame` back into its original LAN topic and `DynamicData`.
struct WanDecoded {
    std::string topic;                        ///< Original LAN topic name (`original_topic`).
    dds::core::xtypes::DynamicData data;      ///< Decoded LAN sample, or empty typed data for a key-only frame.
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
    /// Only infrastructure types come from XML. Applications register on discovery.
    WanCodec(dds::core::QosProvider types, bool monitoring);

    /**
     * @brief Register a LAN-discovered structure. Repeated registration must
     * agree on the registered type name and structure for this topic.
     * If preparation fails, discard only a newly inserted mapping.
     */
    void register_dynamic_type(const std::string& topic,
                               const std::string& type_name,
                               const dds::core::xtypes::DynamicType& type,
                               const std::function<void()>& prepare = {});

    /// Pack a valid local `DynamicData` sample and `metadata` into a `WanFrame`.
    dds::core::xtypes::DynamicData pack(
            const std::string& topic,
            const dds::core::xtypes::DynamicData& local,
            const WanMetadata& metadata) const;

    /// Build a key-only binary `WanFrame` directly from `metadata.source_id` and `metadata.instance_id`.
    dds::core::xtypes::DynamicData key_frame(
            const std::string& topic,
            const WanMetadata& metadata) const;

    /// Unpack a valid `WanFrame` and verify its schema version and FNV-1a type tag.
    WanDecoded unpack(const dds::core::xtypes::DynamicData& frame) const;

    /// Extract outer key metadata from a key-only `WanFrame`.
    WanDecoded unpack_key(const dds::core::xtypes::DynamicData& frame) const;

private:
    struct TopicType {
        std::string name;
        dds::core::xtypes::DynamicType type;
        uint32_t tag;
    };
    dds::core::xtypes::DynamicType frame_type_;
    size_t payload_max_bytes_ = 0;
    std::unordered_map<std::string, TopicType> topics_;
};

} // namespace router
