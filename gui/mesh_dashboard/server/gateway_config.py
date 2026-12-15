# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Gateway configuration draft, LAN discovery, inline validation, and bundle export (Milestone U3)."""

import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import threading
import xml.etree.ElementTree as ET

import yaml

_RENDER_ENV_LOCK = threading.Lock()
LOCATOR_PREFIX_RE = re.compile(r"^(?:\[[^\]]+\]@)?(?:builtin\.)?udpv[46]://", re.IGNORECASE)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_TYPES_XML = REPO_ROOT / "example" / "datamodel" / "gen" / "ActTypes.xml"
DEFAULT_QOS_XML = REPO_ROOT / "example" / "qos" / "act_qos_profiles.xml"
DEFAULT_GATEWAY_XML = REPO_ROOT / "router" / "config" / "gateway.xml"
DEFAULT_RS_BUILD = REPO_ROOT / "router" / "build"

RADIO_PRESETS = {
    "tactical_rf_2mbps": {
        "label": "Tactical RF (2 Mbps)",
        "description": "2 Mbps RF Pipe / EMANE tactical radio with 300 s blackout survival.",
        "wan_bandwidth_bps": 2000000,
        "wan_timeout_sec": 300,
        "wan_hb_period_sec": 1,
    },
    "constrained_rf_256kbps": {
        "label": "Constrained RF (256 kbps)",
        "description": "Low-rate tactical link with longer 600 s blackout window and 2 s heartbeat.",
        "wan_bandwidth_bps": 2000000,
        "wan_timeout_sec": 600,
        "wan_hb_period_sec": 2,
    },
    "satcom_high_latency": {
        "label": "SATCOM High-Latency",
        "description": "High-latency WAN link with 4 Mbps burst ceiling and 600 s timeout.",
        "wan_bandwidth_bps": 4000000,
        "wan_timeout_sec": 600,
        "wan_hb_period_sec": 2,
    },
    "bench_loopback": {
        "label": "Bench / Loopback",
        "description": "Fast local laptop/CI testing with 30 s timeout and 8 Mbps ceiling.",
        "wan_bandwidth_bps": 8000000,
        "wan_timeout_sec": 30,
        "wan_hb_period_sec": 1,
    },
}

VALID_ROLES = {"control", "platform"}
VALID_FAMILIES = {"event", "state", "periodic"}
VALID_PRIORITIES = {"high", "low"}
VALID_DIRECTIONS = {"tx", "rx", "both"}
VALID_AUDIENCES = {"global", "control", "team", "addressed"}
INTERNAL_DISCOVERY_PREFIXES = ("Gw", "GatewayControl", "ActRouter", "High_", "Low_")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _render_static_gateway_xml(norm, plugin_so):
    """Parameterize the static zero-schema gateway.xml defaults from a normalized draft."""
    tree = ET.parse(DEFAULT_GATEWAY_XML)
    root = tree.getroot()
    lan_profile = (
        "ACT_QOS_LIB::lan_control_router_participant"
        if norm["node_role"] == "control"
        else "ACT_QOS_LIB::lan_router_participant"
    )
    channel_topics = {
        "HIGH_EVENT_TOPICS": set(),
        "LOW_EVENT_TOPICS": set(),
        "HIGH_STATE_TOPICS": set(),
        "LOW_STATE_TOPICS": set(),
        "HIGH_PERIODIC_TOPICS": set(),
        "LOW_PERIODIC_TOPICS": set(),
    }
    for b in norm.get("bindings", []):
        if not b.get("enabled", True):
            continue
        topic_name = b["topic_name"]
        family, priority = _parse_channel(b.get("channel"), topic_name)
        var_name = f"{priority.upper()}_{family.upper()}_TOPICS"
        channel_topics[var_name].add(topic_name)
    overrides = {
        "NODE_NAME": norm["node_name"],
        "ROLE": norm["node_role"],
        "ROUTER_NAME": norm["router_name"],
        "LAN_DOMAIN": str(norm["lan_domain"]),
        "WAN_DOMAIN": str(norm["wan_domain"]),
        "LAN_QOS_PROFILE": lan_profile,
        "WAN_QOS_PROFILE": "ACT_QOS_LIB::rs_six_topic_participant_emane_v6",
        "TYPES_XML": str(norm["types_uri"]),
        "PLUGIN_LIB": str(plugin_so),
        **{k: ",".join(sorted(v)) for k, v in channel_topics.items()},
    }
    for el in root.findall("./configuration_variables/value/element"):
        name_el = el.find("name")
        val_el = el.find("value")
        if name_el is not None and val_el is not None and name_el.text in overrides:
            val_el.text = overrides[name_el.text]
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


