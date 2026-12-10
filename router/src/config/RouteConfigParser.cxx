// RouteConfigParser.cxx — yaml-cpp route/participant parsing + role-aware selection (D36).

#include "config/RouteConfigParser.hpp"
#include "config/Sha256.hpp"
#include "core/QosAliasPolicy.hpp"
#include "core/WanInterests.hpp"

#include <yaml-cpp/yaml.h>

#include <algorithm>
#include <fstream>
#include <sstream>
#include <stdexcept>

namespace router {

bool has_participant(const std::vector<ParticipantState> &participants,
                    const std::string &name) {
    for (const auto &ps : participants) {
        if (ps.name == name) return true;
    }
    return false;
}

namespace {

std::string get_str(const YAML::Node &n, const std::string &key,
                    const std::string &dflt = "") {
    return (n && n[key]) ? n[key].as<std::string>() : dflt;
}

// Normalize a YAML scalar-or-sequence value into a flat list of nodes — shared by
// participant_partition and protected_partition_entries (D83/D103), both of which accept
// either a single scalar name or a sequence for convenience.
std::vector<YAML::Node> as_entry_list(const YAML::Node &n) {
    std::vector<YAML::Node> entries;
    if (n.IsSequence()) {
        for (std::size_t i = 0; i < n.size(); ++i) entries.push_back(n[i]);
    } else {
        entries.push_back(n);
    }
    return entries;
}

// True for a plain SQL numeric literal: [+-]digits[.digits][(e|E)[+-]digits].
bool is_numeric_literal(const std::string &v) {
    std::size_t i = 0;
    if (i < v.size() && (v[i] == '+' || v[i] == '-')) ++i;
    std::size_t digits = 0;
    while (i < v.size() && v[i] >= '0' && v[i] <= '9') { ++i; ++digits; }
    if (i < v.size() && v[i] == '.') {
        ++i;
        while (i < v.size() && v[i] >= '0' && v[i] <= '9') { ++i; ++digits; }
    }
    if (digits == 0) return false;
    if (i < v.size() && (v[i] == 'e' || v[i] == 'E')) {
        ++i;
        if (i < v.size() && (v[i] == '+' || v[i] == '-')) ++i;
        std::size_t exp_digits = 0;
        while (i < v.size() && v[i] >= '0' && v[i] <= '9') { ++i; ++exp_digits; }
        if (exp_digits == 0) return false;
    }
    return i == v.size();
}

// Substitute ${node.name}, then make the value a valid SQL filter parameter. The member
// type is unknown at the YAML layer (it lives with the DDS type; typed resolution is a
// Phase 5+ concern), so quoting follows how the author wrote the YAML scalar (D43): an
// explicitly quoted parameter (`Tag() == "!"` for single/double-quoted scalars, vs `"?"`
// for a plain/bare one — verified against yaml-cpp 0.8.0) is always a string, regardless
// of shape, so a numeric-looking id like "101" or "PLATFORM232" written in quotes is never
// misquoted. Only a plain/bare scalar (an actual number in the config) falls back to the
// numeric-shape check (string comparison requires quotes — validated 7.7).
std::string substitute_node_name(std::string v, const std::string &node_name) {
    const std::string token = "${node.name}";
    std::string::size_type pos;
    while ((pos = v.find(token)) != std::string::npos) {
        v.replace(pos, token.size(), node_name);
    }
    return v;
}

std::string resolve_filter_param(const YAML::Node &param, const std::string &node_name) {
    std::string v = substitute_node_name(param.as<std::string>(), node_name);
    if (v.size() >= 2 && v[0] == '\'' && v[v.size() - 1] == '\'') {
        return v; // author embedded the SQL quotes directly
    }
    bool explicitly_quoted = (param.Tag() == "!");
    if (explicitly_quoted || !is_numeric_literal(v)) {
        return "'" + v + "'";
    }
    return v;
}

// Fill a RouterRouteEndpointSpec from a side's input/output YAML node.
void fill_endpoint(const YAML::Node &ep, RouterRouteEndpointSpec &out,
                   const std::string &node_name, bool is_input) {
    if (!ep) {
        return;
    }
    out.participant = get_str(ep, "participant");
    out.reader_qos = get_str(ep, "reader_qos");
    out.writer_qos = get_str(ep, "writer_qos");
    out.subscriber_partition = get_str(ep, "subscriber_partition");
    out.publisher_partition = get_str(ep, "publisher_partition");
    if (is_input && ep["filter"]) {
        const YAML::Node &f = ep["filter"];
        out.filter_expression = get_str(f, "expression");
        if (f["parameters"]) {
            for (std::size_t i = 0; i < f["parameters"].size(); ++i) {
                out.filter_parameters.push_back(
                    resolve_filter_param(f["parameters"][i], node_name));
            }
        }
    }
}

} // namespace

bool parse_route_config(const std::string &path, RouteConfig &out, std::string &error,
                        const std::string &role_override,
                        const std::string &name_override) {
    // config_hash (D80): SHA-256 over the file's raw bytes, computed once at load —
    // the same bytes every node of the fleet is supposed to be running.
    {
        std::ifstream in(path, std::ios::binary);
        if (!in.is_open()) {
            error = "cannot open config file: " + path;
            return false;
        }
        std::ostringstream bytes;
        bytes << in.rdbuf();
        out.config_hash = sha256_hex(bytes.str());
    }

    YAML::Node root;
    try {
        root = YAML::LoadFile(path);
    } catch (const std::exception &e) {
        error = std::string("cannot load config: ") + e.what();
        return false;
    }

    try {
        const YAML::Node &node = root["node"];
        out.node_name = name_override.empty() ? get_str(node, "name") : name_override;
        out.node_role = role_override.empty() ? get_str(node, "role") : role_override;
        if (out.node_role.empty()) {
            error = "missing node.role";
            return false;
        }
        if (out.node_name.empty()) {
            error = "missing node.name";
            return false;
        }

        const YAML::Node &router = root["router"];
        // Stale-config guard (D79 addendum, same posture as D73's unknown-sentinel
        // rule): router.id is retired — a silently ignored identity field is exactly
        // how a stale fleet config would hide.
        if (router && router["id"]) {
            error = "router.id is retired (D79: the router name is the only identity) "
                    "— remove it from the config";
            return false;
        }
        // The router half of the identity is a fleet-wide constant under D80's one
        // system-wide config; absent => default "router" (D79 addendum).
        out.router_name = get_str(router, "name", "router");
        out.wan_contract = get_str(router, "wan_contract", "legacy");
        if (out.wan_contract != "legacy" && out.wan_contract != "two_topic_union"
                && out.wan_contract != "three_topic_union"
                && out.wan_contract != "six_topic_union"
                && out.wan_contract != "six_channel") {
            error = "router.wan_contract must be legacy, two_topic_union, three_topic_union, six_topic_union or six_channel";
            return false;
        }
        // router.type_name retired (7c, D70): topic types are wire-learned. A leftover
        // type_name: key in a config is silently ignored.
        out.admin_participant = get_str(router, "admin_participant");

        // router.presence_participant (Phase 8, D75): which participant carries the
        // RouterHealth heartbeat pair — normally this role's WAN participant. Two forms:
        //   presence_participant: platform_wan            # scalar (single-role config)
        //   presence_participant: {control: control_wan,  # per-role map (one shared
        //                          platform: platform_wan} # config file, two roles)
        // Absent (or no entry for this role) = presence disabled for this process.
        if (router && router["presence_participant"]) {
            const YAML::Node &pp = router["presence_participant"];
            if (pp.IsMap()) {
                if (pp[out.node_role]) {
                    out.presence_participant = pp[out.node_role].as<std::string>();
                }
            } else {
                out.presence_participant = pp.as<std::string>();
            }
        }

        // router.link_stats_period_ms (Phase 9, D14/D81): config-fixed poll cadence. Must
        // be > 0 — a 0/negative value would build the collector's WAN entities but leave it
        // silently inert (the DrainThread tick guard is period > 0), so reject it up front
        // (D79 fail-fast posture) rather than ship a half-live collector.
        if (router && router["link_stats_period_ms"]) {
            out.link_stats_period_ms = router["link_stats_period_ms"].as<int>();
            if (out.link_stats_period_ms <= 0) {
                error = "router.link_stats_period_ms must be a positive integer (ms); got "
                        + std::to_string(out.link_stats_period_ms);
                return false;
            }
        }

        out.types_xml_path = get_str(root["types"], "xml");
        for (std::size_t i = 0; i < root["qos_libraries"].size(); ++i) {
            out.qos_library_paths.push_back(root["qos_libraries"][i].as<std::string>());
        }
        if (root["qos_profiles"]) {
            for (auto it = root["qos_profiles"].begin(); it != root["qos_profiles"].end();
                 ++it) {
                out.qos_profiles[it->first.as<std::string>()] = it->second.as<std::string>();
            }
        }

        for (auto it = root["participants"].begin(); it != root["participants"].end(); ++it) {
            ParticipantState ps;
            ps.name = it->first.as<std::string>();
            const YAML::Node &p = it->second;
            if (p["domain"]) {
                ps.domain = p["domain"].as<std::int32_t>();
            }
            ps.role = get_str(p, "role");
            ps.qos_profile_alias = get_str(p, "qos");
            // Two orthogonal per-participant flags (the is_wan decomposition, 2026-07-22):
            //   team_scoped (D83) — protected-identity partition default + non-removable
            //     protection. platform_wan-only post-D103 (team_wan retired). Was the old
            //     conflated `wan:` key.
            //   on_wan       — this participant's route legs are on the WAN; drives link-stats
            //     WAN-leg detection (RouteEntityFactory). EVERY WAN participant.
            // SPDP2|SEDP discovery is now fixed in the WAN XML participant profile, not a
            // YAML/code QoS switch.
            // A third, independent flag (D103): protected_partition_entries — literal
            // non-removable partition values (e.g. control_wan's standing "*" wildcard),
            // parsed below alongside participant_partition.
            ps.team_scoped = p["team_scoped"] && p["team_scoped"].as<bool>();
            ps.team_partitions_on_endpoints = p["team_partitions_on_endpoints"] &&
                    p["team_partitions_on_endpoints"].as<bool>();
            if (ps.team_partitions_on_endpoints && !ps.team_scoped) {
                error = "team_partitions_on_endpoints requires team_scoped: true";
                return false;
            }
            if (ps.team_partitions_on_endpoints) {
                ps.team_partition.push_back(out.node_name);
            }
            ps.on_wan = p["on_wan"] && p["on_wan"].as<bool>();

            // participant_partition (D83): a sequence of names, or a single scalar name
            // for convenience — either way the ${node.name} token is substituted (same
            // rule as filter parameters). An unknown sentinel (the retired
            // "inherit_participant") is a hard parse error (D73), not a silent no-op.
            if (p["participant_partition"]) {
                for (const YAML::Node &entry : as_entry_list(p["participant_partition"])) {
                    std::string v = entry.as<std::string>();
                    if (v == "inherit_participant") {
                        error = "participant '" + ps.name + "' participant_partition: "
                                "'inherit_participant' is retired (D73) — team scope is "
                                "the participant partition alone; route endpoints use "
                                "the default partition";
                        return false;
                    }
                    ps.participant_partition.push_back(substitute_node_name(v, out.node_name));
                }
            }
            // Every team_scoped participant's set always contains its own protected
            // identity entry (D83), config-time only — never removable by command.
            // Deliberately independent of protected_partition_entries below (not folded
            // into it): is_protected_partition_name's team_scoped check is self-contained
            // off ParticipantState alone, so it stays correct for a ParticipantState built
            // by any caller, not just ones that route through this parser.
            if (ps.team_scoped && !ps.team_partitions_on_endpoints &&
                std::find(ps.participant_partition.begin(), ps.participant_partition.end(),
                         out.node_name) == ps.participant_partition.end()) {
                ps.participant_partition.insert(ps.participant_partition.begin(),
                                                out.node_name);
            }
            // protected_partition_entries (D103): literal partition values that are
            // auto-seeded into participant_partition here (same convention as
            // team_scoped's identity auto-prepend above) and never removable by command
            // (is_protected_partition_name, RouterState.hpp) — independent of
            // team_scoped, e.g. control_wan's standing "*" wildcard. Scalar-or-sequence,
            // same shape as participant_partition; no ${node.name} substitution (a
            // protected entry is a literal like "*", not an identity token).
            if (p["protected_partition_entries"]) {
                for (const YAML::Node &entry : as_entry_list(p["protected_partition_entries"])) {
                    std::string v = entry.as<std::string>();
                    ps.protected_partition_entries.push_back(v);
                    if (std::find(ps.participant_partition.begin(),
                                 ps.participant_partition.end(),
                                 v) == ps.participant_partition.end()) {
                        ps.participant_partition.push_back(v);
                    }
                }
            }
            // The wire status field is a bounded sequence<string, 16>
            // (RouterAdminTypes.idl) — reject an oversized config at parse time rather
            // than let it overflow silently on the first status publish.
            if (ps.participant_partition.size() > kMaxParticipantPartitionEntries) {
                error = "participant '" + ps.name + "' participant_partition: " +
                        std::to_string(ps.participant_partition.size()) + " entries "
                        "exceeds the " + std::to_string(kMaxParticipantPartitionEntries) +
                        "-entry bound (RouterParticipantStatus.participant_partition, "
                        "RouterAdminTypes.idl)";
                return false;
            }
            out.participants.push_back(ps);
        }
        // D103: router_main resolves the team-scoped participant (PresenceMonitor's
        // team_partition source) by filtering for team_scoped==true and taking the
        // first match — that lookup has no way to detect a second one, so reject a
        // config declaring more than one team_scoped participant here instead of
        // letting it silently bind to whichever comes first in YAML order.
        {
            int team_scoped_count = 0;
            std::string first_team_scoped_name;
            for (const ParticipantState &ps : out.participants) {
                if (ps.team_scoped) {
                    if (team_scoped_count == 0) {
                        first_team_scoped_name = ps.name;
                    }
                    ++team_scoped_count;
                }
            }
            if (team_scoped_count > 1) {
                error = "config declares " + std::to_string(team_scoped_count) +
                        " team_scoped participants (first: '" + first_team_scoped_name +
                        "') — at most one is supported per config (router_main resolves "
                        "the team-scoped participant by this flag alone, D103)";
                return false;
            }
        }

        for (std::size_t r = 0; r < root["routes"].size(); ++r) {
            const YAML::Node &rt = root["routes"][r];
            // D80: the flat top-level input:/output: route shape is retired before it
            // ever shipped — every route declares a source/destination role pair. A
            // route missing either key is a hard parse error, not a silently skipped
            // route (the bug this superseded: a flat route just fell through the old
            // role-match `continue`, invisible on every node that loaded the config).
            if (!rt["source"] || !rt["destination"]) {
                error = "route '" + get_str(rt, "name") + "' is missing source/destination "
                        "— the flat input:/output: route shape is retired (D80); every "
                        "route must declare a source/destination role pair";
                return false;
            }
            const std::string source = get_str(rt, "source");
            const std::string dest = get_str(rt, "destination");

            // Role-aware side selection: this node materializes the side matching its
            // role. A same-role pair (e.g. platform<->platform team routes) always
            // resolves to source_side — destination_side is reserved for a future
            // symmetric-route need and is never read while source == destination.
            std::string side_key;
            if (out.node_role == source) {
                side_key = "source_side";
            } else if (out.node_role == dest) {
                side_key = "destination_side";
            } else {
                continue; // route not for this node's role
            }
            const YAML::Node &side = rt[side_key];
            if (!side) {
                error = "route '" + get_str(rt, "name") + "' missing " + side_key;
                return false;
            }

            RouterRouteSpec spec;
            spec.route_name = get_str(rt, "name");
            spec.desired_enabled = rt["enabled"] ? rt["enabled"].as<bool>() : false;
            // D120: a per-side enabled: field overrides the route-level default.
            // The C2 (control/destination) relay declares enabled: true inside its
            // destination_side block so it's always ready to forward whatever arrives,
            // while the source (platform) side stays disabled until commanded.
            if (side["enabled"]) {
                spec.desired_enabled = side["enabled"].as<bool>();
            }
            spec.forwarding_mode = get_str(rt, "forwarding_mode");
            fill_endpoint(side["input"], spec.input, out.node_name, /*is_input=*/true);
            fill_endpoint(side["output"], spec.output, out.node_name, /*is_input=*/false);
            if (!has_participant(out.participants, spec.input.participant)) {
                error = "route '" + spec.route_name + "' " + side_key
                        + ".input.participant '" + spec.input.participant
                        + "' is not a declared participant";
                return false;
            }
            if (!has_participant(out.participants, spec.output.participant)) {
                error = "route '" + spec.route_name + "' " + side_key
                        + ".output.participant '" + spec.output.participant
                        + "' is not a declared participant";
                return false;
            }
            for (std::size_t t = 0; t < rt["topics"].size(); ++t) {
                RouterRouteTopicSpec topic;
                topic.name = get_str(rt["topics"][t], "name");
                spec.topics.push_back(topic);
            }
            out.routes.push_back(spec);
        }
    } catch (const std::exception &e) {
        error = std::string("parse error: ") + e.what();
        return false;
    }

    return true;
}

bool validate_wan_contract(const RouteConfig &cfg, std::string &error) {
    if (cfg.wan_contract == "legacy") {
        return true;
    }
    try {
        const bool separate_contacts =
                cfg.wan_contract == "three_topic_union" ||
                cfg.wan_contract == "six_topic_union" ||
                cfg.wan_contract == "six_channel";
        if (cfg.wan_contract != "two_topic_union" && !separate_contacts) {
            throw std::runtime_error("unknown WAN contract");
        }
        if (cfg.types_xml_path.empty() || cfg.qos_library_paths.empty()) {
            throw std::runtime_error(cfg.wan_contract + " requires types.xml and qos_libraries");
        }
        const auto validate_qos_class = [&](const WanMapping& mapping) {
            const auto alias = std::string(mapping.qos_profile);
            const auto profile = alias == "wan_periodic"
                    ? "ACT_QOS_LIB::wan_union_periodic"
                    : alias == "wan_contacts"
                        ? "ACT_QOS_LIB::wan_union_contacts"
                        : separate_contacts ? "ACT_QOS_LIB::wan_three_topic_event"
                                            : "ACT_QOS_LIB::wan_event";
            const auto configured = cfg.qos_profiles.find(alias);
            if (configured == cfg.qos_profiles.end() || configured->second != profile) {
                throw std::runtime_error(cfg.wan_contract + " requires QoS alias '" + alias
                                         + "' to use " + profile);
            }
        };
        if (separate_contacts) {
            validate_qos_class(wan_transport_mapping("ContactReport", true));
        }
        size_t count = 0;
        std::map<std::string, ParticipantState> participants;
        for (const auto& participant : cfg.participants) {
            participants.emplace(participant.name, participant);
            if (participant.on_wan &&
                (participant.role.empty() || participant.role == cfg.node_role)) {
                ++count;
                const auto profile = cfg.qos_profiles.at(participant.qos_profile_alias);
                const bool six_topic =
                        cfg.wan_contract == "six_topic_union" || cfg.wan_contract == "six_channel";
                const std::string required = six_topic ? "ACT_QOS_LIB::rs_six_topic_participant_v6"
                    : separate_contacts ? "ACT_QOS_LIB::wan_three_topic_participant"
                                        : "ACT_QOS_LIB::wan_two_topic_participant";
                const std::string emane_required = six_topic
                    ? "ACT_QOS_LIB::rs_six_topic_participant_emane_v6"
                    : required + "_emane";
                if (profile != required && profile != emane_required) {
                    throw std::runtime_error(cfg.wan_contract + " requires its opt-in WAN participant profile");
                }
                if (participant.team_scoped && !participant.team_partitions_on_endpoints) {
                    throw std::runtime_error(cfg.wan_contract + " requires discovery-independent team state");
                }
            }
        }
        if (count != 1) {
            throw std::runtime_error(cfg.wan_contract + " requires exactly one local WAN participant");
        }
        if (!cfg.presence_participant.empty()) {
            const auto presence = participants.find(cfg.presence_participant);
            if (presence == participants.end() || !presence->second.on_wan ||
                (!presence->second.role.empty() && presence->second.role != cfg.node_role)) {
                throw std::runtime_error(cfg.wan_contract + " presence must use the local WAN participant");
            }
            validate_qos_class(wan_mapping("RouterHealth"));
            validate_qos_class(wan_mapping("RouterConfig"));
        }
        for (const auto& route : cfg.routes) {
            const auto& input = participants.at(route.input.participant);
            const auto& output = participants.at(route.output.participant);
            if (!input.on_wan && !output.on_wan) {
                continue;
            }
            if (input.on_wan == output.on_wan || route.forwarding_mode != "dynamic_data") {
                throw std::runtime_error(cfg.wan_contract + " routes require one LAN/WAN hop in dynamic_data mode");
            }
            const bool source = output.on_wan;
            const auto& lan = source ? route.input : route.output;
            const auto& wan = source ? route.output : route.input;
            if (lan.participant != cfg.admin_participant ||
                !lan.subscriber_partition.empty() || !lan.publisher_partition.empty() ||
                (source && !lan.filter_expression.empty())) {
                throw std::runtime_error(cfg.wan_contract + " requires unpartitioned local admin-LAN endpoints");
            }
            for (const auto& topic : route.topics) {
                const auto mapping = wan_transport_mapping(topic.name, separate_contacts);
                if (std::string(mapping.branch) == "health"
                    || std::string(mapping.branch) == "router_config") {
                    throw std::runtime_error(topic.name
                            + " is owned by presence_participant, not application routes");
                }
                const auto alias = std::string(mapping.qos_profile);
                validate_qos_class(mapping);
                const auto& configured = source ? wan.writer_qos : wan.reader_qos;
                // Mixed Event routes retain their legacy hint; the validated catalog
                // selects the independent State profile in three-topic mode.
                const bool event_hint = separate_contacts && topic.name == "ContactReport"
                                        && configured == "wan_event";
                if (!configured.empty() && configured != "default" && configured != alias && !event_hint) {
                    throw std::runtime_error("unsupported WAN QoS class for " + topic.name);
                }
                const bool command = topic.name == "Mission";
                const bool mode = topic.name == "ActPlatformStatusMode";
                if (!wan.filter_expression.empty() &&
                    (source || (!command && !mode) ||
                     wan.filter_expression != (command ? "destination = %0" : "platform_node = %0") ||
                     wan.filter_parameters.size() != 1 ||
                     wan.filter_parameters.at(0) != "'" + cfg.node_name + "'")) {
                    throw std::runtime_error("unsupported legacy filter translation for " + topic.name);
                }
                wan_interest(route, source ? output : input, cfg.node_name, source, topic.name);
            }
        }
        return true;
    } catch (const std::exception& exception) {
        error = std::string("router.wan_contract: ") + exception.what();
        return false;
    }
}

bool validate_qos_aliases(const RouteConfig &cfg, std::string &error) {
    for (std::size_t r = 0; r < cfg.routes.size(); ++r) {
        const RouterRouteSpec &spec = cfg.routes[r];
        if (!is_resolvable_qos_alias(spec.input.reader_qos, cfg.qos_profiles)) {
            error = "route '" + spec.route_name + "' input.reader_qos '"
                    + spec.input.reader_qos
                    + "' is not \"\", \"default\", or a declared qos_profiles: key";
            return false;
        }
        if (!is_resolvable_qos_alias(spec.output.writer_qos, cfg.qos_profiles)) {
            error = "route '" + spec.route_name + "' output.writer_qos '"
                    + spec.output.writer_qos
                    + "' is not \"\", \"default\", or a declared qos_profiles: key";
            return false;
        }
    }
    for (std::size_t p = 0; p < cfg.participants.size(); ++p) {
        const ParticipantState &ps = cfg.participants[p];
        if (!is_resolvable_qos_alias(ps.qos_profile_alias, cfg.qos_profiles)) {
            error = "participant '" + ps.name + "' qos '" + ps.qos_profile_alias
                    + "' is not \"\", \"default\", or a declared qos_profiles: key";
            return false;
        }
    }
    return true;
}

} // namespace router
