#pragma once

#include "ActTypes.hpp"
#include <cstdint>

namespace router {

// Keep native snapshots per matched endpoint; only the interval deltas roll up by peer.
struct WriterLinkDeltas {
    WriterProtocolSnapshot protocol;
    bool reliable_match = false;
    std::uint64_t pushed_samples = 0, pushed_fragment_bytes = 0;
    std::uint64_t pulled_samples = 0, pulled_fragment_bytes = 0;
    std::uint64_t nacks_received = 0, nack_frags_received = 0;
    std::uint64_t heartbeats_sent = 0, samples_rejected_remote = 0;
};

struct ReaderLinkDeltas {
    ReaderProtocolSnapshot protocol;
    bool reliable_match = false;
    std::uint64_t reader_samples_lost_total = 0; // Reader-wide; never sum across peers.
    std::uint64_t fragments_received = 0, fragments_dropped = 0, nack_frags_sent = 0;
    std::uint64_t samples_received = 0, duplicates_received = 0, heartbeats_received = 0;
    std::uint64_t nacks_sent = 0, out_of_range_rejected = 0, samples_rejected_local = 0;
    std::uint32_t uncommitted_samples = 0; // Maximum across endpoints, not sum.
};

} // namespace router