def _infer_preset(bw, timeout_sec, hb_sec):
    for key, spec in RADIO_PRESETS.items():
        if (spec["wan_bandwidth_bps"] == bw and spec["wan_timeout_sec"] == timeout_sec
                and spec["wan_hb_period_sec"] == hb_sec):
            return key
    return "custom"


def _parse_channel(channel, topic_name):
    parts = (channel or "periodic_normal").split("_", 1)
    family = parts[0] if parts[0] in VALID_FAMILIES else "periodic"
    level = parts[1] if len(parts) > 1 else "normal"
    if topic_name == "RouterConfig":
        return "state", "high"
    if topic_name == "Team":
        return "event", "high"
    if topic_name == "RouterHealth":
        return "periodic", "high"
    if family == "event":
        priority = "low" if level == "low" else "high"
    elif family == "state":
        priority = "high" if level == "high" else "low"
    else:
        priority = "high" if (level == "high" or (topic_name == "PlatformStatus" and level != "low")) else "low"
    return family, priority


def _channel_for(family, priority, topic_name):
    if topic_name == "Team":
        return "event_high"
    if topic_name == "RouterHealth":
        return "periodic_high"
    if family == "event":
        return "event_high" if priority == "high" else "event_low"
    if family == "state":
        return "state_high" if priority == "high" else "state_low"
    return "periodic_high" if priority == "high" else "periodic_low"


def default_draft():
    return {
        "preset": "tactical_rf_2mbps",
        "node_name": "Node_30",
        "node_role": "platform",
        "router_name": "gateway",
        "lan_domain": 30,
        "wan_domain": 200,
        "wan_bandwidth_bps": 2000000,
        "wan_timeout_sec": 300,
        "wan_hb_period_sec": 1,
        "wan_peers": ["fd42:88::1", "fd42:88::2"],
        "teams": [],
        "monitoring": True,
        "types_uri": str(DEFAULT_TYPES_XML),
        "bindings": [
            {
                "id": "status",
                "topic_name": "PlatformStatus",
                "type": "platform_init_status",
                "branch": "navigation",
                "instance_id": "source",
                "family": "periodic",
                "priority": "high",
                "direction": "tx",
                "audience": "control",
                "enabled": True,
            },
            {
                "id": "mission",
                "topic_name": "Mission",
                "type": "control_command",
                "branch": "command",
                "instance_id": "source",
                "family": "event",
                "priority": "high",
                "direction": "rx",
                "audience": "addressed",
                "enabled": True,
            },
            {
                "id": "team",
                "topic_name": "Team",
                "type": "TeamAssignment",
                "branch": "team_assignment",
                "instance_id": "platform_node",
                "family": "event",
                "priority": "high",
                "direction": "rx",
                "audience": "global",
                "enabled": True,
            },
        ],
    }


def _sibling_xml_for_role(xml_path, role):
    """Locate sibling platform/control rendered XML next to xml_path when available."""
    if not xml_path or role not in VALID_ROLES:
        return xml_path
    base = Path(xml_path)
    if not base.parent.is_dir():
        return xml_path
    if role == "control":
        candidate = base.parent / "control-platform-20.xml"
        if candidate.is_file():
            return str(candidate)
    else:
        for candidate in sorted(base.parent.glob("control-platform-3*.xml")):
            if candidate.is_file() and not candidate.name.endswith(".types.xml"):
                return str(candidate)
    return xml_path


