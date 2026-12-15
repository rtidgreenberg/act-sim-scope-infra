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
 * @file GatewayModel.hpp
 * @brief Application-agnostic routing, priority, rate-cap, and CFT model for a
 * single gateway node.
 *
 * Owns the binding table mapping local LAN topics onto the 6 shared WAN
 * channels (`High`/`Low` x `Event`/`State`/`Periodic`), active team membership,
 * node-wide and per-source RX subscriptions, TX publication gates, per-topic
 * TX `TimeBasedFilter` rate caps, and the shared WAN bandwidth budget.
 *
 * Copy-validate-commit pattern:
 *   Every runtime mutation (`update_teams`, `apply_publications`,
 *   `apply_subscriptions`, `register_discovered_topic`, etc.) mutates a local
 *   copy, validates all WAN interests and CFT byte budgets (`< 16,384` bytes),
 *   and commits only on success. `apply_filters()` pushes updated CFTs to live
 *   Connext `ContentFilteredTopic` handles and rolls back all 6 channels if any
 *   channel update throws.
 */

#include "core/GatewayTypes.hpp"
#include "core/WanInterests.hpp"
#include <functional>
#include <set>

namespace act_rs {

/**
 * @brief Truncate an error string to <= 255 UTF-8 bytes so it fits bounded IDL
 * diagnostic string fields without splitting multi-byte UTF-8 sequences.
 */
std::string diagnostic_message(const std::string &message);

/**
 * @brief Compute the expected `EntityName` (`<node>/<router>/<participant>`)
 * for the local LAN `DomainParticipant`, falling back to a SHA-256 digest if
 * the concatenated string exceeds Connext's 255-byte `EntityName` bound.
 */
std::string lan_participant_identity(
        const std::string &node,
        const std::string &router_name,
        const std::string &participant);

/**
 * @brief One configured or auto-discovered LAN <-> WAN topic binding and its
 * resolved WAN audience rules.
 */
struct Binding {
    std::string topic;             ///< Logical LAN topic name (`original_topic` on WAN).
    std::string participant;       ///< Local LAN participant configuration name.
    std::string qos;               ///< Optional QoS profile summary string.
    bool enabled;                  ///< True when TX forwarding or RX subscription is active.
    router::WanInterest interest;  ///< Resolved WAN audience flags and destination IDs.
};

/**
 * @brief Active RX source filter for one topic: either `all_sources = true` or
 * an explicit allow-list of remote `source_id` node names compiled into CFTs.
 */
struct SourceSubscription {
    bool all_sources = true;            ///< True to accept samples from any peer node.
    std::set<std::string> source_nodes; ///< Allowed `source_id` nodes when `!all_sources`.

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

/**
 * @brief Pure value-semantic state model for one gateway instance (no live DDS
 * entities owned), testable in-process and swappable transactionally.
 */
class GatewayModel {
public:
    /**
     * @brief Parse and validate XML `<processor><property>` key/value pairs,
     * computing a deterministic `config_hash` and initial topic bindings.
     * @throws std::runtime_error on missing, unknown, or inconsistent properties.
     */
    explicit GatewayModel(const std::map<std::string, std::string> &properties);

    // -- WAN codec & Content-Filtered Topic synthesis ----------------------

    /**
     * @brief Extract outbound `WanMetadata` (source identity, audience flags,
     * dynamic addressed destination, and optional delivery-audit fields) for a
     * local LAN sample before `WanCodec::pack()`.
     */
    router::WanMetadata metadata(
            const std::string &topic,
            const dds::core::xtypes::DynamicData &data) const;

    /**
     * @brief Synthesize the SQL Content-Filtered Topic expression and `%0..%N`
     * parameter list for one of the 6 WAN input channels (`family`).
     * @throws std::runtime_error if the combined expression + parameters reach
     * Connext's 16,384-byte `contentfilter_property_max_length` limit.
     */
    router::WanReceiveFilter receive_filter(const std::string &family) const;

    /// Resolve a symbolic QoS alias (`default` or configured map entry) to a full profile name.
    std::string profile(const std::string &alias, bool reader) const;

    /// Return the HPF flow-controller publication priority (`600`, `300`, `250`, or `100`) for `topic`.
    int publication_priority(const std::string &topic) const;

