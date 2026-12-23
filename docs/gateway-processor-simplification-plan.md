# Standalone gateway processor simplification

2026-12-18. Scope: [GatewayProcessor.cxx](../router/src/GatewayProcessor.cxx)
and its direct dependencies, not the legacy custom router. Start: 917 lines.
Prefer clear ownership and fewer operations over a line-count target.

Routing Service owns endpoint discovery and creation. The plugin bridges
discovered LAN structures to six shared WAN channels, applies routing policy,
and relays instance lifecycle. Preserve schema 5, application-owned LAN keys,
the WAN instance-handle key, XML QoS, sender filtering, monitoring and the
external delivery audit. Do not retain another route's callback reference.

## A. Simplify without changing behavior

- P1: Share type, destination, QoS classification and policy registration.
  Keep reader rate limits and local writer ignore direction-specific.
- P2/P3: Replace string direction checks and duplicate active flags with typed
  directions and owned topic names. Make disable, stop and destruction idempotent.
- P6: Separate filter refresh, control, LAN TX, WAN RX and dispatch timing.
  Preserve their order, per-sample error isolation and the 32-sample budgets.
- P8: Check the channel before querying match status; reuse endpoint lookups.
- P10/P11: Relay LAN lifecycle from sample information without constructing
  an empty application structure. Share dispose/unregister dispatch. Keep
  WAN key verification, RX handle mappings and final-state ordering.

Completed in source on 2026-12-18 (917 to 869 processor lines). Fresh private
Connext 7.7 build passed: 1 C++ test, 2 native gateway cases and 5 launcher
tests, no skips. The native cases covered forwarding, distinct application
keys, disposal, late replay, control, team changes and health. No fleet rerun
or deployment. Failure injection and endpoint churn remain Phase B work.

## B. Correctness and failure recovery

- P4: Stage registration so a type, policy or reader QoS failure cannot leave
  partial state. Inject failures and retry with corrected input.
- P13: Test independent producer disposal, rapid revival, endpoint churn,
  subscription disable/re-enable and restart with retained state.
- P16: Track the last installed filters independently of the discovery model.
  Fail an intermediate native update and verify rollback on every channel,
  explicit rollback errors and successful retry. Review diagnostics and includes.

**Completed in source (2026-12-18).** Registration stages endpoint, type and
policy changes through native configuration. C++ tests cover rejected policy,
type conflict, configuration failure, reattachment and retry. The hub reads
the six initial filters from the native readers and saves subsequent complete
installations independently of discovery. A disposable Connext 7.7 build
submitted invalid SQL to the fourth channel (`Low_Event`) after verifying
the third had changed. Native readback confirmed all six expressions and
parameter lists restored, then all six updated on retry. The permanent C++
test also injects a failed restore and checks bounded diagnostics.

Private checks: 1 C++ target, 2 native gateway cases and 5 launcher tests
passed. The default-field case verified independent disposal, rapid revival,
reader recreation, subscription disable/re-enable and latest State replay
after receiver restart without a new write. The source stayed alive; this
does not establish persistence across source restart. No EMANE rerun or
deployment.

## C. Measure before optimizing

- P7: Remove the per-pump TX name snapshot only after proving iteration safe
  during callbacks, detach and policy replacement.
- P9: Compare current per-instance selection, cached queries and channel-wide
  dispatch. Verify invalid-data isolation and unmatched-reader retention.
- P14: Trace callback threads, reentry and shutdown before narrowing locks.
- P15: Compare hub polling with LAN-triggered forwarding using owned endpoint
  handles. Measure latency, CPU, throughput and fairness under load and churn.

### Phase C results (2026-12-18, private Connext 7.7)

**Keep the current production paths.** In particular, a LAN data callback
cannot replace the hub timer for a publisher-only LAN. The following are
loopback measurements, not fleet capacity or latency guarantees.

Three isolated Routing Service processes, four High_Periodic topics from
Platform_30 to Control_20, 16 rotating keys per topic, no separation filter.
Each rate ran for 3 seconds plus 200 ms drain. Timing starts before the
four writes and ends at Python receipt (about 1 ms polling). Entries are
means of two runs in opposite order, not pooled percentiles. CPU is summed
user + system time for the three gateway process groups as % of one core.
The initial 20 Hz trial synchronized with the 50 ms pump; repeats used 23 Hz.

