---
marp: true
theme: rti
paginate: true
size: landscape
title: Connext ACT — User Guide & Architecture Overview
description: Plain-language guide to Connext ACT channels, runtime control, monitoring, and DDIL resilience
footer: "RTI Connext ACT | User Overview | 2026-12-10"
style: |
  section { justify-content: flex-start; font-size: 22px; }
  section h1 { font-size: 36px; margin-bottom: 14px; }
  section img { max-width: 100%; }
  section table { font-size: 18px; width: 100%; }
  section th, section td { padding: 7px 10px; }
  section th strong { color: #ffffff; }
  section blockquote { font-size: 20px; margin-top: 12px; }
  section.lead { justify-content: center; }
  section.lead h1 { font-size: 56px; margin-bottom: 10px; }
  section.lead h2 { color: #ffffff; font-weight: 600; font-size: 30px; margin-top: 4px; }
  section.lead p { color: #e2e8f0; font-size: 23px; margin-top: 14px; }
  .brand-act { color: var(--rti-orange); letter-spacing: 0.04em; }
  .brand-a { height: 0.72em; width: 0.80em; vertical-align: baseline; display: inline-block; margin-right: 0.03em; }
  .pill-high { background: var(--rti-orange); color: #ffffff; padding: 2px 8px; border-radius: 4px; font-weight: 700; font-size: 16px; }
  .pill-low { background: var(--rti-blue); color: #ffffff; padding: 2px 8px; border-radius: 4px; font-weight: 700; font-size: 16px; }
---

<!-- _class: lead -->

# Connext <span class="brand-act"><svg class="brand-a" viewBox="0 0 18 16" aria-hidden="true"><polygon points="7.1,0 10.9,0 18,16 14.2,16 9,4.0 3.8,16 0,16" fill="currentColor"/></svg>CT</span>
## Getting Started & Architecture Overview

Resilient edge networking over contested, intermittent radio links — no deep DDS expertise required

---

# What Connext ACT does

![width:860px](assets/connext-act-overview.svg)

- **Keep your existing LAN apps untouched:** each platform and C2 node runs one **Connext ACT Gateway** (RTI Routing Service).
- **Bridge only what matters over the radio:** gateways pack, compress, prioritize, and filter selected LAN topics across the WAN.

---

# The Channel Concept (1/2): Three Data Patterns

Every topic you send across a radio link falls into one of **three plain-English data patterns**:

| Data Pattern | Think of it like… | What happens during a radio drop? | Examples |
|---|---|---|---|
| **Event** | A **command or receipt** — every single message matters | **Reliable, keep all:** held and retried in order until acknowledged (up to the blackout window). | Missions, Command ACKs, Alerts |
| **State** | A **status board** — only the latest value per item matters | **Reliable, keep latest per item:** newer updates replace older ones; latest state replays automatically after reconnect or restart. | Team assignments, Contact tracks, Config |
| **Periodic** | A **live speedometer** — only the newest reading matters | **Best effort, no retries:** stale readings are dropped so old data never clogs the radio. | GPS position, Battery/Power, Heartbeats |

> **No DDS QoS tuning needed:** pick the data pattern that matches how your application uses the data — the gateway applies the proven delivery rules automatically.

---

# The Channel Concept (2/2): Data Pattern × Priority

Combining the **3 data patterns** with **2 priority tiers** gives **6 shared WAN channels**:

| Priority Tier | **Event** (Reliable · All) | **State** (Reliable · Latest + Replay) | **Periodic** (Best Effort · Freshest) |
|---|---|---|---|
| <span class="pill-high">HIGH</span> **Mission-Critical** | **`High_Event`**<br>Missions, Command ACKs | **`High_State`**<br>Team assignments, Router config | **`High_Periodic`**<br>Platform position, Router health |
| <span class="pill-low">LOW</span> **Routine / Detail** | **`Low_Event`**<br>Low-priority discrete events | **`Low_State`**<br>Contact reports, tactical tracks | **`Low_Periodic`**<br>Detail, power, thruster, diagnostics |

- **One shared bandwidth budget:** High-priority channels are always sent ahead of Low-priority channels when the radio link is busy.
- **Bring your own data types:** All 6 channels carry compressed binary **`WanFrame`** envelopes — your custom LAN topics cross the WAN with **zero WAN schema changes**.

---

# How the 6 WAN channels work

![width:860px](assets/connext-act-channels.svg)

- **Fixed WAN transport, flexible LAN topics:** Any number of custom LAN topics map onto the same **6 shared WAN channels** with zero WAN schema changes.
- **End-to-end bandwidth protection:** `TimeBasedFilter` caps LAN TX rates, sender-side CFTs drop unneeded receivers, and the shared HPF token bucket lets `High_*` preempt `Low_*`.

---

# Gateway control & monitoring interface

![width:880px](assets/connext-act-control-interface.svg)

- **Clean product boundary:** the **Connext ACT Gateway** stays application-agnostic; the **customer's local orchestrator** owns mission state, team logic, and rate policy.
- **100% LAN-only control & status:** **1 input service** (`GatewayControl` RPC) and **1 output topic** (`GwStatus`) stay on the local LAN — only compact `RouterHealth` heartbeats cross the WAN.

---

# Runtime control: `GatewayControl` RPC requests

LAN-only **Connext Request-Reply** service (`GatewayControl`) using a **5-op discriminated union** — no restarts:

| RPC Operation | What it changes | Typical trigger |
|---|---|---|
| **`GW_SET_TEAMS`** | Active team tags (audience tags & sender-side team CFTs) | Assign `TEAM_A` / `TEAM_B` |
| **`GW_SET_SUBSCRIPTIONS`** | Inbound WAN RX (`replace_all`, `enabled`, `all_sources`, `source_nodes[]`) | Mission state or peer toggle |
| **`GW_SET_PUBLICATIONS`** | Outbound WAN TX (`replace_all`, `enabled`, `wan_channel`, `min_separation_ms`) | Mute/EMCON, priority, or rate cap |
| **`GW_SET_BANDWIDTH_BPS`** | Live WAN `FlowController` pacing (`bytes_per_token` + `period`) | RF link rate or congestion |
| **`GW_GET_TOPICS`** | Current `publications[]`, `subscriptions[]`, teams & bandwidth | Orchestrator discovery & sync |

> **Synchronous & self-describing:** Every reply returns `accepted`, `state_revision`, `active_teams`, `async_bandwidth_bps`, `publications[]` & `subscriptions[]`.

---

# Runtime control: dynamic filtering

The **gateway** enforces **sender-side Content-Filtered Topics (CFTs)**; the **customer's local orchestrator** owns mission state and drives filters via `GatewayControl`:

- **Per-team isolation (`GW_SET_TEAMS`):** Platforms receive peer traffic only for their assigned team (`TEAM_A` / `TEAM_B`); unassigned platforms receive zero peer team traffic.
- **Mission-state filtering (`GW_SET_SUBSCRIPTIONS`):** Declarative policy (`mission_policy.yaml`) keeps **idle** platforms at minimal C2 and peer traffic:

| Mission State | Platform-to-Platform WAN Traffic | Platform-to-C2 WAN Traffic |
|---|---|---|
| **Idle / Complete / Cancelled** | **Minimal:** C2 `Mission`, `Team` & health only — no peer reports | **Minimal:** `PlatformStatus`, command ACKs & health only |
| **Active** (`TRANSIT`, `ORBIT`, `RTB`, `HOLDING`) | Same-team `PlatformMissionStatus`, `ContactReport` & fleet `PlatformStatus` | C2 enables per-platform detailed & debug reports via source CFTs |

> **Sender-side savings:** Filtering runs at the sending gateway on `WanFrame` headers — excluded topics cost **zero** radio airtime.

---

# Gateway monitoring: single LAN status topic (`GwStatus`)

Each **Connext ACT Gateway** publishes **one** unified DDS status topic (**`GwStatus`**, type `RouterStatus`) on its **local LAN** (~1 Hz) so local apps, orchestrators, or dashboards subscribe once:

| Section in `GwStatus` | Key Fields | What it tells you |
|---|---|---|
| **Local state & routes** | `publications[]`, `subscriptions[]`, `active_teams`, `async_bandwidth_bps`, `state_revision` | Active TX/RX topics, channels, rates, source filters & pacing |
| **Process health** | `process_cpu_pct`, `process_rss_kib`, `dispatch_avg_us`, `dispatch_max_us`, `wan_*_queue_depth` | Local gateway CPU, memory, dispatch latency & WAN backlog |
| **Mesh presence (`peers[]`)** | `presence` (`ALIVE`/`STALE`/`DEAD`), `last_seen_delta_ms`, passive `rtt_ms`, remote `RouterHealth` | Peer reachability, RTT, and remote process-health scalars |
| **Protocol pressure (`link_stats[]`)** | Per-peer & per-channel RTPS NACKs, repairs, uncommitted backlog, and drops | Quantified RF link degradation without guesswork |

> **Minimal WAN footprint:** `GwStatus` stays strictly on the LAN; remote process-health scalars (~24 B) piggyback inside `RouterHealth` instead of a separate WAN diagnostics topic.

---

# Router health: presence awareness & passive RTT

The gateway tracks peer reachability and round-trip latency **without finite writer liveliness** (which would disable sender-side filtering) and **without dedicated ping packets**:

- **Lightweight 5 s heartbeat (`RouterHealth`):** Each gateway publishes a compact periodic heartbeat on **`High_Periodic`** (`BEST_EFFORT`).
- **Two-stage presence state machine:**
  - **`PRESENCE_ALIVE`:** Heartbeats arriving within the 10 s deadline.
  - **`PRESENCE_STALE`:** Missed 10 s deadline — signals link disruption while tolerating brief RF fades.
  - **`PRESENCE_DEAD`:** Silent beyond `WAN_TIMEOUT_SEC` (default **300 s**, configurable) — marks the peer unreachable without dropping historical link state.
- **Passive RTT piggybacking:** Each gateway echoes a peer's latest heartbeat sequence and timestamp inside its own next `RouterHealth` message, measuring live round-trip delay at **zero extra packet cost**.

> **Clean separation:** Presence answers *"can the gateway still hear this peer?"* independently of application traffic or transient retransmissions.

---

# Using protocol stats for calibrated link health

The gateway exposes real RTPS reliability metrics inside **`GwStatus.link_stats[]`** so link degradation is quantified from protocol pressure rather than guesswork:

| Health Tier | Calibrated Default Trigger (any metric) | Operational Meaning & Adaptation |
|---|---|---|
| **Healthy** | Loss `< 5%`, NACKs `0`, Uncommitted `0`, RTT `< 350 ms` | Nominal delivery; reliable channels completing on first attempt |
| **Low degradation** | Loss `≥ 5%`, NACKs `≥ 1/int`, Uncommitted `≥ 1`, or RTT `≥ 350 ms` | Mild RF loss or latency; RTPS repairs actively recovering reliable data |
| **Medium degradation** | Loss `≥ 25%`, NACKs `≥ 3/int`, Uncommitted `≥ 5`, or RTT `≥ 750 ms` | Sustained RF impairment; backlog growing, Low-priority traffic shedding |
| **Timed out** | Peer presence = **`PRESENCE_DEAD`** | Peer silent beyond blackout window; reliable queues hold until reconnect |

> **DDS-backed calibration (`GwLinkThresholds`):** Thresholds are published as `TRANSIENT_LOCAL` state so local controllers and operators share one tunable definition of link health.

---

# Proven DDIL gateway resilience (6-platform validation)

Measured end-to-end across 7 live **Connext ACT Gateways** (`C2` + 6 platforms over RF emulation, **0 gateway errors**):

| Live DDIL Scenario | Measured Gateway Result |
|---|---|
| **Single-platform 100% blackout** (`Platform_30`) | `STALE` in **9.1 s** (other 5 `ALIVE`) → back to `ALIVE` in **0.51 s**; fresh mission ACK **259 ms** |
| **Full C2 blackout → 6-gateway reconnect storm** | 6/6 `STALE` in **9.8 s** → 6/6 back to `ALIVE` in **0.54 s**; 6/6 mission ACKs **254 ms** |
| **Live team reassignment** (`Platform_32` `A → B`) | Reassigned over `High_State` + `GatewayControl` RPC in **0.51 s**; 6/6 fleet ACKs **509 ms** |
| **Simultaneous 6-gateway restart storm** | 6/6 restarted + **auto-rejoined teams** (no C2 resend) in **18.0 s**; post-restart ACK **254 ms** |

> **For engineering details & spike outcomes:** see the companion deck **Connext ACT — Internal Technical Design Decisions** (`connext-act-design-decisions.md`).
