# Connext ACT (Autonomous Collaborative Teaming) — Project Plan

**Date:** 2026-12-18  
**Status:** Engineering & packaging complete (300 commits, July–December 2026); ready for public release, architecture dissemination, marketing demo, and technical blog series.

---

## Use-Case Characterization & Baseline Assumptions

The ACT gateway architecture, WAN framing, QoS profiles, and EMANE test scenarios were baselined against empirical analysis of customer packet captures (PCAPs), recorder databases, and UMAA routing configurations (documented in [comms-workload-characterization.md](./comms-workload-characterization.md) and [comms-characterization-plan.md](./comms-characterization-plan.md)).

### Customer / PCAP Workload Baseline
* **Large Local LAN vs. Small Off-Platform Working Set:** Behind each node sits a rich local DDS ecosystem (~401 UMAA catalog topic/type registrations; 154 distinct topic names / 153 types seen in historical recordings), but only a **small off-platform working set** crosses the radio (**14 distinct direct-UMAA topic suffixes**, or aggregated `/umaaOutgoingStatus` + `/umaaOutgoingCommand` channels).
* **Sample Sizes:** Operational WAN samples are mostly small—**60 to 4,420 bytes** for direct-UMAA types (basic pose/velocity/speed status maxima are **104–332 bytes**; typical normal samples **100–500 bytes**; occasional mission/contact updates **1.5–4.4 KB**), not multi-megabyte blobs.
* **Publication Rates & Patterns:**
  * Primary vehicle status (pose, velocity, speed): **~1 Hz** (measured **0.987 Hz** average).
  * Contact-set elements: **~0.78 updates/s** aggregate with keyed add/update/dispose lifecycle.
  * Mission plans, waypoints, and commands: **sparse, bursty, and reliability-critical**.
* **Cross-Network Bandwidth Calibration:**
  * Clean 3-node cross-network calibration (1 CCS + 2 platforms): **376.04 kbps** as captured (including alternate-locator sends and leaked discovery), with **198.64 kbps** strictly in user DATA-bearing frames between the three cross-network IPs.
  * Pathological 7-boat simulator capture (**21.22 Mbps**, 94.6% user DATA) was identified as simulator geospatial/nav fan-out contamination rather than an endpoint-discovery explosion—explicitly separated from the clean operational baseline.
* **Discovery vs. Steady-State Separation:** Mid-run captures showed participant announcements without endpoint announcements; startup and rejoin discovery must be characterized independently from steady-state telemetry.

### Key Architectural & Experimental Assumptions
* **Topology & Scale:** 1 Command & Control (C2 / Control) node + $N$ autonomous platforms (calibrated at 2–5 nodes in EMANE, designed to scale to 7–8+ platforms). Each node runs a local LAN domain (isolated behind its gateway) and shares a single constrained WAN domain (`200`) over `emane0`.
* **In-Band Operational C2:** Operational commands, team assignments, and dynamic routing updates ride the **same constrained RF link** as bulk telemetry and are subject to DDIL impairment. Only test-rig orchestration (Docker lifecycle, EMANE event injection) is out-of-band.
* **Local Autonomy First (No Split-Brain):** C2 publishes desired state (`High_State` / `TRANSIENT_LOCAL`), while each platform's local controller owns its gateway via LAN-only Request-Reply RPC—allowing platforms to operate and shed load autonomously during blackouts and reconcile on reconnect.
* **Unsecured Dev/Test, Deployment-Time Security:** Performance, discovery, and EMANE characterization run **unsecured** for full packet-level observability; DDS Security is treated as a deployment-tier switch (tracked in Phase 9) with a known passive-visibility degradation ladder ([decisions-and-risks.md](./decisions-and-risks.md)).
* **Zero-Schema WAN Assumption:** Gateways should not require compiling or distributing customer application IDL/types into the WAN transport layer; binary `WanFrame` + `AutoKeyCodec` + `<auto_topic_route>` decouples the WAN fabric from evolving LAN data models.
* **External Distribution Guardrail:** Customer-derived PCAP findings remain internal reference material and are excluded from the sanitized public deliverable exported by [export_public.sh](../scripts/export_public.sh).