| Source LAN / variant | 23 Hz/topic p95 ms | 100 Hz/topic median / p95 ms | CPU at 100 Hz/topic |
|---|---:|---:|---:|
| TX only, baseline | 54.6 | 34.1 / 57.2 | 19.4% |
| TX only, direct input iteration | 55.0 | 31.0 / 53.5 | 12.2% |
| TX only, cached DDS queries | 56.1 | 33.0 / 56.2 | 18.0% |
| TX only, channel scan | 55.3 | 33.3 / 56.3 | 15.3% |
| TX only, LAN callback + hub fallback | 55.2 | 33.5 / 56.0 | 13.8% |
| Local readers too, baseline | 53.2 | 31.6 / 54.8 | 15.8% |
| Local readers too, LAN callback + hub fallback | 13.0 | 7.5 / 12.8 | 17.5% |

Each repeat observed all 276 and 1,200 distinct writes respectively (92
and 400 writes/s offered). During a separate 50 Hz/topic interval, a fifth
writer was created and closed eight times while publication of topic four
was toggled. Topics one through three each delivered 150/150; topic four
delivered 97-102/150 including the last write. No exact delivery expectation
was assigned across policy transitions.

- **P7/P14:** Direct iteration passed churn, but CPU varied substantially
  (direct iteration was 24.4% in the initial 100 Hz trial). The locked
  callbacks showed no overlap or recursive entry, yet shutdown entered
  `stop()` on two threads. This does not prove a map iterator survives
  reentrant detach. Keep the snapshot and recursive lock.
- **P9:** Cached per-reader/topic queries and scanning by instance across
  a channel both passed sibling disposal and unmatched-reader checks.
  Neither showed a consistent latency advantage. A scan still needs key
  checks, per-topic budgets and selective takes, and can revisit every
  unmatched instance. Keep the current query and key check.
