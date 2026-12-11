---
marp: true
theme: rti
paginate: true
size: landscape
title: Connext ACT — Internal Technical Design Decisions
description: Plain-language internal overview of the engineering decisions and spike outcomes behind Connext ACT
footer: "RTI Connext ACT | Internal Design Decisions | 2026-12-09"
style: |
  section { justify-content: flex-start; font-size: 22px; }
  section h1 { font-size: 36px; margin-bottom: 14px; }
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
---

<!-- _class: lead -->

# Connext <span class="brand-act"><svg class="brand-a" viewBox="0 0 18 16" aria-hidden="true"><polygon points="7.1,0 10.9,0 18,16 14.2,16 9,4.0 3.8,16 0,16" fill="currentColor"/></svg>CT</span>
## Internal Technical Overview & Design Decisions

Why the gateway is built the way it is — in plain language, backed by spike outcomes

---

# Why we disabled built-in service-request & endpoint features

| Feature disabled or avoided | Why we couldn't use it on the WAN | What we use instead |
|---|---|---|
| **Built-in service-request / remote admin** | Breaks during blackouts and creates split-brain with local platform autonomy. | **LAN-only Request-Reply** (`GatewayControl`) + **desired state on `High_State`**. |
| **Endpoint-level finite writer liveliness** | In Connext 7.7, finite writer liveliness **disables writer-side content filtering** — unwanted traffic floods the radio. | **Infinite writer liveliness** + 5 s `RouterHealth` (`10 s` STALE, `300 s` DEAD). |
| **Native Instance State Consistency (ISC) alone** | Validated in 7.7: recovers same-writer reconnects, **not** a restarted writer with a new GUID. | **`High_State` (`TRANSIENT_LOCAL`)** + local reconciler (`platform_gw_control`). |
| **Monitoring Library 2.0 (Observability)** | Leaked IPv4 multicast discovery on Domains 0 and 101 onto the radio interface. | **Explicitly disabled** in XML + container env; lean `Gw*` LAN topics. |

> **Core rule:** On a narrow radio link, never enable a convenience feature that adds discovery traffic or disables sender-side filtering.

---

# Spike outcome: why `State` needed its own channel

**Test:** Two-minute WAN blackout with **14,561** contact updates and **180** commands queued.

| Design tested | Command ACKs delivered | Contact catch-up time | Outcome |
|---|---|---|---|
| **Share `Event` (keep every update)** | 180 / 180 | **60.3 s** | Old contact positions clogged the radio after reconnect. |
| **Share `Event` (keep latest only)** | **60 / 180** (120 lost!) | 12.9 s | Fast contacts, but newer commands overwrote older ones. |
| **Separate `State` from `Event`** | **180 / 180** | **19.1 s** | Every command arrived; only the latest contact state crossed. |

> **Decision:** Keep every command on **`Event`** (`KEEP_ALL`), collapse per-item updates on **`State`** (`KEEP_LAST(1)` + `TRANSIENT_LOCAL`), and never retry stale **`Periodic`** telemetry.

---

# Spike outcome: why binary `WanFrame` + ZLIB won

Earlier prototypes sent typed DDS unions over the WAN. Moving to a fixed binary envelope (`WanFrame`) unlocked external usability:

| Aspect | Typed WAN unions (older) | Binary `WanFrame` + ZLIB (current) |
|---|---|---|
| **Adding a new user topic** | Edit central IDL/XML, rebuild every gateway. | **Zero WAN schema changes** — local apps keep their own types. |
| **Sender-side filtering** | Works on header + payload. | **Still works** — routing metadata (`original_topic`, `audience`, `source_id`) stays in the typed outer header. |
| **Wire efficiency** | Uncompressed CDR. | **ZLIB compression** shrinks structured payloads; `MASK_NONE` keeps WAN discovery minimal. |
| **Custom-topic monitoring** | Blocked for non-ACT bindings. | **Single unified LAN topic (`GwStatus`)** carrying local state, process health, `peers[]`, `link_stats[]`, and RTT. |

> **Key insight:** Binary on the WAN does **not** mean giving up DDS filtering — the outer envelope stays typed so Connext still filters at the sender before packets hit the radio.

---

# Spike outcomes: discovery isolation, LBED & positive ACKs

Every extra discovery or protocol packet steals radio airtime from mission data.

- **LBED (Static Endpoint Discovery) rejected:** In our Routing Service spike, SPDP2 + LBED let receivers filter locally, but **sender-side filtering did not suppress transmissions** — every sample still crossed the WAN.
- **`disable_positive_acks` rejected for `Event`:** Measured A/B at 6 readers saved only **~2.66 kb/s** of ACKNACKs while pinning **100% of samples** for `keep_duration` (unsuitable for 300 s blackout `Event` channels).
- **Unicast IPv6 + `WAN_RECEIVE_MULTICAST=0` + bounded `initial_peers` (`[0-1]@`):** Eliminates broadcast/multicast storms and 16-slot peer probing over EMANE RF Pipe.
- **Zero observability leak:** Disabling Monitoring Library 2.0 eliminated all stray IPv4 port `7400` / `32650` packets on `emane0`.