def _default_draft_for_role(role):
    draft = default_draft()
    if role == "control":
        draft["node_name"] = "Control_20"
        draft["node_role"] = "control"
        draft["lan_domain"] = 20
        for b in draft["bindings"]:
            if b["direction"] == "tx":
                b["direction"] = "rx"
            elif b["direction"] == "rx":
                b["direction"] = "tx"
    draft["source_xml"] = None
    draft["presets"] = RADIO_PRESETS
    return draft


def draft_from_router_xml(xml_path, role=None):
    """Extract an editable gateway draft from an existing Routing Service XML for the requested role."""
    resolved_xml = _sibling_xml_for_role(xml_path, role)
    if not resolved_xml or not Path(resolved_xml).is_file():
        return _default_draft_for_role(role)
    xml_path = resolved_xml

    root = ET.parse(xml_path).getroot()
    cfg_vars = {}
    for elem in root.findall("./configuration_variables/value/element"):
        name = (elem.findtext("name") or "").strip()
        value = (elem.findtext("value") or "").strip()
        if name:
            cfg_vars[name] = os.environ.get(name, value)

    def _expand(text):
        return re.sub(
            r"\$\(([^)]+)\)",
            lambda m: os.environ.get(m.group(1), cfg_vars.get(m.group(1), m.group(0))),
            text,
        )

    props = {}
    for elem in root.findall(".//topic_route[@name='wan_hub']/processor/property/value/element"):
        name = (elem.findtext("name") or "").strip()
        value = _expand((elem.findtext("value") or "").strip())
        if name:
            props[name] = value
    if not props:
        for elem in root.findall(".//processor/property/value/element"):
            name = (elem.findtext("name") or "").strip()
            value = _expand((elem.findtext("value") or "").strip())
            if name and name not in props:
                props[name] = value

    if role in VALID_ROLES and props.get("role") and props.get("role") != role:
        return _default_draft_for_role(role)

    bw = int(props.get("async_bandwidth_bps", "2000000"))
    timeout_sec = int(cfg_vars.get("WAN_TIMEOUT_SEC", "300"))
    hb_sec = int(cfg_vars.get("WAN_HB_PERIOD_SEC", "1"))
    peers = []
    for key in ["WAN_PEER_V6"] + [f"WAN_PEER_V6_{i}" for i in range(2, 12)]:
        val = cfg_vars.get(key)
        if val and val not in peers:
            peers.append(val)
    if not peers:
        for key in ["WAN_PEER"] + [f"WAN_PEER{i}" for i in range(2, 12)]:
            val = cfg_vars.get(key)
            if val and val not in peers:
                peers.append(val)

    groups = {}
    for key, value in props.items():
        if key.startswith("binding."):
            parts = key.split(".", 3)
            if len(parts) == 4:
                groups.setdefault(parts[2], {})[parts[3]] = value

    bindings = []
    for bid, spec in sorted(groups.items()):
        topic_name = spec.get("topic_name", "")
        if not topic_name:
            continue
        has_tx = "tx.port" in spec
        has_rx = "rx.port" in spec
        direction = "both" if (has_tx and has_rx) else ("tx" if has_tx else "rx")
        audience = spec.get("tx.recipients") or spec.get("rx.recipients") or "global"
        if audience not in VALID_AUDIENCES:
            audience = "global"
        enabled = (spec.get("tx.enabled", "true") == "true" if has_tx else False) or (
            spec.get("rx.enabled", "true") == "true" if has_rx else False
        )
        family, priority = _parse_channel(spec.get("channel", ""), topic_name)
        bindings.append({
            "id": bid,
            "topic_name": topic_name,
            "type": spec.get("type", ""),
            "branch": spec.get("branch", ""),
            "instance_id": spec.get("instance_id", ""),
            "family": family,
            "priority": priority,
            "direction": direction,
            "audience": audience,
            "enabled": enabled,
        })

    teams = [t.strip() for t in props.get("teams", "").split(",") if t.strip()]
    return {
        "source_xml": str(xml_path),
        "presets": RADIO_PRESETS,
        "preset": _infer_preset(bw, timeout_sec, hb_sec),
        "node_name": props.get("node", "Node_30"),
        "node_role": props.get("role", "platform"),
        "router_name": props.get("router", "gateway"),
        "lan_domain": int(props.get("lan_domain", "30")),
        "wan_domain": int(props.get("wan_domain", "200")),
        "wan_bandwidth_bps": bw,
        "wan_timeout_sec": timeout_sec,
        "wan_hb_period_sec": hb_sec,
        "wan_peers": peers,
        "teams": teams,
        "monitoring": props.get("monitoring", "true") == "true",
        "types_uri": props.get("types_uri", str(DEFAULT_TYPES_XML)),
        "bindings": bindings,
    }


