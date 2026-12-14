# Router Python end-to-end tests

Real black-box tests: launch two real `router_main` subprocesses (control-role,
platform-role) against a trimmed config, then simulate app-side publish/subscribe in
Python (`util/dds_probe.py`) and assert data actually flows through the running router
binary and the real WAN hop between them.

This is a different layer than `custom_router/test/*` (CTest, C++): those construct the router's
library pieces directly in one process; this suite drives the real, separately-built
executable as two OS processes, closer to a real deployment.

## Prerequisites

```bash
export NDDSHOME=/home/rti/rti_connext_dds-7.7.0
cd router
cmake -B build -DCONNEXTDDS_ARCH=x64Linux4gcc7.3.0
cmake --build build
```

`rti.connextdds` (the Python API) must be importable — already installed in this
environment.

## Run

From the **repo root** (paths in the configs are repo-root-relative):

```bash
pytest custom_router/test_e2e -v
```

## QoS source of truth

Normal test participants, readers and writers load
[`ACT_QOS_LIB`](../../example/qos/act_qos_profiles.xml), the same XML library
used by the deployed router, dashboard and journal subscriber. There is no test
QoS library or parallel set of policy defaults. The probe defaults use
`lan_router_participant`, `router_default_reader` and `router_default_writer`;
WAN probes explicitly select `wan_router_participant`, including its SPDP2
discovery settings. Domain IDs and runtime identity/partition membership remain
test-specific. WAN timing and transport-variable defaults also come from the XML,
not a separate test environment tuning table.

Explicit policy overrides are allowed only through `incompatible_reader_qos`
and `incompatible_writer_qos` in incompatibility tests. These start from a named
production profile and change only the policies being tested. Normal calls to
`reader_qos` and `writer_qos` accept a profile name, not independent policy values.

Empty route aliases also load the fixed production default profiles. A peer
requesting a tighter deadline produces an incompatibility warning; it does not
retune the router's writer or clear that warning as if an update succeeded.

For a disposable Docker run, mount the checkout read-only and bind only its `debug/`
directory writable at `/workspace/debug`. Set `PYTHONPYCACHEPREFIX=/tmp/pycache`,
`TMPDIR=/tmp`, and use `-p no:cacheprovider` so interpreter caches and pytest state do
not become retained run artifacts.

## What this covers today

The [two-topic controller tests](test_two_topic_controller.py) additionally run
three real routers using the opt-in union contract. They cover all fourteen
application branches with unchanged LAN payload equality, exactly Event/Status
WAN publication names, addressed commands, broadcast assignments, status mode,
team joins/leaves, exact-name isolation, route-specific interests, source-alias
gates, rejected-command rollback, and wire-type readiness/error containment.
Presence remains enabled: health shares the single `wan_union_periodic` writer
and reader with application Status. The health controller test checks three-key
envelope identity/audit fields, exact shared endpoint counts, idle health,
LAN summaries, passive RTT and physical send/receive counters, health deadline
STALE, ignored nonhealth deadlines, application-Status recovery, graceful
NO_WRITERS/dispose, the non-restarting 30-second DEAD countdown, and same-name
restart with a fresh session. With application traffic the WAN
publication set is exactly Event/Status; health alone creates only Status.
Application-only traffic keeps direct source ages fresh while cached health
topology ages continue increasing; a new health report resets the cached age.
The contact controller case sends multiple contacts from one system and a
reused contact ID from another, checking `(source_id, original_topic, instance_id)`
on the WAN and distinct DDS `(source, contact_id)` instance handles at C2.
Contact producers leave `source` empty; the receiving router fills it from the
WAN `source_id`. Updates with a forged producer source retain the same C2 instance.
Other payload fields remain unchanged, and `contact_id` supplies the generic
WAN `instance_id`.
The application lifecycle gate
`test_application_instance_lifecycle_through_route` checks ContactReport/Event and
PlatformInitStatus/Status at both LAN-to-WAN-to-LAN and direct WAN-to-LAN boundaries.
It observes native `ALIVE`, `NOT_ALIVE_DISPOSED` and `NOT_ALIVE_NO_WRITERS` states;
unregister is tested with the loaded writer profile's autodispose disabled.
Valid delivery and revival are required before and after each operation, with
stable reader instance handles. Invalid samples are identified by previously
observed handles because taking a final NO_WRITERS sample may remove its key cache.