    /// WAN channel carrying periodic `RouterHealth` heartbeats (`High_Periodic`).
    std::string health_family() const;

    /// WAN channel carrying event-driven `RouterConfig` snapshots (`High_State`).
    std::string config_family() const;

    /// True if `family` is `High_State` or `Low_State` (`TRANSIENT_LOCAL`, `KEEP_LAST(1)`).
    bool is_state_family(const std::string &family) const;

    /// True if `family` is `High_Periodic` or `Low_Periodic` (`BEST_EFFORT`, `KEEP_LAST(1)`).
    bool is_periodic_family(const std::string &family) const;

    /// True if `family` is `High_Event` or `Low_Event` (`RELIABLE`, `KEEP_ALL`).
    bool is_event_family(const std::string &family) const;

    /// Ordered list of the 6 shared WAN channel names (`High_*` then `Low_*`).
    std::vector<std::string> families() const;

    /// Resolve `topic` to its concrete physical WAN channel (`High_Event`, `Low_Periodic`, etc.).
    router::WanMapping transport_mapping(const std::string &topic) const;

    /// Validate `family` and return its registered WAN envelope type name (`WanFrame`).
    std::string transport_type(const std::string &family) const;

    /// Return all initial topic mappings to pre-validate when constructing `WanCodec`.
    std::vector<router::WanMapping> codec_mappings() const;

    /// Return the Routing Service input port name for a static LAN TX topic.
    std::string input_port(const std::string &topic) const;

    /// Return the Routing Service output port name for a static LAN RX topic.
    std::string output_port(const std::string &topic) const;

    /// Format the active semicolon-delimited audience scope string (`global`, `teams`, `addressed`, etc.).
    std::string audience_scope(const std::string &topic, bool source) const;

    // -- Runtime control mutations (driven via LAN GatewayControl RPCs) ----

    /// Replace active team membership tags on team-scoped (`platform`) nodes and recompute interests.
    void update_teams(const std::vector<std::string> &teams);

    /// Enable only the listed RX `topics` (all sources) and disable all other known RX topics.
    void set_subscriptions(const std::vector<std::string> &topics);

    /// Add or remove a single `source` node in the per-source RX allow-list for `topic`.
    void set_source_subscription(
            const std::string &topic,
            const std::string &source,
            bool enabled);

    /// Enable only the listed TX `topics` and mute all other known TX topics.
    void set_publications(const std::vector<std::string> &topics);

    /// Switch a topic between `high` and `low` WAN priority within its delivery pattern.
    void set_topic_priority(
            const std::string &topic,
            const std::string &priority);

    /// Reassign `topic` to `wan_channel` (`High_Event`, `Low_Periodic`, etc.).
    void set_topic_channel(
            const std::string &topic,
            const std::string &wan_channel);

    /// Update the TX or RX audience selector (`global`, `control`, `teams`, `addressed`, `exact:<id>`).
    void set_topic_audience(
            const std::string &topic,
            const std::string &audience_scope,
            bool is_tx);

    /**
     * @brief Dynamically register a LAN topic discovered via `<auto_topic_route>`
     * (`auto_discover` mode), applying any pre-staged publication/subscription rule.
     * @return True if a new TX or RX binding was added; false if already registered.
     */
    bool register_discovered_topic(
            const std::string &topic,
            const std::string &type_name,
            const std::string &base_family,
            const std::string &priority,
            bool is_tx,
            const std::string &recipient = "global",
            bool enabled = true);

    /**
     * @brief Apply a `GW_SET_PUBLICATIONS` batch (patch or `replace_all`).
     * @return Map of `topic_name -> min_separation_ms` for readers whose live
     * `TimeBasedFilter` QoS must be updated on the LAN `DataReader`.
     */
    std::map<std::string, uint32_t> apply_publications(
            const std::vector<GatewayPublication> &pubs,
            bool replace_all);

    /// Apply a `GW_SET_SUBSCRIPTIONS` batch (patch or `replace_all`), including per-source filters.
    void apply_subscriptions(
            const std::vector<GatewaySubscription> &subs,
            bool replace_all);

    /// Set the shared WAN asynchronous token-bucket budget in bits/sec (`>= 8000`).
    void set_bandwidth_bps(uint32_t bps);

