#!/usr/bin/env python3
# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Pure-Python mission-state policy and trackers for customer-example orchestrators.

Translates application-owned mission states (e.g. IDLE vs. active mission phases)
into generic GatewayControl RPC payloads (GW_SET_TEAMS, GW_SET_SUBSCRIPTIONS,
GW_SET_SOURCE_SUBSCRIPTIONS, GW_SET_PUBLICATIONS, GW_SET_BANDWIDTH_BPS).
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

import yaml

# GatewayControlOp ordinals (ActTypes.idl declaration order)
GW_SET_TEAMS = 0
GW_SET_SUBSCRIPTIONS = 1
GW_SET_TOPIC_PRIORITY = 2
GW_SET_SOURCE_SUBSCRIPTIONS = 3
GW_GET_AVAILABLE_TOPICS = 4
GW_SET_PUBLICATIONS = 5
GW_SET_BANDWIDTH_BPS = 6
GW_SET_TOPIC_MIN_SEPARATION = 7

DEFAULT_POLICY_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "mission_policy.yaml"
)


@dataclass
class MissionPolicy:
    platform_default_state: str
    platform_states: Dict[str, List[str]]
    control_always_subscribed: List[str]
    control_active_states: Set[str]
    control_terminal_states: Set[str]
    control_active_topics: List[str]

    @classmethod
    def from_yaml(cls, path: Path = DEFAULT_POLICY_PATH) -> "MissionPolicy":
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        plat = raw["platform"]
        ctrl = raw["control"]
        states = {
            str(state): [str(t) for t in cfg.get("subscriptions", [])]
            for state, cfg in plat["states"].items()
        }
        default_state = str(plat.get("default_state", "IDLE"))
        if default_state not in states:
            raise ValueError(f"default_state {default_state!r} not in platform.states")
        return cls(
            platform_default_state=default_state,
            platform_states=states,
            control_always_subscribed=[str(t) for t in ctrl["always_subscribed"]],
            control_active_states={str(s) for s in ctrl["active_states"]},
            control_terminal_states={str(s) for s in ctrl["terminal_states"]},
            control_active_topics=[str(t) for t in ctrl["active_mission_topics"]],
        )


class PlatformMissionTracker:
    """Tracks local platform mission phase & team state and computes desired gateway RPCs."""

    def __init__(self, node: str, policy: MissionPolicy,
                 available_rx_topics: Optional[Sequence[str]] = None):
        self.node = node
        self.policy = policy
        self.available_rx_topics: Optional[Set[str]] = (
            set(available_rx_topics) if available_rx_topics is not None else None
        )
        self.state: str = policy.platform_default_state
        self._last_timestamp: int = 0
        self._last_sequence: int = 0
        self.desired_teams: Optional[List[str]] = None

    def set_available_rx_topics(self, topics: Sequence[str]) -> None:
        self.available_rx_topics = set(topics)

    def observe_team(self, platform_node: str, team_name: str) -> bool:
        if platform_node != self.node:
            return False
        teams = [team_name] if team_name else []
        if teams == self.desired_teams:
            return False
        self.desired_teams = teams
        return True

    def observe_mission_status(self, *, source: str, mission_phase: str,
                               timestamp: int, sequence: int) -> bool:
        if source != self.node:
            return False
        if mission_phase not in self.policy.platform_states:
            return False
        if timestamp <= 0 or sequence <= 0:
            return False
        if (timestamp < self._last_timestamp or
                (timestamp == self._last_timestamp and sequence <= self._last_sequence)):
            return False
        self._last_timestamp = timestamp
        self._last_sequence = sequence
        changed = mission_phase != self.state
        self.state = mission_phase
        return changed

    def desired_subscriptions(self) -> List[str]:
        topics = list(self.policy.platform_states[self.state])
        if self.available_rx_topics is not None:
            topics = [t for t in topics if t in self.available_rx_topics]
        return sorted(set(topics))


