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

#include "WanInterests.hpp"

#include <algorithm>
#include <map>
#include <stdexcept>

namespace router {
namespace {

/// Validate `value` (`<= 255` bytes, no `'` or NUL) and wrap in SQL single quotes.
std::string sql_string(const std::string& value) {
    if (value.size() > 255) {
        throw std::runtime_error("WAN audience names exceed the 255-byte bound");
    }
    if (value.find('\'') != std::string::npos || value.find('\0') != std::string::npos) {
        throw std::runtime_error("WAN audience names cannot contain apostrophes or NULs");
    }
    return "'" + value + "'";
}

/// Validate `value` as a literal audience ID (no wildcards), deduplicate, and enforce the 16-entry cap.
void add_destination(std::vector<std::string>& destinations, const std::string& value) {
    if (value.empty() || value.find_first_of("*?[]") != std::string::npos) {
        throw std::runtime_error("WAN interests require nonempty exact names, not patterns");
    }
    sql_string(value);
    if (std::find(destinations.begin(), destinations.end(), value) == destinations.end()) {
        destinations.push_back(value);
    }
    if (destinations.size() > kMaxDestinationIds) {
        throw std::runtime_error("WAN aggregate receive interests exceed 16 names");
    }
}

} // namespace

// Group enabled topics in `family` by shared audience selector (`control`, `global`,
// or `audience.destination_ids[0..15] = %N`) to produce a compact Connext SQL CFT.
WanReceiveFilter wan_receive_filter(
        const std::string& node,
        const std::vector<WanInterest>& interests,
        const std::map<std::string, std::set<std::string>>& source_filters) {
    WanReceiveFilter filter;
    // `%0` is always the local node identity (`source_id <> %0` + direct-peer match).
    filter.parameters.push_back(sql_string(node));
    std::vector<std::string> destinations;
    for (const auto& interest : interests) {
        for (const auto& destination : interest.destination_ids) {
            if (destination != node) {
                add_destination(destinations, destination);
            }
        }
    }
    // Reserve `%1 .. %D` for team/addressed destination IDs before allocating any
    // per-topic source allow-list parameters (`source_id = %N`).
    std::vector<std::pair<std::string, size_t>> destination_params;
    for (const auto& destination : destinations) {
        destination_params.emplace_back(destination, filter.parameters.size());
        filter.parameters.push_back(sql_string(destination));
    }
    std::map<std::string, size_t> source_parameters;
    const auto topic_predicate = [&](const std::string& topic) {
        const auto discriminator = "original_topic = " + sql_string(topic);
        const auto src_it = source_filters.find(topic);
        if (src_it == source_filters.end() || src_it->second.empty()) {
            return discriminator;
        }
        std::string source_clause;
        for (const auto& source : src_it->second) {
            auto idx = source_parameters.emplace(source, filter.parameters.size());
            if (idx.second) {
                filter.parameters.push_back(sql_string(source));
            }
            if (!source_clause.empty()) {
                source_clause += " OR ";
            }
            source_clause += "source_id = %" + std::to_string(idx.first->second);
        }
        return "(" + discriminator + " AND (" + source_clause + "))";
    };
    const auto cases_for = [&](size_t kind, const std::string& destination) {
        std::string cases;
        for (const auto& interest : interests) {
            if (interest.topic == "RouterHealth" || interest.topic == "RouterConfig")
                continue;
            const bool enabled = kind == 0 ? interest.control :
                    kind == 1 ? interest.global :
                    std::find(interest.destination_ids.begin(), interest.destination_ids.end(), destination)
                            != interest.destination_ids.end();
            if (!enabled) {
                continue;
            }
            if (!cases.empty()) {
                cases += " OR ";
            }
            cases += topic_predicate(interest.topic);
        }
        return cases;
    };
    std::vector<std::pair<std::string, std::string>> clauses;
    const auto add_clause = [&](const std::string& selector, const std::string& cases) {
        if (!cases.empty()) {
            for (auto& clause : clauses) {
                if (clause.first == cases) {
                    clause.second += " OR (" + selector + ")";
                    return;
                }
            }
            clauses.emplace_back(cases, "(" + selector + ")");
        }
    };
    const std::vector<std::string> selectors = {
        "audience.control = TRUE", "audience.global = TRUE"};
    for (size_t kind = 0; kind < selectors.size(); ++kind) {
        add_clause(selectors[kind], cases_for(kind, ""));
    }
    const auto destination_selector = [](size_t parameter) {
        std::string matches;
        for (size_t outgoing = 0; outgoing < kMaxDestinationIds; ++outgoing) {
            if (!matches.empty()) {
                matches += " OR ";
            }
            matches += "audience.destination_ids[" + std::to_string(outgoing) + "] = %"
                       + std::to_string(parameter);
        }
        return matches;
    };
    add_clause(destination_selector(0), cases_for(2, node));
    for (const auto& entry : destination_params) {
        add_clause(destination_selector(entry.second), cases_for(2, entry.first));
    }
    for (const auto& clause : clauses) {
        if (!filter.expression.empty()) {
            filter.expression += " OR ";
        }
        filter.expression += "((" + clause.first + ") AND (" + clause.second + "))";
    }
    if (filter.expression.empty()) {
        filter.expression = "original_topic = ''";
    }
    filter.expression = "source_id <> %0 AND (" + filter.expression + ")";
    size_t property_size = filter.expression.size();
    for (const auto& parameter : filter.parameters) {
        property_size += parameter.size() + 1;
    }
    if (property_size >= 16384) {
        throw std::runtime_error("WAN filter exceeds the qualified 16384-byte property budget");
    }
    return filter;
}

// Check that every topic's destination list in `interests` obeys SQL syntax and the 16-ID cap.
void validate_wan_source_interests(const std::vector<WanInterest>& interests) {
    std::map<std::string, std::vector<std::string>> destinations;
    for (const auto& interest : interests) {
        for (const auto& destination : interest.destination_ids) {
            add_destination(destinations[interest.topic], destination);
        }
    }
}

} // namespace router
