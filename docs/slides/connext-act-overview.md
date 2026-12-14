---
marp: true
theme: rti
paginate: true
size: landscape
title: Connext ACT — Architecture & Operational Overview
description: External architecture overview of Connext ACT WAN channels, WanFrame envelopes, discovery isolation, topic-filter intake, runtime control, and DDIL resilience
footer: "RTI Connext ACT | Architecture Overview | 2026-12-14"
style: |
  section { justify-content: flex-start; font-size: 22px; }
  section h1 { font-size: 36px; margin-bottom: 14px; }
  section img { display: block; margin: 0 auto; max-width: 100%; }
  section table { font-size: 18px; width: 100%; }
  section th, section td { padding: 7px 10px; }
  section th strong { color: #ffffff; }
  section blockquote { font-size: 20px; margin-top: 12px; }
  section.lead { justify-content: center; }
  section.lead h1 { font-size: 56px; margin-bottom: 10px; }
  section.lead h2 { color: #ffffff; font-weight: 600; font-size: 30px; margin-top: 4px; }
  section.lead p { color: #e2e8f0; font-size: 23px; margin-top: 14px; }
  .brand-act { color: var(--rti-orange); letter-spacing: 0.04em; }
  .pill-high { background: var(--rti-orange); color: #ffffff; padding: 2px 8px; border-radius: 4px; font-weight: 700; font-size: 16px; }
  .pill-low { background: var(--rti-blue); color: #ffffff; padding: 2px 8px; border-radius: 4px; font-weight: 700; font-size: 16px; }
---

<!-- _class: lead -->

# Connext <span class="brand-act">ACT</span>
## Architecture & Operational Overview

Resilient DDS across contested, intermittent radio links — with zero changes to your LAN applications

---

# What Connext ACT does

![width:880px](assets/connext-act-overview.svg)

- **Leave existing LAN apps untouched:** Each C2 and edge platform runs one **Connext ACT Gateway** (RTI Routing Service) on its isolated local DDS domain.
- **Send only what matters over the radio:** Gateways compress, prioritize, pace, and sender-filter selected topics across constrained WAN links.

---

# Three data patterns — no manual QoS tuning

| Data Pattern | Operational Meaning | Behavior Across Radio Drops | Typical Topics |
|---|---|---|---|
| **Event** | **Command or receipt** — every discrete message matters | **Reliable, keep all:** queued and retried in order until acknowledged across blackouts. | Missions, Command ACKs, Alerts |
| **State** | **Live status board** — only the latest value per item matters | **Reliable, keep latest per key:** newer updates replace older ones; latest state replays on rejoin or reboot. | Team assignments, Contact tracks, Config |
| **Periodic** | **Live gauge** — only the freshest reading matters | **Best effort, no retries:** stale samples drop immediately so old telemetry never clogs the link. | Position, Power, Heartbeats |

> **Intent-driven delivery:** Choose the pattern that matches how your system uses the data — the gateway applies proven tactical DDS QoS automatically.

---

# Six shared WAN channels: pattern × priority

| Priority Tier | **Event** (Reliable · All) | **State** (Reliable · Latest + Replay) | **Periodic** (Best Effort · Freshest) |
|---|---|---|---|
| <span class="pill-high">HIGH</span> **Mission-Critical** | **`High_Event`**<br>Missions, Command ACKs | **`High_State`**<br>Team assignments, Gateway config | **`High_Periodic`**<br>Platform position, Gateway health |
| <span class="pill-low">LOW</span> **Routine / Detail** | **`Low_Event`**<br>Routine discrete events | **`Low_State`**<br>Contact reports, tactical tracks | **`Low_Periodic`**<br>Diagnostics, power, subsystem detail |

- **Shared token-bucket budget:** `High_*` channels always preempt `Low_*` channels when radio capacity tightens.
- **Schema-free WAN:** All 6 channels carry fixed **`WanFrame`** envelopes — custom user topics cross the WAN with **zero WAN schema changes**.

---

# End-to-end flow across the 6 WAN channels

![width:880px](assets/connext-act-channels.svg)

- **Four-stage outbound protection:** `TimeBasedFilter` caps LAN TX rates, ZLIB shrinks payloads, sender-side CFTs drop unneeded peers, and the shared HPF pacer protects `High_*` traffic.
- **Transparent remote restore:** Receiving gateways decompress and republish native typed DDS samples onto the destination LAN.

---

# Inside `WanFrame`: binary payload + typed header

![width:880px](assets/connext-act-wanframe.svg)

- **DDS power without WAN schema coupling:** Serialized user samples ride inside a ZLIB-compressed `octet` payload (`MASK_NONE` on WAN), so application types evolve independently.
- **Full key, deletion & CFT semantics:** Auto-extracted `@key` fields (`source_id`, `original_topic`, `instance_id`) and `audience` stay in the typed header for `State` compaction, deletions, and sender CFTs.

---

# WAN discovery isolation & startup hygiene

![width:880px](assets/connext-act-discovery-isolation.svg)

- **Constant radio footprint:** Local LAN app churn and `TypeLookup` stay local; each gateway exposes just **1 WAN participant + 6 channel pairs** over bounded unicast peers.
- **No startup or reconnect storms:** Preemptive app NACKs are suppressed and discovery responses spread across `0–1 s`, while retaining SEDP so sender-side CFTs suppress unwanted traffic.

---

# Topic filter intake & dynamic runtime control

![width:880px](assets/connext-act-topic-intake.svg)

- **Pull topics in via topic filter:** Native `<auto_topic_route>` (`allow`/`deny` filters) matches local LAN apps on demand, auto-discovers types/QoS, and keeps `Gw*`/`DCPS*` on the LAN.
- **Control dynamically from there:** Local orchestrators read `GwStatus` / `GW_GET_TOPICS` and steer TX mute, `High_*`/`Low_*` channel, rate caps, teams & RX CFTs live via `GatewayControl`.

---

# Clean product boundary: LAN control & status

![width:880px](assets/connext-act-control-interface.svg)

- **Application-agnostic gateway:** Connext ACT owns WAN transport mechanics; your local controller owns mission phase, team rules, and rate policy.
- **100% LAN-local control plane:** **1 RPC service** (`GatewayControl`) and **1 status topic** (`GwStatus`) stay strictly on the local node LAN.

---

# Live runtime control: `GatewayControl` RPC

LAN-only **Connext Request-Reply** service (`5-op` discriminated union) — **zero XML edits or restarts**:

| RPC Operation | Live Adjustment | Typical Operational Trigger |
|---|---|---|
| **`GW_SET_TEAMS`** | Active team tags & sender-side team CFTs | Team assignment or tasking change |
| **`GW_SET_SUBSCRIPTIONS`** | WAN RX enable + `all_sources` or `source_nodes[]` (`replace_all` / patch) | Mission phase or peer inspection |
| **`GW_SET_PUBLICATIONS`** | WAN TX enable/mute, `wan_channel`, `audience`, `min_separation_ms` | EMCON, priority shift, or rate throttle |
| **`GW_SET_BANDWIDTH_BPS`** | Shared WAN token-bucket send ceiling | Radio mode switch or link congestion |
| **`GW_GET_TOPICS`** | Current `publications[]`, `subscriptions[]`, teams & pacing | Controller startup & state sync |

> **Atomic & self-describing:** Every reply returns `accepted`, `state_revision`, active teams, pacing budget, and full TX/RX topic state.

---

# Fleet control without split-brain

![width:880px](assets/connext-act-desired-state.svg)

- **Desired state over WAN, never remote RPCs:** C2 publishes keyed `TeamAssignment` state on `High_State` (`TRANSIENT_LOCAL`), which automatically replays after blackouts or reboots.
- **Sole local platform authority:** Each platform reconciles C2 intent with onboard mission phase and link health via LAN `GatewayControl` — even while disconnected.

---

# Dynamic sender-side audience & mission filtering

Local controllers drive **Content-Filtered Topics (CFTs)** that execute at the **sending gateway**:

| Operational Mode | Platform-to-Platform WAN Traffic | Platform-to-C2 WAN Traffic |
|---|---|---|
| **Unassigned / Idle** | **Zero peer reports:** receives only C2 `Mission`, `Team` & health | **Minimal baseline:** core position, command ACKs & health only |
| **Active Mission** | **Team-scoped only:** receives `ContactReport` & mission status for matching team | **On-demand detail:** C2 enables per-platform detail/diagnostics via `source_nodes[]` |

- **Strict team isolation:** Unassigned or other-team platforms never receive another team's peer traffic.

> **Zero wasted airtime:** Filtering evaluates against typed `WanFrame` headers at the sender before packets touch the radio.

---

# Unified LAN observability: `GwStatus`

Each gateway publishes **one** ~1 Hz status topic (**`GwStatus`**) on its local LAN for controllers and UIs:

| `GwStatus` Section | Key Fields | Operational Insight |
|---|---|---|
| **Active policy & routes** | `publications[]`, `subscriptions[]`, `active_teams`, `async_bandwidth_bps`, `state_revision` | Live TX/RX state, channels, rate caps, source CFTs & pacing |
| **Gateway process health** | `process_cpu_pct`, `process_rss_kib`, `dispatch_avg_us`, `wan_*_queue_depth` | Local CPU, memory, dispatch latency & WAN queue depth |
| **Peer presence (`peers[]`)** | `presence` (`ALIVE`/`STALE`/`DEAD`), `last_seen_delta_ms`, passive `rtt_ms` | Per-peer reachability, round-trip delay & remote health scalars |
| **Link pressure (`link_stats[]`)** | Per-peer / per-channel RTPS NACKs, repairs, uncommitted backlog & drops | Quantified RF loss and retransmission pressure |

> **Lean WAN overhead:** `GwStatus` never crosses the WAN; compact remote health scalars (~24 B) piggyback inside `RouterHealth`.

---

# Closed-loop link health & adaptive shedding

![width:880px](assets/connext-act-link-health-loop.svg)

- **Zero-probe sensing:** 5 s `RouterHealth` heartbeats track `ALIVE`/`STALE`/`DEAD` presence (without disabling writer CFTs) and piggyback echoed timestamps for **passive RTT** alongside RTPS protocol counters.
- **Bounded local adaptation:** Controllers react to degraded link tiers via `GatewayControl` — throttling `Low_*` rates or RX filters while `High_Event` commands remain protected.

---

# Calibrated link-health tiers (`GwLinkThresholds`)

Real RTPS reliability pressure and passive RTT classify each peer link into four actionable tiers:

| Health Tier | Default Calibrated Trigger (any metric) | System Meaning & Typical Response |
|---|---|---|
| **Healthy** | Loss `< 5%`, NACKs `0`, Uncommitted `0`, RTT `< 350 ms` | Nominal RF link; full-rate `High_*` and `Low_*` delivery |
| **Low degradation** | Loss `≥ 5%`, NACKs `≥ 1/int`, Uncommitted `≥ 1`, or RTT `≥ 350 ms` | Mild RF loss/delay; RTPS repairs active, optional rate trim |
| **Medium degradation** | Loss `≥ 25%`, NACKs `≥ 3/int`, Uncommitted `≥ 5`, or RTT `≥ 750 ms` | Sustained impairment; throttle `Low_*` rates & shed optional RX |
| **Timed out** | Peer presence = **`PRESENCE_DEAD`** | Silent beyond blackout window; reliable queues hold for rejoin |

> **Shared tunable thresholds:** Published on the LAN as `TRANSIENT_LOCAL` state so controllers and operator displays share one definition of link health.

---

# Measured DDIL resilience (7-gateway RF mesh)

Validated end-to-end across **7 live Connext ACT Gateways** (`C2` + 6 edge platforms over tactical RF emulation, **0 gateway errors**):

| Contested RF Scenario | Measured System Result |
|---|---|
| **Single-platform 100% RF blackout** | Marked `STALE` in **9.1 s** (other 5 stay `ALIVE`) → `ALIVE` in **0.51 s** on return; mission ACK **259 ms** |
| **Full C2 blackout → 6-platform reconnect** | 6/6 `STALE` in **9.8 s** → 6/6 `ALIVE` in **0.54 s**; all 6/6 mission ACKs delivered in **254 ms** |
| **Live team reassignment (`Team A → B`)** | Converged via `High_State` + `GatewayControl` in **0.51 s**; 6/6 fleet ACKs in **509 ms** |
| **Simultaneous 6-platform reboot storm** | 6/6 rebooted + **auto-rejoined teams** (zero C2 resend) in **18.0 s**; post-reboot ACK **254 ms** |

> **Production-ready edge pattern:** Application-agnostic Routing Service gateways, zero WAN schema coupling, and autonomous local control built to survive real tactical link dropouts.
