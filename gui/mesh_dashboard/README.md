# gui/mesh_dashboard — Phase 16 v1: mesh node graph

**Link detail** names the measuring router and separates its writer (outbound)
and reader (inbound) counters from round-trip measurements. Each topic row
also names that endpoint and shows the direction of data flow.
In **Link detail → Full protocol statistics**, expand a topic's reader or writer
to see its native matched-endpoint snapshot. Native totals, change values,
sequence numbers and gauges are shown as reported, not summed across topics.
These snapshots are published on the observer's LAN at the normal link-stat rate.

Use the **Columns: Left / Right** buttons above **Per-topic link counters**
to see columns beyond the panel width. **Reader lost (all senders)**
shows Connext's cumulative sample-loss count since the named observer's reader
was created. A shared reader reports the same total on each matching peer row:
do not sum those values or attribute them to the selected sender. Writer rows
and older telemetry show a dash. This counter does not affect link color.
Link colors use the highest severity observed in either direction:

- **Red:** a fresh direct or relayed report explicitly says `PRESENCE_DEAD`.
  Relayed evidence ages from the reporting router's heartbeat, not the last
  receive from the timed-out peer. An omitted peer is not a timeout.
- **Orange:** at least one reliable sample is missing or recovered on the wire,
  or a fresh native interval reports a reliable-match rejection, NACK,
  retransmission, or uncommitted backlog. Match reliability comes from the
  subscribing endpoint's QoS, not the topic name.
- **Yellow:** at least one sample is missing on the wire, or a fresh native
  interval reports a dropped fragment or rejected sample.

Wire counts require complete capture coverage for that flow and use the rolling
30-second window, refreshed even if no more packets arrive. With no warning, fresh receives are green; stale or quiet
telemetry alone is gray, not evidence that the peer timed out.
For each matched writer, the reader reports RTPS fragments received, fragments
dropped by the reader, and fragment repair requests (NACK_FRAG) sent during
the reporting interval. Receiving fragments is normal. None is a count of
lost application samples, and zero does not rule out best-effort packet loss.
Rebuild routers and deploy matching generated types and configurations together.

### Observed WAN filters

Select a router (including the local observer) and expand **Observed WAN filters**.
Entries are grouped by physical WAN topic (Event/Status, or Event/State/Telemetry
in three-topic mode) and short remote reader system name. Cards show
named `original_topic` selectors labeled **Topic filters** and distinct parameter
values labeled **Audience filters**;
expand **View SQL filter** for the full router identity, line-broken SQL
and indexed parameters.
Topic chips identify equality selectors, not a separate authorization/delivery
summary; the SQL remains authoritative. Full names are also available on hover.
Reader expansion is retained across telemetry refreshes. Team reassignment updates these after
discovery propagation, not merely when the local assignment command is accepted.
Unfiltered readers, unidentified readers, polling failures, truncation, and missing
telemetry are distinguished. Filter details arrive reliably in the `RouterConfig`
branch of the existing Event topic on changes and a 30-second full refresh.
WAN health never carries them; the receiving router embeds the last matching-session
config in its LAN mesh view. An empty config list clears it, and a new session cannot inherit
the old snapshot. Report age uses the receiving router's monotonic snapshot age,
bridge-cache age and browser elapsed time, not the latest heartbeat age. After
35 seconds it is labeled stale. Older routers without snapshot ages retain their
eight-second health-age fallback. This does not prove that the writer is actively
executing the filter. Deploy the changed IDL/XML and router together before
expecting the bandwidth reduction; a browser refresh alone is insufficient.
Event durability remains VOLATILE: new/returning readers recover from a subsequent
full snapshot, not historical replay. Reliability does not imply operator acceptance.

Two-topic WAN filters select the original LAN topic name rather than numeric union
discriminators. The codec sets both from the same catalog and rejects inconsistent
received frames. Team membership changes update receive filters and outgoing
audience metadata, not WAN participant/endpoint partitions. The **reported team
names** row is telemetry, not proof of live DDS partition QoS; legacy mode still
uses its existing partition routing.

Three-topic mode retains those logical audience rules but puts ContactReport on
State. The Config tab resolves all three profiles separately, and Delivery
shows the actual contact writer KEEP_LAST(1)/reader KEEP_ALL policy. RouterHealth
shares Telemetry; infrastructure bandwidth includes all shared WAN topics and
is not a separate health measurement or RF-airtime estimate.

WAN schema version 3 uses a shared `audience.destination_ids` list for individual
and team targets across the shared topics, capped at 16 exact IDs. Topic and audience
filters remain separately labeled; expanded SQL shows the actual indexed-list
predicates. Team-addressed ControlCommand and PlatformStatusMode delivery is
supported; the dashboard's mission workflow retains its per-platform command/ACK
tracking. Global/control broadcasts remain separate, additive audience flags.

