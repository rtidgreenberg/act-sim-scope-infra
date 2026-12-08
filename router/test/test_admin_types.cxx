// test_admin_types.cxx — proves the generated admin command/status types compile and are
// usable in a standalone program (Phase 0 evidence: "generated command/status types
// compile in a standalone test"). This links the Connext Modern C++ type support but
// creates NO participants/entities — it exercises construction and field access only.
//
// rtiddsgen generated these types as plain structs with public data members and
// vector-like bounded_sequence fields, so access is by field, not fluent accessors.

#include "ActTypes.hpp"
#include <dds/dds.hpp>
#include <rti/topic/cdr.hpp>

#include <cstdio>
#include <string>

static int g_failures = 0;

#define CHECK(cond)                                                                      \
    do {                                                                                 \
        if (!(cond)) {                                                                   \
            std::fprintf(stderr, "FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond);         \
            ++g_failures;                                                                \
        }                                                                                \
    } while (0)

int main() {
    // RouterStatus: keyed identity + a route table entry.
    RouterStatus status;
    status.target_node = "Platform_30";
    status.target_router = "platform-30-control-platform";
    status.status_id = "status-1";
    status.state_revision = 1; // uint64 monotonic counter (design-decisions.md D5)

    RouterRouteStatus route;
    route.route_name = "control_command";
    route.state = RouterRouteOperationalState::ROUTE_DISABLED;
    route.discovery_state = RouterRouteDiscoveryState::DISCOVERY_NONE; // D1 second field
    route.state_revision = 1;
    route.samples_forwarded = 0;

    // Per-topic status sequence (D11): route active when >= 1 topic forwards.
    RouterRouteTopicStatus topic;
    topic.name = "Mission";
    topic.discovery_state = RouterRouteDiscoveryState::DISCOVERY_READY;
    topic.topic_state = RouterRouteTopicState::TOPIC_FORWARDING;
    topic.samples_forwarded = 3;
    route.topic_status.push_back(topic);
    status.routes.push_back(route);

    RouterParticipantStatus part;
    part.name = "platform_wan";
    part.domain = 200;
    part.participant_partition.push_back("Platform_30"); // D83: multi-valued set
    status.participants.push_back(part);

    CHECK(status.target_node == "Platform_30");
    CHECK(status.routes.size() == 1);
    CHECK(status.routes.at(0).route_name == "control_command");
    CHECK(status.routes.at(0).state == RouterRouteOperationalState::ROUTE_DISABLED);
    CHECK(status.routes.at(0).discovery_state == RouterRouteDiscoveryState::DISCOVERY_NONE);
    CHECK(status.routes.at(0).topic_status.size() == 1);
    CHECK(status.routes.at(0).topic_status.at(0).topic_state
          == RouterRouteTopicState::TOPIC_FORWARDING);
    CHECK(status.routes.at(0).topic_status.at(0).samples_forwarded == 3u);
    CHECK(status.state_revision == 1u);
    CHECK(status.participants.size() == 1);

    // RouterCommand / RouterCommandAck round-trip of scalar fields.
    RouterCommand cmd;
    cmd.target_node = "Platform_30";
    cmd.command_id = "cmd-42";
    cmd.kind = RouterCommandKind::ENABLE_ROUTE;
    cmd.route_name = "platform_detail_status";
    CHECK(cmd.kind == RouterCommandKind::ENABLE_ROUTE);
    CHECK(cmd.command_id == "cmd-42");

    RouterCommandAck ack;
    ack.command_id = cmd.command_id;
    ack.route_name = cmd.route_name;
    ack.accepted = true;
    ack.message = "enabled; waiting for discovery";
    CHECK(ack.accepted);
    CHECK(ack.command_id == "cmd-42");

    // RouterRouteSpec nested endpoint + sequence fields.
    RouterRouteSpec spec;
    spec.route_name = "control_command";
    spec.desired_enabled = true;
    spec.forwarding_mode = "dynamic_data";
    spec.topics.resize(1);
    spec.topics.at(0).name = "Mission";
    spec.input.filter_parameters.push_back("Platform_30");
    CHECK(spec.topics.size() == 1);
    CHECK(spec.input.filter_parameters.size() == 1);

    RouterHealth health;
    health.router = "Platform_30/router";
    health.heartbeat_seq = (std::uint64_t(1) << 40) + 1;
    health.session_id = (std::uint64_t(1) << 60) + 3;
    RouterCompactRouteHealth compact;
    compact.route_name = "platform_debug_status";
    compact.state = RouterRouteOperationalState::ROUTE_ERROR;
    compact.discovery_state = RouterRouteDiscoveryState::DISCOVERY_READY;
    compact.samples_forwarded = (std::uint64_t(1) << 40) + 7;
    health.routes.push_back(compact);
    RouterWriterFilterObservation observed;
    observed.topic_name = "Status";
    observed.observed_at_ns = 123456789;
    observed.poll_ok = true;
    observed.matched_readers = 1;
    RouterReaderFilterObservation reader_filter;
    reader_filter.reader_id = "reader-guid";
    reader_filter.peer_router = "Platform_31/router";
    reader_filter.has_filter = true;
    reader_filter.expression = "audience.destination_ids[0] = %0";
    reader_filter.parameters.push_back("'TEAM_A'");
    observed.reader_filters.push_back(reader_filter);
    CHECK(!health.wan_writer_filters.is_set());
    health.wan_writer_filters.set({});
    health.wan_writer_filters.get().push_back(observed);
    for (unsigned int i = 0; i < 70; ++i) {
        RouterPeerRef peer;
        peer.router = "Platform_" + std::to_string(i + 30) + "/platform-router";
        peer.presence = RouterPresenceState::PRESENCE_STALE;
        peer.last_seen_delta_ms = 12345;
        peer.ack_session_id = health.session_id;
        peer.ack_heartbeat_seq = health.heartbeat_seq;
        peer.ack_age_at_send_us = 680000;
        health.peers_seen.push_back(peer);
    }
    std::vector<char> buffer;
    rti::topic::to_cdr_buffer(buffer, health);
    const auto restored = rti::topic::from_cdr_buffer<RouterHealth>(buffer);
    CHECK(restored.heartbeat_seq == health.heartbeat_seq);
    CHECK(restored.session_id == health.session_id);
    CHECK(restored.wan_writer_filters.is_set());
    CHECK(restored.wan_writer_filters.get().size() == 1);
    CHECK(restored.wan_writer_filters.get().at(0).topic_name == "Status");
    CHECK(restored.wan_writer_filters.get().at(0).observed_at_ns == observed.observed_at_ns);
    CHECK(restored.wan_writer_filters.get().at(0).poll_ok);
    CHECK(restored.wan_writer_filters.get().at(0).matched_readers == 1);
    CHECK(!restored.wan_writer_filters.get().at(0).truncated);
    CHECK(restored.wan_writer_filters.get().at(0).last_error.empty());
    CHECK(restored.wan_writer_filters.get().at(0).reader_filters.at(0).reader_id
          == reader_filter.reader_id);
    CHECK(restored.wan_writer_filters.get().at(0).reader_filters.at(0).has_filter);
    CHECK(restored.wan_writer_filters.get().at(0).reader_filters.at(0).expression
          == reader_filter.expression);
    CHECK(restored.wan_writer_filters.get().at(0).reader_filters.at(0).peer_router
          == reader_filter.peer_router);
    CHECK(restored.wan_writer_filters.get().at(0).reader_filters.at(0).parameters.at(0)
          == "'TEAM_A'");
    CHECK(restored.peers_seen.at(0).ack_session_id == health.session_id);
    CHECK(restored.peers_seen.at(0).ack_heartbeat_seq == health.heartbeat_seq);
    CHECK(restored.peers_seen.at(0).ack_age_at_send_us == 680000);
    CHECK(restored.routes.at(0).samples_forwarded == compact.samples_forwarded);
    CHECK(restored.routes.at(0).state == compact.state);
    CHECK(restored.peers_seen.size() == 70);
    CHECK(restored.peers_seen.at(69).router == health.peers_seen.at(69).router);
    CHECK(restored.peers_seen.at(69).presence == RouterPresenceState::PRESENCE_STALE);
    CHECK(restored.peers_seen.at(69).last_seen_delta_ms == 12345);
    std::printf("RouterHealth 70-peer CDR size: %zu bytes\n", buffer.size());
    health.peers_seen.resize(5);
    rti::topic::to_cdr_buffer(buffer, health);
    std::printf("RouterHealth 5-peer CDR size: %zu bytes\n", buffer.size());
    CHECK(buffer.size() < 1400);

    auto &long_filter = health.wan_writer_filters.get().at(0).reader_filters.at(0);
    long_filter.expression = reader_filter.expression + std::string(1024, ' ');
    long_filter.parameters.at(0) = "'" + std::string(255, 'A') + "'";
    rti::topic::to_cdr_buffer(buffer, health);
    const auto long_restored = rti::topic::from_cdr_buffer<RouterHealth>(buffer);
    CHECK(long_restored.wan_writer_filters.get().at(0).reader_filters.at(0).expression
          == long_filter.expression);
    CHECK(long_restored.wan_writer_filters.get().at(0).reader_filters.at(0).parameters.at(0).size()
          == 257);
    const auto long_expression = long_filter.expression;
    const auto full_size = buffer.size();
    const auto filters = health.wan_writer_filters;
    health.wan_writer_filters.reset();
    rti::topic::to_cdr_buffer(buffer, health);
    CHECK(buffer.size() + 1000 < full_size);
    const auto omitted = rti::topic::from_cdr_buffer<RouterHealth>(buffer);
    CHECK(!omitted.wan_writer_filters.is_set());
    const auto dynamic = rti::core::xtypes::convert(health);
    CHECK(!dynamic.member_exists("wan_writer_filters"));
    CHECK(!rti::core::xtypes::convert<RouterHealth>(dynamic).wan_writer_filters.is_set());
    health.wan_writer_filters.set({});
    rti::topic::to_cdr_buffer(buffer, health);
    const auto empty = rti::topic::from_cdr_buffer<RouterHealth>(buffer);
    CHECK(empty.wan_writer_filters.is_set());
    CHECK(empty.wan_writer_filters.get().empty());
    health.wan_writer_filters = filters;
    auto& readers = health.wan_writer_filters.get().at(0).reader_filters;
    while (readers.size() < 14) readers.push_back(readers.at(0));
    rti::topic::to_cdr_buffer(buffer, health);
    const auto detailed_size = buffer.size();
    const auto detailed_filters = health.wan_writer_filters;
    health.wan_writer_filters.reset();
    rti::topic::to_cdr_buffer(buffer, health);
    std::printf("RouterHealth 14-reader CDR bytes: detailed=%zu compact=%zu\n",
                detailed_size, buffer.size());
    CHECK(buffer.size() + 14000 < detailed_size);
    health.wan_writer_filters = detailed_filters;

    RouterMeshStatus mesh;
    mesh.observer_node = "Platform_30";
    mesh.observer_router = health.router;
    mesh.observer_health = health;
    mesh.observer_health_age_ms = 25;
    RouterMeshPeer mesh_peer;
    mesh_peer.health = health;
    mesh_peer.health_age_ms = 5000;
    mesh.peers.push_back(mesh_peer);
    rti::topic::to_cdr_buffer(buffer, mesh);
    const auto restored_mesh = rti::topic::from_cdr_buffer<RouterMeshStatus>(buffer);
    CHECK(restored_mesh.observer_health_age_ms == 25);
    CHECK(restored_mesh.observer_health.wan_writer_filters.get().at(0).topic_name == "Status");
    CHECK(restored_mesh.peers.at(0).health_age_ms == 5000);
    CHECK(restored_mesh.peers.at(0).health.wan_writer_filters.get().at(0).reader_filters.at(0).expression
          == long_expression);

    RouterConfig three_topic;
    for (const auto& name : {"Event", "State", "Telemetry"}) {
        RouterWriterFilterObservation entry;
        entry.topic_name = name;
        three_topic.wan_writer_filters.push_back(entry);
    }
    const auto config_roundtrip = rti::core::xtypes::convert<RouterConfig>(
        rti::core::xtypes::convert(three_topic));
    CHECK(config_roundtrip.wan_writer_filters.size() == 3);
    CHECK(config_roundtrip.wan_writer_filters.at(1).topic_name == "State");
    RouterHealth three_topic_health;
    three_topic_health.wan_writer_filters.set(three_topic.wan_writer_filters);
    const auto health_roundtrip = rti::core::xtypes::convert<RouterHealth>(
        rti::core::xtypes::convert(three_topic_health));
    CHECK(health_roundtrip.wan_writer_filters.get().size() == 3);

    RouterConfig six_topic;
    for (const auto* name : {"High_Event", "High_State", "High_Periodic",
                             "Low_Event", "Low_State", "Low_Periodic"}) {
        RouterWriterFilterObservation entry;
        entry.topic_name = name;
        six_topic.wan_writer_filters.push_back(entry);
    }
    rti::topic::to_cdr_buffer(buffer, six_topic);
    CHECK(rti::topic::from_cdr_buffer<RouterConfig>(buffer) == six_topic);
    RouterHealth six_topic_health;
    six_topic_health.wan_writer_filters.set(six_topic.wan_writer_filters);
    rti::topic::to_cdr_buffer(buffer, six_topic_health);
    CHECK(rti::topic::from_cdr_buffer<RouterHealth>(buffer) == six_topic_health);

    if (g_failures == 0) {
        std::printf("test_admin_types: OK\n");
        return 0;
    }
    std::fprintf(stderr, "test_admin_types: %d failure(s)\n", g_failures);
    return 1;
}