---

## Part 1: Completed Work (Phases 1–5)

### Phase 1 — Technical Investigations & Gap Analysis (`Completed`)
* **DDIL Requirements & Middleware Positioning:** Captured tactical-edge DDIL requirements (multi-tier federation, store-and-forward, prioritization, causality, security/MLS) and mapped Connext DDS capabilities against alternatives in [ddil-requirements-and-roadmap.md](./ddil-requirements-and-roadmap.md), [zenoh-router-feature-inventory.md](./zenoh-router-feature-inventory.md), and [zenoh-vs-act-router-feature-gaps.md](./zenoh-vs-act-router-feature-gaps.md).
* **WAN Architecture & Schema Tradeoffs:** Evaluated 2-topic, 3-topic, and 6-channel WAN layouts, union vs. typed serialization, and schema propagation strategies in [wan-topic-tradeoffs-2026-11-12.md](./wan-topic-tradeoffs-2026-11-12.md), [wan-schema-propagation-options.md](./wan-schema-propagation-options.md), and [open-wan-investigations.md](./open-wan-investigations.md).
* **Comms & Traffic Characterization:** Defined WAN workload, passive RTPS traffic accounting, and delivery-audit semantics in [comms-workload-characterization.md](./comms-workload-characterization.md), [traffic-accounting-design.md](./traffic-accounting-design.md), and [delivery-audit-framework.md](./delivery-audit-framework.md).
* **RTI Product Gaps & AI Validation Log:** Documented 7 long-pole product asks (`LP-1` through `LP-7`, covering Routing Service ISC, Persistence Service sync, RTPS Analyzer contract, participant-partition diagnostics, per-sequence ACK/NACK telemetry, and SPDP2 metadata) in [product-gaps.md](./product-gaps.md) and empirical Connext 7.7 corrections in [connext-ai-issues/](./connext-ai-issues/).

---

### Phase 2 — Technical Spikes (`Completed` — 38 Empirical Proofs in [`spikes/`](../spikes/))
All major architectural choices were validated with isolated wire-level or runtime spikes before production integration:

| Track | Key Spikes Completed | Key Outcome / Decision |
|---|---|---|
| **Discovery & Partitioning** | `spdp2_delayed_enable`, `spdp2_partition_visibility`, `spdp2_wan_lan_mix`, `cpp_partition_discovery`, `dp_partition_monitor`, `partition_retarget`, `c2_peer_bootstrap`, `routing_service_lbed`, `routing_service_peer_api` | Validated explicit unicast UDPv4 `initial_peers`, `MASK_NONE` on WAN, participant-partition invisibility (`LP-5`), and zero-reannounce dynamic filtering. |
| **WAN Framing, Schema & Compression** | `binary_wan_auto_keys`, `binary_wan_compression`, `full_union_compression`, `serialized_wan_envelope`, `three_topic_wan`, `two_topic_union_adapter`, `topic_layout`, `type_discovery`, `discovered_union_catalog`, `union_auto_qos`, `wan_dp_route_tradeoffs`, `wan_topic_discovery` | Converged on schema-5 **Binary `WanFrame`** (`sequence<octet, 65536>`) with `AutoKeyCodec` and `ZLIB` compression—zero application types on WAN. |
| **DDIL Recovery & Instance Lifecycle** | `isc_recovery`, `instance_churn_reconnect`, `instance_state_resources`, `contact_disposal_timing`, `reader_instance_purge`, `disable_positive_acks`, `preemptive_acknack` | Proved native ISC limits (`LP-1`), validated `TRANSIENT_LOCAL` `KEEP_LAST(1)` state replay across blackouts, and tuned fast heartbeat / positive-ACK strategies. |
| **Routing Service & Gateway Mechanics** | `rs_auto_topic_route`, `topic_subscriptions`, `qos_alias`, `matched_endpoints`, `xml_channel_env_vars` | Proved zero-schema `<auto_topic_route>` discovery, single-`QosProvider` XML alias resolution, and pure-XML 6-channel topic mapping via `$(VAR)` env vars. |
| **Link Health, Accounting & EMANE** | `presence`, `link_probe`, `link_stats_cost`, `mac_rtps_accounting`, `write_drop_accounting`, `emane_feasibility`, `wis_mesh_dashboard` | Replaced active probes with passive RTT piggybacked on `RouterHealth`, validated EMANE RF Pipe + CommEffect containers, and measured RTPS overhead. |

