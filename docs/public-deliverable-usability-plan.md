# Public Deliverable Usability & Control Plan

Date: 2026-12-08

This plan defines a **clean-sheet, zero-backward-compatibility** packaging of the
**Connext Routing Service + `libact_gateway_processor.so`** gateway for external users
(the public "legacy harness" deliverable). Dropping legacy 2-/3-topic unions, legacy
partition commands, and ACT-specific receive policies keeps the public codebase small,
self-evident, and easy for a new team to configure and run in minutes.

### Clean-Sheet Simplifications (No Legacy Carryover)
- **One WAN contract only:** schema-5 **Binary `WanFrame`** (`sequence<octet, 65536>`)
  across the symmetric **3-High / 3-Low** topics (`High_Event`, `High_State`,
  `High_Periodic`, `Low_Event`, `Low_State`, `Low_Periodic`) with `AutoKeyCodec`,
  `ZLIB`, `TRANSIENT_LOCAL` State, and `MASK_NONE` on WAN. Drop `legacy`,
  `two_topic_union`, `three_topic_union`, `WanEvent`, and `WanStatus`.
- **One runtime backend only:** Routing Service + processor plugin only (no custom
  `router_main` path in the public deliverable).
- **One LAN control interface only:** RTI Connext Request-Reply API (`service_name = "GatewayControl"`, `rti::request::Replier` in C++11 / `rti.rpc.Requester` in Python) using `GatewayControlRequest` / `GatewayControlReply` (`SET_TEAMS`, `SET_SUBSCRIPTIONS`, `SET_TOPIC_PRIORITY`, `SET_REPORT_SELECTION`). Drop `ActRouterCommand` / `ActRouterCommandAck` and `ADD_PARTICIPANT_PARTITION` / `REMOVE_PARTICIPANT_PARTITION` aliases.
- **Neutral `Gw*` monitoring topics:** `GwMeshStatus`, `GwLinkStats`, `GwStatus`, and `GwDiagnostics` replace `ActRouter*` on the Routing Service mesh.
- **No ACT-hardcoded receive policy:** drop `act.receive_policy=mission` and implicit
  `PlatformMissionStatus` sniffing inside the processor; every node uses the same
  generic bindings + local reconciler.

Related documents:
- [DDIL requirements and next-steps roadmap](ddil-requirements-and-roadmap.md)
- [DDIL end-to-end test results log](ddil-test-results-log.md) (Runs 1–14)
- [Routing Service native XML guide](../router/routing_service/README.md)

---

## 1. Two-Layer Datamodel & Package Boundary

Now that `six_topic_union` uses **schema-5 Binary `WanFrame`** (`sequence<octet, 65536> payload`,
zero application types/enums on WAN), **`AutoKeyCodec`**, and **`MASK_NONE`** on WAN:

1. **Base Router Package (shipped fixed, user-extensible):**
   - `libact_gateway_processor.so`
   - `GatewayTypes.xml` / `.idl`: only `WanFrame` + `WanAudience`, WAN housekeeping
     (`RouterHealth`, `RouterConfig`), and LAN admin/observability types
     (`GatewayControlRequest`/`Reply`, `RouterMeshStatus`, `RouterLinkStats`,
     `RouterStatus`, `RouterDiagnostics`).
   - `act_qos_profiles.xml`: symmetric **3-High / 3-Low** profiles
     (`High_Event`, `High_State`, `High_Periodic`, `Low_Event`, `Low_State`,
     `Low_Periodic`) with `ZLIB`, `TRANSIENT_LOCAL` State, `0.5 s` fast HB / `600`
     retries / `600 s` `LIFESPAN` Event, `[0-1]@` EMANE `initial_peers`, `MASK_NONE`
     on WAN, and Monitoring Library 2.0 disabled.
2. **User / Application Datamodel (completely separate):**
   - Users keep their own LAN DDS topics and types untouched.
   - **Core unlock required:** lift the legacy guard in `GatewayModel.cxx` that blocked
     `act.monitoring=true` for custom (`static`) bindings so *any* customer using their
     own topics gets mesh presence, 5 s `RouterHealth`, passive RTT, `High_State`
     `RouterConfig`, link stats, and runtime control out of the box.

---

## 2. Desired-State + Local-Reconciler Control Model

To avoid split-brain between C2 and local platform autonomy during DDIL blackouts:

