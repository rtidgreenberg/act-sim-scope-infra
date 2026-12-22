# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

import json
import os
import time
from pathlib import Path


def sample_key(event):
    # Native router heartbeat numbers start again at one in a new DDS session.
    # Both ends record the original heartbeat send timestamp, not their local arrival time.
    stamp = event["sent_at_ns"] if event["topic"] == "RouterHealth" else 0
    return event["topic"], event["source_node"], event["sequence"], stamp


class DeliveryAudit:
    def __init__(self, node_name, run_id):
        debug_dir = os.environ.get("NODE_DEBUG_DIR")
        self.path = Path(debug_dir, "events.jsonl") if debug_dir else None
        self.node_name = node_name
        self.run_id = run_id
        self.previous_send = {}
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, event, topic, sample):
        if not self.path:
            return
        record = {
            "event": event,
            "run_id": sample["run_id"],
            "node": self.node_name,
            "topic": topic,
            "source_node": sample["source_node"],
            "sequence": int(sample["audit_sequence"]),
            "sent_at_ns": int(sample["sent_at_ns"]),
            "recorded_at_ns": time.time_ns(),
        }
        if event == "sent":
            # An ACK payload echoes the command timestamp, not the time of this write.
            if topic == "PlatformCommandAck":
                record["sent_at_ns"] = record["recorded_at_ns"]
            key = (record["run_id"], topic, record["source_node"])
            record["previous_sent_at_ns"] = self.previous_send.get(key, 0)
            self.previous_send[key] = record["sent_at_ns"]
        for field in ("source", "destination", "command_id"):
            try:
                record[field] = sample[field]
            except Exception as error:
                if error.__class__.__name__ != "InvalidArgumentError":
                    raise
                pass
        with self.path.open("a", encoding="utf-8") as events:
            events.write(json.dumps(record, sort_keys=True) + "\n")
