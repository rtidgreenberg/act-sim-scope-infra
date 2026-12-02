"""C2's committed per-platform report selections and original control-LAN samples."""

import json
import re
import time

from harness_v2.receive_policy import control_report_selected

REPORTS = (
    "PlatformStatus", "PlatformMissionStatus", "PlatformDetailStatus", "PlatformWaypointStatus",
    "PlatformDebugStatus", "PlatformThrusterStatus", "PlatformPowerStatus", "ContactReport",
    "ActRouterDiagnostics", "PlatformData",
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
        if topic == "ActRouterDiagnostics":
            node = sample.get("router", "").partition("/")[0]
            stamp = sample.get("send_timestamp")
        else:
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

    def snapshot(self, run, node, records):
        if (not records or records[-1][1].get("receive_profile") != "PerPlatformMission"
                or "PlatformStatus" not in records[-1][1].get("report_topics", ())
                or "report_overrides" not in records[-1][1]):
            raise RuntimeError("Current C2 report selection audit is unavailable")
        state = records[-1][1]
        known = node in state.get("observed_sources", ())
        mission = node in state["detail_sources"]
        rows = []
        now = time.time_ns()
        for topic in REPORTS + FIXED_TOPICS:
            selected = _selected(state, node, topic)
            sample_available = topic not in ("RouterHealth", "RouterConfig") and (
                topic in FIXED_TOPICS or topic in state["report_topics"])
            if topic in ("RouterHealth", "RouterConfig"):
                reason = "Required WAN housekeeping; original samples are not published on the control LAN"
            elif topic == "PlatformCommandAck":
                reason = "Required acknowledgement; a sample arrives only when the platform acknowledges a command"
            elif topic not in state["report_topics"]:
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
                # Reject queued/replayed data from before the most recent enable,
                # even if a disable/enable occurred entirely between HTTP requests.
                for since, previous in reversed(records):
                    if not _selected(previous, node, topic):
                        break
                    if since <= latest[1]:
                        sample = latest[2]
                        break
            rows.append(dict(name=topic, selected=selected, editable=not reason, reason=reason,
                             sample_available=sample_available, sample=sample,
                             sample_json=json.dumps(sample, indent=2) if sample is not None else None))
        return dict(platform_node=node, mission_state=("Mission" if mission else "Idle") if known else "Unknown",
                    topics=rows)