Live browser dashboard: one node per router (`"<node>/<router>"`), edges colored by presence
(green=ALIVE, amber=STALE, red=DEAD). Design:
[docs/cpp_router/gui-visualization.md](../../docs/cpp_router/gui-visualization.md). Plan:
[docs/cpp_router/implementation-plan.md#phase-16](../../docs/cpp_router/implementation-plan.md#phase-16-mesh-gui-v1--node-graph-over-web-integration-service).

**LAN-side, not WAN (scope correction, 2026-07-21).** WIS subscribes to `ActRouterMeshStatus`
on the C2/control node's admin LAN participant (`control_lan`, domain `20`), not
`RouterHealth` on the WAN. Two reasons this replaced the original WAN-based plan:

1. User direction — the LAN "full resolution" topic, not the WAN presence heartbeat.
2. Independently confirmed while building the WAN version first: `control_wan`/`platform_wan`
   use QoS profiles with an explicit unicast `initial_peers` list and multicast receive
   disabled — an arbitrary external subscriber like WIS isn't in that peer list and can't
   passively discover WAN participants the way the original doc assumed. The LAN admin
   participant has no such restriction, and `ActRouterMeshStatus` is a strictly richer
   dataset anyway: each peer entry is that peer's **complete** last `RouterHealth` summary
   (not the WAN topic's trimmed `peers_seen` refs) — literally "full resolution."

**Trade-off accepted:** `control_lan` is node-local, so this instance sees the mesh only from
the C2/control node's own point of view. That node's `ActRouterMeshStatus` already aggregates
every peer it knows about (D75/D76 presence design), and each peer's embedded heartbeat
carries *its own* `peers_seen` roster too — so the page reconstructs the fuller multi-hop
graph, not just a star centered on the observer — but it's still one vantage point, not a
run-anywhere WAN-wide view.

v1 is presence-only — no link-quality edge coloring. That's Option C, tracked separately
(direction set, not implemented — see the design doc).

**Data bridge replaced 2026-07-29: `server/mesh_bridge.py`, not RTI Web Integration
Service (WIS).** WIS itself is no longer used by this dashboard. Three real, reproduced
WIS problems motivated the replacement (the XML config-parser `base_type` collision, the
"REST seed silently returns `[]`" black-box bug documented further down in this file, and
a PUT/POST write-verb inconsistency) — see
[docs/cpp_router/mesh-dashboard-bridge-implementation-plan.md](../../docs/cpp_router/mesh-dashboard-bridge-implementation-plan.md)
for the full rationale and design. The sections below describing WIS's protocol and the
bugs found against it are kept as historical record (they're real, reproduced findings),
but are no longer how this dashboard actually runs — see "How it works" and "Running it
against a real mesh" for the current mechanism.

## Traffic layers and compact router diagnostics

Mission waypoint dots are 6 pixels across plus a thin outline, with 9-pixel labels,
independent of map zoom. An invisible 20-pixel drag target keeps the smaller markers easy to
move or right-click.

Selected mission boats have a white outer ring with a dark outline and a heavier
white hull outline. Team colors and stale/offline colors remain unchanged; the
selection ring follows both map and fleet-list selection, including multi-select.

### Config tab

In the gateway builder, the orange top border marks High channels and the
light blue border marks Low channels. The channel names also show priority.
The reference tables below the builder are read-only.

**Config** provides human-readable tables for the supplied router configuration:
WAN contract, configuration fingerprint, presence deadlines and the final
last-Status/Telemetry-to-DEAD policy, resolved shared-topic writer and reader QoS, participant domains,
transports and discovery leases, and initial per-side route enablement. Mission
freshness, acknowledgement timeout, plan lifetime, delivery grace periods and
dashboard polling are listed separately to avoid confusing them with presence.
The system timeout defaults to 300 seconds from the last received Status.
Reliable heartbeat period and derived retry count are also shown. Changing
`WAN_TIMEOUT_SEC` or `WAN_HB_PERIOD_SEC` requires a coordinated restart, not a
Config-tab refresh. The new policy is not automatically deployed to an already
running mesh.

`GET /api/system_config` returns an allowlisted snapshot loaded from
`--router-config` and its inherited QoS profiles at dashboard startup. Refresh
view re-fetches that snapshot; it neither reloads nor changes router settings.
There is no write API. The page labels launch-time templates and configured
values rather than claiming fleet-wide runtime introspection. Compiled router
timers absent from the configuration/telemetry (heartbeat publication cadence
and dead-peer roster retention) explicitly show **Not reported**, not guessed
defaults. Missing configuration and request errors are visible in the tab.
**Network conditions** stays visible on Graph, Mission, and Delivery, with a
**Radio config** popup showing the read-only EMANE runtime radio parameters.
On Graph, the same toolbar includes the health legend and team filters, while
the chart selector stays docked at the bottom of the graph (defaulting to WAN
Traffic).
The solid and dashed lines beside Direct and Relayed are the link-style key.
Select an edge, a single boat (boat to control), or a Delivery link. Expand
**Adjust**, check direction, choose a preset, then **Apply changes**. Presets
only prepare edits. Applying replaces that direction's CommEffect profile;
zero unicast kbps means unlimited. Restore individual profiles from the list
or use **Restore all links** to clear the entire experiment, including pathloss.

Compare configured loss with observed graph health, Mission position age and
WAN delivery, not application delivery. On the Delivery link chart, amber
and green markers indicate changes and restorations observed by this browser.
Legend arrows compare the last reading before the latest change with the latest
available reading. Rolling windows can include traffic from both conditions.

For a multi-platform walkthrough, start with the direct peer count in the
header. In Delivery, **By Channel** starts with High_Periodic and puts the
selected direction first when present. Compare its WAN receipt with other
directions, then switch to **By Link** for recovery counts. Enable **Show
idle channels** to see inactive channels. Selecting boats in Mission enables
**Mission selection** in Delivery, limiting links to those boats; clear it to
compare the entire fleet. Mission counts current positions
separately from router presence: a reachable router may have no position data.
EMANE CommEffect models link effects such as loss and delay, not the source of interference.

### WAN Wire Delivery

Delivery measures **source WAN interface TX to destination WAN interface RX**,
not LAN publication, DDS reader acceptance, or application consumption. Each node's
traffic monitor writes `wan_events.jsonl` by parsing raw RTPS in domain 200.
The EMANE launcher supplies `WAN_DELIVERY_NODES` with the actual node/IP map;
host-only captures without a distinct per-node WAN mapping cannot provide this metric.

Samples match on domain, physical writer GUID, RTPS sequence, source IP and
destination IP. The decoder accepts DATA, DATA_FRAG and RTI DATA_SESSION; the
latter uses its wire/session sequence, not its additional virtual sequence.
IP and RTPS fragmentation are reconstructed; repair traffic and
duplicate copies to the same destination node count once. Unicast fanout counts
once per destination node, not per reader or UDP port. Multicast and unmapped
destinations are explicitly unsupported, not assigned inferred recipients.

Rows are grouped by **discovered writer QoS**: Reliable, Best Effort, then
Unknown QoS. A complete writer discovery ParameterList may omit default-valued
QoS: an absent reliability parameter restores the standard DataWriter default,
Reliable (DDSI-RTPS 2.3 Table 9.14 and DDS 1.4 RELIABILITY defaults). Explicit
Best Effort overrides that default. Missing discovery stays unknown; malformed
discovery is reported as a capture error, not defaulted. Topic names and local
configuration do not determine captured QoS. The ParameterList terminator is
required, but its length is ignored as specified by DDSI-RTPS 2.3 section 9.4.2.11.
Reliable samples have a 15-second observation grace period, other groups 2 seconds.
The rolling window is anchored to source sends, so late repair corrects an earlier
missing observation while its send remains in the window. A reporting-mode change
does not reinterpret LAN samples or erase captured history. Mode is an explicit
display filter only.

**Avg recovery** reports the mean original WAN send to complete WAN receipt for
Reliable samples received after a confirmed retry. Confirmation requires an
ACKNACK or NACK_FRAG requesting that writer/sequence at the source, followed by
repeat DATA/DATA_FRAG for the same destination and matching reader. Original
fanout copies, acknowledgements without missing bits, first-attempt deliveries,
and still-missing samples do not contribute. A fragmented receipt finishes when
all fragments arrive, not when its first fragment arrives. Each sample contributes
once, including multiple-retry recoveries, in its original rolling send window;
the loss grace period does not delay this metric. The parenthesized count exposes
the average's sample size. No confirmed recoveries shows a dash, not zero;
unavailable capture coverage shows Unknown. Missing request/retry observations
can omit recoveries, so a dash does not prove that no retransmissions occurred.
This includes loss detection and retry delays, not just repair-packet latency.

A left-side reading guide explains the continuously sliding 30-second window,
why steady-rate counts level off, and the difference between settled summary
cards and newer receives in the table. Reliable rows use blue and Best Effort
rows use teal, matching the guide; Unknown QoS stays neutral. Text headings
identify each group without relying on color. On narrow screens the guide
stacks above the counters.

Source and Destination filters constrain the direction of the displayed flows.
The Topics menu supports any combination of topics, with Select all and Clear
controls. These filters also update the comparison cards; they do not change
capture or accounting. The existing either-end Node and Mode filters remain
available, including mission-selection integration. Explicit source, destination,
and topic choices survive a temporary absence of observations.

The **Configured WAN QoS** sidebar lists the selected topics' configured WAN
writer and reader profiles, reliability, history/depth, durability, deadline, and
liveliness lease. With all topics selected, expand individual topic headings.
These settings are resolved from the active router YAML's QoS libraries once at
dashboard startup, including inherited XML policies; the reader and writer can
have different settings. The dedicated RouterHealth profile is
included alongside forwarding routes. Auto-QoS legs are marked as runtime-learned
instead of receiving invented static settings. This is a configuration reference,
**not a writer association or a fallback for observed QoS classification**.
Configured enabled states follow side-specific overrides, then the route-level
setting, defaulting to disabled, just like the router. They are startup settings,
not the current state after runtime mode changes. Both scalar and per-role
`presence_participant` configurations are supported.

The canonical launchers pass `--router-config` to the bridge. Standalone launches
should pass the YAML actually used by the router; without it, the sidebar
explicitly reports unavailable configuration. Config edits are not hot-reloaded
as though they had already been deployed. `GET /api/delivery_config` exposes this
startup configuration snapshot. Capture diagnostics remain fleet-wide and are
labeled separately from the filtered table.

The **Network conditions** bar includes a read-only **Radio config** popup.
`GET /api/emane_configuration` runs a local `emanesh ... get config <nem> all`
query, with a three-second timeout and a five-second cache, off the HTTP event
loop. It shows the dashboard observer's NEM explicitly; other nodes may differ.
Model-library identities come from that node's generated EMANE XML, while
parameter values come from the running EMANE process, not XML defaults or traffic
counters. Missing tools, disabled EMANE, invalid responses, and failed queries
are shown as unavailable rather than retaining a successful-looking old snapshot.

The summary displays MAC and virtual-transport rates in Mbps, channel width in
MHz, frequency in GHz, TX power/noise figure, delay/jitter in ms, propagation,
fading, noise mode, and CommEffect defaults. Expand **All runtime parameters**
for the complete returned parameter set in native EMANE units. Rates are
per-radio settings, not a shared mesh-capacity budget or measured goodput;
channel width is independent of data rate. RF Pipe/CommEffect is not a calibrated
Silvus/Persistent MIMO, contention, or multi-hop model. This panel changes no
radio settings; commanded directional impairments remain separate below it.

Capture status exposes fresh contributors, unsupported paths, incomplete samples,
and invalid observations. Flows without fresh enabled source/destination captures
show Unknown loss and are excluded from comparison summaries. Coverage must span
the entire selected delivery window: startup, capture rotation/restarts, unhealthy
capture reports, or missing reporting intervals restart this coverage period.
Parser-error totals remain cumulative diagnostics; only new errors invalidate
the reporting interval. An error-counter reset also restarts coverage. A historical
error does not prevent recovery after a full clean window.
A fresh live report alone does not establish historical coverage; loss and recovery
averages stay Unknown until a full uninterrupted window is available. Kernel capture drops
are unreported, not zero: missing observations are not proof of RF loss. Captures
on different hosts require synchronized clocks. Existing application `events.jsonl`
audits remain separate diagnostics and never feed this tab.

For new Routing Service runs the harness journal reader records local `GwStatus`
as `routing_snapshot` events. `GET /api/delivery_stats?scope=application`
uses the observed publication, membership and subscription on either side of
each application send. `pending_routes` awaits status; `indeterminate` covers
gaps, changes and rate filtering. `unexpected` lists unintended receipts.
`sampled_health` counts observed summaries, not heartbeat loss. The default
endpoint and Delivery tab remain wire-only. The CLI also compares configured
paths with required baseline recipients. Historical `receive_policy` and static
runs retain the legacy resolver. See the [design](../../docs/external-delivery-verification.md).

The workspace tabs are **Graph**, **Mission**, **Delivery**, and **EMANE**.

On a bridge that supports platform restarts, right-click a platform in the graph
and choose **Restart platform…**. The inline confirmation names the platform
and warns that restarting resets its mission state. Cancel makes no change.
After confirmation, the menu shows the bridge's restart and recovery status.
Recovery requires a new platform session, fresh PlatformStatus at C2 and
the same effective C2 topic selections verified against the platform's WAN
writer filters. The bridge compares selections, not legacy override logs.
For the standalone gateway, the observer and reader use `Control_20` and
each platform uses its exact system name. Legacy composite names remain
supported for historical meshes.
The graph badge reads **RESTARTING** in every browser during both phases,
without opening the menu. The bridge pushes restart snapshots; the dashboard
also fetches them on load and every three seconds to catch missed updates.
When the experiment ends, the badge returns to the reported mission state.
Tracking continues if you close the menu; reopen it to compare discovery TX
bytes for that node and the fleet in the ten seconds before and after restart.
The first post-restart bucket is the capture second containing the owner-confirmed stop;
these totals cover that fixed window, not all discovery for the lifetime of the
new session. Fleet TX includes discovery transmitted by responding peers.
Missing measurements are not zero. Enable **Infrastructure stats** to see
the marker at that stop time in the WAN chart. A request alone never marks
the chart; a confirmed stop still counts if the subsequent recovery fails. The browser
uses only the dashboard API; older bridges omit the restart action.

Right-click a platform in the graph and expand **Requested topics** to inspect
what C2 requests from that platform. Checked means requested, not verified or
received. Each row separately reports the platform WAN writer's observation of
the exact C2 reader on the configured WAN family. Status stays on one line so
checkboxes do not move; hover over shortened status text to read it in full.
**Verified enabled** lists
only requested topics that the observed filter admits from that platform.
An ACK and a matching audit entry confirm a request, not the native filter or
delivery. If the two disagree, the row shows both states. Missing, stale,
incomplete, pre-policy or unrecognized filter evidence is **unknown**; allow
up to the 30-second native snapshot refresh for a change to propagate.
Mandatory and non-C2 topics are read-only; the menu shows the reason. Edits
include the observed **Mission state** (Idle or Mission); an unknown state does
not permit edits. The dashboard waits for the bridge to confirm the selection.
Editing a topic leaves the current stats view in place. To see samples, click
the platform and expand **Platform Data**. It displays the full original JSON for
requested topics without rounding 64-bit values, or “Waiting for fresh data”
until a sample arrives. This LAN sample is separate evidence from native
filter verification. If the
bridge has no original LAN reader for a topic, the inspector explains why no
sample can be shown instead of waiting indefinitely. The menu
and inspector poll `/api/platform_topics` while open on the Graph tab.

The graph starts in the C2 operator view. **Infrastructure stats** is unchecked on
every fresh page. It controls both the entire WAN traffic panel (including WAN
data TX) and node DDS TX/RX overlays. The overlays use the latest three seconds
of each node's own WAN captures, included in the chart's regular history poll
while enabled. Polled and pushed windows are merged by node and capture time;
either path can supply a missing window without regressing the latest reading. An incomplete
window or stale latest sample does not produce a live rate.
Enabling the toggle shows total TX, discovery, mesh overhead and application data;
disabling it hides the panel and node rate overlays and returns that space to the
mesh graph. Traffic history continues updating while hidden. Mesh presentation is DDS-only: MAC
values are retained in diagnostic collection/API responses, not drawn as a
competing traffic rate or used to scale the chart.
The shared axis rounds the largest visible one-second rate up in small steps
in kb/s. For example, a 1,674 kb/s peak uses a 1,750 kb/s ceiling, not a fixed cap.
The bottom ruler uses capture time (UTC), with ten-second ticks and thirty-second
labels in the five-minute view at normal width. Click a burst or restart marker
to pin its time, then hover over another to read elapsed seconds. Click to move
the pin or press Escape to clear it.
It changes presentation only. RouterLinkStats, link activity, health, connected
peers, route badges, and mission/delivery operations remain available when unchecked.

**WAN data TX (includes health)** uses the monitor's measured `data_tx` counters:
identified application and infrastructure data frames, counted once. Router health
shares Status with application data in two-topic mode, so a separate RouterHealth
topic-based bandwidth series would misleadingly stay at zero. Legacy separate health
traffic is included in the same total. This is not a per-union-branch measurement.
Discovery can legitimately be zero between discovery updates; zero mixed/unknown
means no such frames were observed. Missing or stale measurements remain unavailable,
not zero. The chart retains its capture-time, duration-weighted three-second average.

The link inspector reports **Heartbeat RTT**, measured from direct RouterHealth
acknowledgments rather than an active probe. It subtracts the remote peer's wait
before its next scheduled heartbeat from the local round-trip elapsed time; no
cross-host timestamp subtraction or clock synchronization is needed. Receive
dispatch and send queueing can remain, so this is application-observed RTT, not
pure wire latency.

The link inspector uses a 340 px, viewport-limited panel with single-column stats,
fixed table columns and tabular digits. The per-topic table scrolls horizontally
to keep all counters accessible. Refreshes preserve both scroll positions, and
changing counters or repair warnings do not move the rows. Hover over clipped labels,
values or direction summaries to see their full text; numeric precision is unchanged.

**Last heartbeat RTT** shows the last accepted measurement and its age, even
when **Samples this interval** is zero. It is not the previous interval mean.
Interval min/mean/max require `rtt_valid=true`, `rtt_count>0`, and fresh telemetry.
A zero count means no interval measurement, shown as `-`, not zero latency; an
accepted zero RTT is displayed as `0 us`. Missing RTT measurements and heartbeat
acknowledgment ages also show `-`. The inspector shows the last sample age (router-reported age plus
monotonic bridge-cache age and browser `performance.now()` elapsed time since
receipt) and last heartbeat acknowledgment age (the immutable
subtracted peer wait). Core measurement freshness lasts 32 s, including intervals
with no new samples; interval RTT still requires a positive count. Measurements
older than 32 s or stats telemetry older than 5 s are presented as stale/unavailable
even while the inspector remains open. Missing validity shows `-`; unknown freshness
remains explicit, not interpreted as legacy probe RTT. The bridge forwards the generated
type's JSON fields unchanged, including health session IDs, nested peer
acknowledgment metadata, and link-stat validity/ages. Python preserves uint64
integers; JavaScript must not use those identity tokens for RTT correlation.
Link-stat snapshots add `telemetry_sample_id` (opaque per-sample token) and
`telemetry_age_ms` (monotonic age since the bridge received that sample).
Repeated REST/WebSocket snapshots cannot reset sample freshness, and server/browser
wall-clock offsets or jumps do not affect RTT availability or link-stats aging.
Deploy the regenerated types and routers together in a coordinated restart;
mixed-version DDS assignability is not promised by this dashboard.

**Link activity** is a right-edge drawer that starts collapsed as a vertical tab.
Click its title to expand it alongside the graph or collapse it again. Filters
stack above the scrollable activity list, and the drawer stops above the WAN
chart. The graph reserves the drawer's width so activity does not cover nodes.

The chart plots total DDS/RTPS TX, discovery payload, mesh overhead and application
payload. Ethernet, IP, UDP and RTPS headers, reliability/control messages,
RouterHealth, RouterConfig and ActRouterDiagnostics count as overhead. Periodic
writers can carry both diagnostics and application reports: the monitor reads the
original topic from a complete plain or zlib-compressed envelope and counts its
on-wire bytes, not its inflated size. Unsupported encodings, unknown originals
and partial RTPS samples on these shared writers remain unclassified. This is
distinct from IP fragmentation, which the monitor reassembles.
The compressed application payload
includes the router envelope: its compressed bytes cannot be separated exactly.
Discovery excludes shared packet headers. LAN-only RouterLinkStats bytes do not
enter the domain-200 WAN chart. Undecodable or unidentified bytes are excluded
from the three categories and shown in an explicit unclassified warning; they
are still included in total TX. SPDP2 bootstrap/configuration traffic is recognized
by its built-in writer IDs; other RTI-specific writer IDs are not automatically
treated as discovery.

The DDS values are domain-200 RTPS traffic captured at `emane0`, not native EMANE
MAC counters and not payload-only throughput. Node rates include all captured DDS
traffic in each direction. Network chart rates sum sender TX rates, never RX copies,
using the latest capture window common to all expected contributors.
Incomplete receive-side IP fragments are flagged but do not interrupt the fleet
TX chart: those rates use sender captures. Delivery coverage still treats the
affected interval as incomplete. A missing sender, transmit fragment error,
or capture failure still prevents a complete fleet rate. Older monitors without
fragment direction information retain the conservative gap behavior.
Each chart series title appears above its three-second average; the stat blocks
wrap on narrow screens and the graph spacing follows the rendered panel height.
The total-rate tooltip reports node coverage and capture drops separately. The
chart has no standing explanatory footer; warnings appear for incomplete data.

Monitor schema 4 supplies the TX byte breakdown; older monitors must be restarted
before the new chart can display rates. Schema 3 and later assign each physical
frame to its original capture-time window,
not the time tshark finishes decoding it. A single `dumpcap` handle rotates
bounded temporary files, even when idle. Only after the decoder consumes a closed
file can the monitor advance its processed-through timestamp. Window closure
also waits for the settling period and unresolved IP fragments. A slow decoder
therefore delays a reading instead of producing an apparent healthy zero. Late
rows invalidate their original retained interval, not the next one.
Finite `tshark` sessions decode batches of at most 2,048 packets or about 2 MiB,
so decoder history cannot grow with run duration. Unfinished IP fragments
and fragmented SEDP samples are replayed into the next session; replay rows never
enter accounting or delivery events twice. The replay budget is 16 MiB; exceeding
it fails capture explicitly rather than silently discarding reassembly state.
Decoder timeouts/failures and missing output rows are explicit capture failures.
All children and pipes are reaped before monitor shutdown completes.
When the dashboard replays application audit logs, it prunes expired samples
every 1,024 records rather than retaining the full historical input until the
end of each file. This does not bound wire-delivery replay, monitor identity
history, or the on-disk audit logs.
Initial continuous-pipe verification on 2026-11-06 crossed the former five-minute restart boundary:
all seven nodes retained their capture/decoder processes, with zero restarts and
no gaps in 370–372 settled one-second windows per node. A 315-second browser/API
check found no unavailable network rates, all six peers healthy, and no browser
errors. See the [retained continuity report](../../debug/test_reports/capture-continuity-after-20261106.json).
That initial check did not test long-run decoder memory. The bounded-session
follow-up processed 480,000 offline frames with exact byte/packet conservation:
parent RSS stabilized at approximately 26 MiB and peak decoder RSS stayed below
145 MiB, instead of accumulating per-packet state throughout the run. Offline
regressions also verify reordered/duplicate IPv4 fragments and fragmented SEDP
across real decoder sessions.
After deployment, all seven nodes retained their capture/monitor processes with
195–196 consecutive settled windows and no gaps or late rows. Monitor RSS stayed
approximately 23–25 MiB during the 135-second live browser/API check; all six peers
remained healthy and every sampled network rate was valid. See the
[memory stress report](../../debug/test_reports/bounded-decoder-memory-20261106.json)
and [live verification](../../debug/test_reports/bounded-decoder-live-20261106.json).
Node and chart averages require three contiguous seconds of valid capture coverage;
gaps, restarts, invalid rows, stale sources, and incomplete network coverage clear
the average and show unavailable/warming instead of a depressed rate. Graph lines
break at invalid windows and missing capture intervals. Older processing-time monitors are explicitly unavailable
until upgraded. Live freshness allows up to three seconds for capture processing,
then a grace period of five seconds or three sample intervals, whichever is longer.
A late report cannot renew that deadline. Historical rates still use capture time.
Nodes retry unacknowledged traffic windows in capture order, retaining eight per
monitored domain across failed posts. Expiry is logged; this is not durable
storage. The bridge deduplicates by run, node, domain and capture timestamp
before publication. Both launchers provide a shared per-run identity. The bridge
retains eight seconds of node and fleet windows (80 windows at 100 ms). The
chart shares the graph's WebSocket and polls `/api/traffic_stats?history=1` for
compact cached chart records. Both paths update the same timestamped browser
history, including late corrections. Freshness limits the live readout, not the
historical line: a delayed copy of a complete capture cannot erase its point.
Invalidated or missing captures remain gaps and are never interpolated.
The endpoint without the query parameter retains the detailed latest snapshot.

Stale/missing contributors are explicitly unavailable/partial. Packet reassembly counts
all physical fragments in their original windows; monitor startup precedes DDS discovery and cached full
writer identities support capture rotation/restart. On the supported `dumpcap`
version, kernel drops are available at capture shutdown for the **whole capture**,
not per second. The monitor logs this summary if available; a live window shows
unknown, not zero. Neither missing contributors nor unclassified bytes are
evidence of a kernel drop. EMANE radio counters remain a separate measurement;
the monitor queries the local EMANE control port for the named MAC counters
instead of spawning a shell per sample.
Container startup waits for the canonical launcher to establish the nominal RF matrix
before enabling DDS; use the owned mesh lifecycle rather than starting individual nodes.

Runtime participant profiles inherit `ACT_QOS_LIB::participant_discovery_base`,
which disables RTPX default-domain announcements with an infinite announcement
period. The journal subscriber uses the external UDPv4-only
`router_journal_participant` profile, and standalone bridge launches also use the
XML LAN base rather than factory defaults. Ordinary SPDP/SPDP2 and SEDP
discovery are unchanged. RTI tools must explicitly join the desired domains;
automatic domain discovery through RTPX is no longer available.

LAN profiles inherit `ACT_QOS_LIB::lan_participant_base`, which denies `emane0`
for UDPv4. This prevents LAN participants from advertising/receiving on the radio
interface and sending their discovery multicast there, while preserving their
other LAN interfaces and existing loopback allow-list. WAN profiles do not inherit
this deny-list; the EMANE WAN profile still explicitly allows `emane0`.
DDS domain IDs separate discovery/matching and UDP port ranges, not physical
interfaces: unrestricted LAN discovery can otherwise be sent over the radio
directly, without a forwarded application route. An interface deny-list is not a
firewall for explicitly addressed unicast; outgoing unicast still follows OS routes.
Restart all mesh participants through the owned lifecycle to apply the XML change;
running participants do not hot-reload it.

RouterHealth is a 1 Hz Best Effort, KEEP_LAST(1) latest-state heartbeat on the WAN;
new heartbeats supersede missed ones without reliable repair traffic. Both endpoints
use the external `router_health` profile. Commands and acknowledgements retain their
Reliable event profiles. Delivery groups health under Best Effort with a 2-second
observation grace period; presence deadline/liveliness timing is separate and unchanged.
RouterHealth contains compact route summaries and the always-on peer roster.
Full platform `ActRouterDiagnostics` snapshots follow `platform_debug_status` only
while debug is enabled. C2-local diagnostics remain LAN-local. The bridge exposes
`GET /api/router_diagnostics` and WebSocket `router_diagnostics` updates; the graph
refreshes diagnostics through REST so freshness is checked even if publishing stops.
Full detail is displayed only for a current matching configuration/revision and
debug-entry timestamp. The expandable **Full router diagnostics** section includes
the complete snapshot, including desired configuration, matching, QoS and errors.
Compact state remains authoritative.

Aggregate responses include `aggregated_at_ms` to order REST/WebSocket snapshots
independently of the newest source timestamp. Late contributor corrections replace
the current chart point and its averaging weight rather than adding duplicate history.
Reported debug-route state, not a remembered UI request, controls diagnostics eligibility.
The browser expires displayed diagnostics even while refresh requests are pending,
invalidates detail after failed refreshes, and never reopens a closed panel on polling.

**Schema rollout:** rebuild/restart routers and all consumers with the matching
IDL/generated XML. Mixed old/new RouterHealth and RouterMeshStatus are not a supported
rolling deployment. See [measurements, implementation and remaining acceptance gates](../../docs/cpp_router/emane-stats-and-health-optimization-plan.md).

## How it works

`server/mesh_bridge.py` is a small standalone Python process: one `DomainParticipant` on
`control_lan` (domain `20`), one `DynamicData` reader on `ActRouterMeshStatus`, one
`DynamicData` writer on `ActTeamAssignment` — built with the plain `rti.connextdds`
Python binding (`QosProvider` against the real, unmodified
`example/datamodel/gen/ActTypes.xml`, no WIS-style XML service-config parsing
involved). It exposes:

- `GET /api/mesh_status` — the current cached `ActRouterMeshStatus` samples (REST seed).
- `GET /ws` — a WebSocket that pushes `{"data": {...}}` for every new sample.
- `POST /api/team_assignment` — body `{"platform_node": ..., "team_name": ...}`, writes
  one `ActTeamAssignment` sample.
- The dashboard's own static files (`static/`) at `/`.

`static/mesh_graph.js` talks to exactly this contract — a single always-on WebSocket, no
HELLO/bind handshake, no connection-creation POST (that was all WIS's own
application-level protocol on top of the real WS upgrade).

## Running it against a real mesh

```bash
# from the repo root
export NDDSHOME=/opt/rti.com/rti_connext_dds-7.7.0

# 1. Have (or already have running) a router_main mesh whose control-role process uses
#    control_lan as its admin participant (control-platform.yaml's default for --role
#    control with --admin-participant control_lan) -- this dashboard reads THAT process's
#    ActRouterMeshStatus.

# 2. Start the bridge (serves the dashboard page itself too, no second web server):
python3 gui/mesh_dashboard/server/mesh_bridge.py --domain 20 --port 8080

# 3. Open http://localhost:8080/ in a browser.
```

`example/scripts/run_mesh.sh up --with-dashboard` does exactly this (single process,
tracked by one PID in `pids.txt` — no shell-wrapper/child-process pair to track or kill,
unlike WIS).

## Directory layout

- `server/mesh_bridge.py` — **current data bridge** (replaced WIS, 2026-07-29): a small
  standalone `rti.connextdds` + `aiohttp` process serving the dashboard's REST/WebSocket
  API and the static page itself. See "How it works" above and
  [docs/cpp_router/mesh-dashboard-bridge-implementation-plan.md](../../docs/cpp_router/mesh-dashboard-bridge-implementation-plan.md).
- `static/index.html`, `static/mesh_graph.js` — the dashboard page.
- `static/vendor/vis-network.min.js` — vendored (pinned 9.1.13, no CDN dependency at
  deploy time) graph-rendering library.

## Browser verification (2026-07-22)

This dev VM has no browser installed, so earlier passes (v1, team ring, interactivity)
could only be checked by hand-reading `mesh_graph.js`. Closed that gap: `pip install --user
playwright` (no sudo — pure-Python wheel) + `python3 -m playwright install chromium`
(downloads a headless Chromium build to `~/.cache/ms-playwright`, no system package
changes) gives a real, if headless, browser in this environment.

Driven against a live 2-process mesh (`control-platform.yaml`, control-role `Control_20` +
platform-role `Platform_30`, WIS on `:8080` per "Running it against a real mesh" above)
with a short Playwright script: `page.goto("http://localhost:8080/")`, screenshot, then
`page.mouse.click()` on the rendered node. Confirmed real: the graph draws both nodes
"heard directly" (blue) with a green ALIVE edge, the legend renders, clicking a node opens
the detail side panel with live `RouterHealth` fields (role/overall_state/presence/routes/
team/raw team_partition/heartbeat_seq/config_hash), and `console --errors` equivalent
(`page.on("console")` filtered to `type == "error"`) was empty throughout.

Not covered by this pass: the team **filter** legend chips (needs ≥2 distinct teams
present) and multi-hop placeholder-node rendering (needs a 3rd, indirectly-known router) —
both still only hand-read, not watched render.

**Follow-up pass (same day) — scaled to 4 nodes, team-filter chips now verified too.**
Added `Platform_31`/`Platform_32` (own `control-platform.yaml` copies with `platform_lan`
bumped to domain 31/32, everything else identical/shared WAN) alongside the original
`Platform_30`, all four mutually discovered. Assigned real team memberships over the
live admin channel (`ADD_PARTICIPANT_PARTITION platform_wan=<name>`, the same mechanism
`test_mesh_team_partition.py` uses) — `Platform_30`+`Platform_31` → `TEAM_A`,
`Platform_32` → `TEAM_B` (+`TEAM_C` later, to prove a peer can carry >1 non-identity
partition and still classify correctly). Browser-confirmed: 4 nodes render, `TEAM_A`/
`TEAM_B` rings and legend chips are correct, and clicking the `TEAM_A` chip dims
`Platform_32` while keeping `Platform_30`/`Platform_31` (matching team) and `Control_20`
(observer, exempt per spec) at full opacity — the first real verification of the
filter-chip feature. Screenshots + driver scripts: see the session's scratchpad (not
committed — ephemeral verification aids, not part of the shipped page).

**Real finding — WIS REST seed can silently return nothing even with correct, current
data sitting in the reader** (historical; this is one of the three bugs that motivated
replacing WIS with `server/mesh_bridge.py` — see the note near the top of this file).
Reproduced repeatedly, not a one-off: after the mesh sits idle for a while (no roster/team
change since the last one), a *fresh* browser load logs
`Seeded 0 sample(s) from REST`, and a **direct REST `GET` against the same reader
resource also returns `[]`** — even right after **restarting WIS from scratch** (a brand
new `MeshStatusReader` object, freshly matched). This is NOT the query-parameter/state-
mask issue it might look like (tried `sampleStateMask=READ|NOT_READ`,
`viewStateMask=NEW|NOT_NEW`, `instanceStateMask=ALIVE|NOT_ALIVE_DISPOSED|
NOT_ALIVE_NO_WRITERS` explicitly wide open — still `[]`), and NOT a QoS/config problem
either: a plain `rti.connextdds` Python reader built from WIS's own generated QoS profile
(`MeshDashboardQosLib::MeshStatusReaderQos`, same domain/topic) instantly gets 1 matched
publication and 1 valid sample via the same `TRANSIENT_LOCAL` replay every time. WIS's own
log confirms the gap is internal to WIS, not the wire: `Read 0 DynamicData samples from
DataReader's cache`, logged by WIS's own DDS wrapper. **What does work:** once a genuinely
NEW change happens (another `ADD_PARTICIPANT_PARTITION`, a presence transition, etc.)
while a page's WebSocket is already connected, that page receives it live and renders
correctly — confirmed twice. **Practical implication:** a viewer opening the dashboard
after the mesh has been stable for a while sees an empty graph and no obvious error until
the next real topology change — worth knowing if a demo/screenshot needs "current state
visible immediately." Root cause is unconfirmed (WIS is closed-source; this is a black-box
behavioral finding, not a source-level diagnosis) — logged here rather than in
`docs/connext-ai-issues/connext-ai-issues.md` since that file is scoped to AI-assistant
wrong claims, not general product behavior.

**Also surfaced by scaling to 3 platforms, then FIXED (D96): `PlatformInitStatus` was
unkeyed.** Real `platform_sim.py` instances were run for all three platforms (genuine 1Hz
app traffic, not just router heartbeats). Reading `PlatformInitStatus` on `control_lan`
showed `matched_publications: 1` and exactly one visible sample at any time — control's
single re-publishing writer for this topic had no per-platform key, so each platform's
update overwrote the same instance rather than coexisting as three trackable values. Fixed
by keying `platform_init_status` on `msg.source` in `example/datamodel/act_types.xml`
(see design-decisions.md D96 for the full rationale, including the empirically-confirmed
two-level `key="true"` annotation this needed). Verified live: after restarting the 4
routers + 3 sims to pick up the new type, `control_lan` shows all three sources
(`Platform_30`, `Platform_31`, `Platform_32`) coexisting. Deliberately narrow — every other
`base_type`-wrapped route (`control_command`, `platform_status`, `platform_detail_status`,
`platform_data`, `contact_report`) is untouched and stays unkeyed, matching what was asked.

## Known limitations (v1 scope, not bugs)

- Single vantage point (`control_lan`) — see "Trade-off accepted" above. Deploying one WIS
  instance per node (reading each node's own admin LAN participant) is the natural next step
  if per-node siloed views are wanted instead of/alongside this one.
- Presence only — no RTT/loss edge coloring (Option C, separately tracked).
- A router only known via another router's own roster (not the observer's direct peer list)
  renders as a gray placeholder node.

## Team-membership ring (follow-on, 2026-07-21)

Each known node now renders with a colored ring (border) whose fill color is unchanged
(still known-directly-blue vs. placeholder-gray) — the ring encodes team membership,
derived from a new `RouterHealth.team_partition` field (`platform_wan`'s live
participant-partition set under D103, absorbed from `team_wan`; D83/D87). Since
`RouterHealth` rides `control_wan`/`platform_wan` (matched via `control_wan`'s standing
protected wildcard, D103), this reaches the dashboard with no dependency on a separate
gated discovery mechanism — sidesteps D89's GUID-only-for-cross-team problem entirely for
this specific consumer.

**Classification, not a wire-level tag.** `team_partition` is the RAW partition set —
D83's single-mechanism design means it mixes the node's own protected identity, an
optional team name, and any ad-hoc direct-peer-tap names with no structural marker
distinguishing them. `mesh_graph.js` classifies client-side: it subtracts every node
identity it already knows about (its own + every peer's, from `RouterHealth.router`)
from the set; whatever's left is treated as the team name(s) to color by. **Known,
accepted edge case:** a team named identically to a real node's own identity string
misclassifies as "no team" — not solved here, flagged in both the IDL comment and the JS.

Verified end-to-end (real 3-process mesh: 1 control + 2 platform, `test_mesh_team_partition.py`,
stable 3/3 + the full e2e suite 25/25): before any team is assigned, `team_partition` on
the wire is exactly the protected-identity singleton; after `ADD_PARTICIPANT_PARTITION
platform_wan=TEAM_A` on both platforms, it becomes `{identity, "TEAM_A"}` on both
`RouterHealth` directly and on the control node's own `ActRouterMeshStatus` aggregate —
proving the field survives `PresenceMonitor`'s roster-copy path unmodified.

**Browser-verified 2026-07-22** (see "Browser verification" below) against a 2-node
mesh with no team assigned: the ring-vs-fill classification logic itself (team name
subtracted out of known node identities) was not exercised with an actual second team in
that pass, but the rendering pipeline it depends on (node fill/ring draw, detail panel
pulling `team_partition` off the `vis-network` `DataSet`) is now confirmed live rather
than only hand-read.

## Interactivity (follow-on, 2026-07-21)

Two additions, both pure front-end over the same `ActRouterMeshStatus` samples — no new
subscription, no wire change:

- **Node detail panel** — click any node for a side panel with its full `RouterHealth`:
  role, overall state, presence, last-seen delta, route counts (routes / degraded / error),
  derived team, the raw `team_partition` set, heartbeat seq, and a truncated `config_hash`.
  Placeholder nodes (known only via a peer's roster) and the observer node show an
  explanatory note instead. An open panel live-refreshes in place as new samples arrive.
  All fields are read back from the `vis-network` `DataSet` (stashed on each node at ingest),
  not re-parsed off the wire.
- **Team filter** — the team legend chips are clickable: click one (or several) to
  highlight only those teams' nodes and dim the rest; click again to remove; empty = show
  all. The observer node stays full-opacity regardless (it's your own vantage point).

**Browser-verified 2026-07-22** (see "Browser verification" below): the node detail panel
was exercised in a real headless Chromium against a live 2-node mesh and renders the
expected fields (role, overall_state, presence, routes, team, raw team_partition,
heartbeat_seq, config_hash) sourced correctly off the `vis-network` `DataSet`. The team
**filter** chips were not clicked in that pass (only one, un-teamed node was present, so
there was no second team to filter against) — still unexercised in a real browser.

## A real bug this scope change caught

Building the (now-retired) WAN version first surfaced a genuine WIS-config bug worth keeping
in mind for any future topic/type change: giving `register_type` a **local alias name that
differs from the real struct name** (done there only to dodge an XML-DOM `addChild`
collision with the topic's own name) silently broke SEDP type matching — the reader
advertised type name `RouterHealthType`, the real writer advertised `RouterHealth`, and
Connext logged `type names ... do not match` and never matched (verbosity 4 required to see
it; it's otherwise silent). This config's topic name (`ActRouterMeshStatus`) and struct name
(`RouterMeshStatus`) already differ, so no alias — and no bug class — is needed here.