@dataclass
class _PeerMissionState:
    run_id: str = ""
    mission_id: str = ""
    phase: str = "IDLE"
    final_mission: str = ""
    final_phase: str = ""
    status_timestamp: int = 0
    status_sequence: int = 0
    active_timestamp: int = 0
    selected: bool = False


class C2MissionTracker:
    """Tracks per-platform mission state on C2 and computes per-source gateway subscriptions."""

    def __init__(self, policy: MissionPolicy,
                 available_rx_topics: Optional[Sequence[str]] = None):
        self.policy = policy
        self.available_rx_topics: Optional[Set[str]] = (
            set(available_rx_topics) if available_rx_topics is not None else None
        )
        self._peers: Dict[str, _PeerMissionState] = {}
        self._overrides: Dict[str, Dict[str, bool]] = {}

    def set_available_rx_topics(self, topics: Sequence[str]) -> None:
        self.available_rx_topics = set(topics)

    def peer_selected(self, source: str) -> Optional[bool]:
        peer = self._peers.get(source)
        return None if peer is None else bool(peer.selected)

    def observe_report(self, *, topic: str, source: str, run_id: str,
                       mission_id: str, mission_phase: str,
                       timestamp: int, sequence: int) -> bool:
        if topic not in ("PlatformStatus", "PlatformMissionStatus"):
            return False
        valid_phases = self.policy.control_active_states | self.policy.control_terminal_states
        if mission_phase not in valid_phases or timestamp <= 0 or not source:
            return False

        peer = self._peers.get(source)
        if peer is None:
            if topic != "PlatformStatus":
                return False
            peer = _PeerMissionState()
            self._peers[source] = peer

        prev_selected = peer.selected
        if topic == "PlatformStatus":
            if (timestamp < peer.status_timestamp or
                    (timestamp == peer.status_timestamp and sequence <= peer.status_sequence)):
                return False
            if peer.run_id != run_id:
                self._overrides.pop(source, None)
                peer = _PeerMissionState(run_id=run_id)
                self._peers[source] = peer
            peer.status_timestamp = timestamp
            peer.status_sequence = sequence
            if mission_phase in self.policy.control_active_states:
                if (peer.mission_id != mission_id or
                        peer.phase not in self.policy.control_active_states):
                    peer.final_mission = ""
                    peer.final_phase = ""
                    peer.active_timestamp = timestamp
                peer.selected = True
            elif (mission_phase != "IDLE" and (peer.selected or bool(mission_id)) and
                  (peer.final_mission != mission_id or peer.final_phase != mission_phase)):
                peer.selected = True
            else:
                peer.selected = False
            peer.mission_id = mission_id
            peer.phase = mission_phase
        else:
            if (peer.run_id != run_id or timestamp < peer.active_timestamp or
                    mission_phase not in self.policy.control_terminal_states):
                return False
            peer.final_mission = mission_id
            peer.final_phase = mission_phase
            if peer.mission_id == mission_id and peer.phase == mission_phase:
                peer.selected = False

        if peer.selected != prev_selected:
            self._overrides.pop(source, None)
            return True
        return False

    def set_override(self, source: str, topic: str, enabled: bool) -> None:
        if topic not in self.policy.control_active_topics:
            raise ValueError(f"topic {topic!r} is not a selectable active-mission topic")
        peer = self._peers.get(source)
        active = peer.selected if peer is not None else False
        if enabled != active:
            self._overrides.setdefault(source, {})[topic] = enabled
        else:
            if source in self._overrides:
                self._overrides[source].pop(topic, None)
                if not self._overrides[source]:
                    self._overrides.pop(source, None)

    def desired_source_subscriptions(self) -> List[Dict[str, object]]:
        """Build the GatewayTopicSubscription list for GW_SET_SUBSCRIPTIONS."""
        result: List[Dict[str, object]] = []
        allowed = self.available_rx_topics

        for topic in self.policy.control_always_subscribed:
            if allowed is not None and topic not in allowed:
                continue
            result.append({
                "topic_name": topic,
                "all_sources": True,
                "source_nodes": [],
            })

        active_sources = {src for src, peer in self._peers.items() if peer.selected}
        for topic in self.policy.control_active_topics:
            if allowed is not None and topic not in allowed:
                continue
            sources = set(active_sources)
            for src, topic_map in self._overrides.items():
                if topic in topic_map:
                    if topic_map[topic]:
                        sources.add(src)
                    else:
                        sources.discard(src)
            if sources:
                result.append({
                    "topic_name": topic,
                    "all_sources": False,
                    "source_nodes": sorted(sources),
                })

        result.sort(key=lambda item: str(item["topic_name"]))
        return result


