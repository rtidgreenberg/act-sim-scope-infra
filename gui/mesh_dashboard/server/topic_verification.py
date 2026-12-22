# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Verify C2 report interests from a direct platform writer observation, not an ACK."""

import re
import time

from .platform_topics import FIXED_TOPICS, PLATFORM_NODE, REPORTS


HEALTH_MS = 10_000  # Matches kHealthDeadlineMs (10 s) for 5 s heartbeats.
SOURCE = r"source_id = %([0-9]{1,3})"
TERM = re.compile(r"(?:original_topic = '(\w+)'|\(original_topic = '(\w+)' AND "
                  r"\((source_id = %[0-9]{1,3}(?: OR source_id = %[0-9]{1,3})*)\)\))")
HOUSEKEEPING = re.compile(r"\((.*)\) OR \(source_id <> %0 AND original_topic = '(RouterHealth|RouterConfig)'\)")
C2_DESTINATION = " OR ".join(f"audience.destination_ids[{i}] = %0" for i in range(16))


def _interests(reader, node):
    """Recognize only the gateway's known C2 predicates; unfamiliar SQL is not proof."""
    expression, params = reader.get("expression"), reader.get("parameters")
    if not isinstance(expression, str) or len(expression) >= 16384:
        raise ValueError("Invalid native filter expression")
    if not isinstance(params, list) or not params or params[0] != "'Control_20'":
        raise ValueError("Wrong or missing C2 filter parameter")
    sources = []
    for param in params[1:]:
        if not isinstance(param, str) or not re.fullmatch(r"'Platform_[3-9][0-9]'", param):
            raise ValueError("Invalid source filter parameter")
        sources.append(param[1:-1])
    enabled, named, used = set(), set(), set()
    internal = HOUSEKEEPING.fullmatch(expression)
    if internal:
        expression, topic = internal.groups()
        named.add(topic)
        enabled.add(topic)
    if expression == ("source_id <> %0 AND (((original_topic = 'PlatformCommandAck') "
                      f"AND (({C2_DESTINATION}))))"):
        named.add("PlatformCommandAck")
        enabled.add("PlatformCommandAck")
    elif expression != "source_id <> %0 AND (original_topic = '')":
        group = re.fullmatch(
            r"source_id <> %0 AND \(\(\((.*)\) AND \(\(audience\.(?:control|global) = TRUE\)\)\)\)",
            expression)
        if not group:
            raise ValueError("Unsupported native C2 filter")
        terms = group[1]
        pos = 0
        while True:
            term = TERM.match(terms, pos)
            if not term:
                raise ValueError("Unrecognized native topic or source predicate")
            plain, scoped, conditions = term.groups()
            topic = plain or scoped
            if topic in named or (plain and plain not in ("PlatformStatus", "PlatformCommandAck")) or (
                    scoped and (scoped not in REPORTS or scoped == "PlatformStatus")):
                raise ValueError("Unexpected or ambiguous source scope for " + topic)
            named.add(topic)
            if plain:
                enabled.add(topic)
            else:
                for index in map(int, re.findall(SOURCE, conditions)):
                    if not 1 <= index <= len(sources):
                        raise ValueError("Missing source filter parameter")
                    used.add(index)
                    if sources[index - 1] == node:
                        enabled.add(topic)
            pos = term.end()
            if pos == len(terms):
                break
            if not terms.startswith(" OR ", pos):
                raise ValueError("Unsupported topic predicate")
            pos += 4
    if len(used) != len(sources):
        raise ValueError("Unused source filter parameter")
    return enabled, named


def _observations(mesh, node, age_ms):
    if mesh.get("observer_node") != "Control_20" or not 0 <= age_ms <= HEALTH_MS:
        raise ValueError("C2 mesh status missing or stale")
    router = mesh.get("observer_router")
    health = mesh.get("observer_health") or {}
    c2_age = mesh.get("observer_health_age_ms")
    single_name = router == "Control_20"
    identity = router if single_name else f"Control_20/{router}"
    if (not router or health.get("role") != "control" or health.get("router") != identity
            or type(c2_age) is not int or not 0 <= c2_age <= HEALTH_MS - age_ms):
        raise ValueError("C2 router identity unavailable")
    peers = [p for p in mesh.get("peers", []) if
             p.get("health", {}).get("router", "").partition("/")[0] == node]
    if len(peers) != 1 or peers[0].get("presence") != "PRESENCE_ALIVE":
        raise ValueError("No unique live direct platform peer")
    peer = peers[0]
    health_age = peer.get("health_age_ms")
    filter_age = peer.get("wan_writer_filters_age_ms")
    # RouterConfig is TRANSIENT_LOCAL and event-driven (published on change per
    # session_id), so a non-negative filter_age stays valid while the peer's
    # heartbeat (health_age) is live.
    peer_id = peer["health"]["router"]
    valid_peer = peer_id == node if single_name else bool(peer_id.partition("/")[2])
    if (peer["health"].get("role") != "platform" or not valid_peer
            or type(health_age) is not int or not 0 <= health_age <= HEALTH_MS - age_ms
            or type(filter_age) is not int or filter_age < 0):
        raise ValueError("Platform health or writer snapshot missing or stale")
    remaining_ms = min(HEALTH_MS - c2_age, HEALTH_MS - health_age) - age_ms
    return health["router"], peer["health"].get("wan_writer_filters") or [], remaining_ms