    /**
     * @brief Set or clear (`0`) the LAN TX `TimeBasedFilter` minimum separation
     * in milliseconds for a `State` or `Periodic` topic (`Event` topics reject rate caps).
     */
    void set_topic_min_separation_ms(
            const std::string &topic,
            uint32_t min_separation_ms);

    /// Current LAN TX `TimeBasedFilter` minimum separation in ms (`0` = unthrottled).
    uint32_t tx_min_separation_ms(const std::string &topic) const;

    // -- Read-only snapshots for GwStatus & GW_GET_TOPICS ------------------

    /// Return non-protected team names currently active on the WAN participant.
    std::vector<std::string> active_teams() const;

    /// Return enabled RX topics and their active `SourceSubscription` state.
    std::map<std::string, SourceSubscription> active_subscriptions() const;

    /// Return sorted names of currently enabled TX topics.
    std::vector<std::string> active_publications() const;

    /// Return the active `SourceSubscription` for `topic` (defaults to `all_sources = true`).
    SourceSubscription subscription_state(const std::string &topic) const;

    /**
     * @brief Transactionally push `next`'s synthesized CFTs across all 6 WAN
     * channels via `apply(family, filter)`, rolling back all 6 channels to
     * `this`'s previous filters if any update throws.
     */
    void apply_filters(
            GatewayModel next,
            const std::function<
                    void(const std::string &, const router::WanReceiveFilter &)>
                    &apply);

    /// Reporting label describing the gateway's CFT management mode (`dynamic`).
    std::string receive_profile() const
    {
        return "dynamic";
    }

    /// Last CFT apply/rollback diagnostic message (empty when healthy).
    std::string receive_filter_error;

    /// Round-trip serialize explicit model settings back to XML `<property>` pairs.
    std::map<std::string, std::string> properties() const;

    router::RouteConfig config;  ///< Node/router identity, participant table, and route specs.
    router::ParticipantState wan;  ///< WAN participant domain and active team state.
    std::map<std::string, std::vector<Binding>> sources;       ///< TX topic bindings.
    std::map<std::string, std::vector<Binding>> destinations;  ///< RX topic bindings.
    std::map<std::string, std::string> topic_priorities;       ///< Per-topic `high`/`normal`/`low`.
    std::map<std::string, std::string> periodic_input_profiles;
    uint32_t async_bandwidth_bps = 4000000;  ///< WAN token-bucket target rate (default 4 Mbps).
    bool auto_discover = false;              ///< True when `<auto_topic_route>` discovery is enabled.

    /// Startup channel assignment parsed from `topics.<Channel>` properties.
    struct TopicChannelSpec {
        std::string explicit_family;  ///< `"Event"`, `"State"`, or `"Periodic"`.
        std::string priority;         ///< `"high"` or `"low"`.
    };

    /// Global LAN TX TimeBasedFilter separation (ms) applied to Periodic topics only.
    uint32_t periodic_min_separation_ms = 0;

    /// Startup Connext logger configuration parsed from `log.*` properties.
    struct LoggingConfig {
        std::string service_verbosity;  ///< Optional Routing Service verbosity (`SILENT`..`STATUS_ALL`).
        std::string dds_verbosity;  ///< Optional global baseline (`SILENT`..`STATUS_ALL`).
        std::vector<std::pair<std::string, std::string>> categories;  ///< `(category, verbosity)` overrides.
        std::string print_format;   ///< Optional `DEFAULT`, `TIMESTAMPED`, `VERBOSE`, etc.
        std::string file;           ///< Optional output file path (or prefix when `max_bytes > 0`).
        std::string file_suffix = ".log";
        uint32_t max_bytes = 0;     ///< `> 0` enables `output_file_set` rotation.
        uint32_t max_files = 5;
    };

    /// Startup logging settings parsed from `log.*` properties.
    LoggingConfig logging;

private:
    bool explicit_ = false;
    std::map<std::string, TopicChannelSpec> configured_channels_;
    std::vector<std::pair<std::string, TopicChannelSpec>> configured_channel_patterns_;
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

    /// Validate all active TX source interests and synthesize all 6 RX CFTs to enforce bounds.
    void validate_interests() const;
};

}  // namespace act_rs