- **P15:** With only publishers, the child callback count was zero in
  both repeats. With local readers too, it drained 2,068 and 2,093 samples
  versus 33 and 16 by the hub (whole source process, including warmup and
  churn). The experiment copied native writer handles, never a sibling
  route reference. This is not a supported-lifetime guarantee. The installed
  7.7 `Processor.hpp` limits notifications to running routes; see the
  [RTI Processor API](https://community.rti.com/static/documentation/connext-dds/7.7.0/doc/api/routing_service/api_cpp/group__RTI__RoutingServiceProcessorModule.html).
  Do not add dummy readers or change discovery to get this speedup.

Permanent native tests now exercise a second State topic with the same
payload key and a single telemetry write during a confirmed reader gap.
Uninstrumented gate: 1 C++ target, 2 native cases, 5 launcher checks passed.
Local evidence: `debug/test_reports/phase_c_EVX13641/` (ignored). To repeat
on a disposable copy apply `processor.patch` and `workload.patch`, rebuild
the plugin and run the native custom-field case with `BENCH` set to `base`,
`direct`, `cache`, `scan` or `event`; add `LOCAL_RX=1` for the local-reader
comparison. Use a fresh private network/IPC container per run. For the
isolation cases apply only the processor patch and run the default-field case.

### Output-only IMMEDIATE trial (2026-12-18)

Kept the LAN input on `ON_DOMAIN_MATCH`. With output `IMMEDIATE`, Connext
7.7 rejected writer creation at runtime: `auto_configure_qos requires
creation_mode set to ON_DOMAIN_MATCH`. No telemetry arrived. Disabling
auto-QoS on the output alone enabled publisher-only callbacks in the private
Phase C event prototype (1,200/1,200 telemetry writes, 13.13 ms p95 at
100 Hz/topic), but `LateJoinState` version 1 never reached its first
transient-local reader. Keep the original XML. A future immediate-output
design needs appropriate explicit writer QoS per family and must check
that creating writers without subscribers does not broaden WAN interests.
The production processor still drains TX from the hub, not the LAN callback.

### Split LAN routes (2026-12-18, private Connext 7.7)

An input-only TX template with `ON_DOMAIN_MATCH` and auto-QoS fired LAN
callbacks without a local subscriber or dummy writer. An output-only RX
template on the same LAN attached only the first of four telemetry topics.
The native log showed discovery and filter matches for the other three but
no writer registration. Hub polling reproduced this; so did changing route
order, naming the port, disabling type propagation or using `auto_route`
with `dds_output`. The ordinary mixed-type case missed `LateJoinState` v1.
The underlying cause is unresolved.

Adding an RX input with `deny_topic_name_filter=*` and `ON_DOMAIN_MATCH`
allowed all four topics and the retained State case to pass. With the
private callback prototype, publisher-only runs each delivered 1,200/1,200
at 100 Hz/topic (p95 14.11 and 12.92 ms). But with a local reader as well,
each application writer matched **three** readers instead of two: the
application reader and two gateway readers. Excluding input discovery did
not prevent this extra match once the RX route existed. No duplicate
destination writer was observed. Do not adopt this workaround.

Keep the combined LAN route and hub pump. Local evidence and test patches:
`debug/test_reports/split_routes_M4A7WzaL/`. Any replacement must verify
multiple RX topics and exactly one gateway reader and writer per active
direction, including simultaneous local publication and subscription.

### Mixed automatic LAN and fixed WAN ports (2026-12-18)

The [December 21 investigation](../adoc/investigation/gateway-event-driven-routing.adoc)
closed with the existing polled hub retained. Live administration created
extra WAN endpoints. The snapshot alternative exposed stale State after
short reader gaps, live disposal and delayed replies.

Tested both directions with the installed Connext 7.7 parser and a private
variant of [the auto-route spike](../spikes/rs_auto_topic_route/). An
`auto_topic_route` rejected `topic_name` on the WAN port. A `topic_route`
rejected `allow_topic_name_filter` on the LAN port. A literal `*` topic
matched neither sensor. An exact WAN name filter on an automatic route
still produced two WAN writers with the original sensor names and types,
not one shared envelope writer. This agrees with the
[RTI configuration reference](https://community.rti.com/static/documentation/connext-dds/7.7.0/doc/manuals/connext_dds_professional/services/routing_service/configuration.html).

The explicit control worked across two Routing Service processes: each
processor used only its own route's native handles. Two LAN topics with
different types shared one `WanEnvelope` writer/reader pair. TX and RX data
callbacks delivered IDs 20 and 21 to their respective topics without a timer.
Specifying LAN topic and registered type names sufficed; definitions were
discovered at runtime. Preloading also passed. Omitting type names did not
enable the LAN ports. With both topics configured but only the first present,
the first matched on both LANs but neither route ran in the five-second
window. This is not a replacement for independent wildcard discovery.
Local probe and results: `debug/test_reports/hybrid_kbBoJ2Kx/`. No production
configuration or processor changes.

## D. Retain interests and writer-local lifecycle handles

**Decision, December 21, 2026.** Keep the hub pump on WAN input and the
50 ms timer. [S09](../spikes/rs_capabilities/s09_adapter/REPORT.md) is
the preferred alternative to investigate if latency or CPU measurements
justify it. One worker signalled a FIFO, a second notified the running
hub, and the hub took the LAN sample. The one automatic observation was
11.43 ms. This is a single sample, not a latency target. Require reliable
re-arming, bounded multi-topic workers, concurrent disable and shutdown,
rediscovery, coexistence with six WAN pairs and RTI lifetime guidance
before reconsidering it. See [LP-12](product-gaps.md).

### P5. Port lifetime and reader gaps

The former shared route processor detached both LAN ports on STOP.
A combined route can stop when just one port disables. The surviving
port can remain enabled without another enable callback. A new native
test reproduced loss of the Platform_30 publication match when a
temporary local reader closed. Separate hub and LAN processors now
let each port own its enable/disable interval. The LAN destructor
cleans up any remaining attachment. The hub alone handles START,
STOP, data callbacks and timer dispatch.

* Configured rules can precede discovery. They do not create endpoints.
* Discovered policy remains in the model across detach and reattach.
  Enabled receive interest survives local absence. Explicit disables and
  allowed-source restrictions survive rediscovery.
* Attached means a native endpoint is in the registry. The status match
  bit also requires at least one matched peer. The hub drains application
  RX only with a matched output. A gap is bounded by native history.

### P12. Cache decision

Keep the source and instance mapping for each local output writer.
The [two-domain control](../spikes/rs_rx_handles/README.md) found
equal keyed handle values but unequal unkeyed values. A key-only
WanFrame identifies the remote instance and lacks the original
application key. A default application object failed to locate the
keyed instance. Detach clears the affected writer's cache. No handle
parsing, schema change or replay protocol was introduced.

### Phase D validation

A disposable Connext 7.7 build passed one C++ target and both native
gateway cases. The regression checks both surviving directions by RPC
match and actual delivery. Five launcher checks passed on the host.
No skips, deployment or EMANE rerun.

## E. Standalone production gateway review, December 22, 2026

The polling cadence, snapshot of TX topic names, single-thread session,
recursive lock, six channels and schema 5 remain unchanged. No changes to
the legacy router. S09 remains experimental.

### Control and recovery

A regression on the previous model showed that assigning an Event
channel while retaining a positive TX separation succeeded. The check
was limited to explicit positive rate updates. Validate the final state
of every publication because either direction can change the channel.
An RX-only discovery must not seed a TX rate or reinstate a cleared
one. A publication patch may clear the rate and move in one operation.

The monitor previously committed policy and filters before configuring
live readers. A setter failure could reject a command after committing
part of it. Under the existing hub lock the monitor now saves and
applies reader QoS first. WAN filter installation and model commit follow.
Failures trigger reader restoration even for the throwing setter. A
restore failure names the affected topic in the rejection. This is
best-effort recovery across native entities. It does not guarantee
that simultaneous traffic never observes intermediate QoS.

### Work per sample and per tick

* Format each LAN instance handle once for lifecycle grouping and TX
  metadata. Keep the original valid-data and final-state ordering.
* Compute the type tag on registration and decode CDR into the already
  allocated result object. Retain the size, schema, magic and tag checks.
* Build one status snapshot when status and heartbeat coincide. Preserve
  link-stat collection even on ticks when neither publication is due.

The review found no new evidence to remove per-instance WAN query/key
checks, the RX writer cache or the independent port lifecycle. The
existing 32-sample budgets bound each take. Production queue behavior
under prolonged backpressure still requires a representative workload.

### Phase E validation

Private Connext 7.7 build passed one C++ target, both native gateway
cases (44.331 s on the final run) and five host launcher checks. No
skips. Both native cases exercised rate change, rejected channel move
and reset. Reader mutation and rollback failures were injected with
test doubles. The native run did not force a DDS setter failure.

## F. Production qualification before deployment

Use a matching fresh build and generated configuration. Record the
run ID and retain the compact report. Requalify the seven-node EMANE
baseline with 100% nominal WAN-to-WAN delivery, five mission workflows, ten UI
cases, 42 live peer directions and WAN-only radio isolation. Compare CPU,
delivery and latency under the same workload before claiming a gain.
No fleet run or deployment is part of Phase E.

### December 22, 2026 — initial end-to-end test failed

The following historical counts measure application sequences. The WAN
monitor verdict is recorded separately below. Run `container-20261222T103130-503368` used a
fresh standalone Connext 7.7 plugin, generated Compose configuration,
Control_20 and Platform_30–35. The 50 ms hub timer and 1000 ms periodic
separation stayed in place. The C++ target and seven-node smoke test
passed. All seven radio captures showed only RTPS domain 200 with zero
capture drops. EMANE warned about realtime scheduling.

Before browser tests, the cumulative audit went from 106/106 to
409/410, 446/447 and finally **1076/1079 (99.72%)**. All 35 Mission
deliveries arrived. Control received 1041/1044 PlatformStatus updates
with no duplicates or unexpected deliveries.

| Source | Missing sequence | Time since prior send | PlatformStatus TX count before and after next send |
| --- | ---: | ---: | ---: |
| Platform_30 | 82 | 1001.361 ms | 81 → 82 |
| Platform_34 | 61 | 1000.689 ms | 60 → 61 |
| Platform_35 | 138 | 1002.665 ms | 137 → 138 |

In each case the simulator logged a write and Control received both
neighboring sequences. The source gateway's forwarding count stayed
flat until after the next send. Nearby High_Periodic wire sequences
matched between endpoints. Those numbers identify shared channel
traffic and cannot identify a specific PlatformStatus sample. This
resembles the December 18 failure that preceded the passing rerun.
The evidence does not establish a filter defect or a Phase E regression.

The retained local report is in
`debug/test_reports/gateway_phase_f_20261222.qhvRoaAD/`. It includes
the cumulative audits and `evidence.json` with timestamps, counters and
wire sequences. In a 120 s nominal window, 712 received statuses had
25.28 ms median and 51.90 ms p95 send-to-audit latency. Mean reported
process CPU was 4.08% at control and 3.46–3.65% per platform. There
was no matched comparison build, so no performance claim follows.

All five live mission workflows and ten UI cases passed without skips,
including Platform_30 restart. Fresh journals showed seven ROUTER_OK
gateways and 42/42 live peer directions. The final 30 s dashboard window
showed zero losses on 8 application and 86 wire rows. This does not
change the cumulative nominal verdict. The owned fleet and network
were removed. Nothing was deployed.

### December 22 follow-up — LAN reader filter

The seven-node reproduction traced all three omissions to the sending
gateway's **PlatformStatus LAN reader time-based filter**. The original
Phase F run lacked this counter, so its three misses remain consistent
with this explanation but cannot be individually attributed.

One private build traced the simulator's audit sequence at LAN take
and after successful WAN write. It also recorded changes in the native
reader's `time_based_filter_dropped_sample_count`. Each run started a
fresh EMANE mesh. Only the initial PlatformStatus rate differed between
the two configurations. Other periodic rates remained at 1000 ms and
the hub timer remained at 50 ms.

| Run | Platforms | Separation | PlatformStatus received | Filter drops |
| --- | ---: | ---: | ---: | ---: |
| `container-20261222T113738-573156` | 1 | 1000 ms | 90/90 | 0 |
| `container-20261222T113931-578418` | 1 | 0 ms | 90/90 | 0 |
| `container-20261222T114125-583170` | 6 | 1000 ms | 1081/1084 | 3 |
| `container-20261222T114452-596010` | 6 | 0 ms | 1081/1081 | 0 |

Platform_32 sequence 88, Platform_34 sequence 31 and Platform_35
sequence 2 were absent at LAN take. On each affected reader the drop
counter advanced once between the adjacent successful takes. Each
simulator send interval exceeded 1000 ms. All taken samples reached
the WAN writer. The hub observed each counter change within 38 ms of
the send. This observation time is distinct from the discard time.

Ask Connext's explanation agrees with the installed
[Connext 7.7 TIME_BASED_FILTER manual](https://community.rti.com/static/documentation/connext-dds/7.7.0/doc/manuals/connext_dds_professional/users_manual/users_manual/TIME_BASED_FILTER_QosPolicy.htm).
For the keyed `platform_init_status` type, the reader applies separation
per instance at reception. A slower first arrival can compress the gap
to the next arrival below the sender's interval. The reader does not
expose a reception timestamp through a take for a discarded sample.

With the filter off, Platform_33 sequences 120 and 121 had DDS source
timestamps 1001.368 ms apart and reception timestamps 999.626 ms apart.
Both reached Control. Overall fleet delivery including Mission was
1117/1120 with the filter and 1117/1117 without it. The independent
audit windows had slightly different sample counts. All four test
meshes were removed. The diagnostic patch, logs and comparison scripts
are in `debug/test_reports/status_filter_20261222.Fh2iZUKj/`.

### December 22 decision — demonstrate downsampling

Use the [simulator's 2 Hz PlatformStatus source](../example/sims/platform_sim.py)
and keep the existing 1000 ms gateway separation and 50 ms hub timer.
Only the primary status loop changed. No new processor property, topic
exception or wire change is needed. A 1 Hz comparison with separation
cleared only for PlatformStatus delivered 1123/1123, but would have
required an exemption from the default cap. The example instead shows
how a LAN can carry fresher data than the WAN. See the
[rate design guidance](../router/README.md#choose-where-to-limit-the-rate).

The rebuilt plugin matched the SHA-256 of the original Phase F binary.
Both 2 Hz runs used the same six platforms and Control_20.

* **Uncapped end-to-end check** `container-20261222T115648-631882` set
  `PERIODIC_MIN_SEPARATION_MS=0` for all periodic topics. Control received
  1090/1090 statuses. All 19 Mission deliveries arrived.
* **Default rate check** `container-20261222T115846-641286` retained the
  1000 ms cap. Through the last journal observation in each platform's
  first 150 seconds, 1795 writes produced 900 TX forwards and 900 distinct
  Control receipts. Each platform forwarded 150 updates. Measured source
  rates were 1.9940–1.9946 Hz and receipt rates were 0.9972–0.9975 Hz.

The separate capped end-to-end test marked 2177/2183 status sends indeterminate
because their spacing was below the cap. The six eligible statuses and
37 Mission messages arrived. The aggregate count check cannot establish
individual admission. This uncertainty concerns only the
[application test](external-delivery-verification.md#platformstatus-downsampling-example).

### WAN delivery monitor — passed

Delivery starts when a sample leaves the source WAN interface and ends
when the complete sample appears at the destination WAN interface.
The monitor counts one sample per destination. A LAN write filtered
before egress contributes no WAN send.

Replaying the default run's Domain 200 captures for 150 s ending at
1797958921000 ms Unix time, before intentional impairment, matched
**3480/3480** unique WAN sends across 42 directions and 86 flows.
All 3317 samples past the grace period matched. The other 163 had also
arrived. No losses or pending samples were observed. All seven monitors
had continuous coverage for that window. The replay used `WireDelivery`
with `wan_events.jsonl` and capture health from `traffic_stats.jsonl`.
It makes no claim about destination DDS reader or application consumption.
Local evidence is in `debug/test_reports/platform_status_2hz_20261222.0VphrWGo/`.

The default run passed seven-node smoke, domain 200 isolation on all
seven radios with zero capture drops, five mission workflows and ten UI
cases without skips. Only Platform_30 changed session on managed restart.
It retained 1000 ms separation and resumed at 1.995 Hz sent and 0.999 Hz
received over the last ten observations. All seven gateways were healthy
and all 42 peer directions were alive before owned teardown. No deployment.

## G. Final standalone processor review, December 23, 2026

Reviewed hub and LAN ownership, forwarding and lifecycle dispatch, policy
registration, live reader updates, filter rollback and status reporting.
Keep the 50 ms pump, six channels, per-instance selection, writer-local
handle cache and existing synchronization. No change to schema or XML.

* A second update before discovery could replace a staged channel,
  audience and rate with empty fields and `-1`. The regression failed
  on the original model. Listed rules now retain these fields across
  patches and replacements. Omitted staged rules are removed on replacement.
  Source selection and enabled state still follow the latest request.
* Reject empty topic names, rates below `-1` and explicit staged Event
  channels with positive rates. When the channel depends on discovery,
  validate again at registration. Rejected batches leave prior state intact.
* Hub STOP used to clear endpoint maps while LAN processors retained their
  attachment names. Each LAN port now releases its own endpoint and RX
  keys. Hub STOP resets WAN admission counters and filter state. The first
  subsequent pump refreshes filters. The plugin also leaves stdout buffering
  to its host.

Private Connext 7.7 verification passed one C++ target, five launcher tests,
three configuration tests and two native gateway cases without skips.
The native RPC test verified that rejecting `-2` preserved a 125 ms cap.
A separate diagnostic build invoked hub STOP and START from a callback
with enabled LAN endpoints. Reader/writer counts survived all three
cycles (1/0, 0/1 and 3/2) and the forwarding test passed. This exercises
the callback handlers directly. Routing Service administration sequencing
remains unverified. The regular build contained no probe.

Evidence is in `debug/test_reports/gateway_review_20261223.SjFcbTmL/`.

### Full suite and live mesh follow-up

The first fleet produced routing snapshots on all seven nodes but the
launcher timed out waiting for `rs.gateway.started` in redirected logs.
Flushing stdout once after this message preserved the host buffering
policy and passed both a two-node smoke test and seven-node startup.

Private run `container-20261223T125123-2466589` passed one C++ target
and all 106 Python tests with no skips. These included 88 backend and
native tests, three offline browser tests, five live missions and ten
live UI tests. Radio isolation passed on all seven interfaces. The
blackout case detected WAN loss and verified mission recovery separately.

Immediately after the UI restart test, Platform_31 and Platform_32 still
reported Platform_30's old session as degraded. At the recheck 12 seconds
later all six observers agreed on its new session and all 42 directions
were healthy. This observation does not establish a recovery deadline.
The WAN monitor matched 542/542 settled deliveries before the missions
and 558/558 after recovery in separate 30-second windows. These counts
cover router-to-router delivery only and exclude the deliberate outage.

Evidence is in `debug/test_reports/gateway_suite_20261223.jITsNQiC/`.
The fleet was removed. No deployment was performed. Next, measure CPU,
memory, latency, throughput and queue growth under sustained load, then
requalify the release build.

### Staged Event channel conflict after fleet verification

A private probe staged a 250 ms High_Periodic publication and a High_Event
subscription for the same topic. Both requests succeeded. Publisher-first
discovery then failed to register the subscriber, while subscriber-first
discovery silently moved both directions to High_Periodic.

Validation now rejects the second conflicting batch and preserves the
first policy. A blank publication channel also inherits a registered
subscription's channel during validation. The new regression failed before
the fix and passed afterward for both request orders and discovery orders.
It also covers partial discovery and clearing the cap before switching to
Event. The C++ target and 88 backend and native tests passed. The live
mesh and browser results above predate this follow-up.

Evidence is in `debug/test_reports/gateway_policy_20261223.VoNSB7cU/`.