**Current source result: all four lifecycle cases pass** after implementing
native lifecycle forwarding through the same bindings and output writers as
valid data. No blank valid samples or destination-delivery ledger is used.
The adapter input readers compose infinite NO_WRITERS/DISPOSED instance retention
from external XML; legacy endpoint profiles are unchanged. Automatic instance
purging remains deferred.

The adapter pilot additionally covers shared route removal, multiple writers on
one input key, lifecycle after a non-key CFT update, never-materialized output
keys, queued valid data followed immediately by lifecycle, and recovery after
malformed input. Native reader state may accompany queued valid samples, so
the pump forwards data before applying the final state once per instance in
that taken batch. This temporary batch grouping is not a persistent instance map.
Logical valid-data counters exclude lifecycle operations.

Producer ContactReport aliases with the same boat/contact ID intentionally
share lifecycle as well as data identity, verified by an additional native test
and approved by the user. No per-producer ownership ledger is introduced.
This source gate does not qualify live lifecycle behavior or mission workflows.
Run this isolated gate with:

```bash
python3 -m pytest -vv -p no:cacheprovider custom_router/test_e2e/test_two_topic_controller.py \
  -k application_instance_lifecycle_through_route
```

The historical failing observations are in
[`routed_instance_lifecycle_summary.json`](../../debug/test_reports/routed_instance_lifecycle_summary.json)
and the [JUnit report](../../debug/test_reports/routed_instance_lifecycle.xml).
The passing [initial gate](../../debug/test_reports/native_lifecycle_initial.xml)
and [adapter/controller gate](../../debug/test_reports/native_lifecycle_targeted.xml)
are retained separately rather than overwriting the original failure evidence.
Final broader source qualification passed nine C++ targets, 280 router/dashboard
Python tests plus 177 subtests (25 browser/live skips), 29 WAN qualification
cases, and the additional dispose-then-unregister native case. See
[migration checkpoint 3.20](../../docs/two-topic-wan-migration-plan.md#320-native-lifecycle-implementation-and-isolated-regression-gate-2026-11-10).
Run broad native suites in separate pytest processes within owned network
namespaces to stay within the existing domain allocator budget. Packet impairment
requires the dedicated qualification runner's isolation flag and NET_ADMIN.
Keep the union controller/adapter/filter modules in a separate pytest process
from legacy/production-QoS assertions: their fixtures use different WAN peer
locators, while the probe's QosProvider is cached on first use.
The WAN observer's built-in publication/subscription readers start before the routers;
starting it after discovery loses the evidence this assertion needs.

The [writer-filter observation test](test_wan_filter_observations.py) reads actual
RouterHealth samples from Status and checks Event/Status reader attribution,
TEAM_A-to-TEAM_B filter propagation without reader recreation, stable reporting
router revision, reader departure/restart, and the local observer's LAN mesh
snapshot. A matching-session/heartbeat comparison also requires the local health
snapshot to equal the transmitted health, including nonzero heartbeat
acknowledgments and their receive ages. The dashboard's browser contract test is
[`test_wan_filters.py`](../../gui/mesh_dashboard/tests/test_wan_filters.py); it uses
the real assets with fixture telemetry, not a live mesh.

WAN schema version 3 replaces the separate addressed destination and team list
with `audience.destination_ids` (maximum 16 node/team IDs). The controller gate
checks individual commands before/after team assignment, team-addressed commands,
leave-team exclusion, continued individual delivery and team-targeted status
modes, with TeamAssignment still broadcast. The codec rejects version 2 frames;
do not mix these participants with the version 2 live mesh.
The mission contract gate exercises the simulator's actual command-read/ACK loop
against node/team destinations and authoritative local RouterStatus membership
updates, including team removal and reassignment.

For all five live mission workflows on an owned five-platform two-topic mesh:

```bash
MISSION_DASHBOARD_URL=http://127.0.0.1:8080 MISSION_PLATFORM_COUNT=5 \
MISSION_WAN_CONTRACT=two_topic_union \
python3 -m pytest -vv -p no:cacheprovider custom_router/test_e2e/test_mission_workflow.py
```

The contract flag selects physical Event/Status delivery rows; command ACKs,
LAN mission state, motion, team behavior and recovery assertions are unchanged.
Without that flag the same tests retain legacy wire-topic expectations.
For a six-platform native Routing Service run, set `MISSION_PLATFORM_COUNT=6`,
`MISSION_ROUTER_BACKEND=routing_service` and `MISSION_WAN_CONTRACT=six_topic_union`.
Mission and ACK use `High_Event`; navigation uses `High_Periodic`; `RouterConfig`
uses `High_State`; `ContactReport` uses `Low_State`. Always-on platform
publication does not imply C2 subscribes to every report: verify fresh selected
originals in Idle and Mission, and restore pre-test idle selections on cleanup.

Two standalone Playwright scripts exercise an **owned, idle** dashboard (not
collected by pytest). Run each serially with `--skip-mesh --dashboard-port PORT`:
`test_team_assignment_e2e.py` assigns/removes a team through the mesh menu and
checks the confirmed squad, node fill and detail; `test_status_resolution_e2e.py`
toggles a requested topic on native deployments and checks writer verification
and a fresh displayed sample. On legacy deployments, where there is no mode
menu, it drives a real mission and the debug management API, checking the
rendered route states and fresh original reports. Both accept `--screenshot-dir DIR`.
Without `--skip-mesh`, each script self-launches the legacy custom-router EMANE
mesh. Set `CONNEXT_SHARED_DIR` to the license directory first. The scripts refuse
existing baseline Compose projects, generate a unique `debug/mesh_runs/standalone-legacy-*`
workdir, and tear down only after verifying that project still belongs to it.
Self-launch requires exclusive use of the harness's shared per-node artifact roots.

The mission contract regressions also require zero speed and a matching navigation
state on the first `COMPLETE` or `CANCELLED` update, without waiting for another
simulation tick. Completion is checked with and without onboard navigation.

The [adapter runner](../qualification/run_adapter_checks.sh) fresh-builds the
router and executes nine C++ tests plus thirteen DDS checks (four adapter pilots,
six controller tests and three legacy regressions) in an owned network namespace.
It retains only compact reports in `debug/test_reports`. It does not run the full
legacy/Python/browser suite or complete lifecycle/health-congestion/load qualification.

Domain triples are reserved across `101–199`, `201–232`, `0–19` and `21–29`,
never the live domains and never above 232. Third-node fixtures reserve another
triple. This allocator does not isolate independent concurrent test runs; use
owned network namespaces for those.

Most tests use dedicated trimmed fixtures (`custom_router/config/e2e_*.yaml` — see
`docs/cpp_router/design-decisions.md` D50 for the original rationale). Since Phase 7d
(D71) the **verbatim production `control-platform.yaml`** is ALSO covered, loaded twice
by role exactly as deployed:

- **`test_control_platform_full.py`** — Phase 7d (D71, plan E5/E6): the full production
  config as a control+platform pair; all three enabled routes cross the WAN (CFT'd
  `control_command`, `platform_init_status` on the real `ACT_QOS_LIB` profile, and
  the two-type `platform_events`); per-route `samples_forwarded` advances via the D63
  1 s refresh tick while `state_revision` provably does not move.
- **`test_detail_status_toggle.py`** — Phase 7d (D71, plan E7): `platform_detail_status`
  ships disabled on both routers; `ENABLE_ROUTE` at the platform router alone forwards
  to the WAN but not end-to-end; enabling the control router too completes the flow.
- **`test_presence_roster.py`** — Phase 8 (D75/D76), re-keyed by the router name with
  the D79/D80 rework (evidence E-R1–E-R3 + E-P3): both routers' `ActRouterMeshStatus`
  aggregates name each other ALIVE by `"<node>/<router>"` (the key equals the discovered
  `participant_name` — the D74 join); a heartbeat-withholding probe goes STALE (never
  DEAD, nothing torn down); SIGKILL → the survivor marks the peer DEAD inside the
  `RouterHealth` liveliness window (liveliness-driven, not participant purge); a restart
  under the same identity rejoins ALIVE under the same name. `test_config_hash_drift`
  proves D80's `config_hash` end-to-end (equal hashes off one file, drift visible from a
  modified copy).
