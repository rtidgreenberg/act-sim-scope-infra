# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Evaluate application paths from time-ordered, router-independent observations."""

from bisect import bisect_left


MAX_GAP_NS = 1_500_000_000


def _audience(rule, node, aliases, event, sending):
    tags = set()
    for selector in rule["audience"]:
        if selector in ("global", "control"):
            tags.add(("flag", selector))
        elif selector == "addressed" and sending:
            if "destination" not in event:
                raise ValueError(f"missing destination evidence for {event['topic']}")
            if event["destination"]:
                tags.add(("id", event["destination"]))
        elif selector in ("teams", "addressed"):
            tags.add(("id", node))
            tags.update(("id", alias) for alias in aliases)
        elif selector.startswith("exact:") and selector[6:]:
            tags.add(("id", selector[6:]))
        elif selector != "none":
            raise ValueError(f"unknown audience selector: {selector}")
    return tags


class RoutingHistory:
    def __init__(self, required=False):
        self.required = required
        self.records = {}

    @property
    def enabled(self):
        return self.required or bool(self.records)

    def add(self, event):
        run, node, stamp = event["run_id"], event["node"], event["sent_at_ns"]
        if not isinstance(run, str) or not run or not isinstance(node, str) or not node \
                or type(stamp) is not int or stamp <= 0:
            raise ValueError("invalid routing snapshot identity or time")
        state = event["routing"]
        def names(values):
            return isinstance(values, list) and all(isinstance(v, str) and v for v in values)

        if not isinstance(state, dict) or type(state.get("revision")) is not int \
                or not state.get("observer") or not names(state.get("aliases")):
            raise ValueError(f"incomplete routing snapshot for {node}")
        for direction in ("tx", "rx"):
            if not isinstance(state.get(direction), dict):
                raise ValueError(f"missing {direction} rules for {node}")
            for topic, rule in state[direction].items():
                if (not isinstance(rule, dict) or type(rule.get("enabled")) is not bool
                        or not rule.get("channel") or not names(rule.get("audience"))
                        or not rule["audience"] or type(rule.get("matched")) is not bool
                        or (direction == "tx" and type(rule.get("min_separation_ms")) is not int)
                        or (direction == "rx" and ("sources" not in rule or
                            (rule["sources"] is not None and not names(rule["sources"]))))):
                    raise ValueError(f"invalid {direction} rule for {node}/{topic}")
        records = self.records.setdefault((run, node), [])
        index = bisect_left(records, (stamp,))
        if index < len(records) and records[index][0] == stamp:
            if records[index][1] != state:
                raise ValueError(f"conflicting routing snapshots for {node} at {stamp}")
            return
        records.insert(index, (stamp, state))

    def prune(self, earliest_ns, run):
        for key, records in list(self.records.items()):
            if key[0] != run:
                del self.records[key]
            else:
                del records[:max(0, bisect_left(records, (earliest_ns,)) - 1)]

    def _at(self, event, node):
        records = self.records.get((event["run_id"], node), ())
        when = event.get("sent_at_ns")
        if type(when) is not int or when <= 0:
            raise ValueError(f"missing send timestamp for {node}")
        index = bisect_left(records, (when,))
        if not index or index == len(records):
            raise ValueError(f"no bracketing routing snapshots for {node}")
        start, before = records[index - 1]
        end, after = records[index]
        if end - start > MAX_GAP_NS or before != after:
            raise ValueError(f"routing transition or observation gap for {node}")
        return before

    def recipients(self, event, nodes):
        source, topic = event["source_node"], event["topic"]
        if source not in nodes or len(nodes) < 2:
            raise ValueError(f"incomplete run roster for {source}")
        sender = self._at(event, source)
        tx = sender["tx"].get(topic)
        if not tx or not tx["enabled"]:
            return []
        separation = tx["min_separation_ms"] * 1_000_000
        if separation:
            previous = event.get("previous_sent_at_ns")
            if (type(previous) is not int or previous < 0 or separation < 0
                    or (previous and event["sent_at_ns"] - previous < separation)):
                raise ValueError(f"possible rate filtering: {source}/{topic}")
        audience = _audience(tx, source, sender["aliases"], event, True)
        result = []
        for node in nodes:
            if node == source:
                continue
            receiver = self._at(event, node)
            rx = receiver["rx"].get(topic)
            if not rx or not rx["enabled"] or rx["channel"] != tx["channel"]:
                continue
            if rx["sources"] is not None and source not in rx["sources"]:
                continue
            if audience & _audience(rx, node, receiver["aliases"], event, False):
                result.append(node)
        return result
