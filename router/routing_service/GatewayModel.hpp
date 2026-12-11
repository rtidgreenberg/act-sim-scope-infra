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

// ---------------------------------------------------------------------------
// GatewayModel — Application-agnostic configuration & CFT model for one node.
//
// Owns the declarative binding table (local LAN topics -> 6 shared WAN
// channels), active team tags, node-wide and per-source RX subscriptions,
// TX publication gates, TX TimeBasedFilter rate caps, topic priorities, and
// WAN bandwidth budget.
//
// Design pattern: all runtime mutations (update_teams, set_subscriptions,
// set_source_subscriptions, set_publications, set_topic_priority, etc.) work
// on a copy and validate before committing. apply_filters() pushes updated
// Content-Filtered Topic (CFT) expressions to Connext and rolls back every
// channel if any update throws.
//
// WAN contract: "six_channel" — 6 shared High/Low x Event/State/Periodic
// channels carrying ZLIB-compressed binary WanFrame envelopes.
// ---------------------------------------------------------------------------

#include "config/RouteConfigParser.hpp"
#include "core/WanInterests.hpp"
#include <functional>
#include <set>

namespace act_rs {

std::string diagnostic_message(const std::string &message);
std::string lan_participant_identity(
        const std::string &node,
        const std::string &router_name,
        const std::string &participant);

// One configured LAN <-> WAN topic binding and its resolved WAN audience.
struct Binding {
    std::string topic;
    std::string participant;
    std::string qos;
    bool enabled;
    router::WanInterest interest;
};

// Active RX filter for a single topic: either all_sources=true or an explicit
// allow-list of sending source_nodes (compiled into sender-side CFTs).
struct SourceSubscription {
    bool all_sources = true;
    std::set<std::string> source_nodes;
    bool operator==(const SourceSubscription &other) const
    {
        return all_sources == other.all_sources
                && source_nodes == other.source_nodes;
    }
    bool operator!=(const SourceSubscription &other) const
    {
        return !(*this == other);
    }
};

class GatewayModel {
public:
    // Construct from explicit XML processor properties (production path).
    explicit GatewayModel(const std::map<std::string, std::string> &properties);
    // Construct from development YAML route config (test / rendering path).
    GatewayModel(
            const std::string &path,
            const std::string &role,
            const std::string &node,
            const std::string &name,
            const std::vector<std::string> &teams = { });

    // -- WAN codec & CFT synthesis -----------------------------------------
    router::WanMetadata metadata(
            const std::string &topic,
            const dds::core::xtypes::DynamicData &data) const;
    router::WanReceiveFilter receive_filter(const std::string &family) const;
    std::string profile(const std::string &alias, bool reader) const;
    int publication_priority(const std::string &topic) const;
    std::string health_family() const;
    std::string config_family() const;
    bool is_state_family(const std::string &family) const;
    bool is_periodic_family(const std::string &family) const;
    bool is_event_family(const std::string &family) const;
    std::vector<std::string> families() const;
    router::WanMapping transport_mapping(const std::string &topic) const;
    std::string transport_type(const std::string &family) const;
    std::vector<router::WanMapping> codec_mappings() const;
    std::string input_port(const std::string &topic) const;
    std::string output_port(const std::string &topic) const;
    std::string audience_scope(const std::string &topic, bool source) const;

    // -- Runtime control mutations (driven via LAN GatewayControl RPCs) ----
    void update_teams(const std::vector<std::string> &teams);
    void set_subscriptions(const std::vector<std::string> &topics);
    void set_source_subscription(
            const std::string &topic,
            const std::string &source,
            bool enabled);
    void set_publications(const std::vector<std::string> &topics);
    void set_topic_priority(
            const std::string &topic,
            const std::string &priority);
    void set_topic_channel(
            const std::string &topic,
            const std::string &wan_channel);
    void set_topic_audience(
            const std::string &topic,
            const std::string &audience_scope,
            bool is_tx);
    // Dynamically register a LAN-discovered topic (auto_discover mode).
    // Returns true if a new TX or RX binding was added.
    bool register_discovered_topic(
            const std::string &topic,
            const std::string &type_name,
            const std::string &base_family,
            const std::string &priority,
            bool is_tx,
            const std::string &recipient = "global",
            bool enabled = true);
    std::map<std::string, uint32_t> apply_publications(
            const std::vector<GatewayPublication> &pubs,
            bool replace_all);
    void apply_subscriptions(
            const std::vector<GatewaySubscription> &subs,
            bool replace_all);
    void set_bandwidth_bps(uint32_t bps);
    void set_topic_min_separation_ms(
            const std::string &topic,
            uint32_t min_separation_ms);
    uint32_t tx_min_separation_ms(const std::string &topic) const;

    // -- Read-only snapshots for GwStatus & GW_GET_TOPICS ------------------
    std::vector<std::string> active_teams() const;
    std::map<std::string, SourceSubscription> active_subscriptions() const;
    std::vector<std::string> active_publications() const;
    SourceSubscription subscription_state(const std::string &topic) const;

    // Transactionally push updated CFTs to all WAN channels; rolls back on
    // error.
    void apply_filters(
            GatewayModel next,
            const std::function<
                    void(const std::string &, const router::WanReceiveFilter &)>
                    &apply);
    std::string receive_profile() const
    {
        return "dynamic";
    }
    std::string receive_filter_error;
    std::map<std::string, std::string> properties() const;

    router::RouteConfig config;
    router::ParticipantState wan;
    std::map<std::string, std::vector<Binding>> sources;
    std::map<std::string, std::vector<Binding>> destinations;
    std::map<std::string, std::string> topic_priorities;
    std::map<std::string, std::string> periodic_input_profiles;
    uint32_t async_bandwidth_bps = 4000000;
    bool auto_discover = false;

private:
    bool explicit_ = false;
    std::map<std::string, SourceSubscription> source_filters_;
    std::map<std::string, uint32_t> tx_min_separation_ms_;
    std::map<std::string, GatewayPublication> pending_publications_;
    std::map<std::string, GatewaySubscription> pending_subscriptions_;
    bool publications_replace_all_ = false;
    bool subscriptions_replace_all_ = false;
    std::map<std::string, std::string> input_ports_, output_ports_;
    std::map<std::string, std::string> binding_ids_;
    std::map<std::string, std::string> source_recipients_,
            destination_recipients_;
    std::map<std::string, router::WanMapping> custom_mappings_;
    std::map<std::string, std::string> custom_families_;
    void validate_interests() const;
};

}  // namespace act_rs