> **Result:** Only the 6 shared WAN channels + bounded unicast peer discovery ever touch the radio interface.

---

# Spike outcome: platform presence vs. writer liveliness

Why we measure reachability at the **platform/gateway** level instead of per-endpoint DDS liveliness:

| Concern | Endpoint-level liveliness | Connext ACT platform presence |
|---|---|---|
| **Writer-side CFT filtering** | **Disabled** in Connext 7.7 when finite lease is set. | **Fully active** — sender suppresses unwanted data. |
| **False alarms under RF loss** | Brief packet bursts trip endpoint loss rapidly. | **Two-stage timer:** `10 s` deadline → `STALE`; `300 s` `WAN_TIMEOUT_SEC` → `DEAD`. |
| **Round-trip delay (RTT)** | Not measured. | **Passive RTT** piggybacked on existing 5 s `RouterHealth` heartbeats (zero extra probe packets). |
| **Delivery pressure & thresholds** | Hidden inside protocol layer. | Exposed via **`GwStatus.link_stats[]`** + calibrated **`GwLinkThresholds`** (`TRANSIENT_LOCAL`). |

> **Design principle:** Report **presence**, **RTT**, and **delivery pressure** as three separate facts rather than one ambiguous health score.

---

# Control architecture: desired state + local reconciler

How we avoid split-brain when C2 and platforms disconnect for minutes at a time:

1. **C2 never mutates a remote gateway over the WAN.** Instead, C2 publishes desired `Team` assignments on **`High_State`** (`RELIABLE` + `TRANSIENT_LOCAL`).
2. **Each gateway exposes a LAN-only Connext Request-Reply service (`GatewayControl`, 5-op discriminated union):**
   - `GW_SET_TEAMS` / `GW_SET_SUBSCRIPTIONS` — atomically update team tags, node-wide RX topics, and per-source CFT filters (`replace_all` or patch).
   - `GW_SET_PUBLICATIONS` / `GW_SET_BANDWIDTH_BPS` — mute/enable TX topics, switch `High_*`/`Low_*` channel priority, cap TX rate (`min_separation_ms`), and adapt live WAN pacing.
3. **Customer-example local orchestrators (`platform_gw_control.py` on platforms + `c2_gw_control.py` on C2):** Own application mission state (`mission_policy.yaml`), discover routes via `GW_GET_TOPICS`, and call `GatewayControl` via `rti.rpc.Requester` — keeping the gateway 100% application-agnostic.

> **Payoff:** When a platform restarts mid-mission, `High_State` + `lan_state` replay its team automatically — no C2 resend required (verified live across **6/6 simultaneous restarts in 18.0 s**).

---

# LAN auto-QoS vs. explicit WAN XML profiles

We intentionally configure the two sides of every gateway differently:

| Side of gateway | Startup mode | QoS strategy | Why |
|---|---|---|---|
| **Local LAN routes** | `ON_DOMAIN_MATCH` (starts when local app appears) | `auto_configure_qos=true` | Missing local apps never block health or other routes; adapts to local app QoS automatically. |
| **Shared WAN hub** | `IMMEDIATE` (always on) | **Explicit XML profiles only** (`act_qos_profiles.xml`), auto-QoS off | Local app settings can never accidentally break WAN pacing, compression, deadlines, or `TRANSIENT_LOCAL` rules. |

- **No hardcoded QoS in C++ or Python:** Every reliability, durability, history, deadline, and flow-controller setting lives in XML and is validated inline by `act_rs_config` + `preflight` + `QosProvider`.

---

# Summary of design decisions

| Area | Chosen design | Proven benefit |
|---|---|---|
| **WAN channels** | **6 channels** (`High`/`Low` × `Event`/`State`/`Periodic`) sharing one pacing budget | Commands never stuck behind contacts; stale telemetry never retried. |
| **Wire format** | Binary **`WanFrame`** + **ZLIB** + typed routing header | Custom user topics work without WAN schema edits; sender filtering stays active. |
| **Presence & health** | Infinite writer liveliness + 5 s `RouterHealth` + calibrated `GwLinkThresholds` | Preserves writer-side CFT filtering while giving clean STALE/DEAD, RTT, and Low/Medium health tiers. |
| **Control & restarts** | LAN-only **`GatewayControl`** Request-Reply + **`High_State`** desired teams | Survives blackouts & simultaneous restarts with zero split-brain and automatic team re-convergence. |
| **Configuration** | Single XML + `.env` source of truth edited in the **Config** tab | Inline `preflight` + `QosProvider` checks and portable `.tar.gz` bundle export. |