---

### Phase 3 — Architecture & Core Implementation (`Completed`)
* **Evolution to Clean-Sheet Routing Service Gateway:** Iterated from an initial custom C++ router prototype (isolated to [`custom_router/`](../custom_router/)) to a zero-dependency standalone RTI Routing Service processor plugin in [`router/`](../router/) (documented in [public-deliverable-usability-plan.md](./public-deliverable-usability-plan.md)).
  - [Gateway processor simplification plan](./gateway-processor-simplification-plan.md): P1-P16, phased changes and qualification gates.
* **Symmetric 6-Channel Binary WAN Contract:** Standardized on 3-High / 3-Low WAN channels (`High_Event`, `High_State`, `High_Periodic`, `Low_Event`, `Low_State`, `Low_Periodic`) using binary `WanFrame`, `AutoKeyCodec`, `ZLIB`, `MASK_NONE`, and XML-only configuration profiles.
* **Dynamic Control & Local Autonomy:** Implemented the LAN-only 5-op Request-Reply `GatewayControl` RPC (`SET_TEAMS`, `SET_SUBSCRIPTIONS`, `SET_TOPIC_PRIORITY`, `SET_REPORT_SELECTION`, `GET_AVAILABLE_TOPICS` + live `TimeBasedFilter` and bandwidth control), paired with C2 desired state on `High_State` (`TRANSIENT_LOCAL`) and local platform reconcilers (`c2_gw_control.py` / `platform_gw_control.py`).
* **Containerized EMANE Testbed & Reference Example:** Built the Docker Connext 7.7 image ([`docker/`](../docker/)) and cleaned/standardized the reference mesh & EMANE CommEffect harness in [`example/`](../example/).
* **Mission-First Mesh Dashboard:** Built and redesigned the real-time web UI in [`gui/mesh_dashboard/`](../gui/mesh_dashboard/) with Mission-first 4-tab layout, persistent network/CommEffect controls, calibrated `GwLinkThresholds`, WAN traffic charts, Config Builder, Delivery audit tab, and automated unit + Playwright E2E tests.

---

### Phase 4 — Code, System, and Readiness Reviews (`Completed`)
* **Exhaustive Router & Harness Review (2026-08-11):** Audited C++ unit and Python E2E suites; fixed high-severity issues (`H1`–`H4`) and validated write-drop accounting — [review-2026-08-11-harness-v2-and-router.md](./review-2026-08-11-harness-v2-and-router.md).
* **Scale & Analysis Readiness Review (2026-09-09):** Evaluated 8-platform scaling limits, host-networking isolation gaps, and EMANE prerequisites — [review-2026-09-09-scale-and-analysis-readiness.md](./review-2026-09-09-scale-and-analysis-readiness.md).
* **DDIL Multi-Run E2E Test Campaign:** Executed and logged Runs 1–14 across blackouts, churn, and degraded links — [ddil-test-results-log.md](./ddil-test-results-log.md).
* **Full System Test & Breakage Review (2026-12-14):** Ran all unit/E2E suites plus 7 live 5-node EMANE stress scenarios (`S1`–`S7`: asymmetric loss, 64 kbps cap, 100% blackout recovery, rapid link flap, overlapping multi-profile impairments, invalid inputs, container restart) and fixed the discovered bugs (`Bug #1`–`#6`) in subsequent commits — [system-test-review-2026-12-14.md](./system-test-review-2026-12-14.md).