def subscription_signature(
    subs: Sequence[Dict[str, object]],
) -> Tuple[Tuple[str, bool, Tuple[str, ...]], ...]:
    """Canonical comparable key for a GatewayTopicSubscription sequence."""
    return tuple(sorted(
        (str(item["topic_name"]), bool(item["all_sources"]),
         tuple(sorted(str(s) for s in item.get("source_nodes", []))))
        for item in subs
    ))


class GatewayControlClient:
    """Thin Connext Request-Reply client for the application-agnostic GatewayControl service."""

    def __init__(self, participant, provider, target_node: str, *, timeout_sec: float = 5.0):
        import rti.connextdds as dds
        import rti.rpc as rpc

        self._dds = dds
        self.target_node = target_node
        self.timeout_sec = timeout_sec
        self._req_seq = 0
        self._request_type = provider.type("GatewayControlRequest")
        self._reply_type = provider.type("GatewayControlReply")
        self._requester = rpc.Requester(
            request_type=self._request_type,
            reply_type=self._reply_type,
            participant=participant,
            service_name="GatewayControl",
        )

    def close(self) -> None:
        self._requester.close()

    def _call(self, operation: int, **fields):
        self._req_seq += 1
        req = self._dds.DynamicData(self._request_type)
        req["request_id"] = f"gw-ctrl-{self.target_node}-{self._req_seq}"
        req["target_node"] = self.target_node
        req["operation"] = operation
        for key, value in fields.items():
            req[key] = value
        timeout = self._dds.Duration.from_seconds(self.timeout_sec)
        self._requester.wait_for_service(timeout)
        req_id = self._requester.send_request(req)
        replies = self._requester.receive_replies(timeout, min_count=1, related_request_id=req_id)
        for sample in replies:
            if sample.info.valid:
                return sample.data
        return None

    def get_available_topics(self):
        return self._call(GW_GET_AVAILABLE_TOPICS)

    def set_teams(self, teams: Sequence[str]):
        return self._call(GW_SET_TEAMS, teams=list(teams))

    def set_subscriptions(self, topics: Optional[Sequence[str]] = None, *,
                          source_subscriptions: Optional[Sequence[Dict[str, object]]] = None):
        if source_subscriptions is not None:
            return self._call(GW_SET_SUBSCRIPTIONS, source_subscriptions=list(source_subscriptions))
        return self._call(GW_SET_SUBSCRIPTIONS, topics=list(topics or []))

    def set_source_subscription(self, topic_name: str, source_node: str, enabled: bool):
        return self._call(
            GW_SET_SOURCE_SUBSCRIPTIONS,
            topic_name=topic_name,
            source_node=source_node,
            enabled=bool(enabled),
        )

    def set_publications(self, topics: Sequence[str]):
        return self._call(GW_SET_PUBLICATIONS, topics=list(topics))

    def set_topic_priority(self, topic_name: str, priority: str):
        return self._call(GW_SET_TOPIC_PRIORITY, topic_name=topic_name, priority=priority)

    def set_bandwidth_bps(self, bandwidth_bps: int):
        return self._call(GW_SET_BANDWIDTH_BPS, bandwidth_bps=int(bandwidth_bps))

    def set_topic_min_separation(self, topic_name: str, min_separation_ms: int):
        return self._call(
            GW_SET_TOPIC_MIN_SEPARATION,
            topic_name=topic_name,
            min_separation_ms=int(min_separation_ms),
        )
