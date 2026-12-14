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
 * @file WanInterests.hpp
 * @brief Audience resolution and sender-side Content-Filtered Topic SQL synthesis.
 *
 * Compiles active WAN topic subscriptions, team/node destination tags, and
 * optional per-topic source allow-lists into a single Connext SQL
 * Content-Filtered Topic (CFT) expression + parameter vector (`%0 .. %N`) per
 * WAN channel within the 16,384-byte `contentfilter_property_max_length` limit.
 */

#include "GatewayTypes.hpp"

#include <set>

namespace router {

/**
 * @brief Resolved WAN audience flags and explicit destination tags for one topic.
 */
struct WanInterest {
    std::string topic;                     ///< Logical LAN topic name (`original_topic`).
    bool control = false;                  ///< Matches `audience.control = TRUE`.
    bool global = false;                   ///< Matches `audience.global = TRUE`.
    bool addressed = false;                ///< TX extracts per-sample destination field; RX matches node/teams.
    std::vector<std::string> destination_ids;  ///< Explicit team or node IDs (`<= 16`).
};

/// Derive `WanInterest` for `topic` from a `RouterRouteSpec` and `wan` partition state.
WanInterest wan_interest(const RouterRouteSpec& route, const ParticipantState& wan,
                         const std::string& node, bool source, const std::string& topic);

/**
 * @brief Build the Connext SQL Content-Filtered Topic expression and parameter
 * vector (`%0 = '<node>'`, `%1..%D = destinations`, `%(D+1).. = source_filters`)
 * for `family`, excluding self-originated frames (`source_id <> %0`).
 * @throws std::runtime_error if names contain SQL-unsafe characters or exceed
 * the 16-entry / 16,384-byte CFT limits.
 */
WanReceiveFilter wan_receive_filter(
        const std::string& family,
        const std::string& node,
        const std::vector<WanInterest>& interests,
        bool separate_contacts = false,
        const std::vector<WanMapping>& mappings = {},
        const std::map<std::string, std::set<std::string>>& source_filters = {});

/// Validate all destination IDs in `interests` (exact names, `<= 255` bytes, `<= 16` per topic).
void validate_wan_source_interests(const std::vector<WanInterest>& interests);

/// Populate outbound `WanMetadata` from `interest` and built-in ACT payload fields in `data`.
WanMetadata wan_source_metadata(const WanInterest& interest,
                               const dds::core::xtypes::DynamicData& data,
                               const std::string& node, const std::string& router,
                               const std::string& role, uint64_t revision);

} // namespace router
