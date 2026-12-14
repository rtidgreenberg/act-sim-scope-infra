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
 * @file StatusDeadlineQueue.hpp
 * @brief Bounded, thread-safe queue tracking peer `source_id` deadline-miss
 * epochs between `GatewayMonitor` status callbacks and `PresenceMonitor` ticks.
 */

#include <chrono>
#include <cstddef>
#include <map>
#include <mutex>
#include <string>

namespace router {

/**
 * @brief Records the first monotonic timestamp at which a peer `source` missed
 * its `RouterHealth` deadline (or unregistered), clearing that pending miss
 * atomically if a fresh status arrives before the next snapshot.
 */
class StatusDeadlineQueue {
public:
    using Clock = std::chrono::steady_clock;
    using Events = std::map<std::string, Clock::time_point>;

    /// Construct queue accepting up to `capacity` distinct peer `source_id` entries.
    explicit StatusDeadlineQueue(std::size_t capacity) : capacity_(capacity) {}

    /// Record a deadline miss or lifecycle loss for `source` (returns false if at `capacity_`).
    bool missed(const std::string& source) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (events_.size() >= capacity_ && !events_.count(source)) {
            return false;
        }
        events_.emplace(source, Clock::now());
        return true;
    }

    /// Clear any pending deadline miss for `source` and return the monotonic receipt timestamp.
    Clock::time_point received(const std::string& source) {
        std::lock_guard<std::mutex> lock(mutex_);
        // Recovery ends the old loss epoch atomically with its receipt timestamp.
        events_.erase(source);
        return Clock::now();
    }

    /// Drain all queued `source -> missed_at` events in one lock acquisition.
    Events take() {
        std::lock_guard<std::mutex> lock(mutex_);
        Events events;
        events.swap(events_);
        return events;
    }

private:
    const std::size_t capacity_;
    std::mutex mutex_;
    Events events_;
};

} // namespace router