- **`test_control_command_route.py`** — control app publishes `ControlCommand`; asserts
  it's forwarded to the addressed platform and filtered out for every other destination
  (the `msg.destination` ContentFilteredTopic).
- **`test_platform_status_route.py`** — platform app publishes `PlatformInitStatus`;
  asserts it's forwarded to the control app.
- **`test_platform_mesh_control.py`** — dashboard-equivalent `TeamAssignment` and
  `PlatformStatusMode` samples cross the control routes to the per-platform control
  process; asserts its local router command is accepted and that Mission, Debug, and
  Init produce the expected detail/debug route states.
- **`test_discovery_startup.py`** — regression test for the D52 disabled-startup fix:
  launches the router pair on fresh domains and asserts both sides discover each other's
  participant *promptly* (within 10s, far below the 30s SPDP retry), parametrized over 6
  iterations to expose the race if it regresses. Deliberately bypasses `router_pair`'s
  `wait_for_mutual_discovery` so the mitigation can't mask a regression.
- **`test_router_admin_commands.py`** — Phase 6 slice 6a (D57): drives `ENABLE_ROUTE` /
  `DISABLE_ROUTE` / duplicate-`command_id` at one router over the DDS `ActRouterCommand`
  channel and asserts acks (`ActRouterCommandAck`), route state/`state_revision` off
  `ActRouterStatus`, and that an off-target command is dropped by the D47 CFT.
