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
 * @file WanPolicy.hpp
 * @brief Presence timeout validation and monotonic expiration helpers.
 *
 * Parses positive integer QoS property values (such as
 * `act.presence.dead_timeout_sec` authored on the WAN Periodic reader QoS in
 * `act_qos_profiles.xml`) and evaluates peer timeout expiration.
 */

#include <chrono>
#include <climits>
#include <stdexcept>
#include <string>

namespace router {

struct WanPolicy {
    /// Parse `value` strictly as a base-10 integer in `[1, INT_MAX]` or throw `std::invalid_argument`.
    static int positive_integer(const std::string& value, const std::string& name) {
        if (value.empty() || value.find_first_not_of("0123456789") != std::string::npos) {
            throw std::invalid_argument(name + " must be an integer from 1 to 2147483647");
        }
        std::size_t used = 0;
        const auto number = std::stoll(value, &used);
        if (used != value.size() || number <= 0 || number > INT_MAX) {
            throw std::invalid_argument(name + " must be an integer from 1 to 2147483647");
        }
        return static_cast<int>(number);
    }
};

/// Return true once `now - last_received >= timeout`.
inline bool status_timeout_expired(std::chrono::steady_clock::time_point last_received,
                                   std::chrono::steady_clock::time_point now,
                                   std::chrono::seconds timeout) {
    return now - last_received >= timeout;
}

} // namespace router
