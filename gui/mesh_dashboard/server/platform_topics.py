# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""C2's committed per-platform report selections and original control-LAN samples."""

import json
import re
import time

from example.receive_policy import control_report_selected

REPORTS = (
    "PlatformStatus", "PlatformMissionStatus", "PlatformDetailStatus", "PlatformWaypointStatus",
    "PlatformDebugStatus", "PlatformThrusterStatus", "PlatformPowerStatus", "ContactReport",
    "PlatformData",
)
FIXED_TOPICS = ("PlatformCommandAck", "RouterHealth", "RouterConfig")
PLATFORM_NODE = re.compile(r"Platform_[3-9][0-9]")
FRESH_NS = 12_000_000_000


def _selected(state, node, topic):
    if "report_topics" not in state:
        return False
    if topic in FIXED_TOPICS:
        return True
    return control_report_selected(state, node, topic)


class ReportSamples:
    def __init__(self):
        self.latest = {}

    def record(self, run, topic, sample):
        # The WAN decoder restores the originating platform in this LAN key.
        node = sample.get("source") if topic == "ContactReport" else sample.get("source_node")
        stamp = sample.get("sent_at_ns")
        if sample.get("run_id") != run:
            return
        if (not run or topic not in REPORTS + FIXED_TOPICS
                or not isinstance(node, str) or not PLATFORM_NODE.fullmatch(node)
                or type(stamp) is not int or not 0 <= time.time_ns() - stamp <= FRESH_NS):
            return
        key = (node, topic)
        previous = self.latest.get(key)
        if not previous or previous[0] != run or previous[1] <= stamp:
            self.latest[key] = (run, stamp, sample)

    def snapshot(self, run, node, records, *, gateway_topics=None, mission_active=None,
                 known_platform=False):
        rx_by_topic = None
        if gateway_topics is not None:
            rx_by_topic = {
                t["topic_name"]: t
                for t in gateway_topics
                if t.get("direction") == "rx"
            }
        has_audit = bool(
            records
            and records[-1][1].get("receive_profile") in ("PerPlatformMission", "dynamic")
            and "PlatformStatus" in records[-1][1].get("report_topics", ())
            and "report_overrides" in records[-1][1]
        )
        if rx_by_topic is None and not has_audit:
            raise RuntimeError("Current C2 report selection audit is unavailable")
        state = records[-1][1] if has_audit else {
            "receive_profile": "dynamic",
            "detail_sources": (),
            "observed_sources": (node,) if known_platform else (),
            "report_topics": tuple(rx_by_topic.keys()) if rx_by_topic else (),
            "report_overrides": {},
        }
        known = known_platform or (node in state.get("observed_sources", ()))
        mission = (
            bool(mission_active) if mission_active is not None
            else (node in state.get("detail_sources", ()))
        )
        available_routes = set(rx_by_topic.keys()) if rx_by_topic is not None else set(state["report_topics"])
        rows = []
        now = time.time_ns()
        ordered_topics = list(REPORTS + FIXED_TOPICS)
        if rx_by_topic is not None:
            for extra in sorted(rx_by_topic.keys()):
                if extra not in ordered_topics:
                    ordered_topics.append(extra)
        for topic in ordered_topics:
            gw_info = rx_by_topic.get(topic) if rx_by_topic is not None else None
            if gw_info is not None:
                selected = bool(gw_info.get("enabled")) and (
                    bool(gw_info.get("all_sources"))
                    or node in (gw_info.get("source_nodes") or [])
                )
            elif topic in ("RouterHealth", "RouterConfig"):
                selected = True
            else:
                selected = _selected(state, node, topic)
            sample_available = topic not in ("RouterHealth", "RouterConfig") and (
                topic in FIXED_TOPICS or topic in available_routes)
            if topic in ("RouterHealth", "RouterConfig"):
                reason = "Required WAN housekeeping; original samples are not published on the control LAN"
            elif topic == "PlatformCommandAck":
                reason = "Required acknowledgement; a sample arrives only when the platform acknowledges a command"
            elif topic not in available_routes:
                reason = "No enabled report route to C2"
            elif topic == "PlatformStatus":
                reason = "Required to track platform mission state"
            elif mission and topic == "PlatformMissionStatus":
                reason = "Required until the final mission report"
            elif not known:
                reason = "C2 has not confirmed a platform status in this run"
            else:
                reason = ""
            sample = None
            latest = self.latest.get((node, topic))
            if selected and latest and latest[0] == run and 0 <= now - latest[1] <= FRESH_NS:
                if has_audit:
                    # Reject queued/replayed data from before the most recent enable,
                    # even if a disable/enable occurred entirely between HTTP requests.
                    for since, previous in reversed(records):
                        if not _selected(previous, node, topic):
                            break
                        if since <= latest[1]:
                            sample = latest[2]
                            break
                else:
                    sample = latest[2]
            row = dict(name=topic, selected=selected, editable=not reason, reason=reason,
                       sample_available=sample_available, sample=sample,
                       sample_json=json.dumps(sample, indent=2) if sample is not None else None)
            if gw_info is not None:
                row["wan_channel"] = gw_info.get("wan_channel", "")
                row["audience_scope"] = gw_info.get("audience_scope", "")
                row["lan_matched"] = bool(gw_info.get("lan_matched"))
            rows.append(row)
        return dict(platform_node=node, mission_state=("Mission" if mission else "Idle") if known else "Unknown",
                    topics=rows)