def _family_interests(writers, identity, node, family, now_ns, since_ns):
    matches = [w for w in writers if w.get("topic_name") == family]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous platform WAN writer")
    writer = matches[0]
    readers = writer.get("reader_filters")
    if (writer.get("poll_ok") is not True or writer.get("truncated") is not False
            or writer.get("last_error") != "" or not isinstance(readers, list)
            or writer.get("matched_readers") != len(readers)):
        raise ValueError("Incomplete platform writer poll")
    stamp = writer.get("observed_at_ns")
    if type(stamp) is not int or stamp <= 0 or stamp > now_ns:
        raise ValueError("Native writer observation missing or stale")
    matched = [r for r in readers if r.get("peer_router") == identity]
    if len(matched) != 1:
        raise ValueError("No unique matching C2 reader")
    reader = matched[0]
    if not reader.get("reader_id") or reader.get("last_error") != "" or reader.get("has_filter") is not True:
        raise ValueError("C2 reader filter unavailable")
    return (*_interests(reader, node), HEALTH_MS, stamp)


def verify_topics(snapshot, mesh, age_ms, delivery, since_ns, now_ns=None):
    """Decorate audit rows without changing requested state or edit permissions."""
    node = snapshot["platform_node"]
    now_ns = time.time_ns() if now_ns is None else now_ns
    by_topic = delivery.get("topics", {}) if delivery.get("available") else {}
    families = {name: {r["family"] for r in by_topic.get(name, []) if r.get("endpoint") == "reader"
                       and r.get("role") == "control" and r.get("enabled") and r.get("family")}
                for name in REPORTS + FIXED_TOPICS}
    # In auto-discover mode (no static bindings in gateway.xml), resolve each
    # topic's WAN channel from the live GW_GET_TOPICS snapshot.
    for row in snapshot["topics"]:
        name = row["name"]
        if not families.get(name) and row.get("wan_channel"):
            families[name] = {row["wan_channel"]}
    if not families.get("RouterHealth"):
        families["RouterHealth"] = {"High_Periodic"}
    if not families.get("RouterConfig"):
        families["RouterConfig"] = {"High_State"}
    try:
        if snapshot["mission_state"] == "Unknown" or not PLATFORM_NODE.fullmatch(node):
            raise ValueError("Platform not yet observed in current C2 policy")
        identity, writers, remaining_ms = _observations(mesh, node, age_ms)
    except ValueError as exc:
        for row in snapshot["topics"]:
            row.update(observed=None, verification="unknown", verification_reason=str(exc))
        return snapshot

    evidence = {}
    for family in set().union(*families.values()):
        try:
            enabled, named, writer_ms, stamp = _family_interests(writers, identity, node, family, now_ns, since_ns)
            if any(topic in families and families[topic] != {family} for topic in named):
                raise ValueError("Topic predicate does not match configured WAN family")
            evidence[family] = enabled, "", int(min(remaining_ms, writer_ms)), stamp
        except ValueError as exc:
            evidence[family] = None, str(exc), 0, 0
    for row in snapshot["topics"]:
        topic = row["name"]
        allowed = families[topic]
        enabled, reason, ttl, stamp = evidence[next(iter(allowed))] if len(allowed) == 1 else (
            None, "No unique configured C2 WAN reader family", 0, 0)
        observed = topic in enabled if enabled is not None else None
        if observed is None:
            verification = "unknown"
        elif observed == row["selected"]:
            verification = "verified"
        elif stamp < since_ns:
            observed = None
            verification = "unknown"
            reason = "Awaiting a writer observation after the committed policy"
        else:
            verification = "mismatch"
        row.update(observed=observed, verification=verification, verification_reason=reason)
        if observed is not None:
            row["verification_ttl_ms"] = ttl
    return snapshot