def _type_key_map(types_xml=DEFAULT_TYPES_XML):
    """Map DDS struct name -> first @key member name from types XML."""
    keys = {}
    if not types_xml or not Path(types_xml).is_file():
        return keys
    try:
        root = ET.parse(types_xml).getroot()
        for struct in root.findall(".//struct"):
            name = struct.attrib.get("name")
            if not name:
                continue
            for member in struct.findall("member"):
                if member.attrib.get("key") == "true" and member.attrib.get("name"):
                    keys[name] = member.attrib["name"]
                    break
    except Exception:
        pass
    return keys


def discover_lan_topics(participant, types_xml=DEFAULT_TYPES_XML):
    """Discover live DDS topics, registered type names, and key fields on the participant's LAN domain."""
    discovered = {}
    if participant is None:
        return []
    key_map = _type_key_map(types_xml)
    for role, reader in (("publishers", getattr(participant, "publication_reader", None)),
                         ("subscribers", getattr(participant, "subscription_reader", None))):
        if reader is None:
            continue
        try:
            selector = getattr(reader, "select", None)
            if callable(selector):
                import rti.connextdds as dds
                samples = selector().state(dds.DataState.any_data).read()
            else:
                samples = reader.read()
        except Exception:
            try:
                samples = reader.read()
            except Exception:
                continue
        for item in samples:
            if isinstance(item, tuple) and len(item) == 2:
                data, info = item
            else:
                data, info = getattr(item, "data", None), getattr(item, "info", None)
            if not getattr(info, "valid", False) or data is None:
                continue
            topic_name = str(getattr(data, "topic_name", "") or "")
            type_name = str(getattr(data, "type_name", "") or "")
            if not topic_name or topic_name.startswith(INTERNAL_DISCOVERY_PREFIXES):
                continue
            entry = discovered.setdefault(topic_name, {
                "topic_name": topic_name,
                "type_name": type_name,
                "instance_id": key_map.get(type_name, "source"),
                "publishers": 0,
                "subscribers": 0,
            })
            if type_name and not entry["type_name"]:
                entry["type_name"] = type_name
                entry["instance_id"] = key_map.get(type_name, "source")
            entry[role] += 1
    return sorted(discovered.values(), key=lambda row: row["topic_name"])