- **`test_controller_journal.py`** — Phase 6 slice 6b (D58): a `ControllerJournalRecord`
  reader on `ActRouterControllerJournal` (= "debug mode") asserts one record per processed
  controller event with decision/pre-post revision, strictly-increasing `event_sequence`,
  unchanged route behavior with the journal attached, and no `journal_falling_behind` under
  normal load (D49 backlog signal wired but not force-tested).

## Explicitly NOT covered here

- **Phase 6** (command/status DDS control loop) — **complete** (sliced 6a/6b, D54). 6a
  (D57): `test_router_admin_commands.py` drives `ENABLE_ROUTE`/`DISABLE_ROUTE`/duplicate-
  `command_id` over DDS and asserts the D47 CFT target filter, acks, and route state/revision.
  6b (D58): `test_controller_journal.py` asserts the controller journal
  (`ActRouterControllerJournal`) records, `event_sequence` ordering, unchanged route
  behavior with the journal attached, and `journal_falling_behind` absent under normal load.
- ~~Phase 7~~ — **complete (D65/D67/D69/D70/D71)**: QoS aliases
  (`test_qos_alias_route.py`), create-and-observe matching (`test_create_and_observe.py`),
  partitions incl. runtime `SET_ROUTE_PARTITION` (`test_wan_partition.py`), wire-learned
  multi-type routes (`test_platform_events.py`), and the full production
  `control-platform.yaml` (`test_control_platform_full.py`,
  `test_detail_status_toggle.py`).