### LAN-Only Router Admin (RTI Connext Request-Reply API: `service_name = "GatewayControl"`)
- **Only the local node** calls the router's control interface over its trusted LAN.
- Implemented with the native RTI Connext Request-Reply API (`rti::request::Replier<GatewayControlRequest, GatewayControlReply>` inside `GatewayMonitor` and `rti.rpc.Requester` in Python clients) using `service_name = "GatewayControl"`, which creates `GatewayControlRequest` / `GatewayControlReply` with native RTPS `related_sample_identity` correlation and XML-authored QoS profiles:

```idl
enum GatewayControlOp {
    GW_SET_TEAMS,            // atomically sets full team list (updates audience tags + CFTs)
    GW_SET_SUBSCRIPTIONS,    // atomically sets enabled RX topics (updates sender-side CFTs)
    GW_SET_TOPIC_PRIORITY,   // moves a topic between High_* and Low_* WAN channels
    GW_SET_REPORT_SELECTION  // C2 per-source report topic toggle
};

struct GatewayControlRequest {
    string request_id;
    string target_node;
    GatewayControlOp operation;
    sequence<string, 16> teams;
    sequence<string, 64> topics;
    string topic_name;
    string priority;      // "high" | "low"
    string source_node;
    boolean enabled;
    string expected_state;
};

struct GatewayControlReply {
    string request_id;
    string source_node;
    boolean accepted;
    uint64 state_revision;
    string message;
};
```

### C2 Desired State on `High_State` (`TRANSIENT_LOCAL`) + `platform_gw_control.py`
- C2 **never** reaches across the WAN to directly mutate a remote router.
- Instead, C2 publishes desired **Team Assignment state** (`Team`, type `TeamAssignment`, keyed per
  platform) on **`High_State`** (`RELIABLE` + `TRANSIENT_LOCAL` + `KEEP_LAST(1)`).
- **Why this wins in DDIL:**
  - Survives long blackouts, `DEAD` rediscovery, and platform reboots automatically
    (latest desired team replays on reconnect).
  - Local platform autonomy retains sole authority over its router—it can override teams
    or shed topics while disconnected, and reconcile with C2's desired state on reconnect.
  - Closed-loop confirmation: C2 compares desired team (`High_State`) against each node's
    reported `RouterHealth.team_partition` / `RouterConfig`.
- **Platform Gateway Controller (`platform_gw_control.py`, replacing `platform_mesh_control.py`):**
  subscribes on the local platform LAN to `Team` (`TeamAssignment`), `GwLinkStats`,
  `GwMeshStatus`, and `GwStatus`, and issues `GatewayControlRequest` commands via
  `rti.rpc.Requester` (`service_name = "GatewayControl"`). Default users get C2-driven
  teams and local link/mesh awareness out of the box, while advanced users can extend or
  replace it with their own onboard autonomy policy.

---

## 3. Single Source of Truth Config + Web Config GUI (No Extra YAML Layer)

Avoid introducing another YAML config layer—**Routing Service XML + `act_qos_profiles.xml`
parameterized with native `$(VAR)` environment variables** remains the single source of
truth:

1. **Startup / static config (Web GUI → XML `$(VAR)` / `.env`):**
   - Node & network parameters (`NODE_NAME`, `NODE_ROLE`, `LAN_DOMAIN`, `WAN_DOMAIN`,
     `WAN_PEER_V6_*`, `WAN_BANDWIDTH_BPS`, `WAN_TIMEOUT_SEC`, initial teams) live as
     native `$(...)` variables in the XML and a clean `.env` file.
   - **Visual 2×3 Topic Matrix (`High / Low × Event / State / Periodic`):** the Web GUI
     optionally auto-discovers live topics on the user's LAN domain and lets the user
     assign each topic to a cell, direction (`TX`/`RX`/`Both`), and audience
     (`Global`/`Team`/`Control`/`Addressed`).
   - **Validate & Export:** runs `preflight` + Connext `QosProvider` validation inline and
     exports a self-contained runnable bundle (Routing Service XML + `GatewayTypes.xml` +
     `act_qos_profiles.xml` + `.env` + launch command).
