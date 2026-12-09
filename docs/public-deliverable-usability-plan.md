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
4. **Milestone U4 — Package into Legacy Harness Public Repo:**
   - Extract clean `GatewayTypes.xml` (no ACT sim types), `libact_gateway_processor.so`,
     `act_qos_profiles.xml`, reference reconciler, Web UI, and a 5-minute Quickstart.
