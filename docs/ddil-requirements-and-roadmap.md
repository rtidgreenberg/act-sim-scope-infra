# DDIL Data-Layer Requirements, Gap Analysis, and Next-Steps Roadmap

Date: 2026-12-07

This document captures the key technical requirements for a tactical-edge / robotics
distributed data layer operating in **DDIL** (*Denied, Degraded, Intermittent, and
Limited* communications) environments, compares them against the current ACT router
architecture baseline, and proposes a phased roadmap starting with full end-to-end
multi-platform mission and link-outage testing.

Related documents:
- [Public deliverable usability & control plan](public-deliverable-usability-plan.md)
- [DDIL end-to-end test results log](ddil-test-results-log.md)
- [Open WAN investigations](open-wan-investigations.md) (`WAN-01`–`WAN-04`)
- [Two-topic WAN migration plan](two-topic-wan-migration-plan.md)
- [Product / feature gaps](product-gaps.md) (`LP-1`–`LP-7`)
- [Routing Service native XML guide](../router/routing_service/README.md)

---

## 1. Extracted Domain Requirements & Terminology

### Architecture & Topology
- **Multi-tier data federation:** connecting heterogeneous tiers — individual robots /
  autonomous vehicles, forward-deployed tactical edge servers, and cloud root servers.
- **Data ownership & replication scope:** explicit rules for which tier owns a record
  and how far it replicates (local-only, team/edge, or fleet/cloud).
- **Local-first / offline-first operation:** every node continues operating autonomously
  while disconnected, then converges reliably when connectivity returns.
- **Common Operating Picture (COP) & C2 (Command & Control):** keeping operators and
  autonomous systems aligned in contested environments.

### DDIL Networking & Synchronization
- **Partitions as the normal case:** protocols designed for intermittent, low-bandwidth,
  high-latency, and comms-denied links rather than treating disconnects as rare errors.
- **Store-and-forward:** queueing data locally while offline and forwarding when links
  recover.
- **Delta sync:** transmitting only changes rather than full objects when links are
  constrained.
- **Prioritization & bandwidth-aware scheduling:** ensuring critical C2 commands and
  events overtake bulk telemetry and repair bursts.
- **DTN (Delay/Disruption-Tolerant Networking):** store-and-forward networking such as
  the Bundle Protocol for long disconnections.
- **Tactical comms realities:** tactical radios, mesh networks, **SATCOM** (satellite
  communications), jamming, and network churn.

### Consistency & Conflict Resolution
- **Distributed systems fundamentals:** consistency models, **CAP theorem**
  (Consistency, Availability, Partition tolerance), **causality** (ordering events by
  cause-and-effect rather than wall-clock time), and partition tolerance.
- **Conflict resolution & convergence:** deterministic merging after long partitions,
  including **CRDTs** (*Conflict-free Replicated Data Types*, e.g., Automerge, Yjs)
  and offline-first sync frameworks (e.g., CouchDB/PouchDB).
- **Consensus & Byzantine Fault Tolerance (BFT):** distributed consensus and handling
  compromised or untrusted nodes.

### Security & Adversarial Resilience
- **Identity & authentication:** **PKI** (*Public Key Infrastructure*), **mutual TLS
  (mTLS)**, key management, and hardware-backed identity (**TPM** — Trusted Platform
  Module, **HSM** — Hardware Security Module, secure enclaves).
- **Data protection:** encryption **in transit** (on the wire) and **at rest** (on
  disk), plus **data provenance** (verifying who created data and its custody).
- **Access control & labeling:** fine-grained authorization, **ABAC** (*Attribute-Based
  Access Control*), **MLS** (*Multi-Level Security*), **Cross-Domain Solutions (CDS)**,
  and data labeling/tagging.
- **Adversarial & zero-trust posture:** planning for node capture or compromise, **key
  revocation** under intermittent connectivity, and untrusted peers.

### Testing, Middleware & DoD Context
- **Emulation & chaos testing:** `tc`/`netem`, custom impairment tooling (our EMANE
  RF Pipe + CommEffect harness), modeling **partitions**, **reconnection storms**,
  **clock skew**, and **large-scale fleet behavior**.
