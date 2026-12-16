# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""EMANE pathloss and CommEffect impairment controller mixin for DdsBridge."""

import re
import shutil
import subprocess
import time

EMANE_EVENT_GROUP = "224.1.2.8"
EMANE_EVENT_PORT = "45702"
EMANE_PATHLOSS_MAX_DB = 200
EMANE_CONTROLLER_ENABLED = True
EMANE_COMMEFFECT_MAX_LATENCY_MS = 60_000
EMANE_COMMEFFECT_MAX_BANDWIDTH_BPS = 1_000_000_000


class EmaneControllerMixin:
    """Directional EMANE RF-Pipe pathloss and CommEffect event control."""

    @staticmethod
    def _nem_id(node):
        if node == "Control_20":
            return 1
        match = re.fullmatch(r"Platform_(\d+)", str(node))
        if not match:
            raise ValueError(f"invalid node name: {node}")
        platform_id = int(match.group(1))
        if platform_id < 30 or platform_id > 99:
            raise ValueError(f"platform id out of range: {platform_id}")
        return platform_id - 28

    def emane_controller_status(self):
        missing_tools = [tool for tool in ("emaneevent-pathloss", "emaneevent-commeffect")
                         if shutil.which(tool) is None]
        with self.cache_lock:
            observed = self._aggregate_emane_locked()
        return {
            "available": EMANE_CONTROLLER_ENABLED and not missing_tools,
            "unavailable_reason": (None if not missing_tools
                                   else f"missing EMANE tools: {', '.join(missing_tools)}"),
            "event_group": EMANE_EVENT_GROUP,
            "event_port": int(EMANE_EVENT_PORT),
            "impairments": list(self.emane_impairments.values()),
            "observed_network": observed,
        }

    def _observed_emane_nodes(self):
        nodes = set()
        with self.cache_lock:
            observed = dict(self.latest_emane_aggregate) if self.latest_emane_aggregate else {}
            nodes.update(observed.get("contributors", []))
            for sample in self.cache.values():
                if sample.get("observer_node"):
                    nodes.add(sample["observer_node"])
                for peer in sample.get("peers", []):
                    router = peer.get("health", {}).get("router", "")
                    if router:
                        nodes.add(router.split("/")[0])
        return nodes

    def _emane_pairs(self, source, destination, direction):
        if direction not in {"forward", "reverse", "bidirectional"}:
            raise ValueError("direction must be forward, reverse, or bidirectional")
        if source == destination:
            raise ValueError("source and destination must differ")
        observed_nodes = self._observed_emane_nodes()
        if observed_nodes:
            for endpoint in (source, destination):
                if endpoint not in observed_nodes:
                    raise ValueError(f"unknown EMANE node: {endpoint}")
        source_nem = self._nem_id(source)
        destination_nem = self._nem_id(destination)
        pairs = []
        if direction in {"forward", "bidirectional"}:
            pairs.append((source_nem, destination_nem))
        if direction in {"reverse", "bidirectional"}:
            pairs.append((destination_nem, source_nem))
        return pairs

    def _emane_node_pairs(self, source, destination, direction):
        pairs = []
        if direction in {"forward", "bidirectional"}:
            pairs.append((source, destination))
        if direction in {"reverse", "bidirectional"}:
            pairs.append((destination, source))
        return pairs

    def _known_emane_nems(self, source, destination):
        nodes = {source, destination}
        with self.cache_lock:
            observed = dict(self.latest_emane_aggregate) if self.latest_emane_aggregate else {}
            nodes.update(observed.get("contributors", []))
            for sample in self.cache.values():
                if sample.get("observer_node"):
                    nodes.add(sample["observer_node"])
                for peer in sample.get("peers", []):
                    router = peer.get("health", {}).get("router", "")
                    if router:
                        nodes.add(router.split("/")[0])
        nems = set()
        for node in nodes:
            try:
                nems.add(self._nem_id(node))
            except ValueError:
                continue
        return sorted(nems)

    def _run_emane_event(self, executable_name, args):
        executable = shutil.which(executable_name)
        if executable is None:
            raise RuntimeError(f"{executable_name} is unavailable in this dashboard container")
        result = subprocess.run(
            [executable, "-i", "eth0", "-g", EMANE_EVENT_GROUP,
             "-p", str(EMANE_EVENT_PORT), *args],
            check=False, capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise RuntimeError(f"{executable_name} event failed: {detail or result.returncode}")

    def set_emane_impairment(self, source, destination, direction, kind, values):
        if not EMANE_CONTROLLER_ENABLED:
            raise RuntimeError("EMANE impairment commands are disabled")
        if kind not in {"pathloss", "commeffect"}:
            raise ValueError("kind must be pathloss or commeffect")
        pairs = self._emane_pairs(source, destination, direction)
        node_pairs = self._emane_node_pairs(source, destination, direction)
        if kind == "pathloss":
            return self._set_emane_pathloss(source, destination, direction, pairs, node_pairs, values)
        return self._set_emane_commeffect(source, destination, direction, pairs, node_pairs, values)

    def reset_all_emane_impairments(self):
        with self.cache_lock:
            impairments = list(self.emane_impairments.values())
        for impairment in impairments:
            values = {
                "pathloss_db": 0,
                "latency_ms": 0,
                "jitter_ms": 0,
                "unicast_bps": 0,
                "broadcast_bps": 0,
                "loss_percent": 0,
                "duplicate_percent": 0,
            }
            self.set_emane_impairment(
                impairment["source"], impairment["destination"], "forward",
                impairment.get("kind", "pathloss"), values)
        return self.emane_controller_status()

    def _set_emane_pathloss(self, source, destination, direction, pairs, node_pairs, values):
        pathloss_db = float(values.get("pathloss_db", 0))
        if pathloss_db < 0 or pathloss_db > EMANE_PATHLOSS_MAX_DB:
            raise ValueError(f"pathloss_db must be between 0 and {EMANE_PATHLOSS_MAX_DB}")
        for transmitter_nem, receiver_nem in pairs:
            self._run_emane_event("emaneevent-pathloss",
                                  [str(transmitter_nem), str(pathloss_db),
                                   "-t", str(receiver_nem), "-r", str(transmitter_nem)])
        updated_at = int(time.time() * 1000)
        with self.cache_lock:
            for transmitter_node, receiver_node in node_pairs:
                key = f"pathloss:{transmitter_node}->{receiver_node}"
                if pathloss_db == 0:
                    self.emane_impairments.pop(key, None)
                else:
                    self.emane_impairments[key] = {
                        "kind": "pathloss", "source": transmitter_node, "destination": receiver_node,
                        "direction": "forward", "pathloss_db": pathloss_db, "updated_at": updated_at,
                    }
        return self.emane_controller_status()

    @staticmethod
    def _commeffect_args(latency_ms, jitter_ms, loss_percent, duplicate_percent,
                         unicast_bps, broadcast_bps):
        return [
            f"latency={latency_ms / 1000.0}", f"jitter={jitter_ms / 1000.0}",
            f"loss={loss_percent}", f"duplicate={duplicate_percent}",
            f"unicast={unicast_bps}", f"broadcast={broadcast_bps}",
        ]

    def _set_emane_commeffect(self, source, destination, direction, pairs, node_pairs, values):
        latency_ms = float(values.get("latency_ms", 0))
        jitter_ms = float(values.get("jitter_ms", 0))
        loss_percent = float(values.get("loss_percent", 0))
        duplicate_percent = float(values.get("duplicate_percent", 0))
        unicast_bps = int(values.get("unicast_bps", 0))
        broadcast_bps = int(values.get("broadcast_bps", 0))
        if latency_ms < 0 or latency_ms > EMANE_COMMEFFECT_MAX_LATENCY_MS:
            raise ValueError(f"latency_ms must be between 0 and {EMANE_COMMEFFECT_MAX_LATENCY_MS}")
        if jitter_ms < 0 or jitter_ms > EMANE_COMMEFFECT_MAX_LATENCY_MS:
            raise ValueError(f"jitter_ms must be between 0 and {EMANE_COMMEFFECT_MAX_LATENCY_MS}")
        for name, value in (("loss_percent", loss_percent), ("duplicate_percent", duplicate_percent)):
            if value < 0 or value > 100:
                raise ValueError(f"{name} must be between 0 and 100")
        for name, value in (("unicast_bps", unicast_bps), ("broadcast_bps", broadcast_bps)):
            if value < 0 or value > EMANE_COMMEFFECT_MAX_BANDWIDTH_BPS:
                raise ValueError(f"{name} must be between 0 and {EMANE_COMMEFFECT_MAX_BANDWIDTH_BPS}")
        effects = self._commeffect_args(
            latency_ms, jitter_ms, loss_percent, duplicate_percent, unicast_bps, broadcast_bps)
        reset_effects = ["latency=0", "jitter=0", "loss=0", "duplicate=0", "unicast=0", "broadcast=0"]
        known_nems = self._known_emane_nems(source, destination)
        affected_receivers = {receiver_nem for _, receiver_nem in pairs}
        active = any((latency_ms, jitter_ms, loss_percent, duplicate_percent, unicast_bps, broadcast_bps))
        # Preserve existing active CommEffect profiles on affected receivers instead of wiping them
        # when seeding zero-effect defaults for unimpaired transmitters.
        active_overlay = {}
        with self.cache_lock:
            existing = list(self.emane_impairments.values())
        for record in existing:
            if record.get("kind") != "commeffect":
                continue
            try:
                tx_nem = self._nem_id(record["source"])
                rx_nem = self._nem_id(record["destination"])
            except (KeyError, ValueError):
                continue
            if rx_nem in affected_receivers:
                active_overlay[(tx_nem, rx_nem)] = self._commeffect_args(
                    float(record.get("latency_ms", 0)),
                    float(record.get("jitter_ms", 0)),
                    float(record.get("loss_percent", 0)),
                    float(record.get("duplicate_percent", 0)),
                    int(record.get("unicast_bps", 0)),
                    int(record.get("broadcast_bps", 0)),
                )
        for pair in pairs:
            if active:
                active_overlay[pair] = effects
            else:
                active_overlay.pop(pair, None)
        for receiver_nem in sorted(affected_receivers):
            tx_nems = sorted(set(known_nems) | {tx for tx, rx in active_overlay if rx == receiver_nem})
            unimpaired = [tx for tx in tx_nems if tx != receiver_nem and (tx, receiver_nem) not in active_overlay]
            impaired = [tx for tx in tx_nems if tx != receiver_nem and (tx, receiver_nem) in active_overlay]
            for transmitter_nem in unimpaired:
                self._run_emane_event("emaneevent-commeffect",
                                      [str(transmitter_nem), *reset_effects,
                                       "-t", str(receiver_nem)])
            for transmitter_nem in impaired:
                overlay = active_overlay[(transmitter_nem, receiver_nem)]
                self._run_emane_event("emaneevent-commeffect",
                                      [str(transmitter_nem), *overlay,
                                       "-t", str(receiver_nem), "-r", str(transmitter_nem)])
        updated_at = int(time.time() * 1000)
        with self.cache_lock:
            for transmitter_node, receiver_node in node_pairs:
                key = f"commeffect:{transmitter_node}->{receiver_node}"
                if not active:
                    self.emane_impairments.pop(key, None)
                else:
                    self.emane_impairments[key] = {
                        "kind": "commeffect", "source": transmitter_node, "destination": receiver_node,
                        "direction": "forward", "latency_ms": latency_ms, "jitter_ms": jitter_ms,
                        "loss_percent": loss_percent, "duplicate_percent": duplicate_percent,
                        "unicast_bps": unicast_bps, "broadcast_bps": broadcast_bps,
                        "updated_at": updated_at,
                    }
        return self.emane_controller_status()