2. **Runtime control (Web GUI → DDS `GatewayControlRequest` / `Reply`):**
   - Team changes (publishing desired `TeamAssignment` on C2 `High_State`, or local
     `SET_TEAMS`), subscription toggles (`SET_SUBSCRIPTIONS`), and priority switches
     (`SET_TOPIC_PRIORITY`) execute live without editing files or restarting routers.

---

## 4. Developer Experience & Operational Polish

1. **Actionable "Why isn't my topic flowing?" diagnostics (`--doctor` + UI status):**
   - Surface explicit per-topic state (waiting for LAN publisher/type, matched LAN,
     filtered by audience/team, peer `STALE`/`DEAD`, key/payload rejected) with zero
     silent drops.
2. **Named Radio Presets (preventing QoS footguns):**
   - Ship 3–4 tested XML presets (`tactical_rf_2mbps`, `constrained_rf_256kbps`,
     `satcom_high_latency`, `bench_loopback`) selectable via one env var / dropdown,
     keeping bandwidth, `fast_heartbeat_period`, `max_heartbeat_retries`, and `LIFESPAN`
     consistent automatically.
3. **2-Minute Laptop Quickstart (no EMANE required):**
   - Provide one `docker compose up` + `.env` loopback example with a tiny copy-pasteable
     Python producer/consumer demonstrating a brand-new custom topic (write, `dispose`,
     revival, and `SET_TEAMS`), hiding `NDDSHOME`/`LD_LIBRARY_PATH`/`NDDS_QOS_PROFILES`
     plumbing inside the entrypoint.
4. **Safe default logging & disk caps:**
   - Default to `INFO` (not per-500 ms `DEBUG` `presence_mesh_peer` lines) with log
     rotation / size caps so overnight runs cannot exhaust disk.
5. **Clean, neutral naming:**
   - Use neutral public names (`gateway.*`, `GATEWAY_QOS_LIB`, arbitrary node names)
     instead of internal `act.*` / `Control_20` / `Platform_30` assumptions.

---

## 5. Phased Implementation Checklist

1. **Milestone U1 — Unlock Monitoring for Custom Binary-`WanFrame` Topics (Done):**
   - Remove the `monitoring != "false"` restriction for `static` custom bindings in
     `GatewayModel.cxx` when `six_topic_union` (binary `WanFrame`) is active.
   - Add an isolated test proving 2 custom non-ACT topics + `act.monitoring=true` get
     full `RouterHealth`, passive RTT, `High_State` `RouterConfig`, and `GwMeshStatus`.
2. **Milestone U2 — Connext Request-Reply Control + Neutral `Gw*` Topics + `High_State` `TeamAssignment` (Done):**
   - Hard-cut over Routing Service from `ActRouterCommand`/`ActRouterCommandAck` to the
     RTI Connext Request-Reply API (`service_name = "GatewayControl"`, `rti::request::Replier`
     in `GatewayMonitor` and `rti.rpc.Requester` in Python clients).
   - Rename Routing Service monitoring topics from `ActRouter*` to neutral `GwMeshStatus`,
     `GwLinkStats`, `GwStatus`, and `GwDiagnostics`.
   - Move `Team` (`TeamAssignment`) to `High_State` (`TRANSIENT_LOCAL`) and replace
     `platform_mesh_control.py` with `platform_gw_control.py` (subscribing to `Team`,
     `GwLinkStats`, `GwMeshStatus`, `GwStatus` and sending `GatewayControlRequest` via
     `rti.rpc.Requester`).
3. **Milestone U3 — Web Config GUI (Config Tab Env/XML Editor + 2×3 Topic Matrix + Bundle Export) (Done):**
   - Extend the dashboard's **Config** tab to edit XML `$(VAR)` / `.env` + topic
     bindings, auto-discover LAN topics, run `preflight` + `QosProvider` checks, and
     export a runnable bundle.
4. **Milestone U4 — Package into Public Deliverable Repo (`references/public_deliverable`, In Progress):**
   - Submodule renamed from `references/legacy_harness` → `references/public_deliverable`
     (`https://github.com/rticommunity/rticonnextdds-usecases-act.git`, branch `dev`,
     checked out at `e1f0709`).
   - Extract clean `GatewayTypes.xml` (no ACT sim types), `libact_gateway_processor.so`,
     `act_qos_profiles.xml`, reference orchestrators (`platform_gw_control.py`,
     `c2_gw_control.py`, `mission_policy.yaml`), Web UI, and 5-minute Quickstart
     conforming to `references/public_deliverable/.clang-format`, `.clang-tidy`, and `LICENSE`.