- **Pub/sub middleware landscape:** NATS, MQTT, Kafka (Connext DDS sits in this space
  and should be positioned clearly against these alternatives).
- **DoD ecosystem:** **JADC2 / CJADC2** (*Combined Joint All-Domain Command and
  Control*), **RMF** (*Risk Management Framework*), and **ATO** (*Authority to Operate*).
- **Implementation stack:** Python + systems language (C++, Go, or Rust) targeting
  resource-constrained robots through cloud servers.

---

## 2. Alignment and Gaps vs. Current ACT Baseline

### Where our current architecture already aligns strongly
- **Prioritized WAN traffic & bandwidth-aware pacing:** XML Routing Service processor
  with shared `WanFrame` (schema 4, six-topic Event/State/Periodic families), priority
  bands, shared flow controller, and production zlib compression (`BEST_SPEED`,
  threshold 0).
- **Dynamic replication scoping:** sender-side Content-Filtered Topics (CFTs) driven by
  `audience.destination_ids` (platform, team, global, control) without tearing down or
  recreating DDS partitions.
- **Local-first autonomy & real RF emulation:** platforms continue executing missions
  locally during blackouts; EMANE RF Pipe + CommEffect + delivery audit + dashboard
  provide real impairment testing rather than toy mocks.
- **Matching implementation stack:** C++ router/processor + Python applications,
  orchestration, and test harnesses.

### Key gaps and next-horizon challenges
1. **End-to-end fleet outage behavior is not yet stress-tested on the latest baseline:**
   we have strong isolated/unit gates for the schema-4 six-topic `WanFrame` + zlib +
   transient-local `P2_State` changes, and earlier 5-workflow live mission gates on the
   three-topic deployment, but we have not yet run sustained multi-platform link-kill
   and simultaneous reconnection-storm tests end to end with active missions.
2. **Two-tier vs. three-tier federation:** current topology is `Control_20` ↔
   `Platform_30..35`. Multi-hop **Robot → Forward Edge → Cloud** routing, loop
   prevention, and edge buffering when cloud backhaul drops are not yet demonstrated.
3. **Restart-surviving store-and-forward (long partitions):** `P2_State` transient-local
   durability is in-memory; a source restart clears retained state and writer-restart
   instance-state recovery (Scenario B / `LP-1`) remains open.
4. **Reconnection storms & clock skew:** simultaneous fleet-wide recovery over a shared
   2 Mbps RF channel and clock drift between disconnected nodes have not been
   characterized systematically.
5. **Security & adversarial resilience:** DDS Security (PKI, RTPS encryption,
   governance/permissions), encryption at rest, key revocation during partitions, and
   cryptographically enforced ABAC/data labeling are deferred to later phases.
6. **Conflict resolution for multi-writer offline edits:** current flows are mostly
   single-writer-per-key; concurrent edits across disconnected tiers are not yet
   modeled.

---

## 3. Proposed Next-Steps Roadmap

This roadmap puts **end-to-end multi-platform mission + link-kill validation first** so
real runtime evidence drives what we fix and build next.

### Stage 1 — Full End-to-End Multi-Platform Mission & Link-Kill Baseline (Immediate)
**Goal:** Deploy the current architecture baseline (or run an isolated owned EMANE mesh)
with multiple platforms executing active missions, kill links for sustained periods, and
observe complete end-to-end behavior before adding new complexity.

- **Pre-step:** Confirm whether we are testing the currently deployed three-topic EMANE
  mesh or promoting the source-only six-topic `WanFrame` + zlib + transient-local
  `P2_State` baseline via the owned `run_mesh.sh down` → rebuild → `up` lifecycle.