def _normalize_draft(draft):
    if not isinstance(draft, dict):
        raise ValueError("Draft must be a JSON object")
    errors = []

    node_name = str(draft.get("node_name", "")).strip()
    if not ID_RE.fullmatch(node_name):
        errors.append("node_name must be 1-64 alphanumeric/._- characters")
    node_role = str(draft.get("node_role", "")).strip()
    if node_role not in VALID_ROLES:
        errors.append("node_role must be 'control' or 'platform'")
    router_name = str(draft.get("router_name", "gateway")).strip()
    if not ID_RE.fullmatch(router_name):
        errors.append("router_name must be 1-64 alphanumeric/._- characters")

    def int_field(key, low, high):
        raw = draft.get(key)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or int(raw) != raw:
            errors.append(f"{key} must be an integer between {low} and {high}")
            return low
        val = int(raw)
        if val < low or val > high:
            errors.append(f"{key} must be between {low} and {high} (got {val})")
        return val

    lan_domain = int_field("lan_domain", 0, 232)
    wan_domain = int_field("wan_domain", 0, 232)
    if lan_domain == wan_domain:
        errors.append("lan_domain and wan_domain must differ")
    bw = int_field("wan_bandwidth_bps", 2000000, 2147483647)
    if bw % 800 != 0:
        errors.append("wan_bandwidth_bps must be a multiple of 800")
    timeout_sec = int_field("wan_timeout_sec", 5, 3600)
    hb_sec = int_field("wan_hb_period_sec", 1, 60)

    peers = [LOCATOR_PREFIX_RE.sub("", str(p).strip()) for p in (draft.get("wan_peers") or []) if str(p).strip()]
    peers = [p for p in peers if p]
    if not peers:
        peers = ["fd42:88::1"]
    teams = [str(t).strip() for t in (draft.get("teams") or []) if str(t).strip()]
    for team in teams:
        if not ID_RE.fullmatch(team):
            errors.append(f"invalid team name: {team}")

    types_uri = str(draft.get("types_uri") or DEFAULT_TYPES_XML).strip()
    if not Path(types_uri).is_file():
        errors.append(f"types_uri file not found: {types_uri}")

    bindings = draft.get("bindings")
    if not isinstance(bindings, list) or not bindings:
        errors.append("at least one topic binding is required")
        bindings = []

    seen_topics = set()
    seen_ids = set()
    normalized_bindings = []
    for index, raw in enumerate(bindings):
        if not isinstance(raw, dict):
            errors.append(f"binding[{index}] must be an object")
            continue
        topic_name = str(raw.get("topic_name", "")).strip()
        type_name = str(raw.get("type", "")).strip()
        branch = str(raw.get("branch", "") or re.sub(r"[^a-zA-Z0-9_]", "_", topic_name).lower()).strip()
        instance_id = str(raw.get("instance_id", "")).strip()
        bid = str(raw.get("id", "") or f"b{index}_{re.sub(r'[^a-zA-Z0-9_]', '_', topic_name).lower()}").strip()
        family = str(raw.get("family", "")).strip().lower()
        priority = str(raw.get("priority", "")).strip().lower()
        direction = str(raw.get("direction", "")).strip().lower()
        audience = str(raw.get("audience", "global")).strip().lower()
        enabled = bool(raw.get("enabled", True))
        if not topic_name:
            errors.append(f"binding[{index}] is missing topic_name")
        elif topic_name in seen_topics:
            errors.append(f"duplicate topic_name: {topic_name}")
        else:
            seen_topics.add(topic_name)
        if not type_name:
            errors.append(f"binding '{topic_name or index}' is missing type")
        if not instance_id:
            errors.append(f"binding '{topic_name or index}' is missing instance_id (key field)")
        if bid in seen_ids:
            bid = f"{bid}_{index}"
        seen_ids.add(bid)
        if family not in VALID_FAMILIES:
            errors.append(f"binding '{topic_name}': family must be event, state, or periodic")
        if priority not in VALID_PRIORITIES:
            errors.append(f"binding '{topic_name}': priority must be high or low")
        if direction not in VALID_DIRECTIONS:
            errors.append(f"binding '{topic_name}': direction must be tx, rx, or both")
        if audience not in VALID_AUDIENCES:
            errors.append(f"binding '{topic_name}': audience must be global, control, team, or addressed")
        normalized_bindings.append({
            "id": bid,
            "topic_name": topic_name,
            "type": type_name,
            "branch": branch,
            "instance_id": instance_id,
            "family": family,
            "priority": priority,
            "direction": direction,
            "audience": audience,
            "enabled": enabled,
        })

    return {
        "node_name": node_name,
        "node_role": node_role,
        "router_name": router_name,
        "lan_domain": lan_domain,
        "wan_domain": wan_domain,
        "wan_bandwidth_bps": bw,
        "wan_timeout_sec": timeout_sec,
        "wan_hb_period_sec": hb_sec,
        "wan_peers": peers,
        "teams": teams,
        "monitoring": bool(draft.get("monitoring", True)),
        "types_uri": types_uri,
        "bindings": normalized_bindings,
    }, errors