---

## 6. Session Handoff (2026-12-10)

### Completed & Pushed to `main` (through `8dddb69`)
1. **Application-agnostic gateway & customer-example orchestrators (`bc2e12a`..`cf325c2`):**
   - Removed all ACT-specific mission-state sniffing, hardcoded topic priorities/scopes,
     and artificial caps from `GatewayModel`, `GatewayProcessor`, `GatewayMonitor`, and `run.py`.
   - Generalized `GatewayControl` LAN Request-Reply RPCs (`GW_SET_TEAMS`,
     `GW_SET_SUBSCRIPTIONS`, `GW_SET_SOURCE_SUBSCRIPTIONS`, `GW_SET_PUBLICATIONS`,
     `GW_SET_TOPIC_PRIORITY`, `GW_SET_BANDWIDTH_BPS`, `GW_SET_TOPIC_RATE`,
     `GW_GET_AVAILABLE_TOPICS`) and added first-class state fields (`active_teams`,
     `active_subscriptions`, `active_publications`, `async_bandwidth_bps`) on `RouterStatus`.
   - Added `harness_v2/config/mission_policy.yaml` + `harness_v2/scripts/gw_orchestrator_policy.py`
     (`MissionPolicy`, `PlatformMissionTracker`, `C2MissionTracker`, `GatewayControlClient`).
   - Consolidated C2 orchestration + `GET /api/gateway_topics` + live `GET/POST /api/platform_topics`
     into `gui/mesh_dashboard/server/c2_gw_control.py` (renamed from `mesh_bridge.py`,
     mirroring `platform_gw_control.py`).
   - Verified live over a 3-platform and 6-platform EMANE mesh + live browser screenshots
     (idle minimal filters, active-mission per-platform CFTs, UI toggle + `WAN filter verified on`).
2. **Standardized on `six_channel` binary `WanFrame` (`dde1962`, `58e0963`):**
   - Removed `two_topic_union` / `three_topic_union` / `WanEvent` / `WanStatus` from
     `router/routing_service/` (`GatewayModel`, `GatewayMonitor`, `GatewayProcessor`,
     `ConfigMain`, `run.py`) and updated `run_container_baseline.sh`, `delivery_config.py`,
     `system_config.py`, `gateway_config.py`, and `test_mesh_launcher.py`.
3. **Slides & block diagrams (`32672ce`, `d247f2d`):**
   - Added RTI-styled SVG diagrams `docs/slides/assets/connext-act-channels.svg` and
     `docs/slides/assets/connext-act-control-interface.svg` to `docs/slides/connext-act-overview.md`
     (13 landscape slides) and updated `docs/slides/connext-act-design-decisions.md` (PDF + PPTX).
4. **Public deliverable submodule (`8dddb69`):**
   - Renamed and initialized `references/public_deliverable` (`e1f0709`).

### Currently Uncommitted in Working Tree (Verified Green — Ready to Review & Commit)
- **RTI Coding Style & Disclaimer Headers:** Formatted all 8 C++ files in
  `router/routing_service/` with `clang-format 23.1.5` using
  `references/public_deliverable/.clang-format` and added the RTI example-code
  disclaimer header to all 15 deliverable files (C++, IDL, QoS XML, Python, YAML).
- **Removed `WriteParams::priority()` boilerplate:** Moved constant channel priorities
  (`High_* = 600`, `Low_Event = 300`, `Low_State = 250`, `Low_Periodic = 100`) into
  `<publish_mode><priority>` in `harness_v2/qos/act_qos_profiles.xml`; WAN writes in
  `GatewayProcessor.cxx` and `GatewayMonitor.cxx` now use plain `writer.write(frame)` /
  `dispose_instance(handle)` / `unregister_instance(handle)`.
- **Removed legacy combined-mode (`!independent_`) paths** from `GatewayProcessor.cxx`
  (`act.runtime_mode=independent` is now required).