- **Scenarios to run (Control_20 + 6 platforms, TEAM_A / TEAM_B, active missions):**
  1. **Single-platform sustained blackout during active mission:** assign orbit/waypoint
     mission, kill link (100% CommEffect loss or high pathloss) for 2–5 minutes while
     platform continues locally and generates contacts/status; restore link and verify
     presence (`ALIVE`), command/ACK delivery, `ContactReport` convergence (including
     contacts created and disposed during the outage), and zero stuck states.
  2. **Hub / C2 link blackout → fleet-wide reconnection storm:** sever `Control_20` from
     all 6 platforms simultaneously for 2–5 minutes during active multi-team missions,
     then restore all links at once. Measure:
     - time for all 6 peers to return `PRESENCE_ALIVE` / `ROUTER_OK`,
     - worst fresh C2 command RTT during the recovery burst,
     - `ContactReport` / `P2_State` convergence time and completeness,
     - `emane0` WAN bytes/s, NACK/repair bursts, and zero native errors / capture drops.
  3. **Team-isolation & partitioned peer-to-peer survival:** sever `Control_20` while
     keeping platforms on the same team connected; verify team-scoped traffic continues
     without C2, then reconnect C2 and verify mission reassignment / cancellation ACKs.
  4. **Mid-outage platform restart (honest baseline check):** restart one platform during
     or right after a blackout to observe exact current behavior (expected Init reset,
     cleared retained State, and what republish is required to recover).
- **Exit criterion:** Compact report under `debug/test_reports/` with measured recovery
  times, fresh command RTTs, delivery-audit completeness, and a ranked list of real
  bottlenecks observed under live multi-platform load.
- **Stage 1 status (2026-12-07, Runs 1–2):** Baseline 90–120 s link-kill, simultaneous
  6-platform reconnection storm, partitioned team survival, and managed platform restart
  all passed with **0 router errors** (see [ddil-test-results-log.md](ddil-test-results-log.md)).
  The dashboard CommEffect multi-pair overlay bug was fixed and live-verified.
- **Agreed canonical DDIL baseline test & sourcing (`ACT_SIM_WORKLOAD_PROFILE=worst_case_100kbps`, 2026-12-07):**
  - **Base 1 Hz operational data (~40.7 kbps/boat):** sourced from the local pcap and
    recorder workload analysis in [comms-workload-characterization.md](comms-workload-characterization.md)
    (March 2-platform cross-network capture + 2024-03-10 return-transit mission recorder;
    1 Hz primary status and mission/sensor topics, excluding the pathological 21.22 Mbps
    7-boat simulator fan-out).
  - **`ContactReport` instance-churn load (~53.8 kbps/boat):** sourced from a **verbally
    communicated operational use case** (100 ops/sec of keyed contacts created, updated
    every 2 s, and disposed as contacts come and go), formalized in
    [instance-churn-reconnect-test-plan.md](instance-churn-reconnect-test-plan.md) and
    [spikes/instance_churn_reconnect/README.md](../spikes/instance_churn_reconnect/README.md),
    and integrated into [platform_sim.py](../harness_v2/sims/platform_sim.py).
  - **Measured 6-platform live baseline (Run 7, 1x clock, `six_topic_union` + zlib +
    `[0-1]@` + Observability off):** `10.0 ops/s` per boat (`60` fleet ops/s: 12 creates
    + 36 updates at 2/4/6 s + 12 real `dispose_instance` at 8 s, ~96 active fleet
    contacts + 1 stationary contact/boat) → **94.5 kbps/boat** (`566.7 kbps` fleet
    application payload, `1,605 kbps` EMANE MAC TX = ~80% of the 2 Mbps RF Pipe,
    0 MAC drops, 0 discovery TX, 0 router errors).
  - **Adjacent profiles:** keep `ACT_SIM_WORKLOAD_PROFILE=nominal` (~40.7 kbps/boat,
    1 Hz contacts) for routine capacity/regression checks, and
    `ACT_SIM_CONTACT_OPS_PER_SEC=16.7` (`100` fleet ops/s, `150.9 kbps/boat`, 99% pipe)
    for full-pipe saturation stress.