---

### Phase 5 — Public Packaging, Enablement Assets & Internal Solutions Review (`Completed`)
* **Code Quality, Doxygen & Legal Hygiene:** Formatted C++ to RTI style, added Doxygen reference docs, trimmed QoS XML to customer-deliverable profiles, decoupled public runtime from `debug/scripts` and `custom_router`, and standardized 2026 RTI Connext license headers across all public deliverables.
* **Repeatable Public Export Pipeline:** Created [export_public.sh](../scripts/export_public.sh) and [`scripts/public_templates/`](../scripts/public_templates/) to generate a sanitized tree targeting `rticommunity/rticonnextdds-usecases-act` with automated secret/internal-path/license-header checks.
* **Slide Decks:** Authored and exported landscape Marp decks (`.md`, `.pdf`, `.pptx`) in [`docs/slides/`](./slides/) and [`docs/slides/v2/`](./slides/v2/) covering Overview, Gateway Architecture, Design Decisions, Discovery Strategies, DDIL Recovery, Bandwidth Optimization, and Marketing.
* **Internal Solutions Architecture Feedback** *(Completed prior to dissemination)*:
  - [x] Architecture review with **Mark Swick**
  - [x] Architecture review with **Will Coleman**
  - [x] Incorporated Solutions feedback into the final gateway architecture, 6-channel WAN contract, and overview decks
- [ ] **Gather & Synthesize Selected Customer Feedback**
  - Walk target customers and field engagements through the public ACT reference architecture, 6-channel WAN contract, and EMANE/dashboard workflow:
    - [ ] **Joe Moder — NSWC41** (Original team that did the 8-boat swarm; interested in meeting, planning for January)
    - [ ] **Jason Upchurch — HavocAI**
    - [ ] **Mark Shanks — Metron** (Mentioned discovery issues on office hours call; send to them to assist/get feedback)
    - [ ] **Michael Gracia — HII** (Talked at UMAA seminar in Norfolk; having similar challenges)
  - [ ] Collect structured feedback on workload fit (topic/type patterns, sample sizes, RF constraints), deployment gaps (security/MLS, integration with existing LAN apps), and usability of the XML config and `GatewayControl` RPC.
  - [ ] Feed validated customer findings back into the v2 backlog (Phase 9), RTI product-gap priorities (`LP-1`–`LP-7`), and upcoming blog/demo messaging.

---

## Part 2: Future Work & Dissemination Plan (Phases 6–9)

### Phase 6 — Engineering Release & Architecture Dissemination (`Next Up`)
**Goal:** Publish the clean-sheet Connext ACT gateway & example to the public RTI community repository and disseminate the technical architecture internally and externally.

- [ ] **Pre-Publish Clean-Room Verification**
  - [ ] Run `bash scripts/export_public.sh /tmp/public-export-verify` and confirm zero sanitization or license-header warnings.
  - [ ] Execute a fresh build + smoke test from the exported tree only (Docker build, C++ unit tests, live 5-node EMANE mesh launch, and dashboard verification) to confirm zero hidden dependencies on internal files.
- [ ] **Push to Public ACT Repository (`rticommunity/rticonnextdds-usecases-act`)**
  - [ ] Push sanitized commit / open PR with `router/`, `example/`, `gui/mesh_dashboard/`, `docker/connext-7.7/`, curated `docs/slides/`, `README.md`, and `LICENSE`.
  - [ ] Tag initial public release (e.g., `v2.0.0`) with release notes summarizing the zero-schema Routing Service gateway architecture.
- [ ] **Disseminate Technical Architecture**
  - [ ] Share the public repo, [connext-act-overview.pdf](./slides/v2/connext-act-overview.pdf), [connext-act-gateway.pdf](./slides/connext-act-gateway.pdf), and [connext-act-design-decisions.pdf](./slides/connext-act-design-decisions.pdf) with Field Engineering, Solutions Architects, and Product Management.
  - [ ] Hold an internal architecture walkthrough / brown-bag session covering the 6-channel binary `WanFrame`, `GatewayControl` RPC, and EMANE testbed.
  - [ ] Deliver the prioritized product-gap brief ([product-gaps.md](./product-gaps.md), `LP-1`–`LP-7`) to RTI Core/Infrastructure Engineering for roadmap intake.
