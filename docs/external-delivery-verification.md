# WAN delivery monitoring and end-to-end testing

The Delivery tab and default `GET /api/delivery_stats` measure complete
RTPS samples from source WAN egress to destination WAN ingress. The
[wire monitor](../gui/mesh_dashboard/server/wire_delivery.py) matches
observations within a run by domain, writer GUID, sequence number and
source/destination IP pair. It deduplicates retransmissions. LAN rate
filtering happens before this measurement starts. Destination application
consumption is outside its scope.

## Separate end-to-end test

`run_mesh.sh audit --emane` and `GET /api/delivery_stats?scope=application`
check application sends and receipts. Their verdicts do not feed the WAN
monitor. The remainder of this document describes this test.

Decision, 2026-12-18: the gateway is the system under test. It must not read
experiment IDs, write test logs, or inspect application audit fields. The
verification engine must not need WAN frames, DDS writer identities, SQL
filter expressions or gateway internals.

## Evidence and ownership

1. The application logs a successful send or actual receipt using the existing
   run, topic, source and sequence key. An observer receiving a DDS sample is
   not evidence of application receipt. Packet delivery remains a separate
   measurement.
2. The container harness reuses its LAN journal subscriber. An ACT adapter
   reads `GwStatus` for its own node only, normalizes each observation into
   a timestamped `routing_snapshot` in the node's `events.jsonl`, and leaves
   the raw journal intact. No additional participant or WAN message is needed.
   Another router can supply the same records without changing the evaluator.
3. The dashboard and offline report use the same send-time lookup. The
   scenario is an independent check on required paths, not a copy of the
   gateway's status. A disabled required direct command path must not turn
   a missing delivery into a pass. Dynamic membership inferred solely from
   status cannot prove that an operator's assignment was correct.

## Snapshot contract

Record run, node, observation time (Unix ns), revision, additional addresses,
and per-topic outgoing and incoming rules. Each rule includes enabled state,
channel, LAN match evidence and audience. Outgoing rules include minimum
separation; incoming rules include an optional source allow-list (an empty
list allows nobody). A node always has its direct address. Preserve distinct
global and control flags, exact IDs, and sender/receiver team selectors.
An addressed publication contributes the application's destination; an
addressed subscription accepts the direct ID and aliases. Match any common
flag or ID, require the same channel, exclude self, and enforce source and
topic gates. Never use peer liveness to excuse a missing delivery.

Example: Control sends Mission to TEAM_A. Only nodes listening to TEAM_A
with an enabled matching subscription accepting Control are intended.
A receipt by a different node is unexpected, not a delivery credit.

## Time and limitations

Use status observations bracketing a send on each LAN, on the common
simulation clock. Require stable configuration and revision and a gap no
larger than three nominal 500 ms status periods. Missing startup evidence,
stale observations, changes, restarts and unresolved rate filtering are
indeterminate, not losses. A live send can await the next snapshot. This
is sampled intent, not an atomic distributed change log. The harness must
keep observing through the end of the measurement window.

The simulator logs the preceding successful send time per source/topic
(zero for its first send). With a minimum separation, sends at or beyond
the interval are eligible by application time. Closer sends or missing
timing evidence are indeterminate. This is conservative across multiple
instances and does not reconstruct the middleware's actual admission time.
ACKs use the local write observation, not the command timestamp they echo.
The running baseline audit fixes a cutoff and waits for bracketing status.
Use `GET /api/delivery_stats?scope=application` for the rolling window;
the default API still reports wire observations.

### PlatformStatus downsampling example

The default example sends `PlatformStatus` at 2 Hz on each platform LAN
and caps forwarding at 1 Hz per instance. A 500 ms send interval is
shorter than the 1000 ms reader separation. The application audit marks
those sends indeterminate because it cannot observe which individual
samples passed the reader filter. The capped run can therefore return
an inconclusive verdict even when the wire delivery view is healthy.
Do not infer eligibility from odd or even sequence numbers or report
indeterminate samples as losses.

Check the send cadence, the gateway's PlatformStatus TX count and
Control's distinct receipts over a stable interval to demonstrate
downsampling. For a separate sequence-by-sequence check, launch a
fresh test mesh with `PERIODIC_MIN_SEPARATION_MS=0`. This removes the
default cap on **all** periodic topics and changes the WAN workload.
Keep the two results separate.

Local and peer heartbeat summaries are sampled diagnostics. Deduplicate by
origin/session/sequence; a skipped summary is not proof of packet loss.
Keep operational health/config sequence and timestamp validation. Leave
schema 5 intact with empty application audit header values; deleting wire
members would require a separate coordinated migration.

Legacy runs retain their existing policy records. Qualify the adapter with
real status samples, replay team/filter transitions and gaps, and compare
application receipts independently of status. Full fleet equivalence and
a second router adapter are separate qualification gates.
