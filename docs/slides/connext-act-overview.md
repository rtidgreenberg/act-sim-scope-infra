---
marp: true
theme: rti
paginate: true
size: landscape
title: Connext ACT — User Guide & Architecture Overview
description: Plain-language guide to Connext ACT channels, setup in the Config UI, runtime control, and DDIL resilience
footer: "RTI Connext ACT | User Overview | 2026-12-09"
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

![width:960px](assets/connext-act-overview.svg)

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

![width:960px](assets/connext-act-channels.svg)

- **Fixed WAN transport, flexible LAN topics:** Any number of custom LAN topics map onto the same **6 shared WAN channels** — adding a new topic never changes the WAN schema.
- **End-to-end bandwidth protection:** `TimeBasedFilter` caps LAN TX rates, sender-side CFTs drop unneeded receivers before transmission, and the shared HPF token bucket lets `High_*` preempt `Low_*` under congestion.

---

# Configuring the Connext ACT Gateway

Each node runs a single **Connext ACT Gateway** driven by one declarative XML + QoS profile (generated directly or via the optional Config UI):

1. **WAN link & discovery parameters:**
   - Set the WAN domain, unicast peer list, shared bandwidth budget (e.g., `2 Mbps` tactical RF, `256 kbps` constrained RF, or SATCOM), and blackout timeout (`WAN_TIMEOUT_SEC`).
2. **LAN-to-WAN topic mapping:**
   - Map each local LAN topic to one of the **6 channels** (`High`/`Low` × `Event`/`State`/`Periodic`), flow direction (`LAN → WAN`, `WAN → LAN`, or both), and audience scope (`global`, `control`, `team`, or `addressed`).
3. **Pre-launch validation:**
   - Validated inline against `act_rs_config`, `preflight`, and Connext `QosProvider` so misconfigured QoS, missing types, or conflicting routes are caught before startup.

> **Zero LAN app changes:** LAN routes use `ON_DOMAIN_MATCH` + `auto_configure_qos` to adapt to local apps while the WAN side stays locked to explicit XML profiles.

---

# Gateway control & monitoring interface

![width:960px](assets/connext-act-control-interface.svg)

- **Clean product boundary:** the **Connext ACT Gateway** stays application-agnostic; the **customer's local orchestrator** owns mission state, team logic, and rate policy.
- **100% LAN-only control & status:** `GatewayControl` RPCs and all four `Gw*` monitoring topics stay strictly on the local LAN and never consume WAN radio airtime.

---

# Runtime control: `GatewayControl` RPC requests

LAN-only **Connext Request-Reply** service (`GatewayControl`) for live routing & rate changes without restarts:

| RPC Operation | What it changes | Typical trigger |
|---|---|---|
| **`GW_SET_TEAMS`** | Sets active team tags (audience tags & sender-side team CFTs) | Assign platform to `TEAM_A` / `TEAM_B` |
| **`GW_SET_SUBSCRIPTIONS`** / **`SOURCE`** | Sets active inbound WAN RX topics (node-wide or per-source) | Orchestrator switches Idle ↔ Active Mission |
| **`GW_SET_PUBLICATIONS`** | Enables or mutes outbound WAN TX topics live | Shedding low-priority telemetry or EMCON |
| **`GW_SET_TOPIC_MIN_SEPARATION`** | Sets live LAN TX `TimeBasedFilter` rate cap (`ms`, Periodic/State) | Throttle telemetry rate under link degradation |
| **`GW_SET_TOPIC_PRIORITY`** / **`BANDWIDTH`** | Moves topics (`High_*`/`Low_*`) or adapts live WAN pacing | Priority change or RF link rate change |
| **`GW_GET_AVAILABLE_TOPICS`** | Lists TX/RX topics, channel, scope, filters, `min_separation_ms` | Local orchestrator discovery & reconciliation |

> **Synchronous & application-agnostic:** Returns `accepted`, `state_revision`, `active_teams` & `async_bandwidth_bps`.

---

# Runtime control: dynamic filtering

The **gateway** stays application-agnostic and enforces **sender-side Content-Filtered Topics (CFTs)**; the **customer's local orchestrator** owns mission state and drives filters via `GatewayControl`:

- **Per-team traffic isolation:** Platforms only receive peer mission and contact traffic for their assigned team (`TEAM_A`, `TEAM_B`); unassigned platforms receive no peer team traffic, updated atomically via `GW_SET_TEAMS`.
- **Mission-state filtering (orchestrator-driven):** A declarative policy (`mission_policy.yaml`) maps application states to `GW_SET_SUBSCRIPTIONS` so **idle** platforms request only minimal data to C2 and between platforms:

| Mission State (Orchestrator) | Platform-to-Platform WAN Traffic | Platform-to-C2 WAN Traffic |
|---|---|---|
| **Idle / Complete / Cancelled** | **Minimal:** C2 `Mission` & `Team` + required health only — no peer reports | **Minimal:** `PlatformStatus`, command ACKs & health only (detailed reports suppressed) |
| **Active Mission** (`TRANSIT`, `ORBIT`, `RTB`, `HOLDING`) | Same-team peer `PlatformMissionStatus` & `ContactReport` + fleet `PlatformStatus` | C2 orchestrator enables per-platform detailed & diagnostic reports via per-source CFTs |

> **Sender-side savings:** Filtering runs at the sending gateway on typed `WanFrame` headers — idle nodes and other teams cost **zero** radio airtime for excluded topics.

---

# Gateway monitoring output topics

Each **Connext ACT Gateway** publishes four neutral DDS monitoring topics on its **local LAN** so local applications, controllers, or dashboards can observe link and gateway health:

| Output Topic | Data Type | Role & Key Fields |
|---|---|---|
| **`GwMeshStatus`** | `RouterMeshStatus` | Peer reachability (`ALIVE` / `STALE` / `DEAD`), `last_seen_delta_ms`, passive `rtt_ms`, and `peers_seen` |
| **`GwLinkStats`** | `RouterLinkStats` | Per-channel RTPS protocol pressure: NACKs/interval, repair traffic, unacknowledged backlog, and drops |
| **`GwStatus`** | `RouterStatus` | Active gateway state: available/configured topics (`routes`), current teams, subscriptions, topic-to-channel priority mapping, and `state_revision` |
| **`GwDiagnostics`** | `RouterDiagnostics` | Gateway process health: CPU %, RSS memory (KiB), dispatch latency (avg/max µs), and WAN queue depths |

> **Zero WAN overhead:** all four monitoring topics stay strictly on the local LAN and are never forwarded across the radio.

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

The gateway exposes real RTPS reliability metrics in **`GwLinkStats`** so link degradation is quantified from protocol pressure rather than guesswork:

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