def _build_properties(norm):
    lan_part = "control_lan" if norm["node_role"] == "control" else "platform_lan"
    wan_part = "control_wan" if norm["node_role"] == "control" else "platform_wan"
    props = {
        "version": "1",
        "types_uri": norm["types_uri"],
        "node": norm["node_name"],
        "role": norm["node_role"],
        "router": norm["router_name"],
        "wan_contract": "six_channel",
        "receive_policy": "static",
        "monitoring": "true" if norm["monitoring"] else "false",
        "teams": ",".join(norm["teams"]),
        "admin_participant": lan_part,
        "lan_participant": lan_part,
        "wan_participant": wan_part,
        "lan_domain": str(norm["lan_domain"]),
        "wan_domain": str(norm["wan_domain"]),
        "async_bandwidth_bps": str(norm["wan_bandwidth_bps"]),
    }
    for b in norm["bindings"]:
        prefix = f"binding.{b['id']}."
        props[prefix + "topic_name"] = b["topic_name"]
        props[prefix + "type"] = b["type"]
        props[prefix + "branch"] = b["branch"]
        props[prefix + "instance_id"] = b["instance_id"]
        props[prefix + "channel"] = _channel_for(b["family"], b["priority"], b["topic_name"])
        if b["direction"] in ("tx", "both"):
            tx_port = ("monitor_diagnostics"
                       if norm["monitoring"] and b["topic_name"] == "GwDiagnostics"
                       else f"lan_in_{b['topic_name']}")
            props[prefix + "tx.port"] = tx_port
            props[prefix + "tx.recipients"] = b["audience"]
            props[prefix + "tx.enabled"] = "true" if b["enabled"] else "false"
        if b["direction"] in ("rx", "both"):
            props[prefix + "rx.port"] = f"lan_out_{b['topic_name']}"
            props[prefix + "rx.recipients"] = b["audience"]
            props[prefix + "rx.enabled"] = "true" if b["enabled"] else "false"
    return props


def _render_env(norm):
    lines = [
        f"NODE_NAME={norm['node_name']}",
        f"NODE_ROLE={norm['node_role']}",
        f"ROUTER_NAME={norm['router_name']}",
        f"LAN_DOMAIN={norm['lan_domain']}",
        f"WAN_DOMAIN={norm['wan_domain']}",
        f"WAN_BANDWIDTH_BPS={norm['wan_bandwidth_bps']}",
        f"WAN_TIMEOUT_SEC={norm['wan_timeout_sec']}",
        f"WAN_HB_PERIOD_SEC={norm['wan_hb_period_sec']}",
        "WAN_RECEIVE_MULTICAST=0",
        f"TEAMS={','.join(norm['teams'])}",
    ]
    for idx in range(1, 12):
        peer = norm["wan_peers"][idx - 1] if idx - 1 < len(norm["wan_peers"]) else norm["wan_peers"][0]
        key = "WAN_PEER_V6" if idx == 1 else f"WAN_PEER_V6_{idx}"
        lines.append(f"{key}={peer}")
    return "\n".join(lines) + "\n"


def _render_run_script(slug):
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
        'cd "$DIR"\n'
        'set -a && source "$DIR/.env" && set +a\n'
        'export PLUGIN_LIB="${PLUGIN_LIB:-${GATEWAY_PLUGIN_SO:-$DIR/libact_gateway_processor.so}}"\n'
        f'export TYPES_XML="$DIR/{slug}.types.xml"\n'
        'export NDDS_QOS_PROFILES="$DIR/act_qos_profiles.xml"\n'
        'exec "${NDDSHOME:?Set NDDSHOME}/bin/rtiroutingservice" \\\n'
        f'  -cfgFile "$DIR/{slug}.types.xml;$DIR/{slug}.xml" -cfgName ACTGateway -verbosity WARN\n'
    )