- ~~Phase 8~~ — **complete (D76)**: presence/health (`test_presence_roster.py`).
- ~~Phase 9~~ — **complete (D82)**: link-metrics capture (`test_link_stats.py`).
- ~~Phase 10~~ — **complete (D87)**: team partition membership as a multi-valued set,
  `ADD_PARTICIPANT_PARTITION`/`REMOVE_PARTICIPANT_PARTITION` (`test_team_partition.py`).
  The flat route shape is retired (D80) — team routes are folded into
  `control-platform.yaml`'s role-pair form; `platform-team.yaml` is kept only as a Phase-0
  identity-reader fixture.
- Phase 11/12 (serialized-CDR fast path, general legacy keyed lifecycle mirroring)
  remains separate from the opt-in two-topic native lifecycle implementation above.

## Real bugs this suite found (D51)

Getting these two fixtures to actually forward data surfaced two genuine bugs, not
test-fixture quirks — see `docs/cpp_router/design-decisions.md` D51 for the full analysis:

1. **Auto-QoS output-readiness deadlock — subsequently retired.** A Phase 5 auto-QoS ("") output writer wouldn't
   build until it has already discovered a matched reader, which two *independent*
   `router_main` processes each waiting on the other's not-yet-built WAN entity can never
   satisfy. Both fixtures route around it with `writer_qos: default` on the WAN-crossing
   output leg instead of `""` — a real, general limitation (not just these fixtures), though
   `control-platform.yaml` doesn't hit it today since its WAN legs already use non-empty
   named aliases. The current create-and-observe path no longer has this gate, and
   empty aliases now select fixed XML defaults rather than deriving QoS.
2. **A real discovery bug in the router's own code — FIXED in D52.** Two `router_main`
   processes started back-to-back sometimes had one never see the other's participant at
   all (~50%+ flake). This was initially suspected to be Connext's default 30s SPDP
   re-announcement period colliding with ordinary process-spawn timing — but two standalone
   Python probes (no router code at all, one matching `router_main`'s exact
   2-participant/LAN+WAN-domain shape) discovered each other in under 1.1s in 11/11 runs,
   ruling out the environment. Root cause (confirmed in D52): `router_main` enabled its
   participants at construction, *before* attaching the builtin-reader conditions and
   starting the `AsyncWaitSet` — a peer's SPDP arriving in that window set a condition
   trigger the edge-triggered AWS never dispatched, stranding the participant. Fixed by
   disabled startup: create participants disabled, attach conditions, `aws.start()`, then
   `enable_all()`. `wait_for_mutual_discovery()` remains in `conftest.py` as
   belt-and-suspenders (no longer load-bearing); `test_discovery_startup.py` guards against
   regression. See `docs/cpp_router/design-decisions.md` D52.

## Notes

- Runtime artifacts (rendered per-test configs, subprocess logs) go under
  `debug/logs/router_e2e/`. This is the repository's retained artifact root; tests must
  not write runtime logs elsewhere in the checkout or under `/tmp`.
- Disposable container state stays under `/tmp`; it is limited to Python bytecode,
  pytest cache suppression, package-install state, and other non-retained temporary
  files. The test command must leave its router logs and rendered configurations in
  `debug/logs/router_e2e/`.
- **Test isolation is domain-id-only for now.** Each test gets unique DDS domain ids
  (`conftest.py`'s `unique_domains` fixture) so tests within one pytest run don't collide.
  A stronger, DomainParticipant-level **PARTITION** per test run (an RTI extension to
  `DomainParticipantQos` — mismatched participant partitions block discovery entirely,
  so it also guards against two *concurrent pytest processes* landing on the same
  domains) is deferred to a later pass, once the router_main wiring + e2e suite are
  confirmed working end-to-end.
- Router processes are UDPv4-only and torn down with `SIGTERM` (falling back to `SIGKILL`)
  on teardown — no stray `/dev/shm` segments expected.
- `write_until_seen`'s `check_alive` callback (both tests pass
  `lambda: control_proc.is_alive() and platform_proc.is_alive()`) fails a test immediately
  if either router process crashes, instead of waiting out the full poll timeout.
