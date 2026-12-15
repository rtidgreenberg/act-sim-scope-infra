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
#include "config/Sha256.hpp"
#include <rti/config/Logger.hpp>

#include <algorithm>
#include <set>
#include <sstream>
#include <stdexcept>

namespace act_rs {
namespace {

using Properties = std::map<std::string, std::string>;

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

/// Join items into a semicolon-delimited XML property string, rejecting embedded semicolons.
std::string join(const std::vector<std::string> &values)
{
    std::string result;
    for (const auto &value : values) {
        if (value.find(';') != std::string::npos) {
            throw std::runtime_error(
                    "semicolon is reserved in XML property lists");
        }
        if (!result.empty())
            result += ';';
        result += value;
    }
    return result;
}

/// Split comma-delimited lists (e.g. `log.categories`), skipping empty items.
std::vector<std::string> split_csv(const std::string &text)
{
    std::vector<std::string> out;
    size_t start = 0;
    while (start <= text.size()) {
        const auto comma = text.find(',', start);
        const auto end = comma == std::string::npos ? text.size() : comma;
        std::string item = text.substr(start, end - start);
        while (!item.empty() && (item.front() == ' ' || item.front() == '\t'))
            item.erase(item.begin());
        while (!item.empty() && (item.back() == ' ' || item.back() == '\t'))
            item.pop_back();
        if (!item.empty())
            out.push_back(std::move(item));
        if (comma == std::string::npos)
            break;
        start = comma + 1;
    }
    return out;
}

/// Split comma-delimited topic lists for `<allow_topic_name_filter>` parity:
/// empty tokens are skipped (safe in RS 7.7.0), while leading/trailing whitespace
/// is rejected loudly because RS does not trim spaces around commas.
std::vector<std::string> split_topic_csv_strict(
        const std::string &text,
        const std::string &key)
{
    std::vector<std::string> out;
    size_t start = 0;
    while (start <= text.size()) {
        const auto comma = text.find(',', start);
        const auto end = comma == std::string::npos ? text.size() : comma;
        const std::string item = text.substr(start, end - start);
        if (!item.empty()) {
            const auto is_ws = [](unsigned char c) {
                return c == ' ' || c == '\t' || c == '\r' || c == '\n';
            };
            if (is_ws(static_cast<unsigned char>(item.front()))
                || is_ws(static_cast<unsigned char>(item.back()))) {
                throw std::runtime_error(
                        "whitespace around topic pattern in " + key
                        + " (remove spaces around commas): '" + item + "'");
            }
            out.push_back(item);
        }
        if (comma == std::string::npos)
            break;
        start = comma + 1;
    }
    return out;
}

/// Portable fnmatch-style glob matcher supporting `*` and `?`.
bool glob_match(const std::string &pattern, const std::string &text)
{
    size_t p = 0, t = 0;
    size_t star = std::string::npos, match = 0;
    while (t < text.size()) {
        if (p < pattern.size() && (pattern[p] == '?' || pattern[p] == text[t])) {
            ++p;
            ++t;
        } else if (p < pattern.size() && pattern[p] == '*') {
            star = p++;
            match = t;
        } else if (star != std::string::npos) {
            p = star + 1;
            t = ++match;
        } else {
            return false;
        }
    }
    while (p < pattern.size() && pattern[p] == '*')
        ++p;
    return p == pattern.size();
}

/// Parse an integer property strictly within `[low, high]` (e.g. DDS domain ID `0..232`).
int integer(const std::string &value, const std::string &key, int low, int high)
{
    size_t end = 0;
    int number;
    try {
        number = std::stoi(value, &end);
    } catch (const std::exception &) {
        throw std::runtime_error("invalid integer property: " + key);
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
        const router::ParticipantState &wan,
        const std::string &node,
        bool source)
{
    router::WanInterest result;
    result.topic = topic;
    for (const auto &recipient : split(recipients)) {
        if (recipient == "control")
            result.control = true;
        else if (recipient == "global")
            result.global = true;
        else if (recipient == "addressed") {
            result.addressed = true;
            if (!source) {
                result.destination_ids.insert(
                        result.destination_ids.end(),
                        wan.team_partition.begin(),
                        wan.team_partition.end());
                result.destination_ids.push_back(node);
            }
        } else if (recipient == "teams") {
            result.destination_ids.insert(
                    result.destination_ids.end(),
                    wan.team_partition.begin(),
                    wan.team_partition.end());
            result.destination_ids.push_back(node);
        } else if (recipient.compare(0, 6, "exact:") == 0) {
            result.destination_ids.push_back(recipient.substr(6));
        } else if (recipient != "none" || recipients != "none") {
            throw std::runtime_error(
                    "unknown recipients for " + topic + ": " + recipients);
        }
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

/// Format a resolved `WanInterest` back into canonical selector syntax (`global`, `teams`, `exact:...`).
std::string recipients(
        const router::WanInterest &value,
        const router::ParticipantState &wan,
        const std::string &node,
        bool source)
{
    std::vector<std::string> selectors;
    if (value.addressed)
        selectors.push_back("addressed");
    if (value.global)
        selectors.push_back("global");
    if (value.control)
        selectors.push_back("control");
    const auto dynamic = interest(value.topic, "teams", wan, node, source);
    auto ids = value.destination_ids;
    std::sort(ids.begin(), ids.end());
    if (ids == dynamic.destination_ids && !value.addressed)
        selectors.push_back("teams");
    else if (!value.addressed) {
        for (const auto &id : ids)
            selectors.push_back("exact:" + id);
    }
    return selectors.empty() ? "none" : join(selectors);
}

/// Append a single-topic `RouterRouteSpec` (`.tx` or `.rx`) for `GwStatus` and `RouterHealth` reporting.
void append_route_spec(
        std::vector<RouterRouteSpec> &routes,
        const std::string &route_prefix,
        const std::string &topic,
        const std::string &lan_participant,
        const std::string &wan_participant,
        bool is_tx,
        bool enabled)
{
    RouterRouteSpec route;
    route.route_name = route_prefix + (is_tx ? ".tx" : ".rx");
    route.desired_enabled = enabled;
    route.forwarding_mode = "dynamic_data";
    route.input.participant = is_tx ? lan_participant : wan_participant;
    route.output.participant = is_tx ? wan_participant : lan_participant;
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
    if (result.find("ROLLBACK FAILED") != std::string::npos) {
        result = "ROLLBACK FAILED; " + result;
    }
    size_t end = 252;
    while (end && (static_cast<unsigned char>(result[end]) & 0xc0) == 0x80)
        --end;
    return result.substr(0, end) + "...";
}

// Build `<node>/<router>/<participant>` (or a SHA-256 fallback if > 255 bytes).
std::string lan_participant_identity(
        const std::string &node,
        const std::string &router_name,
        const std::string &participant)
{
    const auto identity = node + "/" + router_name + "/" + participant;
    if (identity.size() <= 255)
        return identity;
    std::string canonical;
    for (const auto &value : { node, router_name, participant }) {
        canonical += std::to_string(value.size()) + ":" + value;
    }
    return "act.lan.sha256/" + router::sha256_hex(canonical);
}

// Parse XML `<processor>` properties, validate domains/participants/bindings,
// compute `config_hash`, and pre-verify the initial `WanCodec` catalog.
GatewayModel::GatewayModel(const Properties &properties) : explicit_(true)
{
    // 1. Fingerprint shared gateway properties (excluding per-route role keys).
    std::string canonical;
    for (const auto &property : properties) {
        if (property.first == "runtime_mode"
            || property.first == "route_role"
            || property.first == "route_topic")
            continue;
        canonical += std::to_string(property.first.size()) + ":"
                + property.first + std::to_string(property.second.size()) + ":"
                + property.second;
    }
    config.config_hash = router::sha256_hex(canonical);
    const std::set<std::string> globals { "version",
                                          "types_uri",
                                          "node",
                                          "role",
                                          "router",
                                          "wan_contract",
                                          "monitoring",
                                          "teams",
                                          "admin_participant",
                                          "lan_participant",
                                          "wan_participant",
                                          "lan_domain",
                                          "wan_domain",
                                          "async_bandwidth_bps",
                                          "receive_policy",
                                          "auto_discover",
                                          "runtime_mode",
                                          "route_role",
                                          "route_topic",
                                          "topics.High_Event",
                                          "topics.Low_Event",
                                          "topics.High_State",
                                          "topics.Low_State",
                                          "topics.High_Periodic",
                                          "topics.Low_Periodic",
                                          "periodic_min_separation_ms",
                                          "log.service_verbosity",
                                          "log.dds_verbosity",
                                          "log.categories",
                                          "log.print_format",
                                          "log.file",
                                          "log.file_suffix",
                                          "log.max_bytes",
                                          "log.max_files" };
    // 2. Partition global `act.*` settings from optional static `binding.<id>.*` groups,
    //    rejecting any unexpanded `$(...)` or `${...}` XML variables.
    std::map<std::string, Properties> groups;
    for (const auto &property : properties) {
        if (property.second.find("$(") != std::string::npos
            || property.second.find("${") != std::string::npos) {
            throw std::runtime_error(
                    "unresolved variable in processor property: "
                    + property.first);
        }
        if (globals.count(property.first))
            continue;
        const std::string prefix = "binding.";
        const auto dot = property.first.find('.', prefix.size());
        if (property.first.compare(0, prefix.size(), prefix) != 0
            || dot == std::string::npos || dot == prefix.size()) {
            throw std::runtime_error(
                    "unknown processor property: " + property.first);
        }
        const auto field = property.first.substr(dot + 1);
        const std::set<std::string> fields {
            "topic_name",    "type",       "channel",   "branch",
            "instance_id",   "tx.port",    "rx.port",   "tx.recipients",
            "rx.recipients", "tx.enabled", "rx.enabled"
        };
        if (!fields.count(field))
            throw std::runtime_error(
                    "unknown binding property: " + property.first);
        groups[property.first.substr(prefix.size(), dot - prefix.size())]
              [field] = property.second;
    }
    if (required(properties, "version") != "1") {
        throw std::runtime_error("unsupported version (expected 1)");
    }
    const auto runtime = properties.find("runtime_mode");
    if (runtime != properties.end()) {
        if (runtime->second != "independent")
            throw std::runtime_error("unsupported runtime_mode");
        const auto &role = required(properties, "route_role");
        if (role != "hub" && role != "tx" && role != "rx")
            throw std::runtime_error("unsupported route_role");
        if (role != "hub")
            required(properties, "route_topic");
        else if (properties.count("route_topic"))
            throw std::runtime_error("hub must not declare route_topic");
    } else if (
            properties.count("route_role")
            || properties.count("route_topic")) {
        throw std::runtime_error("route role requires runtime_mode");
    }
    config.node_name = required(properties, "node");
    config.node_role = required(properties, "role");
    const auto policy = properties.find("receive_policy");
    if (policy != properties.end() && policy->second != "static"
        && policy->second != "dynamic" && policy->second != "mission") {
        throw std::runtime_error(
                "receive_policy must be static or dynamic");
    }
    config.router_name = required(properties, "router");
    config.types_xml_path = required(properties, "types_uri");
    config.wan_contract = required(properties, "wan_contract");
    if (config.node_role != "platform" && config.node_role != "control") {
        throw std::runtime_error("role must be platform or control");
    }
    if (config.wan_contract != "six_channel") {
        throw std::runtime_error(
                "unsupported wan_contract (expected six_channel)");
    }
    const auto monitoring = required(properties, "monitoring");
    if (monitoring != "true" && monitoring != "false") {
        throw std::runtime_error("monitoring must be true or false");
    }
    // 3. Validate node role, WAN contract (`six_channel`), and DDS domain IDs (`0..232`,
    //    preventing RTPS port wraparound above domain 232).
    router::ParticipantState lan;
    lan.name = required(properties, "lan_participant");
    lan.role = config.node_role;
    lan.domain =
            integer(required(properties, "lan_domain"),
                    "lan_domain",
                    0,
                    232);
    wan.name = required(properties, "wan_participant");
    wan.role = config.node_role;
    wan.domain =
            integer(required(properties, "wan_domain"),
                    "wan_domain",
                    0,
                    232);
    if (wan.name == lan.name)
        throw std::runtime_error("LAN and WAN participants must differ");
    wan.on_wan = true;
    wan.team_scoped = config.node_role == "platform";
    wan.team_partitions_on_endpoints = true;
    config.admin_participant = required(properties, "admin_participant");
    if (config.admin_participant != lan.name) {
        throw std::runtime_error(
                "admin_participant must be the local LAN participant");
    }
    config.presence_participant = monitoring == "true" ? wan.name : "";
    config.participants = { lan, wan };
    const auto bandwidth = properties.find("async_bandwidth_bps");
    if (bandwidth != properties.end()) {
        const auto bps =
                integer(bandwidth->second, bandwidth->first, 8000, 2147483647);
        async_bandwidth_bps = static_cast<uint32_t>(bps);
    }
    for (const auto &mapping : router::wan_mappings()) {
        const std::string topic = mapping.topic;
        topic_priorities[topic] =
                (topic == "RouterHealth" || topic == "RouterConfig") ? "high"
                                                                     : "normal";
    }
    const auto auto_disc = properties.find("auto_discover");
    if (auto_disc != properties.end()) {
        if (auto_disc->second != "true" && auto_disc->second != "false") {
            throw std::runtime_error(
                    "auto_discover must be true or false");
        }
        auto_discover = auto_disc->second == "true";
    }
    if (groups.empty() && !auto_discover)
        throw std::runtime_error(
                "at least one explicit act.binding is required");
    // 4. Validate optional explicit `binding.<id>.*` entries against the XML type catalog.
    std::set<std::string> topics, ports;
    for (const auto &group : groups) {
        const auto &binding = group.second;
        const auto topic = required(binding, "topic_name");
        if (!topics.insert(topic).second)
            throw std::runtime_error("duplicate binding topic: " + topic);
        binding_ids_[topic] = group.first;
        const auto channel = required(binding, "channel");
        const auto &catalog = router::wan_mappings();
        const auto builtin = std::find_if(
                catalog.begin(),
                catalog.end(),
                [&](const router::WanMapping &mapping) {
                    return mapping.topic == topic;
                });
        if (builtin == catalog.end()) {
            const auto separator = channel.find('_');
            const auto channel_family = channel.substr(0, separator);
            const std::string family = channel_family == "event" ? "Event"
                    : channel_family == "state"                  ? "State"
                    : channel_family == "periodic"               ? "Periodic"
                                                                 : "";
            if (family.empty()) {
                throw std::runtime_error("unsupported channel for " + topic);
            }
            custom_mappings_[topic] = router::wan_full_type_mapping(
                    dds::core::QosProvider(config.types_xml_path),
                    topic,
                    required(binding, "type"),
                    family == "Event" || family == "State" ? "Event" : "Status",
                    required(binding, "branch"),
                    required(binding, "instance_id"),
                    true);
            custom_families_[topic] = family;
        }
        const auto mapping = builtin == catalog.end()
                ? custom_mappings_.at(topic)
                : *builtin;
        if (required(binding, "type") != mapping.type
            || required(binding, "branch") != mapping.branch
            || required(binding, "instance_id") != mapping.instance_field) {
            throw std::runtime_error(
                    "binding " + group.first
                    + " disagrees with fixed ACT codec catalog for " + topic);
        }
        const auto family = std::string(transport_mapping(topic).family);
        const auto prefix = is_event_family(family) ? "event_"
                : is_state_family(family)           ? "state_"
                                                    : "periodic_";
        const bool allow_low =
                topic != "RouterHealth" && topic != "RouterConfig";
        if (channel != std::string(prefix) + "high"
            && channel != std::string(prefix) + "normal"
            && !(allow_low && channel == std::string(prefix) + "low")) {
            throw std::runtime_error(
                    "binding " + group.first + ": channel/family mismatch for "
                    + topic);
        }
        topic_priorities[topic] = channel.substr(channel.find('_') + 1);
        if (topic == "RouterHealth" && channel != "periodic_high") {
            throw std::runtime_error("RouterHealth requires periodic_high");
        }
        bool any = false;
        for (bool source : { true, false }) {
            const std::string direction = source ? "tx" : "rx";
            const auto port = binding.find(direction + ".port");
            if (port == binding.end()) {
                if (binding.count(direction + ".recipients")
                    || binding.count(direction + ".enabled")) {
                    throw std::runtime_error(
                            "direction settings without " + direction
                            + ".port for " + topic);
                }
                continue;
            }
            const bool internal_diagnostics = source && topic == "GwDiagnostics"
                    && !config.presence_participant.empty()
                    && port->second == "monitor_diagnostics";
            if (port->second.empty() || !ports.insert(port->second).second
                || port->second.compare(0, 7, "wan_in_") == 0
                || port->second.compare(0, 8, "wan_out_") == 0
                || (port->second.compare(0, 8, "monitor_") == 0
                    && !internal_diagnostics)) {
                throw std::runtime_error(
                        "invalid or duplicate LAN port for " + topic);
            }
            any = true;
            const auto recipient = required(binding, direction + ".recipients");
            const auto enabled_property = binding.find(direction + ".enabled");
            const auto enabled_value = enabled_property == binding.end()
                    ? "true"
                    : enabled_property->second;
            if (enabled_value != "true" && enabled_value != "false") {
                throw std::runtime_error(
                        "invalid " + direction + ".enabled for " + topic);
            }
            const bool enabled = enabled_value == "true";
            (source ? input_ports_ : output_ports_)[topic] = port->second;
            (source ? source_recipients_ : destination_recipients_)[topic] =
                    recipient;
            (source ? sources : destinations)[topic].push_back(
                    Binding { topic,
                              lan.name,
                              "",
                              enabled,
                              interest(
                                      topic,
                                      recipient,
                                      wan,
                                      config.node_name,
                                      source) });
            append_route_spec(
                    config.routes,
                    group.first,
                    topic,
                    lan.name,
                    wan.name,
                    source,
                    enabled);
        }
        if (!any)
            throw std::runtime_error(
                    "binding has neither tx.port nor rx.port: " + topic);
    }
    const auto teams = properties.find("teams");
    update_teams(
            teams == properties.end() ? std::vector<std::string> { }
                                      : split(teams->second));

    // Parse per-channel startup topic lists (`topics.<Channel>`) and global
    // Periodic minimum separation (`periodic_min_separation_ms`).
    struct ChannelDef {
        const char *prop;
        const char *family;
        const char *priority;
    };
    const ChannelDef channel_defs[] = {
        { "topics.High_Event",    "Event",    "high" },
        { "topics.Low_Event",     "Event",    "low"  },
        { "topics.High_State",    "State",    "high" },
        { "topics.Low_State",     "State",    "low"  },
        { "topics.High_Periodic", "Periodic", "high" },
        { "topics.Low_Periodic",  "Periodic", "low"  },
    };
    std::set<std::string> seen_patterns;
    for (const auto &def : channel_defs) {
        const auto it = properties.find(def.prop);
        if (it == properties.end() || it->second.empty())
            continue;
        for (const auto &pattern : split_topic_csv_strict(it->second, def.prop)) {
            if (!seen_patterns.insert(pattern).second) {
                throw std::runtime_error(
                        "topic pattern '" + pattern
                        + "' assigned to multiple channels");
            }
            const TopicChannelSpec spec { def.family, def.priority };
            if (pattern.find('*') != std::string::npos
                || pattern.find('?') != std::string::npos) {
                configured_channel_patterns_.emplace_back(pattern, spec);
            } else {
                configured_channels_[pattern] = spec;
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

    // Parse optional startup Connext logger configuration (`log.*`).
    const auto log_opt = [&](const char *key) -> std::string {
        const auto found = properties.find(key);
        return found == properties.end() ? std::string() : found->second;
    };
    logging.service_verbosity = log_opt("log.service_verbosity");
    logging.dds_verbosity = log_opt("log.dds_verbosity");
    logging.print_format = log_opt("log.print_format");
    logging.file = log_opt("log.file");
    const std::string suffix = log_opt("log.file_suffix");
    if (!suffix.empty())
        logging.file_suffix = suffix;
    const std::string max_bytes_str = log_opt("log.max_bytes");
    if (!max_bytes_str.empty()) {
        logging.max_bytes = static_cast<uint32_t>(
                integer(max_bytes_str, "log.max_bytes", 0, 1073741824));
    }
    const std::string max_files_str = log_opt("log.max_files");
    if (!max_files_str.empty()) {
        logging.max_files = static_cast<uint32_t>(
                integer(max_files_str, "log.max_files", 1, 1000));
    }
    const std::string cats = log_opt("log.categories");
    if (!cats.empty()) {
        for (const auto &entry : split_csv(cats)) {
            const auto eq = entry.find('=');
            if (eq == std::string::npos || eq == 0 || eq + 1 >= entry.size()) {
                throw std::runtime_error(
                        "invalid log.categories entry (expected category=VERBOSITY): "
                        + entry);
            }
            logging.categories.emplace_back(
                    entry.substr(0, eq), entry.substr(eq + 1));
        }
    }

    router::WanCodec codec { dds::core::QosProvider(config.types_xml_path),
                             codec_mappings(),
                             true };
}

// Apply `next`'s synthesized CFTs across all 6 WAN channels; roll back every
// channel to `old_filters` if any Connext `ContentFilteredTopic::filter()` call throws.
void GatewayModel::apply_filters(
        GatewayModel next,
        const std::function<
                void(const std::string &, const router::WanReceiveFilter &)>
                &apply)
{
    std::map<std::string, router::WanReceiveFilter> old_filters, new_filters;
    for (const auto &family : families()) {
        old_filters[family] = receive_filter(family);
        new_filters[family] = next.receive_filter(family);
    }
    try {
        for (const auto &family : families())
            apply(family, new_filters.at(family));
    } catch (const std::exception &error) {
        std::string message =
                std::string("receive filter update failed: ") + error.what();
        // Restore even the failing family: a native update may mutate before
        // throwing.
        for (const auto &family : families()) {
            try {
                apply(family, old_filters.at(family));
            } catch (const std::exception &rollback) {
                message +=
                        "; ROLLBACK FAILED " + family + ": " + rollback.what();
            }
        }
        receive_filter_error = diagnostic_message(message);
        rti::config::Logger::instance().error(
                ("rs.receive_policy.update_failed: " + message).c_str());
        throw std::runtime_error(message);
    }
    next.receive_filter_error.clear();
    *this = std::move(next);
}

// Map resolved WAN channel to its HPF FlowController publication priority.
int GatewayModel::publication_priority(const std::string &topic) const
{
    const std::string family = transport_mapping(topic).family;
    if (family == "High_Event" || family == "High_State"
        || family == "High_Periodic")
        return 600;
    if (family == "Low_Event")
        return 300;
    if (family == "Low_State")
        return 250;
    return 100;
}

// `RouterHealth` always rides on `High_Periodic` (`BEST_EFFORT`, `KEEP_LAST(1)`).
std::string GatewayModel::health_family() const
{
    return "High_Periodic";
}

// `RouterConfig` always rides on `High_State` (`RELIABLE`, `TRANSIENT_LOCAL`).
std::string GatewayModel::config_family() const
{
    return "High_State";
}

// Check whether `family` belongs to the `State` pair (`High_State` / `Low_State`).
bool GatewayModel::is_state_family(const std::string &family) const
{
    return family == "High_State" || family == "Low_State";
}

// Check whether `family` belongs to the `Periodic` pair (`High_Periodic` / `Low_Periodic`).
bool GatewayModel::is_periodic_family(const std::string &family) const
{
    return family == "High_Periodic" || family == "Low_Periodic";
}

// Check whether `family` belongs to the `Event` pair (`High_Event` / `Low_Event`).
bool GatewayModel::is_event_family(const std::string &family) const
{
    return family == "High_Event" || family == "Low_Event";
}

// Return the 6 physical WAN channel names in priority order.
std::vector<std::string> GatewayModel::families() const
{
    return { "High_Event", "High_State", "High_Periodic",
             "Low_Event",  "Low_State",  "Low_Periodic" };
}

// Combine `topic`'s base pattern (`Event` / `State` / `Periodic`) with its
// configured priority (`high` / `normal` / `low`) to pick its WAN channel.
router::WanMapping GatewayModel::transport_mapping(
        const std::string &topic) const
{
    const auto custom = custom_mappings_.find(topic);
    router::WanMapping mapping = custom != custom_mappings_.end()
            ? custom->second
            : router::wan_transport_mapping(topic, true);
    if (custom != custom_mappings_.end()) {
        mapping.family = custom_families_.at(topic);
        if (mapping.family == "State")
            mapping.qos_profile = "wan_contacts";
    } else if (std::string(mapping.family) == "Telemetry") {
        mapping.family = "Periodic";
    }
    const auto prio = topic_priorities.find(topic);
    const std::string level =
            prio != topic_priorities.end() ? prio->second : "";
    if (topic == "RouterConfig") {
        mapping.family = "High_State";
    } else if (topic == "RouterHealth") {
        mapping.family = "High_Periodic";
    } else if (std::string(mapping.family) == "Event") {
        mapping.family = level == "low" ? "Low_Event" : "High_Event";
    } else if (std::string(mapping.family) == "State") {
        mapping.family = level == "high" ? "High_State" : "Low_State";
    } else {
        mapping.family = level == "high" ? "High_Periodic" : "Low_Periodic";
    }
    return mapping;
}

// Collect the initial `WanMapping` set for `WanCodec` construction (including
// internal `RouterHealth` and `RouterConfig` when monitoring is enabled).
std::vector<router::WanMapping> GatewayModel::codec_mappings() const
{
    if (custom_mappings_.empty() && !auto_discover)
        return router::wan_mappings(true);
    std::set<std::string> topics;
    for (const auto &source : sources)
        topics.insert(source.first);
    for (const auto &destination : destinations)
        topics.insert(destination.first);
    if (!config.presence_participant.empty()) {
        topics.insert("RouterHealth");
        topics.insert("RouterConfig");
    }
    std::vector<router::WanMapping> result;
    for (const auto &topic : topics) {
        const auto custom = custom_mappings_.find(topic);
        result.push_back(
                custom == custom_mappings_.end()
                        ? router::wan_mapping(topic, true)
                        : custom->second);
    }
    return result;
}

// Verify `family` is one of the 6 supported WAN channels and return `"WanFrame"`.
std::string GatewayModel::transport_type(const std::string &family) const
{
    const auto supported = families();
    if (std::find(supported.begin(), supported.end(), family)
        == supported.end()) {
        throw std::runtime_error(
                "unsupported Routing Service WAN family: " + family);
    }
    return "WanFrame";
}

// Lookup static XML input port name for `topic` (defaults to `lan_in_<topic>`).
std::string GatewayModel::input_port(const std::string &topic) const
{
    const auto port = input_ports_.find(topic);
    return port == input_ports_.end() ? "lan_in_" + topic : port->second;
}

// Lookup static XML output port name for `topic` (defaults to `lan_out_<topic>`).
std::string GatewayModel::output_port(const std::string &topic) const
{
    const auto port = output_ports_.find(topic);
    return port == output_ports_.end() ? "lan_out_" + topic : port->second;
}

// Reconstruct the human-readable audience selector string for `GwStatus` / RPC replies.
std::string GatewayModel::audience_scope(const std::string &topic, bool source)
        const
{
    const auto &map = source ? sources : destinations;
    const auto found = map.find(topic);
    if (found == map.end() || found->second.empty())
        return "none";
    std::vector<std::string> selectors;
    for (const auto &binding : found->second) {
        for (const auto &selector : split(recipients(
                     binding.interest,
                     wan,
                     config.node_name,
                     source))) {
            if (std::find(selectors.begin(), selectors.end(), selector)
                == selectors.end()) {
                selectors.push_back(selector);
            }
        }
    }
    selectors.erase(
            std::remove(selectors.begin(), selectors.end(), "none"),
            selectors.end());
    return selectors.empty() ? "none" : join(selectors);
}

// Validate every active TX interest and dry-run CFT synthesis on all 6 WAN
// channels so oversized or malformed filters fail before mutating `this`.
void GatewayModel::validate_interests() const
{
    std::vector<router::WanInterest> active;
    for (const auto &topic : sources) {
        for (const auto &binding : topic.second) {
            if (binding.enabled)
                active.push_back(binding.interest);
        }
    }
    router::validate_wan_source_interests(active);
    for (const auto &family : families())
        receive_filter(family);
}

// Replace non-protected team names on `wan.team_partition`, preserving the
// node's own direct-peer identity (`config.node_name`) on team-scoped nodes,
// then recompute all `teams` / `addressed` topic interests.
void GatewayModel::update_teams(const std::vector<std::string> &teams)
{
    auto next = *this;
    std::set<std::string> seen;
    for (const auto &team : teams) {
        if (team.find(';') != std::string::npos || !seen.insert(team).second) {
            throw std::runtime_error("invalid or duplicate team: " + team);
        }
        router::WanInterest check;
        check.topic = "team_check";
        check.destination_ids = { team };
        router::validate_wan_source_interests({ check });
    }
    next.wan.team_partition.clear();
    if (wan.team_scoped)
        next.wan.team_partition.push_back(config.node_name);
    for (const auto &entry : wan.team_partition) {
        if (router::is_protected_partition_name(wan, config.node_name, entry)
            && std::find(
                       next.wan.team_partition.begin(),
                       next.wan.team_partition.end(),
                       entry)
                    == next.wan.team_partition.end()) {
            next.wan.team_partition.push_back(entry);
        }
    }
    for (const auto &team : teams) {
        if (std::find(
                    next.wan.team_partition.begin(),
                    next.wan.team_partition.end(),
                    team)
            == next.wan.team_partition.end())
            next.wan.team_partition.push_back(team);
    }
    for (auto &participant : next.config.participants) {
        if (participant.name == wan.name)
            participant = next.wan;
    }
    if (explicit_) {
        for (bool source : { true, false }) {
            const auto &selectors =
                    source ? source_recipients_ : destination_recipients_;
            for (auto &topic : source ? next.sources : next.destinations) {
                topic.second.front().interest = interest(
                        topic.first,
                        selectors.at(topic.first),
                        next.wan,
                        config.node_name,
                        source);
            }
        }
    } else {
        std::map<std::string, size_t> source_indexes, destination_indexes;
        for (const auto &route : config.routes) {
            const bool source = route.output.participant == wan.name;
            for (const auto &topic : route.topics) {
                auto &index =
                        (source ? source_indexes
                                : destination_indexes)[topic.name];
                auto &bindings = (source ? next.sources : next.destinations)
                                         .at(topic.name);
                bindings.at(index++).interest = router::wan_interest(
                        route,
                        next.wan,
                        config.node_name,
                        source,
                        topic.name);
            }
        }
    }
    next.validate_interests();
    *this = std::move(next);
}

// Enable only the requested RX `topics` (all sources), clearing any per-source overrides.
void GatewayModel::set_subscriptions(const std::vector<std::string> &topics)
{
    auto next = *this;
    std::set<std::string> requested;
    for (const auto &topic : topics) {
        if (!next.destinations.count(topic)) {
            throw std::runtime_error("unknown RX subscription topic: " + topic);
        }
        requested.insert(topic);
    }
    for (auto &entry : next.destinations) {
        const bool enabled = requested.count(entry.first) != 0;
        for (auto &binding : entry.second) {
            binding.enabled = enabled;
        }
        next.source_filters_.erase(entry.first);
    }
    next.validate_interests();
    *this = std::move(next);
}

// Add or remove one remote `source` node in `topic`'s per-source RX allow-list,
// disabling the topic's RX binding automatically if its allow-list becomes empty.
void GatewayModel::set_source_subscription(
        const std::string &topic,
        const std::string &source,
        bool enabled)
{
    if (!destinations.count(topic)) {
        throw std::runtime_error("unknown RX subscription topic: " + topic);
    }
    if (source.empty() || source.size() > 255
        || source.find('\'') != std::string::npos
        || source.find('\0') != std::string::npos) {
        throw std::runtime_error("invalid source node name: " + source);
    }
    auto next = *this;
    const bool currently_enabled = std::any_of(
            destinations.at(topic).begin(),
            destinations.at(topic).end(),
            [](const Binding &b) { return b.enabled; });
    if (!enabled && currently_enabled && !source_filters_.count(topic)) {
        throw std::runtime_error(
                "cannot remove single source from an all-sources subscription; "
                "set explicit source_subscriptions");
    }
    auto &sub = next.source_filters_[topic];
    if (!source_filters_.count(topic)) {
        sub.all_sources = false;
    }
    if (enabled) {
        sub.all_sources = false;
        sub.source_nodes.insert(source);
    } else {
        sub.all_sources = false;
        sub.source_nodes.erase(source);
    }
    const bool topic_enabled = sub.all_sources || !sub.source_nodes.empty();
    for (auto &binding : next.destinations.at(topic)) {
        binding.enabled = topic_enabled;
    }
    next.validate_interests();
    *this = std::move(next);
}

// Enable only the requested TX `topics` and mute all other TX bindings.
void GatewayModel::set_publications(const std::vector<std::string> &topics)
{
    auto next = *this;
    std::set<std::string> requested;
    for (const auto &topic : topics) {
        if (!next.sources.count(topic)) {
            throw std::runtime_error("unknown TX publication topic: " + topic);
        }
        requested.insert(topic);
    }
    for (auto &entry : next.sources) {
        const bool enabled = requested.count(entry.first) != 0;
        for (auto &binding : entry.second) {
            binding.enabled = enabled;
        }
    }
    next.validate_interests();
    *this = std::move(next);
}

// Switch a topic between `high` and `low` priority (`RouterHealth` and
// `RouterConfig` are pinned to `High_*` and reject priority overrides).
void GatewayModel::set_topic_priority(
        const std::string &topic,
        const std::string &priority)
{
    if (priority != "high" && priority != "low") {
        throw std::runtime_error("priority must be high or low");
    }
    if (topic == "RouterHealth" || topic == "RouterConfig") {
        throw std::runtime_error(
                "cannot change priority of internal topic: " + topic);
    }
    if (!sources.count(topic) && !destinations.count(topic)) {
        throw std::runtime_error("unknown topic for priority update: " + topic);
    }
    auto next = *this;
    next.topic_priorities[topic] = priority;
    next.validate_interests();
    *this = std::move(next);
}

// Reassign `topic` to `wan_channel`. Auto-discovered topics may move across
// delivery patterns (`Event` / `State` / `Periodic`); static bindings may only
// change priority (`High_*` <-> `Low_*`) within their declared pattern.
void GatewayModel::set_topic_channel(
        const std::string &topic,
        const std::string &wan_channel)
{
    if (wan_channel.empty()) {
        return;
    }
    const auto supported = families();
    if (std::find(supported.begin(), supported.end(), wan_channel)
        == supported.end()) {
        throw std::runtime_error("unsupported wan_channel: " + wan_channel);
    }
    const std::string priority =
            wan_channel.compare(0, 5, "High_") == 0 ? "high" : "low";
    if (auto_discover && custom_families_.count(topic)) {
        const std::string base =
                is_event_family(wan_channel)   ? "Event"
                : is_state_family(wan_channel) ? "State"
                                               : "Periodic";
        auto next = *this;
        next.custom_families_[topic] = base;
        next.topic_priorities[topic] = priority;
        next.validate_interests();
        *this = std::move(next);
        return;
    }
    const std::string current = transport_mapping(topic).family;
    const bool same_pattern =
            (is_event_family(current) && is_event_family(wan_channel))
            || (is_state_family(current) && is_state_family(wan_channel))
            || (is_periodic_family(current) && is_periodic_family(wan_channel));
    if (!same_pattern) {
        throw std::runtime_error(
                "wan_channel " + wan_channel
                + " does not match data pattern for topic " + topic + " ("
                + current + ")");
    }
    set_topic_priority(topic, priority);
}

// Re-parse and apply a new TX or RX audience selector (`global`, `teams`, `addressed`, etc.).
void GatewayModel::set_topic_audience(
        const std::string &topic,
        const std::string &audience_scope,
        bool is_tx)
{
    if (audience_scope.empty()) {
        return;
    }
    auto &table = is_tx ? sources : destinations;
    if (!table.count(topic)) {
        throw std::runtime_error(
                std::string("unknown topic for audience update: ") + topic);
    }
    auto next = *this;
    (is_tx ? next.source_recipients_ : next.destination_recipients_)[topic] =
            audience_scope;
    for (auto &binding : (is_tx ? next.sources : next.destinations).at(topic)) {
        binding.interest = interest(
                topic, audience_scope, next.wan, next.config.node_name, is_tx);
    }
    next.validate_interests();
    *this = std::move(next);
}

// Register a newly discovered LAN TX or RX topic from `<auto_topic_route>`,
// record its `RouterRouteSpec` for health/status reporting, and replay any
// pre-staged `GW_SET_PUBLICATIONS` / `GW_SET_SUBSCRIPTIONS` policy for `topic`.
bool GatewayModel::register_discovered_topic(
        const std::string &topic,
        const std::string &type_name,
        const std::string &base_family,
        const std::string &priority,
        bool is_tx,
        const std::string &recipient,
        bool enabled)
{
    auto &table = is_tx ? sources : destinations;
    if (table.count(topic)) {
        return false;
    }
    auto next = *this;
    std::string effective_family = base_family;
    std::string effective_priority = priority;
    const TopicChannelSpec *matched_spec = nullptr;
    const auto cfg = next.configured_channels_.find(topic);
    if (cfg != next.configured_channels_.end()) {
        matched_spec = &cfg->second;
    } else {
        for (const auto &entry : next.configured_channel_patterns_) {
            if (glob_match(entry.first, topic)) {
                matched_spec = &entry.second;
                break;
            }
        }
    }
    if (matched_spec != nullptr) {
        if (!matched_spec->explicit_family.empty())
            effective_family = matched_spec->explicit_family;
        if (!matched_spec->priority.empty())
            effective_priority = matched_spec->priority;
    }
    if (effective_family == "Periodic"
        && next.periodic_min_separation_ms > 0
        && !next.tx_min_separation_ms_.count(topic)) {
        next.tx_min_separation_ms_[topic] = next.periodic_min_separation_ms;
    }
    if (!next.custom_mappings_.count(topic)) {
        next.custom_mappings_[topic] = router::WanMapping {
            topic,
            type_name,
            (effective_family == "Event" || effective_family == "State")
                    ? "Event"
                    : "Status",
            topic,
            0,
            "",
            ""
        };
        next.custom_families_[topic] = effective_family;
        if (!next.topic_priorities.count(topic) || matched_spec != nullptr) {
            next.topic_priorities[topic] = effective_priority;
        }
    }
    const std::string lan_name = next.config.admin_participant;
    const bool initial_enabled = is_tx
            ? (enabled && !next.publications_replace_all_)
            : (enabled && !next.subscriptions_replace_all_);
    (is_tx ? next.source_recipients_ : next.destination_recipients_)[topic] =
            recipient;
    (is_tx ? next.sources : next.destinations)[topic].push_back(
            Binding { topic,
                      lan_name,
                      "",
                      initial_enabled,
                      interest(
                              topic,
                              recipient,
                              next.wan,
                              next.config.node_name,
                              is_tx) });
    append_route_spec(
            next.config.routes,
            topic,
            topic,
            lan_name,
            next.wan.name,
            is_tx,
            initial_enabled);
    if (is_tx) {
        const auto pending = next.pending_publications_.find(topic);
        if (pending != next.pending_publications_.end()) {
            const auto item = pending->second;
            next.pending_publications_.erase(pending);
            next.apply_publications({ item }, false);
        }
    } else {
        const auto pending = next.pending_subscriptions_.find(topic);
        if (pending != next.pending_subscriptions_.end()) {
            const auto item = pending->second;
            next.pending_subscriptions_.erase(pending);
            next.apply_subscriptions({ item }, false);
        }
    }
    next.validate_interests();
    *this = std::move(next);
    return true;
}

// Apply a `GW_SET_PUBLICATIONS` RPC batch: updates TX enable state, WAN channel,
// audience scope, and `TimeBasedFilter` rate caps; stages unseen topics in
// `pending_publications_` when `auto_discover` is active.
std::map<std::string, uint32_t> GatewayModel::apply_publications(
        const std::vector<GatewayPublication> &pubs,
        bool replace_all)
{
    auto next = *this;
    std::set<std::string> listed;
    std::map<std::string, uint32_t> rate_changes;
    for (const auto &item : pubs) {
        if (!item.wan_channel.empty()) {
            const auto supported = next.families();
            if (std::find(supported.begin(), supported.end(), item.wan_channel)
                == supported.end()) {
                throw std::runtime_error(
                        "unsupported wan_channel: " + item.wan_channel);
            }
        }
        if (!next.sources.count(item.topic_name)) {
            if (next.auto_discover) {
                if (!item.audience_scope.empty()) {
                    (void)interest(
                            item.topic_name,
                            item.audience_scope,
                            next.wan,
                            next.config.node_name,
                            true);
                }
                next.pending_publications_[item.topic_name] = item;
                listed.insert(item.topic_name);
                continue;
            }
            throw std::runtime_error(
                    "unknown TX publication topic: " + item.topic_name);
        }
        listed.insert(item.topic_name);
        for (auto &binding : next.sources.at(item.topic_name)) {
            binding.enabled = item.enabled;
        }
        if (!item.wan_channel.empty()) {
            next.set_topic_channel(item.topic_name, item.wan_channel);
        }
        if (!item.audience_scope.empty()) {
            next.set_topic_audience(item.topic_name, item.audience_scope, true);
        }
        if (item.min_separation_ms >= 0) {
            const uint32_t ms = static_cast<uint32_t>(item.min_separation_ms);
            next.set_topic_min_separation_ms(item.topic_name, ms);
            rate_changes[item.topic_name] = ms;
        }
    }
    if (replace_all) {
        next.publications_replace_all_ = true;
        for (auto &entry : next.sources) {
            if (!listed.count(entry.first)) {
                for (auto &binding : entry.second) {
                    binding.enabled = false;
                }
            }
        }
        for (auto it = next.pending_publications_.begin();
             it != next.pending_publications_.end();) {
            if (!listed.count(it->first))
                it = next.pending_publications_.erase(it);
            else
                ++it;
        }
    }
    next.validate_interests();
    *this = std::move(next);
    return rate_changes;
}

// Apply a `GW_SET_SUBSCRIPTIONS` RPC batch: updates RX enable state, WAN channel,
// audience scope, and all-sources vs. per-source `source_nodes` allow-lists;
// stages unseen topics in `pending_subscriptions_` when `auto_discover` is active.
void GatewayModel::apply_subscriptions(
        const std::vector<GatewaySubscription> &subs,
        bool replace_all)
{
    auto next = *this;
    std::set<std::string> listed;
    for (const auto &item : subs) {
        for (const auto &src : item.source_nodes) {
            if (src.empty() || src.size() > 255
                || src.find('\'') != std::string::npos
                || src.find('\0') != std::string::npos) {
                throw std::runtime_error("invalid source node name: " + src);
            }
        }
        if (!item.wan_channel.empty()) {
            const auto supported = next.families();
            if (std::find(supported.begin(), supported.end(), item.wan_channel)
                == supported.end()) {
                throw std::runtime_error(
                        "unsupported wan_channel: " + item.wan_channel);
            }
        }
        if (!next.destinations.count(item.topic_name)) {
            if (next.auto_discover) {
                if (!item.audience_scope.empty()) {
                    (void)interest(
                            item.topic_name,
                            item.audience_scope,
                            next.wan,
                            next.config.node_name,
                            false);
                }
                next.pending_subscriptions_[item.topic_name] = item;
                listed.insert(item.topic_name);
                continue;
            }
            throw std::runtime_error(
                    "unknown RX subscription topic: " + item.topic_name);
        }
        listed.insert(item.topic_name);
        if (!item.wan_channel.empty()) {
            next.set_topic_channel(item.topic_name, item.wan_channel);
        }
        if (!item.audience_scope.empty()) {
            next.set_topic_audience(item.topic_name, item.audience_scope, false);
        }
        if (!item.enabled) {
            for (auto &binding : next.destinations.at(item.topic_name)) {
                binding.enabled = false;
            }
            next.source_filters_.erase(item.topic_name);
        } else if (item.all_sources) {
            for (auto &binding : next.destinations.at(item.topic_name)) {
                binding.enabled = true;
            }
            next.source_filters_.erase(item.topic_name);
        } else {
            SourceSubscription sub;
            sub.all_sources = false;
            for (const auto &src : item.source_nodes) {
                sub.source_nodes.insert(src);
            }
            const bool active = !sub.source_nodes.empty();
            for (auto &binding : next.destinations.at(item.topic_name)) {
                binding.enabled = active;
            }
            if (active) {
                next.source_filters_[item.topic_name] = std::move(sub);
            } else {
                next.source_filters_.erase(item.topic_name);
            }
        }
    }
    if (replace_all) {
        next.subscriptions_replace_all_ = true;
        for (auto &entry : next.destinations) {
            if (!listed.count(entry.first)) {
                for (auto &binding : entry.second) {
                    binding.enabled = false;
                }
                next.source_filters_.erase(entry.first);
            }
        }
        for (auto it = next.pending_subscriptions_.begin();
             it != next.pending_subscriptions_.end();) {
            if (!listed.count(it->first))
                it = next.pending_subscriptions_.erase(it);
            else
                ++it;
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

// Configure or clear (`0`) the LAN TX `TimeBasedFilter` minimum separation;
// rejects `Event` topics because discrete commands/events must not be sample-dropped.
void GatewayModel::set_topic_min_separation_ms(
        const std::string &topic,
        uint32_t min_separation_ms)
{
    if (!sources.count(topic)) {
        throw std::runtime_error(
                "unknown TX topic for TimeBasedFilter: " + topic);
    }
    if (min_separation_ms == 0) {
        tx_min_separation_ms_.erase(topic);
        return;
    }
    if (is_event_family(transport_mapping(topic).family)) {
        throw std::runtime_error(
                "TimeBasedFilter is not supported on Event topic: " + topic);
    }
    tx_min_separation_ms_[topic] = min_separation_ms;
}

// Return configured LAN TX `TimeBasedFilter` separation in ms (`0` = unthrottled).
uint32_t GatewayModel::tx_min_separation_ms(const std::string &topic) const
{
    const auto found = tx_min_separation_ms_.find(topic);
    return found == tx_min_separation_ms_.end() ? 0 : found->second;
}

// Filter `wan.team_partition` down to operator-assigned team names (excluding
// protected entries such as the platform's own `node_name`).
std::vector<std::string> GatewayModel::active_teams() const
{
    std::vector<std::string> teams;
    for (const auto &name : wan.team_partition) {
        if (!router::is_protected_partition_name(wan, config.node_name, name)) {
            teams.push_back(name);
        }
    }
    return teams;
}

// Return `topic`'s explicit per-source allow-list if configured, else `all_sources = true`.
SourceSubscription GatewayModel::subscription_state(
        const std::string &topic) const
{
    const auto found = source_filters_.find(topic);
    if (found != source_filters_.end())
        return found->second;
    SourceSubscription sub;
    sub.all_sources = true;
    return sub;
}

// Collect all currently enabled RX topics and their source-filtering state.
std::map<std::string, SourceSubscription> GatewayModel::active_subscriptions()
        const
{
    std::map<std::string, SourceSubscription> result;
    for (const auto &entry : destinations) {
        const bool is_enabled = std::any_of(
                entry.second.begin(),
                entry.second.end(),
                [](const Binding &b) { return b.enabled; });
        if (!is_enabled)
            continue;
        result[entry.first] = subscription_state(entry.first);
    }
    return result;
}

// Collect all currently enabled TX topic names.
std::vector<std::string> GatewayModel::active_publications() const
{
    std::vector<std::string> result;
    for (const auto &entry : sources) {
        const bool is_enabled = std::any_of(
                entry.second.begin(),
                entry.second.end(),
                [](const Binding &b) { return b.enabled; });
        if (is_enabled)
            result.push_back(entry.first);
    }
    return result;
}

// Export the model's explicit configuration back into `<processor><property>` key/value pairs.
std::map<std::string, std::string> GatewayModel::properties() const
{
    Properties result {
        { "version", "1" },
        { "types_uri", config.types_xml_path },
        { "node", config.node_name },
        { "role", config.node_role },
        { "router", config.router_name },
        { "wan_contract", config.wan_contract },
        { "receive_policy", "static" },
        { "monitoring",
          config.presence_participant.empty() ? "false" : "true" },
        { "admin_participant", config.admin_participant },
        { "wan_participant", wan.name },
        { "wan_domain", std::to_string(wan.domain) },
        { "async_bandwidth_bps", std::to_string(async_bandwidth_bps) }
    };
    std::vector<std::string> teams;
    for (const auto &name : wan.team_partition) {
        if (!router::is_protected_partition_name(wan, config.node_name, name))
            teams.push_back(name);
    }
    result["teams"] = join(teams);
    for (const auto &participant : config.participants) {
        if (participant.name == config.admin_participant) {
            result["lan_participant"] = participant.name;
            result["lan_domain"] = std::to_string(participant.domain);
        }
    }
    std::set<std::string> topics;
    for (const auto &topic : sources)
        topics.insert(topic.first);
    for (const auto &topic : destinations)
        topics.insert(topic.first);
    for (const auto &topic : topics) {
        const auto mapping = transport_mapping(topic);
        const auto id = binding_ids_.find(topic);
        const auto prefix = "binding."
                + (id == binding_ids_.end() ? topic : id->second) + ".";
        result[prefix + "topic_name"] = topic;
        result[prefix + "type"] = mapping.type;
        result[prefix + "branch"] = mapping.branch;
        result[prefix + "instance_id"] = mapping.instance_field;
        const std::string family = mapping.family;
        result[prefix + "channel"] =
                (is_event_family(family)           ? "event_"
                         : is_state_family(family) ? "state_"
                                                   : "periodic_")
                + topic_priorities.at(topic);
        for (bool source : { true, false }) {
            const auto &bindings = source ? sources : destinations;
            const auto found = bindings.find(topic);
            if (found == bindings.end())
                continue;
            const std::string direction = source ? "tx" : "rx";
            std::vector<std::string> selectors;
            bool enabled = false;
            for (const auto &binding : found->second) {
                if (!binding.enabled)
                    continue;
                enabled = true;
                for (const auto &selector : split(recipients(
                             binding.interest,
                             wan,
                             config.node_name,
                             source))) {
                    if (std::find(selectors.begin(), selectors.end(), selector)
                        == selectors.end()) {
                        selectors.push_back(selector);
                    }
                }
            }
            if (selectors.empty())
                selectors.push_back("none");
            selectors.erase(
                    std::remove(selectors.begin(), selectors.end(), "none"),
                    selectors.end());
            if (selectors.empty())
                selectors.push_back("none");
            result[prefix + direction + ".port"] =
                    source ? input_port(topic) : output_port(topic);
            result[prefix + direction + ".recipients"] = join(selectors);
            result[prefix + direction + ".enabled"] =
                    enabled ? "true" : "false";
        }
    }
    return result;
}

// Resolve `"default"` or a named QoS alias from `config.qos_profiles`.
std::string GatewayModel::profile(const std::string &alias, bool reader) const
{
    if (alias.empty() || alias == "default") {
        return reader ? "ACT_QOS_LIB::router_default_reader"
                      : "ACT_QOS_LIB::router_default_writer";
    }
    const auto found = config.qos_profiles.find(alias);
    if (found == config.qos_profiles.end()) {
        throw std::runtime_error("unresolved QoS alias: " + alias);
    }
    return found->second;
}

// Build the complete Connext SQL Content-Filtered Topic expression and parameter
// list for `family`, appending internal `RouterConfig` / `RouterHealth` clauses
// when mesh monitoring is enabled and enforcing the 16,384-byte property limit.
router::WanReceiveFilter GatewayModel::receive_filter(
        const std::string &family) const
{
    std::vector<router::WanInterest> interests;
    std::map<std::string, std::set<std::string>> selected;
    for (const auto &topic : destinations) {
        if (family != transport_mapping(topic.first).family)
            continue;
        const auto filter_it = source_filters_.find(topic.first);
        if (filter_it != source_filters_.end()
            && !filter_it->second.all_sources) {
            if (filter_it->second.source_nodes.empty())
                continue;
            selected[topic.first] = filter_it->second.source_nodes;
        }
        for (const auto &binding : topic.second) {
            if (binding.enabled)
                interests.push_back(binding.interest);
        }
    }
    transport_type(family);
    std::vector<router::WanMapping> mappings;
    for (auto mapping : codec_mappings()) {
        mapping = transport_mapping(mapping.topic);
        mappings.push_back(std::move(mapping));
    }
    auto filter = router::wan_receive_filter(
            family,
            config.node_name,
            interests,
            true,
            mappings,
            selected);
    if (!config.presence_participant.empty()) {
        const auto internal = family == config_family() ? "RouterConfig"
                : family == health_family()             ? "RouterHealth"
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

// Build outbound `WanMetadata` for `data` on `topic`. For auto-discovered/custom
// structs, dynamically inspects `DynamicData`'s `StructType` for optional
// addressing (`destination` / `target_node` / `platform_node`) and delivery-audit
// (`run_id`, `audit_sequence`, `sent_at_ns`) fields.
router::WanMetadata GatewayModel::metadata(
        const std::string &topic,
        const dds::core::xtypes::DynamicData &data) const
{
    router::WanMetadata result;
    bool initialized = false;
    for (const auto &binding : sources.at(topic)) {
        if (!binding.enabled)
            continue;
        router::WanMetadata current;
        if (custom_mappings_.count(topic)) {
            current.source_id = config.node_name;
            current.source_role = config.node_role;
            current.control = binding.interest.control;
            current.global = binding.interest.global;
            current.destination_ids = binding.interest.destination_ids;
            if (data.type().kind()
                == dds::core::xtypes::TypeKind::STRUCTURE_TYPE) {
                const auto &st =
                        static_cast<const dds::core::xtypes::StructType &>(
                                data.type());
                auto has_str = [&](const std::string &name) {
                    const auto idx = st.find_member_by_name(name);
                    return idx != dds::core::xtypes::StructType::INVALID_INDEX
                            && st.member(idx).type().kind()
                            == dds::core::xtypes::TypeKind::STRING_TYPE;
                };
                if (binding.interest.addressed) {
                    std::string dest;
                    if (has_str("destination"))
                        dest = data.value<std::string>("destination");
                    else if (has_str("target_node"))
                        dest = data.value<std::string>("target_node");
                    else if (has_str("platform_node"))
                        dest = data.value<std::string>("platform_node");
                    if (!dest.empty()
                        && std::find(
                                   current.destination_ids.begin(),
                                   current.destination_ids.end(),
                                   dest)
                                == current.destination_ids.end()) {
                        current.destination_ids.push_back(dest);
                    }
                }
                if (has_str("run_id"))
                    current.run_id = data.value<std::string>("run_id");
                const auto seq_idx = st.find_member_by_name("audit_sequence");
                if (seq_idx != dds::core::xtypes::StructType::INVALID_INDEX
                    && st.member(seq_idx).type().kind()
                            == dds::core::xtypes::TypeKind::UINT_64_TYPE) {
                    current.audit_sequence =
                            data.value<uint64_t>("audit_sequence");
                }
                const auto ts_idx = st.find_member_by_name("sent_at_ns");
                if (ts_idx != dds::core::xtypes::StructType::INVALID_INDEX
                    && st.member(ts_idx).type().kind()
                            == dds::core::xtypes::TypeKind::INT_64_TYPE) {
                    current.sent_at_ns = data.value<int64_t>("sent_at_ns");
                }
            }
        } else {
            current = router::wan_source_metadata(
                    binding.interest,
                    data,
                    config.node_name,
                    config.router_name,
                    config.node_role,
                    0);
        }
        if (!initialized) {
            result = std::move(current);
            initialized = true;
        } else {
            result.control = result.control || current.control;
            result.global = result.global || current.global;
            for (const auto &destination : current.destination_ids) {
                if (std::find(
                            result.destination_ids.begin(),
                            result.destination_ids.end(),
                            destination)
                    == result.destination_ids.end()) {
                    result.destination_ids.push_back(destination);
                }
            }
        }
    }
    if (!initialized)
        throw std::runtime_error("no enabled source binding for " + topic);
    if (result.destination_ids.size() > 16)
        throw std::runtime_error("too many destination IDs");
    return result;
}

}  // namespace act_rs