- [ ] **Gather Internal Technical Feedback (Engineering, R&D, etc.)**
  - [ ] Meet with Core Engineering, Routing Service, and R&D teams to review the 6-channel binary `WanFrame` architecture, QoS profile design, and empirical spike findings.
  - [ ] Validate technical workarounds, review long-pole product gaps ([product-gaps.md](./product-gaps.md), `LP-1`–`LP-7`), and align on Connext roadmap direction before external rollout.
- [ ] **Gather Marketing Feedback**
  - [ ] Review positioning, value propositions, target personas, and demo/blog narratives with Marketing using [connext-act-overview.pdf](./slides/v2/connext-act-overview.pdf) and [connext-act-marketing.pptx](./slides/connext-act-marketing.pptx).
  - [ ] Align terminology, competitive differentiation, and external-safe proof points before customer walkthroughs, demo recording (Phase 7), and blog drafting (Phase 8).
- [ ] **Gather & Synthesize Customer Feedback**
  - [ ] Walk target customers and field engagements through the public ACT reference architecture, 6-channel WAN contract, and EMANE/dashboard workflow.
  - [ ] Collect structured feedback on workload fit (topic/type patterns, sample sizes, RF constraints), deployment gaps (security/MLS, integration with existing LAN apps), and usability of the XML config and `GatewayControl` RPC.
  - [ ] Feed validated customer findings back into the v2 backlog (Phase 9), RTI product-gap priorities (`LP-1`–`LP-7`), and upcoming blog/demo messaging.

---

### Phase 7 — Marketing Enablement & Demo Delivery
**Goal:** Equip Marketing and Sales/Field teams with a repeatable, compelling live and recorded demonstration of Connext DDS operating in contested DDIL environments.

- [ ] **Finalize Demo Storyboard & Script (5–7 min flow)**
  - [ ] **Act 1 — Minimal Baseline & Low-Discovery Restart:** Launch the 5-node containerized EMANE mesh with platforms requesting minimal data; highlight the quiet baseline on the network graph and WAN traffic chart. Restart a platform live and point out the minimal discovery traffic on the wire (explicit unicast `initial_peers`, `MASK_NONE`, zero-schema WAN endpoints).
  - [ ] **Act 2 — Mission Assignment & Dynamic Data Growth:** Assign platforms to a mission/team (`TEAM_A`) and activate mission-specific topics/subscriptions; watch the network graph and WAN traffic chart visibly ramp up as platforms exchange richer mission and team data. Demonstrate live runtime shaping (`TimeBasedFilter`, topic priority promotion, bandwidth cap) without restarting any application.
  - [ ] **Act 3 — Link Degradation & Correlated Protocol Stats / Link Health:** Inject RF impairment via CommEffect (e.g., asymmetric 50% loss + 64 kbps cap); watch graph edge colors degrade and correlate directly with `GwLinkStats` protocol telemetry (NACKs, repairs, passive RTT, calibrated `GwLinkThresholds`) while reliable `High_Event` commands stay at 100% delivery and best-effort `Low_Periodic` sheds gracefully.
  - [ ] **Act 4 — 100% Blackout & Automatic Recovery:** Trigger a full blackout on `Platform_30`, issue team/mission changes while disconnected, restore the link, and show `PRESENCE_STALE → PRESENCE_ALIVE` recovery (~1.7 s) with `High_State` and `High_Event` store-and-forward convergence.