- **Agreed DDIL store-and-forward pattern (`long-lease + LIFESPAN`, 2026-12-07):**
  - Decouple DDS endpoint matching from short-term link reachability: raise
    `WAN_TIMEOUT_SEC` (discovery lease + `max_heartbeat_retries`) so DDS endpoints stay
    matched across long comms-denied blackouts without SPDP/SEDP rediscovery storms,
    while `RouterHealth` (`PRESENCE_ALIVE` / `PRESENCE_STALE`) still provides ~2 s
    operator link-state visibility.
  - Pair long leases with **`LIFESPAN` QoS** on `P2_Event` commands (e.g., 10 min TTL)
    and allow the dashboard (`mesh_bridge.py`) to queue mission commands to
    `PRESENCE_STALE` platforms so Connext's `RELIABLE` + `KEEP_ALL` writer handles
    TTL-bounded store-and-forward delivery automatically on reconnect.
  - Use `fast_heartbeat_period = 0.5 s` on `rs_six_topic_p1_event` /
    `rs_six_topic_p2_event` so dropped commands under partial loss repair in ~1 s
    instead of waiting multiple 3 s heartbeat intervals.
- **Remaining Stage 1.5 gaps to close before Stage 2:**
  1. **Traffic & pcap alignment audit:** verify current live `emane0` message traffic
     (idle + active 6-platform missions) against previous pcap/MAC-RTPS accounting
     baselines to explain the ~1.28 Mbps nominal active-mission MAC TX before scaling.
  2. **> 300 s (`WAN_TIMEOUT_SEC`) blackout → `DEAD` → full rediscovery:** Runs 1–2
     stayed inside 120 s (`rediscovery=0`); test a 6-minute hub blackout to validate full
     SPDP/SEDP rediscovery, `P2_State` transient-local replay, and `P1_Event` repair.
  3. **Sustained degraded links (partial loss + narrow bandwidth):** test 15–30%
     CommEffect loss + 50–100 kbps cap during active missions (not just 0%/100% link
     kills).
  4. **Queued C2 commands & heavy state churn during blackout:** issue C2 commands and
     rapid `ContactReport` create/update/dispose churn *while* links are severed.

### Stage 2 — Reconnection-Storm Hardening & WAN Efficiency
**Goal:** Fix any bottlenecks surfaced by Stage 1 and close the core WAN efficiency
investigations (`WAN-01`–`WAN-04`).

- Budget per-node flow-controller pacing for the **shared** 2 Mbps RF medium (Run 1
  back-to-back outage + churn spiked aggregate MAC TX to 2.99 Mbps and caused an 11.86 s
  tail on `Platform_30`; clean 120 s storms stayed ≤ 2.00 Mbps and ≤ 1.03 s).
- Batch `reset_all_emane_impairments` per unique affected receiver so CommEffect
  simultaneous-restore tests reset in ~1–2 s instead of ~8.3 s.
- Complete `WAN-01` load/loss/radio qualification for production zlib compression.
- Audit and close `WAN-02` (RTPX announcements) and `WAN-03` (ServiceRequest channel
  dependencies).
- Evaluate **delta sync / digest reconciliation** vs. compressed full snapshots for
  large or high-churn state objects during reconnection storms.

### Public Deliverable Track (Parallel / Ahead of Stage 3)
See [public-deliverable-usability-plan.md](public-deliverable-usability-plan.md) for the
clean-sheet (zero-backward-compatibility) packaging plan for the public legacy-harness
repo:
- **U1:** Unlock `monitoring=true` for arbitrary custom binary-`WanFrame` topics.
- **U2:** Clean LAN-only Request/Reply (`GatewayControlRequest`/`Reply`: `SET_TEAMS`,
  `SET_SUBSCRIPTIONS`, `SET_TOPIC_PRIORITY`) + C2 desired `TeamAssignment` on `High_State`
  + thin optional local reconciler.
- **U3:** Web Config GUI (XML `$(VAR)` / `.env` editor, visual 2×3 Topic Matrix,
  `--doctor` diagnostics, named Radio Presets, bundle export — no extra YAML layer).
- **U4:** Neutral naming (`gateway.*`), safe `INFO` log rotation, 2-minute loopback
  Quickstart, and clean drop into the public legacy-harness repo.

### Stage 3 — Restart-Resilient Store-and-Forward & Clock-Skew / Conflict Resolution
**Goal:** Move from "survives link drops" to true "offline-first across restarts and
long partitions."

