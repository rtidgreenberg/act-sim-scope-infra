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

#include "GatewayModel.hpp"
#include <openssl/evp.h>
#include <rti/config/Logger.hpp>

#include <algorithm>
#include <fnmatch.h>
#include <set>
#include <sstream>
#include <stdexcept>

namespace act_rs {
namespace {

using Properties = std::map<std::string, std::string>;

const std::string high_event = "High_Event";
const std::string high_state = "High_State";
const std::string high_periodic = "High_Periodic";
const std::string low_event = "Low_Event";
const std::string low_state = "Low_State";
const std::string low_periodic = "Low_Periodic";

// A replacement discards only omitted rules. Named topics still honor
// the same "unchanged" fields before and after discovery.
template <typename Rule>
void discard_omitted(std::map<std::string, Rule> &pending, const std::vector<Rule> &batch)
{
    if (pending.empty())
        return;
    std::set<std::string> names;
    for (const auto &item : batch)
        names.insert(item.topic_name);
    for (auto it = pending.begin(); it != pending.end();) {
        if (!names.count(it->first))
            it = pending.erase(it);
        else
            ++it;
    }
}

template <typename Rule>
Rule &stage_policy(std::map<std::string, Rule> &pending, const Rule &item)
{
    auto entry = pending.emplace(item.topic_name, item);
    auto &rule = entry.first->second;
    rule.enabled = item.enabled;
    if (!item.wan_channel.empty())
        rule.wan_channel = item.wan_channel;
    if (!item.audience_scope.empty())
        rule.audience_scope = item.audience_scope;
    return rule;
}

void validate_channel(const std::string &channel)
{
    const auto &channels = GatewayModel::wan_channels();
    if (std::find(channels.begin(), channels.end(), channel) == channels.end())
        throw std::runtime_error("unsupported wan_channel: " + channel);
}

/// Fetch a mandatory non-empty XML `<processor><property>` value or throw.
const std::string &required(
        const Properties &properties,
        const std::string &key)
{
    const auto found = properties.find(key);
    if (found == properties.end() || found->second.empty()) {
        throw std::runtime_error("missing processor property: " + key);
    }
    return found->second;
}

/// Split a semicolon-delimited XML property list (`a;b;c`), rejecting empty or duplicate items.
std::vector<std::string> split(const std::string &value)
{
    std::vector<std::string> result;
    if (value.empty())
        return result;
    std::istringstream input(value);
    std::string item;
    while (std::getline(input, item, ';')) {
        if (item.empty()
            || std::find(result.begin(), result.end(), item) != result.end()) {
            throw std::runtime_error("empty or duplicate list entry: " + value);
        }
        result.push_back(item);
    }
    if (value.back() == ';')
        throw std::runtime_error("empty list entry: " + value);
    return result;
}

/// Split comma-delimited topic lists for `<allow_topic_name_filter>` parity:
/// empty tokens are skipped (safe in RS 7.7.0), while leading/trailing whitespace
/// is rejected loudly because RS does not trim spaces around commas.
std::vector<std::string> split_topic_csv_strict(
        const std::string &text,
        const std::string &key)
{
    std::vector<std::string> out;
    std::istringstream input(text);
    std::string item;
    while (std::getline(input, item, ',')) {
        if (item.empty())
            continue;
        if (item.find_first_not_of(" \t\r\n") != 0
            || item.find_last_not_of(" \t\r\n") != item.size() - 1) {
            throw std::runtime_error(
                    "whitespace around topic pattern in " + key
                    + " (remove spaces around commas): '" + item + "'");
        }
        out.push_back(item);
    }
    return out;
}

/// Parse an integer property strictly within `[low, high]`.
int integer(const std::string &value, const std::string &key, int low, int high)
{
    size_t end = 0;
    int number;
    try {
        number = std::stoi(value, &end);
    } catch (const std::invalid_argument &) {
        throw std::runtime_error("invalid integer property: " + key);
    } catch (const std::out_of_range &) {
        throw std::runtime_error("out-of-range processor property: " + key);
    }
    if (end != value.size() || number < low || number > high) {
        throw std::runtime_error("out-of-range processor property: " + key);
    }
    return number;
}

/**
 * @brief Parse semicolon-delimited audience selectors (`control`, `global`,
 * `addressed`, `teams`, `exact:<id>`, `none`) into a validated `WanInterest`.
 */
router::WanInterest interest(
        const std::string &topic,
        const std::string &recipients,
        const std::vector<std::string> &team_tags,
        const std::string &node,
        bool source)
{
    router::WanInterest result;
    result.topic = topic;
    bool include_teams = false;
    for (const auto &recipient : split(recipients)) {
        if (recipient == "control")
            result.control = true;
        else if (recipient == "global")
            result.global = true;
        else if (recipient == "addressed") {
            result.addressed = true;
            if (!source)
                include_teams = true;
        } else if (recipient == "teams") {
            include_teams = true;
        } else if (recipient.compare(0, 6, "exact:") == 0) {
            result.destination_ids.push_back(recipient.substr(6));
        } else if (recipient != "none" || recipients != "none") {
            throw std::runtime_error(
                    "unknown recipients for " + topic + ": " + recipients);
        }
    }
    if (include_teams) {
        result.destination_ids.insert(
                result.destination_ids.end(), team_tags.begin(), team_tags.end());
        result.destination_ids.push_back(node);
    }
    std::sort(result.destination_ids.begin(), result.destination_ids.end());
    result.destination_ids.erase(
            std::unique(
                    result.destination_ids.begin(),
                    result.destination_ids.end()),
            result.destination_ids.end());
    router::validate_wan_source_interests({ result });
    return result;
}

/// Append a single-topic `RouterRouteSpec` (`.tx` or `.rx`) for `GwStatus` and `RouterHealth` reporting.
void append_route_spec(
        std::vector<RouterRouteSpec> &routes,
        const std::string &topic,
        bool is_tx,
        bool enabled)
{
    RouterRouteSpec route;
    route.route_name = topic + (is_tx ? ".tx" : ".rx");
    route.desired_enabled = enabled;
    route.forwarding_mode = "dynamic_data";
    route.input.participant = is_tx ? "lan" : "wan";
    route.output.participant = is_tx ? "wan" : "lan";
    RouterRouteTopicSpec spec;
    spec.name = topic;
    route.topics.push_back(spec);
    routes.push_back(std::move(route));
}

}  // namespace

// Clamp diagnostic strings to 255 UTF-8 bytes without cutting a multi-byte character.
std::string diagnostic_message(const std::string &message)
{
    std::string result = message;
    if (result.size() <= 255)
        return result;
    const auto rollback = result.find("ROLLBACK FAILED");
    if (rollback != std::string::npos && rollback != 0) {
        result = "ROLLBACK FAILED; " + result;
    }
    size_t end = 252;
    while (end && (static_cast<unsigned char>(result[end]) & 0xc0) == 0x80)
        --end;
    return result.substr(0, end) + "...";
}

static std::string config_digest(const std::string &canonical)
{
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned int length = 0;
    if (EVP_Digest(canonical.data(), canonical.size(), digest, &length,
                   EVP_sha256(), nullptr) != 1)
        throw std::runtime_error("cannot compute gateway configuration SHA-256");
    const char hex[] = "0123456789abcdef";
    std::string result;
    for (unsigned int i = 0; i < length; ++i) {
        result += hex[digest[i] >> 4];
        result += hex[digest[i] & 15];
    }
    return result;
}

std::string GatewayModel::config_hash(int lan_domain, int wan_domain) const
{
    return config_digest(property_digest_ + ":" + std::to_string(lan_domain)
                         + ":" + std::to_string(wan_domain));
}

// Only the WAN hub carries gateway settings. LAN routes register through callbacks.
GatewayModel::GatewayModel(const Properties &properties)
{
    std::set<std::string> globals {
        "version", "types_uri", "role", "router", "wan_contract",
        "monitoring", "teams", "async_bandwidth_bps", "destination_field",
        "receive_policy", "route_role", "periodic_min_separation_ms"
    };
    for (const auto &channel : wan_channels())
        globals.insert("topics." + channel);
    std::string canonical;
    for (const auto &property : properties) {
        if (property.second.find("$(") != std::string::npos
            || property.second.find("${") != std::string::npos) {
            throw std::runtime_error(
                    "unresolved variable in processor property: "
                    + property.first);
        }
        if (!globals.count(property.first))
            throw std::runtime_error("unknown processor property: " + property.first);
        if (property.first != "route_role") {
            canonical += std::to_string(property.first.size()) + ":"
                    + property.first + std::to_string(property.second.size()) + ":"
                    + property.second;
        }
    }
    property_digest_ = config_digest(canonical);
    if (required(properties, "version") != "1") {
        throw std::runtime_error("unsupported version (expected 1)");
    }
    if (properties.count("route_role") && properties.at("route_role") != "hub")
        throw std::runtime_error("gateway settings require route_role=hub");
    config.node_role = required(properties, "role");
    // Older bundles label the policy; runtime subscriptions are always dynamic.
    const auto policy = properties.find("receive_policy");
    if (policy != properties.end() && policy->second != "static"
        && policy->second != "dynamic" && policy->second != "mission") {
        throw std::runtime_error(
                "receive_policy must be static, dynamic or mission");
    }
    config.router_name = required(properties, "router");
    if (properties.count("destination_field")) {
        destination_field = required(properties, "destination_field");
        if (destination_field.find_first_not_of(
                    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_")
                    != std::string::npos
            || destination_field.find_first_of("0123456789") == 0)
            throw std::runtime_error("destination_field must be a top-level field name");
    }
    if (config.router_name.find_first_not_of(
                "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")
            != std::string::npos)
        throw std::runtime_error("router must use only letters, digits, '.', '_' or '-'");
    config.types_xml_path = required(properties, "types_uri");
    if (config.node_role != "platform" && config.node_role != "control") {
        throw std::runtime_error("role must be platform or control");
    }
    if (required(properties, "wan_contract") != "six_channel") {
        throw std::runtime_error(
                "unsupported wan_contract (expected six_channel)");
    }
    const auto monitoring = required(properties, "monitoring");
    if (monitoring != "true" && monitoring != "false") {
        throw std::runtime_error("monitoring must be true or false");
    }
    config.monitoring = monitoring == "true";
    const auto bandwidth = properties.find("async_bandwidth_bps");
    if (bandwidth != properties.end()) {
        const auto bps =
                integer(bandwidth->second, bandwidth->first, 8000, 2147483647);
        async_bandwidth_bps = static_cast<uint32_t>(bps);
    }
    std::string teams = properties.count("teams") ? properties.at("teams") : "";
    std::replace(teams.begin(), teams.end(), ',', ';');
    update_teams(split(teams));

    // Parse per-channel startup topic lists (`topics.<Channel>`) and global
    // Periodic minimum separation (`periodic_min_separation_ms`).
    std::set<std::string> seen_patterns;
    for (const auto &channel : wan_channels()) {
        const auto key = "topics." + channel;
        const auto it = properties.find(key);
        if (it == properties.end() || it->second.empty())
            continue;
        for (const auto &pattern : split_topic_csv_strict(it->second, key)) {
            if (!seen_patterns.insert(pattern).second) {
                throw std::runtime_error(
                        "topic pattern '" + pattern
                        + "' assigned to multiple channels");
            }
            if (pattern.find_first_of("*?[") != std::string::npos) {
                configured_channel_patterns_.emplace_back(pattern, channel);
            } else {
                configured_channels_[pattern] = channel;
            }
        }
    }
    const auto sep_it = properties.find("periodic_min_separation_ms");
    if (sep_it != properties.end() && !sep_it->second.empty()) {
        periodic_min_separation_ms = static_cast<uint32_t>(integer(
                sep_it->second,
                "periodic_min_separation_ms",
                0,
                86400000));
    }
}

void GatewayModel::apply_filters(
        GatewayModel next,
        std::map<std::string, router::WanReceiveFilter> &installed,
        const std::function<
                void(const std::string &, const router::WanReceiveFilter &)>
                &apply)
{
    std::map<std::string, router::WanReceiveFilter> new_filters;
    for (const auto &wan_channel : wan_channels()) {
        if (!installed.count(wan_channel))
            throw std::runtime_error("missing installed WAN filter: " + wan_channel);
        new_filters[wan_channel] = next.receive_filter(wan_channel);
    }
    auto updating = wan_channels().begin();
    try {
        for (; updating != wan_channels().end(); ++updating)
            apply(*updating, new_filters.at(*updating));
    } catch (const std::exception &error) {
        std::string message = "receive filter update failed on " + *updating + ": " + error.what();
        std::string failed_channels;
        // A native update may mutate before throwing. Restore the failing channel too.
        for (const auto &wan_channel : wan_channels()) {
            try {
                apply(wan_channel, installed.at(wan_channel));
            } catch (const std::exception &rollback) {
                failed_channels += " " + wan_channel;
                message += "; restore " + wan_channel + ": " + rollback.what();
            }
        }
        // The bounded health diagnostic must not truncate a rollback failure.
        if (!failed_channels.empty())
            message = "ROLLBACK FAILED" + failed_channels + "; " + message;
        receive_filter_error = diagnostic_message(message);
        rti::config::Logger::instance().error(
                ("rs.receive_policy.update_failed: " + message).c_str());
        throw std::runtime_error(message);
    }
    installed.swap(new_filters);
    next.receive_filter_error.clear();
    *this = std::move(next);
}

// `RouterHealth` always rides on `High_Periodic` (`BEST_EFFORT`, `KEEP_LAST(1)`).
const std::string &GatewayModel::health_channel()
{
    return high_periodic;
}

// `RouterConfig` always rides on `High_State` (`RELIABLE`, `TRANSIENT_LOCAL`).
const std::string &GatewayModel::config_channel()
{
    return high_state;
}

bool GatewayModel::is_state_channel(const std::string &wan_channel)
{
    return wan_channel == high_state || wan_channel == low_state;
}

bool GatewayModel::is_event_channel(const std::string &wan_channel)
{
    return wan_channel == high_event || wan_channel == low_event;
}

// This order also breaks ties between overlapping wildcard rules.
const std::vector<std::string> &GatewayModel::wan_channels()
{
    static const std::vector<std::string> channels {
        high_event, high_state, high_periodic, low_event, low_state, low_periodic
    };
    return channels;
}

const std::string &GatewayModel::channel(const std::string &topic) const
{
    if (topic == "RouterConfig")
        return config_channel();
    if (topic == "RouterHealth")
        return health_channel();
    return channels_.at(topic);
}

// Validate every active TX interest and dry-run CFT synthesis on all 6 WAN
// channels so oversized or malformed filters fail before mutating `this`.
void GatewayModel::validate_interests() const
{
    const auto validate_rate = [this](const std::string &name, const std::string &tx_channel, int64_t ms) {
        if (ms <= 0)
            return;
        // A staged subscription can select the shared channel after TX
        // attaches. Reject that conflict before discovery order matters.
        const auto rx = pending_subscriptions_.find(name);
        if (is_event_channel(tx_channel)
            || (rx != pending_subscriptions_.end() && is_event_channel(rx->second.wan_channel)))
            throw std::runtime_error("TimeBasedFilter is not supported on Event topic: " + name);
    };
    // A blank TX channel inherits the channel of an already registered RX.
    // Otherwise registration resolves the LAN delivery family.
    for (const auto &entry : pending_publications_) {
        const auto &rule = entry.second;
        const auto &selected = rule.wan_channel.empty() && channels_.count(entry.first)
                ? channel(entry.first) : rule.wan_channel;
        validate_rate(entry.first, selected, rule.min_separation_ms);
    }
    std::vector<router::WanInterest> active;
    for (const auto &topic : publications_) {
        // Both policy directions can change the shared channel. Check the
        // final batch, including rates retained by an unchanged (-1) patch.
        validate_rate(topic.first, channel(topic.first), tx_min_separation_ms(topic.first));
        if (topic.second.enabled)
            active.push_back(topic.second.interest);
    }
    router::validate_wan_source_interests(active);
    for (const auto &wan_channel : wan_channels())
        receive_filter(wan_channel);
}

// Preserve the platform's direct address when replacing operator-assigned teams.
void GatewayModel::update_teams(const std::vector<std::string> &teams)
{
    auto next = *this;
    next.team_tags.clear();
    if (config.node_role == "platform")
        next.team_tags.push_back(config.router_name);
    std::set<std::string> seen;
    for (const auto &team : teams) {
        if (team.find_first_of(";,") != std::string::npos
            || team.find_first_not_of(" \t\r\n") != 0
            || team.find_last_not_of(" \t\r\n") != team.size() - 1
            || !seen.insert(team).second) {
            throw std::runtime_error("invalid or duplicate team: " + team);
        }
        if (team != config.router_name)
            next.team_tags.push_back(team);
    }
    interest("team_check", "teams", next.team_tags, config.router_name, true);
    for (bool source : { true, false }) {
        for (auto &topic : source ? next.publications_ : next.subscriptions_) {
            topic.second.interest = interest(
                    topic.first, topic.second.audience, next.team_tags,
                    config.router_name, source);
        }
    }
    next.validate_interests();
    *this = std::move(next);
}

// Register a newly discovered LAN TX or RX topic from `<auto_topic_route>`,
// record its `RouterRouteSpec` for health/status reporting, and replay any
// pre-staged `GW_SET_PUBLICATIONS` / `GW_SET_SUBSCRIPTIONS` policy for `topic`.
bool GatewayModel::register_discovered_topic(
        const std::string &topic,
        const std::string &base_family,
        bool is_tx,
        uint32_t destination_index,
        const std::function<void(const GatewayModel &)> &prepare)
{
    auto &table = is_tx ? publications_ : subscriptions_;
    if (table.count(topic)) {
        if (prepare)
            prepare(*this);
        return false;
    }
    auto next = *this;
    // Both directions share the first channel chosen for this topic.
    if (!next.channels_.count(topic)) {
        std::string selected;
        const auto exact = configured_channels_.find(topic);
        if (exact != configured_channels_.end()) {
            selected = exact->second;
        } else {
            for (const auto &entry : configured_channel_patterns_) {
                if (fnmatch(entry.first.c_str(), topic.c_str(), 0) == 0) {
                    selected = entry.second;
                    break;
                }
            }
        }
        if (selected.empty()) {
            if (base_family == "Event")
                selected = high_event;
            else if (base_family == "State")
                selected = low_state;
            else if (base_family == "Periodic")
                selected = low_periodic;
            else
                throw std::runtime_error("unknown LAN delivery family: " + base_family);
        }
        next.channels_.emplace(topic, selected);
    }
    const auto &selected_channel = next.channel(topic);
    if (is_tx && (selected_channel == high_periodic || selected_channel == low_periodic)
        && periodic_min_separation_ms > 0)
        next.tx_min_separation_ms_.emplace(topic, periodic_min_separation_ms);
    const bool initial_enabled = !(is_tx ? next.publications_replace_all_
                                         : next.subscriptions_replace_all_);
    const std::string recipient = destination_index ? "addressed" : "global";
    (is_tx ? next.publications_ : next.subscriptions_).emplace(
            topic,
            TopicPolicy { initial_enabled, recipient,
                          interest(topic, recipient, next.team_tags, next.config.router_name, is_tx),
                          destination_index });
    append_route_spec(
            next.config.routes,
            topic,
            is_tx,
            initial_enabled);
    if (is_tx) {
        const auto pending = next.pending_publications_.find(topic);
        if (pending != next.pending_publications_.end()) {
            next.apply_publication(pending->second);
            next.pending_publications_.erase(pending);
        }
    } else {
        const auto pending = next.pending_subscriptions_.find(topic);
        if (pending != next.pending_subscriptions_.end()) {
            next.apply_subscription(pending->second);
            next.pending_subscriptions_.erase(pending);
        }
    }
    next.validate_interests();
    if (prepare)
        prepare(next);
    *this = std::move(next);
    return true;
}

bool GatewayModel::apply_topic_policy(
        const std::string &topic,
        const std::string &channel,
        const std::string &audience,
        bool is_tx,
        bool enabled)
{
    if (topic.empty())
        throw std::runtime_error("topic_name is required");
    if (!channel.empty())
        validate_channel(channel);
    auto &table = is_tx ? publications_ : subscriptions_;
    auto found = table.find(topic);
    if (!audience.empty()) {
        auto resolved = interest(topic, audience, team_tags, config.router_name, is_tx);
        if (found != table.end()) {
            if (resolved.addressed && !found->second.destination_index)
                throw std::runtime_error("addressed topic " + topic
                        + " lacks destination field " + destination_field);
            found->second.audience = audience;
            found->second.interest = std::move(resolved);
        }
    }
    if (found == table.end())
        return false;
    if (!channel.empty())
        channels_.at(topic) = channel;
    found->second.enabled = enabled;
    return true;
}

bool GatewayModel::apply_publication(const GatewayPublication &item)
{
    if (item.min_separation_ms < -1)
        throw std::runtime_error("min_separation_ms must be -1 or nonnegative");
    if (!apply_topic_policy(item.topic_name, item.wan_channel,
                            item.audience_scope, true, item.enabled))
        return false;
    if (item.min_separation_ms == 0) {
        tx_min_separation_ms_.erase(item.topic_name);
    } else if (item.min_separation_ms > 0) {
        tx_min_separation_ms_[item.topic_name] = static_cast<uint32_t>(item.min_separation_ms);
    }
    return true;
}

std::map<std::string, uint32_t> GatewayModel::apply_publications(
        const std::vector<GatewayPublication> &pubs,
        bool replace_all)
{
    auto next = *this;
    if (replace_all) {
        next.publications_replace_all_ = true;
        discard_omitted(next.pending_publications_, pubs);
        for (auto &entry : next.publications_)
            entry.second.enabled = false;
    }
    std::map<std::string, uint32_t> rate_changes;
    for (const auto &item : pubs) {
        if (!next.apply_publication(item)) {
            auto &rule = stage_policy(next.pending_publications_, item);
            if (item.min_separation_ms != -1)
                rule.min_separation_ms = item.min_separation_ms;
        } else if (item.min_separation_ms >= 0) {
            rate_changes[item.topic_name] = static_cast<uint32_t>(item.min_separation_ms);
        }
    }
    next.validate_interests();
    *this = std::move(next);
    return rate_changes;
}

bool GatewayModel::apply_subscription(const GatewaySubscription &item)
{
    for (const auto &src : item.source_nodes) {
        if (src.empty() || src.size() > 255 || src.find('\'') != std::string::npos
            || src.find('\0') != std::string::npos)
            throw std::runtime_error("invalid source node name: " + src);
    }
    const bool enabled = item.enabled && (item.all_sources || !item.source_nodes.empty());
    if (!apply_topic_policy(item.topic_name, item.wan_channel,
                            item.audience_scope, false, enabled))
        return false;
    if (enabled && !item.all_sources)
        source_filters_[item.topic_name] = std::set<std::string>(
                item.source_nodes.begin(), item.source_nodes.end());
    else
        source_filters_.erase(item.topic_name);
    return true;
}

void GatewayModel::apply_subscriptions(
        const std::vector<GatewaySubscription> &subs,
        bool replace_all)
{
    auto next = *this;
    if (replace_all) {
        next.subscriptions_replace_all_ = true;
        discard_omitted(next.pending_subscriptions_, subs);
        next.source_filters_.clear();
        for (auto &entry : next.subscriptions_)
            entry.second.enabled = false;
    }
    for (const auto &item : subs) {
        if (!next.apply_subscription(item)) {
            auto &rule = stage_policy(next.pending_subscriptions_, item);
            rule.all_sources = item.all_sources;
            rule.source_nodes = item.source_nodes;
        }
    }
    next.validate_interests();
    *this = std::move(next);
}

// Enforce minimum 8 kbps WAN token-bucket budget before storing `bps`.
void GatewayModel::set_bandwidth_bps(uint32_t bps)
{
    if (bps < 8000) {
        throw std::runtime_error("bandwidth_bps must be >= 8000");
    }
    async_bandwidth_bps = bps;
}

// Return configured LAN TX `TimeBasedFilter` separation in ms (`0` = unthrottled).
uint32_t GatewayModel::tx_min_separation_ms(const std::string &topic) const
{
    const auto found = tx_min_separation_ms_.find(topic);
    return found == tx_min_separation_ms_.end() ? 0 : found->second;
}

// Exclude the platform's direct address from operator-assigned teams.
std::vector<std::string> GatewayModel::active_teams() const
{
    std::vector<std::string> teams;
    for (const auto &name : team_tags) {
        if (config.node_role != "platform" || name != config.router_name) {
            teams.push_back(name);
        }
    }
    return teams;
}

const std::set<std::string> &GatewayModel::allowed_sources(
        const std::string &topic) const
{
    static const std::set<std::string> unrestricted;
    const auto found = source_filters_.find(topic);
    return found == source_filters_.end() ? unrestricted : found->second;
}

// Build the complete Connext SQL Content-Filtered Topic expression and parameter
// list for `wan_channel`, appending internal `RouterConfig` / `RouterHealth` clauses
// when mesh monitoring is enabled and enforcing the 16,384-byte property limit.
router::WanReceiveFilter GatewayModel::receive_filter(
        const std::string &wan_channel) const
{
    std::vector<router::WanInterest> interests;
    for (const auto &topic : subscriptions_) {
        if (topic.second.enabled && wan_channel == channel(topic.first))
            interests.push_back(topic.second.interest);
    }
    validate_channel(wan_channel);
    auto filter = router::wan_receive_filter(config.router_name, interests, source_filters_);
    if (config.monitoring) {
        const auto internal = wan_channel == config_channel() ? "RouterConfig"
                : wan_channel == health_channel()             ? "RouterHealth"
                                                        : "";
        if (std::string(internal).size()) {
            filter.expression = "(" + filter.expression
                    + ") OR (source_id <> %0 AND original_topic = '" + internal
                    + "')";
        }
    }
    size_t size = filter.expression.size();
    for (const auto &parameter : filter.parameters)
        size += parameter.size() + 1;
    if (size >= 16384)
        throw std::runtime_error(
                "Routing Service filter exceeds 16384-byte budget");
    return filter;
}

router::WanMetadata GatewayModel::metadata(const std::string &topic) const
{
    const auto &policy = publications_.at(topic);
    if (!policy.enabled)
        throw std::runtime_error("publication disabled for " + topic);
    router::WanMetadata result;
    result.source_id = config.router_name;
    result.source_role = config.node_role;
    result.control = policy.interest.control;
    result.global = policy.interest.global;
    result.destination_ids = policy.interest.destination_ids;
    return result;
}

}  // namespace act_rs
