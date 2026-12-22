# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Historical, successfully applied platform receive selections for delivery audits."""

from bisect import bisect_right

from example.routing_history import RoutingHistory


def control_report_selected(state, source, topic):
    if "report_topics" in state and topic not in state["report_topics"]:
        return False
    mission = source in state["detail_sources"]
    if topic == "PlatformStatus" or (mission and topic == "PlatformMissionStatus"):
        return True
    return state.get("report_overrides", {}).get(source, {}).get(topic, mission)


class ReceivePolicyHistory:
    def __init__(self, require_snapshots=False):
        self.records = {}
        self.routing = RoutingHistory(require_snapshots)

    def add(self, event):
        run, node = event.get("run_id"), event.get("node")
        timestamp = event.get("sent_at_ns")
        profile = event.get("receive_profile")
        field = "detail_sources" if profile == "PerPlatformMission" else "teams"
        members = event.get(field)
        if (not isinstance(run, str) or not run or not isinstance(node, str) or not node
                or type(timestamp) is not int or timestamp <= 0
                or profile not in ("Init", "ActiveMission", "PerPlatformMission", "dynamic")
                or not isinstance(members, list) or not all(isinstance(item, str) for item in members)):
            raise ValueError(f"invalid receive-policy audit record for {node}")
        state = {"receive_profile": profile, field: tuple(members)}
        if profile == "dynamic":
            state["detail_sources"] = ()
        if profile in ("PerPlatformMission", "dynamic") and "observed_sources" in event:
            observed = event["observed_sources"]
            if (not isinstance(observed, list) or not all(isinstance(item, str) for item in observed)
                    or (profile == "PerPlatformMission" and not set(members).issubset(observed))):
                raise ValueError(f"invalid observed C2 sources for {node}")
            state["observed_sources"] = tuple(observed)
        if profile in ("PerPlatformMission", "dynamic") and ("report_topics" in event or "report_overrides" in event):
            topics, overrides = event.get("report_topics"), event.get("report_overrides")
            if (not isinstance(topics, list) or not all(isinstance(t, str) for t in topics)
                    or not isinstance(overrides, dict)
                    or not all(isinstance(source, str) and isinstance(values, dict)
                               and all(topic in topics and type(enabled) is bool
                                       for topic, enabled in values.items())
                               for source, values in overrides.items())):
                raise ValueError(f"invalid C2 report selection snapshot for {node}")
            state.update(report_topics=tuple(topics),
                         report_overrides={source: dict(values) for source, values in overrides.items()})
        records = self.records.setdefault((run, node), [])
        index = bisect_right([item[0] for item in records], timestamp)
        if index and records[index - 1][0] == timestamp:
            if records[index - 1][1] != state:
                raise ValueError(f"conflicting receive-policy audit records for {node} at {timestamp}")
            return
        records.insert(index, (timestamp, state))

    def has_node(self, run, node):
        return (run, node) in self.records

    def control_expects(self, event, node="Control_20"):
        if event["topic"] not in {"PlatformDetailStatus", "PlatformMissionStatus", "PlatformWaypointStatus",
                                 "PlatformDebugStatus", "PlatformThrusterStatus", "PlatformPowerStatus",
                                 "PlatformData", "ContactReport", "GwDiagnostics"}:
            return True
        records = self.records.get((event.get("run_id"), node), [])
        if not records or records[0][1]["receive_profile"] not in ("PerPlatformMission", "dynamic"):
            return True  # Static and older runs used fixed control interests.
        index = bisect_right([item[0] for item in records], event["sent_at_ns"])
        if not index:
            return False
        state = records[index - 1][1]
        return control_report_selected(state, event["source_node"], event["topic"])

    def state_at(self, run, node, timestamp):
        records = self.records.get((run, node), [])
        if not records or records[0][1]["receive_profile"] != "Init":
            raise ValueError(f"missing initial receive-policy audit record for {node} in run {run}")
        if type(timestamp) is not int or timestamp <= 0:
            raise ValueError(f"missing valid send timestamp for receive-policy audit of {node}")
        index = bisect_right([item[0] for item in records], timestamp)
        # A platform that has not started yet cannot receive navigation.
        return records[index - 1][1] if index else {"receive_profile": "Init", "teams": ()}

    def prune(self, earliest_ns, run):
        self.routing.prune(earliest_ns, run)
        for key, records in list(self.records.items()):
            if key[0] != run:
                del self.records[key]
                continue
            index = bisect_right([item[0] for item in records], earliest_ns)
            # Keep startup evidence and the last selection before the rolling window.
            if index > 2:
                del records[1:index - 1]
