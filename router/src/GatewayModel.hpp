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
 * Maps discovered LAN topics onto the 6 shared WAN
 * channels (`High`/`Low` x `Event`/`State`/`Periodic`), active team membership,
 * node-wide and per-source RX subscriptions, TX publication gates, per-topic
 * TX `TimeBasedFilter` rate caps, and the shared WAN bandwidth budget.
 *
 * Copy-validate-commit pattern:
 *   Each policy batch, team update or discovery mutates a local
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

/// One discovered topic's policy in one direction (LAN TX or RX).
struct TopicPolicy {
    bool enabled;
    std::string audience;
    router::WanInterest interest;
    uint32_t destination_index;  ///< One-based DynamicData index, zero if absent.
};

/**
 * @brief Pure value-semantic state model for one gateway instance (no live DDS
 * entities owned), testable in-process and swappable transactionally.
 */
class GatewayModel {
public:
    /**
     * @brief Parse and validate XML `<processor><property>` key/value pairs,
     * computing the processor property digest and startup channel rules.
     * @throws std::runtime_error on missing, unknown, or inconsistent properties.
     */
    explicit GatewayModel(const std::map<std::string, std::string> &properties);

    /// Include the domains resolved by Routing Service in the health fingerprint.
    std::string config_hash(int lan_domain, int wan_domain) const;

    // -- WAN codec & Content-Filtered Topic synthesis ----------------------

    /// Source identity and resolved publication policy, independent of the payload.
    router::WanMetadata metadata(const std::string &topic) const;

    /**
     * @brief Synthesize the SQL Content-Filtered Topic expression and `%0..%N`
     * parameter list for one of the 6 WAN input channels (`wan_channel`).
     * @throws std::runtime_error if the combined expression + parameters reach
     * Connext's 16,384-byte `contentfilter_property_max_length` limit.
     */
    router::WanReceiveFilter receive_filter(const std::string &wan_channel) const;

    /// WAN channel carrying periodic `RouterHealth` heartbeats (`High_Periodic`).
    static const std::string &health_channel();

    /// WAN channel carrying event-driven `RouterConfig` snapshots (`High_State`).
    static const std::string &config_channel();

    /// True if `wan_channel` is `High_State` or `Low_State` (`TRANSIENT_LOCAL`, `KEEP_LAST(1)`).
    static bool is_state_channel(const std::string &wan_channel);

    /// True if `wan_channel` is `High_Event` or `Low_Event` (`RELIABLE`, `KEEP_ALL`).
    static bool is_event_channel(const std::string &wan_channel);

    /// Ordered list of the 6 shared WAN channel names (`High_*` then `Low_*`).
    static const std::vector<std::string> &wan_channels();

    /// Resolve `topic` to its concrete physical WAN channel (`High_Event`, `Low_Periodic`, etc.).
    const std::string &channel(const std::string &topic) const;

    // -- Runtime control mutations (driven via LAN GatewayControl RPCs) ----

    /// Replace active team membership tags on team-scoped (`platform`) nodes and recompute interests.
    void update_teams(const std::vector<std::string> &teams);

    /**
     * @brief Dynamically register a LAN topic discovered via `<auto_topic_route>`,
     * applying any pre-staged publication/subscription rule. Run `prepare`
     * before commit, including when reattaching a previously discovered topic.
     * @return True if a new TX or RX binding was added; false if already registered.
     */
    bool register_discovered_topic(
            const std::string &topic,
            const std::string &base_family,
            bool is_tx,
            uint32_t destination_index = 0,
            const std::function<void(const GatewayModel &)> &prepare = {});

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

    /// Current LAN TX `TimeBasedFilter` minimum separation in ms (`0` = unthrottled).
    uint32_t tx_min_separation_ms(const std::string &topic) const;

    // -- Read-only snapshots for GwStatus & GW_GET_TOPICS ------------------

    /// Return non-protected team names currently active on the WAN participant.
    std::vector<std::string> active_teams() const;

    /// Discovered policies include disabled topics. Views expire on model updates.
    using Policies = std::map<std::string, TopicPolicy>;
    const Policies &publications() const { return publications_; }
    const Policies &subscriptions() const { return subscriptions_; }

    /// Empty means unrestricted for an enabled subscription.
    const std::set<std::string> &allowed_sources(const std::string &topic) const;

    /**
     * @brief Transactionally push `next`'s synthesized CFTs across all 6 WAN
     * channels via `apply(wan_channel, filter)`, rolling back all 6 channels to
     * the last successfully installed filter set if any update throws.
     */
    void apply_filters(
            GatewayModel next,
            std::map<std::string, router::WanReceiveFilter> &installed,
            const std::function<
                    void(const std::string &, const router::WanReceiveFilter &)>
                    &apply);

    /// Last CFT apply/rollback diagnostic message (empty when healthy).
    std::string receive_filter_error;

    router::RouteConfig config;
    std::string destination_field = "act_dest";
    std::vector<std::string> team_tags;  ///< Includes the platform's direct-address tag.
    uint32_t async_bandwidth_bps = 4000000;  ///< WAN token-bucket target rate (default 4 Mbps).

private:
    Policies publications_;
    Policies subscriptions_;
    /// Global LAN TX TimeBasedFilter separation (ms) applied to Periodic topics only.
    uint32_t periodic_min_separation_ms = 0;

    std::string property_digest_;
    /// Startup channel assignments from `topics.<Channel>`; exact names win.
    std::map<std::string, std::string> configured_channels_;
    std::vector<std::pair<std::string, std::string>> configured_channel_patterns_;
    std::map<std::string, std::set<std::string>> source_filters_;
    std::map<std::string, uint32_t> tx_min_separation_ms_;
    std::map<std::string, GatewayPublication> pending_publications_;
    std::map<std::string, GatewaySubscription> pending_subscriptions_;
    bool publications_replace_all_ = false;
    bool subscriptions_replace_all_ = false;
    std::map<std::string, std::string> channels_;

    bool apply_publication(const GatewayPublication &item);
    bool apply_subscription(const GatewaySubscription &item);

    /// Validate a batch entry on the candidate model; false means stage it until discovery.
    bool apply_topic_policy(
            const std::string &topic,
            const std::string &channel,
            const std::string &audience,
            bool is_tx,
            bool enabled);

    /// Validate all active TX source interests and synthesize all 6 RX CFTs to enforce bounds.
    void validate_interests() const;
};

}  // namespace act_rs