- **Cleaned up 6-channel QoS inheritance & UDPv6 MTU in `act_qos_profiles.xml`:**
  - Replaced `rs_three_topic_*` hop (which inherited `<multi_channel>` and disabled
    writer-side CFTs unless explicitly cleared) with 3 direct semantic bases
    (`rs_six_topic_event_base`, `rs_six_topic_state_base` from `wan_event`;
    `rs_six_topic_periodic_base` from `wan_union_periodic`).
  - Parameterized `WAN_MESSAGE_SIZE_MAX` (default `1400`) in `<configuration_variables>`,
    `rs_six_topic_participant_v6`, `run_container_baseline.sh`, `delivery_config.py`,
    and `system_config.py`.
- **Connext AI issue logged:** Appended 2026-12-10 entry in
  `docs/connext-ai-issues/connext-ai-issues.md` documenting Connext 7.7.0's
  `bytes_per_token >= 1024` consistency requirement on `FlowControllerTokenBucketProperty`.
- **Verification on uncommitted tree:** `QosProvider OK`, 10/10 C++ unit tests
  (`router/run_tests.sh`), live `test_native_six_topic_custom_with_monitoring` E2E
  (sender-side CFT `pushed_samples == 0`, `256 kbps` bandwidth, `500 ms` TimeBasedFilter),
  8/8 `test_native_routing_config.py`, and 5/5 `test_mesh_launcher.py` all passed.

### Target Simplified Public Interface (Agreed for Next Session)
Before packaging into `references/public_deliverable`, simplify the LAN gateway surface to **1 Control Service + 1 Status Topic** and remove `GwDiagnostics` from the WAN:

1. **Control In — 1 LAN Request-Reply Service (`GatewayControl`, 5 ops, discriminated `union`):**
   - `GW_SET_PUBLICATIONS` (`sequence<GatewayPublication>`, `replace_all`): controls TX mute/unmute (`enabled`), channel/priority (`wan_channel`, `""` = unchanged, pattern-locked), and LAN `TimeBasedFilter` rate cap (`int32 min_separation_ms`, `-1` = unchanged, `0` = full rate, `>0` = ms) in one atomic RPC.
   - `GW_SET_SUBSCRIPTIONS` (`sequence<GatewaySubscription>`, `replace_all`): controls RX subscribe/unsubscribe (`enabled`) and node-wide (`all_sources`) vs. per-source (`source_nodes[]`) sender-side CFTs.
   - `GW_SET_TEAMS` (`sequence<string> teams`): active team tags & team CFTs.
   - `GW_SET_BANDWIDTH_BPS` (`uint32 bandwidth_bps`): live shared token-bucket pacing budget.
   - `GW_GET_TOPICS`: returns `publications[]`, `subscriptions[]`, `active_teams[]`, `async_bandwidth_bps` using the exact same structs.
2. **Status Out — 1 LAN DDS Topic (`GwStatus`, type `GatewayStatus`, keyed by `node`, `RELIABLE + TRANSIENT_LOCAL + KEEP_LAST(1)`):**
   - Consolidates `GwStatus`, `GwMeshStatus`, `GwLinkStats`, and `GwDiagnostics` into one coherent ~1 Hz (plus on-change) snapshot reusing `GatewayPublication` and `GatewaySubscription`.
3. **WAN Internal Traffic — `RouterHealth` & `RouterConfig` only:**
   - Remove `GwDiagnostics` from WAN routing; fold the 6 scalar process-health fields (`process_cpu_pct`, `process_rss_kib`, `dispatch_avg_us`, `dispatch_max_us`, `wan_writer_queue_depth`, `wan_reader_queue_depth` — ~24–32 bytes) directly into `RouterHealth`.
4. *(Note: working tree currently has an uncommitted `GW_SET_TOPIC_MIN_SEPARATION` → `GW_SET_TOPIC_RATE` rename; supersede or revert it when implementing the 5-op API above.)*

### Next Steps for New Session
1. Review and commit/push the uncommitted working tree (note: commit/push
   `docs/connext-ai-issues` submodule first, then re-pin in parent repo).
2. Migrate `references/public_deliverable` (on a branch of
   `rticonnextdds-usecases-act`) to the new `six_channel` `WanFrame` processor,
   cleaned QoS XML, LAN `GatewayControl` orchestrators, and updated public docs
   (`README.md`, `QUICKSTART.md`, `TECHNICAL_DETAILS.md`), checking `.clang-tidy`
   before publishing.
3. *(Optional)* Migrate legacy 2/3-topic tests in `router/routing_service/test_config.py`
   and `router/test_e2e/test_routing_service*.py` to `six_channel`.