- [ ] **Produce Marketing Assets**
  - [ ] Record a narrated 1080p demo video using the live dashboard + EMANE harness for trade shows, webinars, and web embeds.
  - [ ] Align [connext-act-marketing.pptx](./slides/connext-act-marketing.pptx) with the final 4-tab Mission Dashboard screenshots and verified EMANE benchmark numbers.
  - [ ] Package a "Demo-in-a-Box" quickstart guide so Field Engineers can spin up the live demo on any Docker-capable Linux/AWS host in minutes.

---

### Phase 8 — Technical Documentation: 4-Part Blog Series
**Goal:** Publish four standalone, deeply technical blog posts translating the empirical spike and architecture work into developer-facing thought leadership.

| # | Proposed Title | Core Technical Narrative | Primary Repo Sources |
|---|---|---|---|
| **1** | **Discovery Across a Shared Network** | Why default multicast SPDP breaks down over shared tactical RF/WAN links; explicit unicast `initial_peers`, `MASK_NONE` / zero-schema WAN endpoints, isolating LAN discovery from WAN discovery, and minimizing discovery chatter at scale. | [dds-discovery-strategies.md](./slides/dds-discovery-strategies.md), [startup-optimization.md](./slides/startup-optimization.md), `spikes/spdp2_*`, `spikes/wan_topic_discovery` |
| **2** | **Dynamic Control of Data** | Controlling what crosses a constrained link *at runtime* without touching application code: LAN-only Request-Reply `GatewayControl` RPC, sender-side Content-Filtered Topics (CFTs) for team/topic routing, live `TimeBasedFilter` rate shaping, dynamic High/Low channel priority promotion, and desired-state reconciliation (`High_State`) so local autonomy never split-brains with C2. | [public-deliverable-usability-plan.md](./public-deliverable-usability-plan.md), [adaptive-runtime-tuning.md](./slides/adaptive-runtime-tuning.md), `spikes/topic_subscriptions`, `spikes/partition_retarget` |
| **3** | **DDIL Data Handling Strategies** | Separating traffic by delivery semantics into symmetric High/Low `Event`, `State`, and `Periodic` channels; `TRANSIENT_LOCAL` `KEEP_LAST(1)` state snapshots vs. `RELIABLE` `LIFESPAN`-bounded events vs. `BEST_EFFORT` telemetry; fast heartbeats, positive-ACK tuning, passive RTT / `RouterHealth` liveliness, and surviving 100% blackouts without reconnection storms. | [ddil-recovery.md](./slides/ddil-recovery.md), [event-state-telemetry.md](./slides/event-state-telemetry.md), [system-presence-liveliness.md](./slides/system-presence-liveliness.md), [ddil-test-results-log.md](./ddil-test-results-log.md) |
| **4** | **Zero-Schema Binary Framing & Validating Tactical DDS with EMANE** | Decoupling application data models from WAN infrastructure via Routing Service `<auto_topic_route>`, binary `WanFrame`, `AutoKeyCodec`, and `ZLIB` compression—plus how to build a reproducible, container-isolated EMANE + CommEffect testbed to empirically prove delivery, latency, and bandwidth claims. | [bandwidth-optimization.md](./slides/bandwidth-optimization.md), [wan-schema-propagation-options.md](./wan-schema-propagation-options.md), [system-test-review-2026-12-14.md](./system-test-review-2026-12-14.md), `spikes/binary_wan_*` |

**Blog Execution Workflow (per post):**
- [ ] Outline & technical review (verify QoS snippets, numbers, and diagrams against repo configs/results).
- [ ] Draft prose and adapt SVG diagrams from [`docs/slides/v2/assets/`](./slides/v2/assets/).
- [ ] Link directly to runnable configs and code in `rticommunity/rticonnextdds-usecases-act`.
- [ ] Editorial/marketing review and staged publication (e.g., 1 post every 1–2 weeks).

---

### Phase 9 — Optional Follow-On / v2 Backlog

#### Future technical investigations

**[Gossip-based peer discovery](./gossip-discovery-design.md)**