- **Persistent store-and-forward (`DDIL-02`):** compare three Connext 7.7 options so
  required events and latest state survive node reboots during long comms-denied
  windows:
  1. **Durable Writer History (DWH, SQLite)** directly on the existing `WanFrame`
     Routing Service writers (preferred first step — preserves single WAN participant,
     CFTs, zlib, and priority bands without hitting `LP-2`),
  2. **Persistence Service (PRS) per platform on the WAN domain** (parallel to RS due to
     `LP-2`, required if multi-hop peer-to-peer anti-entropy gossip is needed when the
     original source stays dead),
  3. **Local LAN-side PRS** paired with WAN DWH for clean robot-vs-WAN separation.
- **Clock skew audit (`DDIL-03`):** inject 30 s–5 min clock offsets between containers
  and verify what breaks (delivery audit, health/RTT, DDS source timestamps, LWW rules).
- **Conflict resolution (`DDIL-03`):** define and prototype deterministic convergence
  (causal versioning or CRDT-style merge) for any state that multiple disconnected
  nodes/tiers can modify.

### Stage 4 — DDS Security & Adversarial Resilience over DDIL
**Goal:** Bring security into the data layer and measure its real cost over constrained
tactical links.

- **Connext Security Plugins over EMANE (`DDIL-04`):** enable PKI authentication,
  RTPS payload encryption, and governance/permissions on the WAN union; measure wire
  overhead, handshake latency on reconnect, and reconnection-storm impact.
- **Node capture & key revocation (`DDIL-04`):** prototype revoking a compromised
  platform's credentials when peers are intermittently connected (CRL distribution,
  short-lived certs, or group rekeying).
- **Data labeling / ABAC & encryption at rest:** map classification/team/role tags onto
  `WanFrame` + DDS Security permissions, and encrypt persisted store-and-forward queues.

### Stage 5 — Three-Tier Federation & Architecture Positioning
**Goal:** Extend from 2-tier C2↔Platform to 3-tier Robot↔Edge↔Cloud and document clear
tradeoffs for external technical discussions.

- **Three-tier Routing Service chaining (`DDIL-05`):** Robot → Forward Edge Gateway →
  Cloud/C2 across two independent WAN links (e.g., tactical RF + intermittent SATCOM),
  verifying replication scoping, loop prevention, and edge buffering.
- **DDS vs. DTN / NATS / MQTT / CRDTs brief (`DDIL-06`):** an evidence-backed comparison
  mapping each DDIL requirement to what Connext DDS solves natively vs. where an edge
  or application layer is needed.

---

## 4. Technical Investigation Backlog

Companion to `WAN-01`–`WAN-04` in [open-wan-investigations.md](open-wan-investigations.md):

| ID | Investigation | Stage | Primary Question |
|---|---|---|---|
| DDIL-01 | Multi-platform blackout & reconnection storm | Stage 1–2 | How do command RTT, State convergence, and NACK/repair traffic behave when 6+ platforms with active missions recover simultaneously over 2 Mbps RF? |
| DDIL-02 | Restart-resilient store-and-forward | Stage 3 | What is the cleanest disk-backed mechanism to survive reboots during hours-long partitions without breaking Routing Service or `LP-1`/`LP-2` constraints? |
| DDIL-03 | Clock skew & multi-writer conflict resolution | Stage 3 | What fails under injected clock drift, and how should concurrent offline edits converge without relying on synchronized wall clocks? |
| DDIL-04 | DDS Security & key revocation over DDIL | Stage 4 | What are the wire/latency costs of Connext Security over RF, and how do we isolate a captured node when the mesh is partitioned? |
| DDIL-05 | Three-tier Robot → Edge → Cloud federation | Stage 5 | How do we chain Routing Service across two WAN hops with tier-scoped replication and edge store-and-forward? |
| DDIL-06 | DDS vs. DTN / NATS / MQTT / CRDTs positioning | Stage 5 | Where does Connext DDS win natively for DDIL robotics, and where should it pair with DTN or CRDT patterns? |
