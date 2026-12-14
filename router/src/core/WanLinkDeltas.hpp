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
 * @file WanLinkDeltas.hpp
 * @brief Per-matched-endpoint RTPS protocol snapshots and interval deltas
 * produced by `WanStatsPoll.hpp` and consumed by `LinkStatsCollector`.
 */

#include "ActTypes.hpp"
#include <cstdint>

namespace router {

/// Writer-side RTPS protocol snapshot + interval counter deltas for one matched peer reader.
struct WriterLinkDeltas {
    WriterProtocolSnapshot protocol;
    bool reliable_match = false;
    std::uint64_t pushed_samples = 0, pushed_fragment_bytes = 0;
    std::uint64_t pulled_samples = 0, pulled_fragment_bytes = 0;
    std::uint64_t nacks_received = 0, nack_frags_received = 0;
    std::uint64_t heartbeats_sent = 0, samples_rejected_remote = 0;
};

/// Reader-side RTPS protocol snapshot + interval counter deltas for one matched peer writer.
struct ReaderLinkDeltas {
    ReaderProtocolSnapshot protocol;
    bool reliable_match = false;
    std::uint64_t reader_samples_lost_total = 0; ///< Reader-wide cumulative count (not summed across peers).
    std::uint64_t fragments_received = 0, fragments_dropped = 0, nack_frags_sent = 0;
    std::uint64_t samples_received = 0, duplicates_received = 0, heartbeats_received = 0;
    std::uint64_t nacks_sent = 0, out_of_range_rejected = 0, samples_rejected_local = 0;
    std::uint32_t uncommitted_samples = 0; ///< Instantaneous gauge (aggregated via `std::max`, not sum).
};

} // namespace router
