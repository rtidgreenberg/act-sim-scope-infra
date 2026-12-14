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
 * @file WanWriterObservations.hpp
 * @brief Sender-side Content-Filtered Topic (CFT) introspection on WAN writers.
 *
 * Connext 7.7 reference pattern:
 *   When a remote WAN `DataReader` subscribes through a `ContentFilteredTopic`,
 *   Connext propagates that reader's SQL filter expression and parameters to
 *   matching `DataWriters` via SEDP so writer-side filtering suppresses
 *   unwanted samples before they hit the wire.
 *
 *   `observe_wan_writer()` queries the local WAN `DataWriter`'s discovery cache:
 *     - `dds::pub::matched_subscriptions(writer)`
 *     - `dds::pub::matched_subscription_data(writer, handle)->content_filter_property()`
 *     - `rti::pub::matched_subscription_participant_data(writer, handle)->participant_name()`
 */

#include "ActTypes.hpp"
#include "WanStatsPoll.hpp"

#include <rti/config/Logger.hpp>

#include <algorithm>
#include <chrono>
#include <stdexcept>

namespace router {

/**
 * @brief Snapshot every remote `DataReader`'s propagated SQL Content-Filtered
 * Topic expression and parameters currently matched on `writer`.
 *
 * @note Matched handles are sorted deterministically by `wan_handle_key()` so
 * unchanged filter snapshots compare equal across ticks without triggering
 * redundant `RouterConfig` publications, and string/sequence bounds are
 * validated before assigning into IDL-bounded fields.
 */
inline RouterWriterFilterObservation observe_wan_writer(
        const dds::pub::DataWriter<dds::core::xtypes::DynamicData>& writer) {
    RouterWriterFilterObservation observation;
    observation.topic_name = writer.topic().name();
    observation.observed_at_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::system_clock::now().time_since_epoch()).count();
    observation.poll_ok = true;
    try {
        auto readers = dds::pub::matched_subscriptions(writer);
        observation.matched_readers = static_cast<uint32_t>(readers.size());
        // Sort handles so snapshot equality does not depend on DDS enumeration order.
        std::sort(readers.begin(), readers.end(), [](const dds::core::InstanceHandle& a,
                                                    const dds::core::InstanceHandle& b) {
            return wan_handle_key(a) < wan_handle_key(b);
        });
        for (const auto& handle : readers) {
            if (observation.reader_filters.size() == observation.reader_filters.max_size()) {
                observation.truncated = true;
                observation.poll_ok = false;
                observation.last_error = "matched reader filter observations exceed capacity";
                rti::config::Logger::instance().warning(
                        ("wan_filter_observations_truncated topic=" + observation.topic_name
                         + " matched_readers=" + std::to_string(readers.size())).c_str());
                break;
            }
            RouterReaderFilterObservation reader;
            reader.reader_id = wan_handle_key(handle);
            try {
                // `operator->` accesses RTI's SubscriptionBuiltinTopicData extensions
                // (`content_filter_property()`).
                const auto subscription = dds::pub::matched_subscription_data(writer, handle);
                const auto& filter = subscription->content_filter_property();
                const auto expression = filter.filter_expression();
                reader.has_filter = bool(expression);
                if (expression) {
                    // Guard against IDL `string<16384> expression` bound before assignment.
                    if (expression->size() > 16384) {
                        throw std::runtime_error("reader filter expression exceeds observation capacity");
                    }
                    reader.expression = *expression;
                }
                for (const auto& parameter : filter.expression_parameters()) {
                    // Guard against IDL `string<257>` parameter bound before push_back.
                    if (parameter.size() > 257) {
                        throw std::runtime_error("reader filter parameter exceeds observation capacity");
                    }
                    reader.parameters.push_back(parameter);
                }
                // Local handles (if self-ignore were disabled) resolve from our own
                // participant QoS; remote handles resolve from discovered participant data.
                auto participant = writer.publisher().participant();
                const auto name = participant.contains_entity(handle)
                    ? participant.qos().policy<rti::core::policy::EntityName>().name()
                    : rti::pub::matched_subscription_participant_data(writer, handle)
                          ->participant_name().name();
                if (name.is_set()) reader.peer_router = name.get();
            } catch (const std::exception& error) {
                reader.last_error = "Reader discovery query failed; see router log.";
                observation.poll_ok = false;
                rti::config::Logger::instance().warning(
                        ("wan_reader_filter_poll_failed topic=" + observation.topic_name
                         + " reader=" + reader.reader_id + " error=" + error.what()).c_str());
            }
            observation.reader_filters.push_back(std::move(reader));
        }
    } catch (const std::exception& error) {
        observation.poll_ok = false;
        observation.last_error = "Writer discovery query failed; see router log.";
        rti::config::Logger::instance().warning(
                ("wan_writer_filter_poll_failed topic=" + observation.topic_name
                 + " error=" + error.what()).c_str());
    }
    return observation;
}

} // namespace router