def validate_draft(draft, *, build_dir=DEFAULT_RS_BUILD, qos_provider_cls=None):
    """Validate draft against the static gateway.xml template and QosProvider."""
    norm, errors = _normalize_draft(draft)
    warnings = []
    if errors:
        return {"valid": False, "errors": errors, "warnings": warnings}

    if not DEFAULT_GATEWAY_XML.is_file():
        return {
            "valid": False,
            "errors": [f"Static gateway XML not found at {DEFAULT_GATEWAY_XML}"],
            "warnings": warnings,
        }

    plugin_so = Path(build_dir) / "libact_gateway_processor.so"
    slug = SAFE_SLUG_RE.sub("-", f"{norm['node_name']}-{norm['router_name']}".lower()).strip("-") or "gateway"

    try:
        xml_text = _render_static_gateway_xml(norm, plugin_so)
        ET.fromstring(xml_text)
    except Exception as exc:
        return {"valid": False, "errors": [f"gateway XML render failed: {exc}"], "warnings": warnings}

    if qos_provider_cls is not None:
        env_vars = {
            "WAN_TIMEOUT_SEC": str(norm["wan_timeout_sec"]),
            "WAN_HB_PERIOD_SEC": str(norm["wan_hb_period_sec"]),
            "WAN_RECEIVE_MULTICAST": "0",
        }
        for idx in range(1, 12):
            peer = norm["wan_peers"][idx - 1] if idx - 1 < len(norm["wan_peers"]) else norm["wan_peers"][0]
            env_vars["WAN_PEER_V6" if idx == 1 else f"WAN_PEER_V6_{idx}"] = peer
        with _RENDER_ENV_LOCK:
            old_env = {k: os.environ.get(k) for k in env_vars}
            try:
                os.environ.update(env_vars)
                qos_provider_cls(str(DEFAULT_QOS_XML))
            except Exception as exc:
                return {"valid": False, "errors": [f"QosProvider XML validation failed: {exc}"], "warnings": warnings}
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    env_text = _render_env(norm)
    run_script = _render_run_script(slug)
    return {
        "valid": True,
        "errors": [],
        "warnings": warnings,
        "slug": slug,
        "xml_preview": xml_text,
        "env_preview": env_text,
        "run_script": run_script,
        "launch_command": f"bash {slug}/run.sh",
    }


def export_bundle_tar_gz(draft, *, build_dir=DEFAULT_RS_BUILD, qos_provider_cls=None):
    """Validate draft and package a self-contained runnable .tar.gz bundle."""
    result = validate_draft(draft, build_dir=build_dir, qos_provider_cls=qos_provider_cls)
    if not result["valid"]:
        raise ValueError("; ".join(result["errors"]))

    slug = result["slug"]
    types_path = Path(draft.get("types_uri") or DEFAULT_TYPES_XML)
    plugin_so = Path(build_dir) / "libact_gateway_processor.so"
    portable_xml = result["xml_preview"].replace(str(types_path), f"{slug}.types.xml")
    portable_xml = portable_xml.replace(str(plugin_so), "libact_gateway_processor.so")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def add_bytes(rel_path, data, mode=0o644):
            info = tarfile.TarInfo(name=f"{slug}/{rel_path}")
            info.size = len(data)
            info.mode = mode
            tar.addfile(info, io.BytesIO(data))

        add_bytes(f"{slug}.xml", portable_xml.encode("utf-8"))
        add_bytes(f"{slug}.types.xml", types_path.read_bytes())
        add_bytes("act_qos_profiles.xml", DEFAULT_QOS_XML.read_bytes())
        add_bytes(".env", result["env_preview"].encode("utf-8"))
        add_bytes("run.sh", result["run_script"].encode("utf-8"), mode=0o755)
        readme = (
            f"# {slug} Gateway Bundle\n\n"
            "1. Review or edit `.env` for node/peer/radio variables.\n"
            "2. Ensure `NDDSHOME` and `RTI_LICENSE_FILE` are set.\n"
            f"3. Run: `bash {slug}/run.sh`\n"
        ).encode("utf-8")
        add_bytes("README.md", readme)
    return f"{slug}-bundle.tar.gz", buf.getvalue()