- [ ] Generate overlapping unicast seed lists from platform IDs, group size and overlap. Check connectivity with missing platforms and compare local windows with and without distant seeds.
- [ ] Test `add_peer` and discovered-participant checks in Routing Service. Consolidate changes on each heartbeat, cap additions per pulse and compare synchronized restarts with and without per-ID offsets.
- [ ] Run the [six-platform EMANE comparison](./roadmap.md#s6-backlog-overlapping-unicast-seeds-and-gossip-based-peer-discovery) against static and C2-assisted discovery. Measure convergence time, peak traffic and total bytes at startup and after a network partition.

**[ROS 2 integration](./ros2-integration-design.md)**

- [ ] Bridge two independent robot domains without modifying their applications. Compare preserving ROS 2 wire names with automatic LAN-side topic and type name mangling. Check for double mangling and verify subscriber delivery.
- [ ] Prototype C2 output for two robots publishing unkeyed `/odom`: dynamically generated keyed fleet wrappers, standard per-robot ROS 2 namespaces or both. Test startup without a local message definition.
- [ ] Verify independent latest values, disposal and restart for each robot. Compare delivery across Connext, Fast DDS and Cyclone DDS, and record endpoint counts and LAN traffic by output mode.

**Low-bandwidth plugin characterization**

- [ ] Investigate candidate low-bandwidth plugins using the
  [ACT workload reference](./comms-workload-characterization.md) and
  [characterization plan](./comms-characterization-plan.md). Compare plugin-enabled
  and baseline runs under matched low-rate scenarios; document compatibility,
  configuration requirements, delivered throughput, latency, reliability and
  recovery, and resource overhead. Separate ACT measurements from vendor claims
  and make no default-configuration change as part of this investigation.

#### Other follow-on tasks

- [ ] **Deployment-Tier DDS Security:** Enable DDS Security on the 6-channel WAN and characterize bandwidth/handshake overhead under EMANE impairment.
- [ ] **Larger-Scale Fleet Characterization:** Scale EMANE runs beyond 5–8 nodes to characterize multi-hop/mesh discovery and aggregate RF contention.
- [ ] **Track RTI Product Gaps (`LP-1`–`LP-7`):** Revisit Routing Service ISC integration (`LP-1`), Persistence Service sync across RS (`LP-2`), and participant-partition visibility (`LP-5`) as future Connext releases land.

---

## Summary Milestone Tracker

| Phase | Workstream | Status | Primary Deliverable | Exit Criterion |
|---|---|---|---|---|
| **1–2** | Investigations & 38 Spikes | **Done** | [`docs/`](./), [`spikes/`](../spikes/) | Architecture grounded in wire-level & runtime evidence |
| **3–4** | Gateway, EMANE, Dashboard & Reviews | **Done** | [`router/`](../router/), [`example/`](../example/), [`gui/mesh_dashboard/`](../gui/mesh_dashboard/) | All unit/E2E suites green; S1–S7 EMANE stress review resolved |
| **5** | Packaging & Slide Decks | **Done** | [export_public.sh](../scripts/export_public.sh), [`docs/slides/v2/`](./slides/v2/) | Sanitized export & landscape decks ready |
| **6** | Public Repo Push, Arch Dissemination & Feedback | **Planned** | `rticommunity/rticonnextdds-usecases-act` release, internal walkthrough & feedback logs (Eng/R&D, Marketing, Customer) | Clean-room build passes; repo live; `LP-1`–`LP-7` handed off; internal, marketing & customer feedback synthesized |
| **7** | Marketing Demo Delivery | **Planned** | Live demo script, 5–7 min video, updated marketing deck | Repeatable live demo + recorded asset delivered to Marketing |
| **8** | Technical Blog Series (4 Posts) | **Planned** | 4 published technical articles linked to public repo | All 4 posts reviewed, illustrated, and published |
| **9** | [Gossip Discovery & ROS 2 Investigations](#future-technical-investigations) | **Optional backlog** | Discovery benchmarks and ROS 2 interoperability results | Document measured tradeoffs, limitations and an adoption recommendation for each investigation |
