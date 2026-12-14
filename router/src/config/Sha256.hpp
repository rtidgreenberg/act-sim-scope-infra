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

/**
 * @file Sha256.hpp
 * @brief Self-contained FIPS 180-4 SHA-256 digest helper for `config_hash`.
 *
 * Stamps a 64-character lowercase hex digest of the canonical gateway processor
 * properties into `RouterHealth.config_hash` and `RouterConfig.config_hash` so
 * C2 can spot configuration drift across gateways without linking an external
 * crypto library into the Routing Service plugin.
 */

#pragma once

#include <cstddef>
#include <string>

namespace router {

/// Compute the 64-character lowercase hex SHA-256 digest of `len` bytes at `data`.
std::string sha256_hex(const void *data, std::size_t len);

/// Compute the 64-character lowercase hex SHA-256 digest of `bytes`.
inline std::string sha256_hex(const std::string &bytes) {
    return sha256_hex(bytes.data(), bytes.size());
}

} // namespace router
