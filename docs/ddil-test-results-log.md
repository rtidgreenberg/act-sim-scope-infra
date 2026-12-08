# DDIL End-to-End Test Results Log

Append-only log of end-to-end multi-platform DDIL, link-kill, reconnection-storm,
restart, and security test runs against the ACT EMANE mesh.

Related roadmap: [ddil-requirements-and-roadmap.md](ddil-requirements-and-roadmap.md)

---

## Run 1 — 2026-12-07 · Stage 1 Baseline (`six_topic_union` + zlib + transient-local `P2_State`)

- **Test ID:** `stage1_link_kill_20261207`
- **Commit:** `4b198cd` (fresh `router/build`, 10/10 C++ unit tests passed in `0.78 s`)
- **Run ID:** `container-20261207T195635-3530081` (`debug/mesh_runs/emane`)
- **Topology & Contract:** `Control_20` + `Platform_30`–`Platform_35` (6 platforms, `TEAM_A` = 30–32, `TEAM_B` = 33–35, 20x sim clock, active ORBIT missions around `target_1` / `target_2`, 2 Mbps EMANE RF Pipe + CommEffect shim).
- **WAN Contract:** `six_topic_union` (`routing_service` backend), verified observed WAN topics on all 7 routers: `P1_Event`, `P1_Periodic`, `P2_Event`, `P2_Periodic`, `P2_State`, `P3_Periodic`.
- **Raw JSON artifact:** `debug/test_reports/stage1_link_kill_20261207.json`
- **Overall Result:** **4/4 scenarios PASSED**, **0 router `ERROR` lines**, clean postflight (`6/6 ALIVE`, `all_zero_speed: true`, `impairments: []`).

### Scenario Summary

| Scenario | Fault Applied | Key Measurements | Result |
|---|---|---|---|
| **1. Single-platform 90 s blackout** | `Control_20 <-> Platform_30` 100% loss (CommEffect) for 90 s; `target_1` toggled mid-outage | `time_to_stale`: **2.52 s**; 5 other peers stayed `ALIVE`; `Platform_30` kept moving locally; `time_to_alive`: **< 0.5 s**; fresh `replace_route` ACK: **868.7 ms**; post-recovery `position_age_ms`: **479 ms** | **PASS** |
| **2. C2 hub 90 s blackout → 6-platform reconnection storm** | `Control_20 <-> Platform_30..35` 150 dB pathloss for 90 s, then simultaneous restore | `time_to_all_stale`: **1.52 s**; recovery to `ALIVE`: **0.41 s** (`Platform_31`–`35`), **11.86 s** (`Platform_30`); peak recovery RF MAC TX: **2.99 Mbps** (vs. **1.28 Mbps** nominal); fresh `replace_route` ACKs 6/6: median **322.6 ms**, max **1,870.6 ms** (`Platform_30`); max `position_age_ms`: **844 ms** | **PASS** |
| **3. Partitioned team survival + C2 reconnect & reassign** | `Control_20 <-> Platform_30..35` 150 dB pathloss for 45 s (platform-to-platform RF intact), then restore + reassign `Platform_32` `TEAM_A` → `TEAM_B` | Platform-to-platform RF during C2 cut: **755.9 kbps TX** (`150.8 pps`, 0 TX drops); `time_to_all_alive`: **1.01 s**; team reassignment confirmed in **0.50 s**; fleet `cancel` ACKs 6/6: **209.5–413.4 ms** | **PASS** |
| **4. Managed platform restart during active mission** | `POST /api/platform_restart` on `Platform_35` while orbiting | Restart to `PRESENCE_ALIVE` + `Init`/`IDLE`: **14.56 s**; fresh post-restart `route` ACK: **209.7 ms** | **PASS** |

### Findings & Defects Surfaced

1. **Dashboard CommEffect multi-pair bug (verified on `Control_20` `shim0`):**
   - In `gui/mesh_dashboard/server/mesh_bridge.py` (`_set_emane_commeffect`), applying a CommEffect impairment to a new pair resets all known transmitters on each affected receiver to zero-effect profiles without re-applying previously stored impairments for that receiver.
   - Result: sequentially applying 100% CommEffect loss to `Control_20 <-> Platform_30..35` silently wiped the earlier `Platform_30..34 -> Control_20` drops on NEM 1 (`emanesh localhost get table 1 shim0` showed only 3–7 drops on NEMs 3–6 vs. 202 drops on NEM 7), while `/api/emane_controller` still reported all 12 directional pairs at 100% loss.
   - Workaround used for Scenarios 2–3: 150 dB RF Pipe pathloss per pair (does not overwrite other pairs).
   - **Follow-up:** Fix `_set_emane_commeffect` to re-overlay all active stored impairments for each `affected_receiver` after seeding zero-effect defaults, with a regression test.
2. **Reconnection-storm tail latency on `Platform_30`:**
   - In Scenario 2, 5 of 6 platforms returned `PRESENCE_ALIVE` in **0.41 s** with **210–423 ms** fresh command ACKs, while `Platform_30` took **11.86 s** to return `ALIVE` and **1,870.6 ms** for its fresh ACK, as aggregate MAC TX spiked to **2.99 Mbps** (above the 2 Mbps RF Pipe nominal rate).
   - **Follow-up (`DDIL-01` / Stage 2):** Capture `emane0` pcaps and per-peer protocol stats (`link_stats`) during a longer (3–5 min) hub blackout to inspect whether the 11.86 s tail is NACK/repair contention, flow-controller queueing, or residual state from Scenario 1.

---

## Run 2 — 2026-12-07 · CommEffect Multi-Pair Fix + 120 s Reconnection-Storm Deep Dive (`Platform_30`)

- **Test ID:** `stage1_storm_deep_dive_20261207`
- **Code change validated:** Fixed `_set_emane_commeffect` in `gui/mesh_dashboard/server/mesh_bridge.py` to preserve existing active CommEffect overlays on affected receivers when seeding zero-effect defaults; added regression test `CommEffectOverlayTests` in `gui/mesh_dashboard/tests/test_emane_config.py` (**11/11 passed**, `0.857 s`).
- **Lifecycle:** Owned `run_mesh.sh down --emane` → `up --emane` (`six_topic_union`, 6 platforms, 20x clock, active ORBIT missions + `target_1`/`target_2` visible).
- **Raw JSON artifact:** `debug/test_reports/stage1_storm_deep_dive_20261207.json`
- **Overall Result:** **2/2 trials PASSED**, **0 router `ERROR` lines**, CommEffect multi-pair fix live-verified on `Control_20` `shim0`.

### Trial Summary

| Trial | Fault Applied | `Control_20` `shim0` Drop Deltas (NEM 2–7) | Recovery to `ALIVE` & Fresh Position (after reset) | Fresh `replace_route` ACKs (6/6) | Peak Recovery MAC TX |
|---|---|---|---|---|---|
| **Trial A (fixed CommEffect)** | `Control_20 <-> Platform_30..35` 100% CommEffect loss for **120 s** | `{2: 183, 3: 227, 4: 327, 5: 279, 6: 310, 7: 285}` (all 6 NEMs active) | **0.02–0.53 s** (`Platform_30`: **0.02 s**) | **191.7–329.3 ms** (`Platform_30`: **191.7 ms**) | 0.81 Mbps (`reset_call_s`: 8.26 s) |
| **Trial B (pathloss)** | `Control_20 <-> Platform_30..35` 150 dB pathloss for **120 s** | N/A (dropped at PHY) | **0.01–1.03 s** (`Platform_30`: **0.01 s**) | **157.7–310.0 ms** (`Platform_30`: **157.7 ms**) | **2.00 Mbps** (`reset_call_s`: 1.39 s) |

### Conclusions
1. **CommEffect multi-pair bug is resolved:** All 6 NEMs on `Control_20` dropped packets simultaneously during the 120 s CommEffect blackout, and all 6 platforms transitioned to `PRESENCE_STALE` and recovered cleanly on `reset_all`.
2. **`Platform_30` has no inherent reconnection-storm defect:** Under clean 120 s 6-platform hub blackouts (both CommEffect and fast-reset pathloss), `Platform_30` recovered in **0.01–0.02 s** with **157.7–191.7 ms** fresh command ACKs and passive RTT **50.8 ms** (`nacks_received=0`, `rediscovery=0`). The 11.86 s tail seen in Run 1 Scenario 2 occurred only during back-to-back outage + `ContactReport` churn when aggregate MAC TX transiently exceeded the 2 Mbps RF Pipe rate (`2.99 Mbps`).

---

## Run 3 — 2026-12-07 · Live Idle `emane0` PCAP vs. 2026-12-02 Reference PCAP & `/api/traffic_stats`

- **Capture:** Bounded 20 s + 10 s `dumpcap -i emane0` on `Control_20` (0 kernel/capture drops), decoded with `tshark` and compared against `debug/pcap/platform_restart_private_20261202/control_20.pcapng` (2-platform reference), `/api/traffic_stats`, and `/api/emane_controller`.
- **Alignment:** Live `/api/traffic_stats` 7-node idle TX (`57,012 B/s` = **456 kbps**) aligns with EMANE MAC TX (`50,992 B/s` unicast + `3,060 B/s` broadcast = `54,052 B/s` = **432 kbps**). Of that 456 kbps idle TX, **96.7% (`441 kbps`) is classified as overhead** and only **3.3% (`15 kbps`) is application payload**.

### Per-Writer Idle Breakdown on `Control_20` `emane0` (10 s capture vs. 2026-12-02 2-platform pcap)

| Writer EntityId / Traffic | Submessages | Live 6-Platform Idle (`Control_20`) | 2026-12-02 2-Platform Reference | Notes |
|---|---|---|---|---|
| `0x80002102` (`P1_Periodic` / `RouterHealth`) | `0x09,0x15` | **101.3 kbps** (`12.7 pps`, avg **997 B**) | 12.6 kbps (`2.0 pps`, avg 809 B) | Largest idle consumer (59% of C2 `emane0` bytes); grows with peer count + per-peer health fields |
| `0x00010082` (builtin SPDP2 / liveliness) | `0x09,0x15` | **54.0 kbps** (`25.2 pps`, avg **267 B**) | 2.7 kbps (`1.3 pps`, avg 261 B) | ~20× higher packet rate than the 2-platform reference |
| `0x80008402` (DATA + `GAP` `0x08`) | `0x09,0x15` + `0x0e,0x08` | **31.0 kbps** (`24.1` DATA + `6.9` GAP) | Not present | Every DATA sample accompanied by a 130 B `GAP` submessage |
| `0x80000002` (`RouterConfig` / Event) | `0x09,0x15` | **12.1 kbps** (`1.2 pps`, avg **1,255 B**) | 0.6 kbps (`0.07 pps`, avg 994 B) | Periodic config snapshots |
| `0x000100c2` (**IPv4 multicast SPDP leak**) | `0x09,0x15` | **7.9 kbps** (`1.4 pps`, 702 B, IPv4 `239.255.0.1`) | **0 kbps** (100% IPv6) | **`Observability Domain Participant`** on all 7 nodes leaking **Domain 101 (port 32650)** & **Domain 0 (port 7400)** onto `emane0` |

### Actionable Findings
1. **Domain-isolation / `WAN-02` leak confirmed & FIXED (2026-12-07):** `Observability Domain Participant` (Monitoring Library 2.0) in all 7 containers was multicasting IPv4 SPDP onto `emane0` for Domain 101 (`32650`) and Domain 0 (`7400`). Disabled via `<participant_factory_qos><monitoring><enable>false</enable></monitoring>` in `harness_v2/qos/act_qos_profiles.xml` (9/9 native `test_wan_policy.py` passed) and `RTI_MONITORING2_ENABLE=false` in `docker/connext-7.7/node-entrypoint.sh`. Post-restart 20 s `emane0` capture on `Control_20` (835 pkts, 0 drops): **0 IPv4 packets**, **0 port `7400`/`32650` packets**, **6/6 `PRESENCE_ALIVE`/`ROUTER_OK`**, **0 router errors**.
2. **Idle WAN overhead is 96.7% of TX (`441 kbps` of `456 kbps` across 7 nodes):** Dominated by `RouterHealth` (`0x80002102`, ~1 KB/pkt) and builtin SPDP2/liveliness (`0x00010082`, 25.2 pps on C2), plus `0x80008402` DATA+GAP pairs. Trimming these directly recovers RF headroom before scaling past 6 platforms.

---

## Run 4 — 2026-12-07 · EMANE `initial_peers` Participant Index Limited to `[0-1]@`

- **Change:** Overrode `<discovery><initial_peers>` on `rs_six_topic_participant_emane_v6` in `harness_v2/qos/act_qos_profiles.xml` from `[0-15]@` (16 slots) to **`[0-1]@`** (2 slots: index 0 for the WAN router, index 1 for an optional diagnostic participant), leaving `rs_six_topic_participant_v6` at `[0-15]@` for single-host loopback tests.
- **Validation:** `harness_v2/qos/test_wan_policy.py` passed **9/9** (`0.173 s`) inside `connext:7.7.0`; owned mesh restart reached **6/6 `PRESENCE_ALIVE`/`ROUTER_OK`**.
- **Measurement:** Bounded 35 s `dumpcap -i emane0` capture on `Control_20` (993 packets, 0 drops, covering a full 30 s SPDP2 cycle) + `/api/traffic_stats`:

| Metric | Before (Run 3: `[0-15]@` + o11y on) | After (Run 4: `[0-1]@` + o11y off) | Delta |
|---|---|---|---|
| `0x00010082` (SPDP2 on `Control_20`) | 54.0 kbps (`25.2 pps`) | **1.5 kbps** (`0.7 pps`) | **-97%** |
| `ICMPv6` bounces on `Control_20` | 8.8 kbps (`3.9 pps`) | **1.6 kbps** (`1.5 pps`) | **-82%** |
| IPv4 Domain 0 / 101 leak | 7.9 kbps | **0.0 kbps** | **-100%** |
| `Control_20` `emane0` total idle | 171.1 kbps (`42.0 pps`) | **129.8 kbps** (`28.7 pps`) | **-24% kbps / -32% pps** |
| 7-node aggregate idle TX (`/api/traffic_stats`) | 456.1 kbps (`57,012 B/s`) | **359.3 kbps** (`44,916 B/s`) | **-96.8 kbps (-21%)** |

---

## Run 5 — 2026-12-07 · 6-Platform Operational User-Data Baseline (ALL Topics Requested, 1x Clock)

- **Configuration:** `Control_20` + `Platform_30`–`Platform_35` (`TEAM_A` = 30–32, `TEAM_B` = 33–35), **1x real-time clock**, active ORBIT missions around `target_1`/`target_2` (both visible), and **all 12 operational topics selected and observed** on every platform (`PlatformStatus`, `PlatformMissionStatus`, `PlatformDetailStatus`, `PlatformWaypointStatus`, `PlatformDebugStatus`, `PlatformThrusterStatus`, `PlatformPowerStatus`, `ContactReport`, `ActRouterDiagnostics`, `PlatformCommandAck`, `RouterHealth`, `RouterConfig`, plus team `PlatformData`).
- **Measurement:** 30 s `emane0` capture on `Control_20` + 10 polled `/api/traffic_stats` & `/api/emane_controller` snapshots (averaged over 30 s), then cleanly restored to idle.

| Layer / Category | 6-Platform Live Baseline (`six_topic_union` + zlib + `[0-1]@` + o11y off) | Notes |
|---|---:|---|
| **Application payload TX** (7-node avg) | **244.1 kbps** (25.6% of TX; **~40.7 kbps / platform**) | Compare vs. 198.64 kbps (2-platform March cross-network capture in `comms-workload-characterization.md`) |
| **Overhead TX** (7-node avg) | **708.4 kbps** (74.1% of TX) | Includes `RouterHealth` (`P1_Periodic`), `RouterConfig`, RTPS headers/GAPs |
| **Discovery TX** (7-node avg) | **3.0 kbps** (0.3% of TX) | Down from ~54+ kbps before `[0-1]@` + Observability disable |
| **Total Ethernet TX** (7-node avg) | **955.5 kbps** | `Control_20` `emane0`: **380.1 kbps** (`63.3 pps`, 181 GAPs in 30 s) |
| **EMANE MAC TX unicast** (7-node avg) | **1,069.1 kbps** (`219.6 pps`) | ~53% of the 2 Mbps RF Pipe ceiling |

---

## Run 6 — 2026-12-07 · Realistic Worst-Case ~100 kbps/boat Mission-Mode Baseline (`worst_case_100kbps`)

- **Implementation:** Added optional `sequence<octet, 4096> payload;` to `platform_data` and `contact_report` in `harness_v2/datamodel/ActTypes.idl` (empty in default `nominal` mode), regenerated `ActTypes.xml`, rebuilt `router/build` (**10/10 C++ tests passed**, `0.70 s`), and added opt-in `ACT_SIM_WORKLOAD_PROFILE=worst_case_100kbps` (`3,000 B` `ContactReport` + `1,600 B` `PlatformData` semi-random bytes at 1 Hz) in `harness_v2/sims/platform_sim.py` and `harness_v2/scripts/run_container_baseline.sh`.
- **Configuration:** 6 platforms (`TEAM_A` = 30–32, `TEAM_B` = 33–35), **1x clock**, active ORBIT missions, `target_1`/`target_2` visible, Mission-mode topics active (`six_topic_union` + zlib + `[0-1]@` + o11y off).

| Metric (7-Node 30 s Average) | Measured Rate | Notes |
|---|---:|---|
| **Application payload TX (user data)** | **626.2 kbps** (**104.4 kbps / boat**) | **50.3%** of total TX — right on the ~100 kbps/boat worst-case operational target |
| **Overhead TX** | **619.5 kbps** | **49.7%** of total TX |
| **Discovery TX** | **0.0 kbps** | Steady-state discovery overhead eliminated |
| **Total Ethernet TX** | **1,245.7 kbps** | — |
| **EMANE MAC TX unicast** | **1,373.0 kbps** (`215.0 pps`) | **0 MAC TX drops**; ~69% of the 2 Mbps RF Pipe (~31% headroom) |
| **Router `ERROR` lines** | **0** | Clean across all 7 containers |

---

## Run 7 — 2026-12-07 · Canonical DDIL Baseline Test (6-Platform Mission Mode + `ContactReport` Churn)

- **Workload sourcing & provenance:**
  - *Base operational data (~40.7 kbps/boat at 1 Hz):* derived from local customer/mission pcap and recorder characterization in [comms-workload-characterization.md](comms-workload-characterization.md) (March 2-platform cross-network capture + 2024-03-10 mission recorder; excludes the pathological 21.22 Mbps 7-boat simulator fan-out).
  - *`ContactReport` instance churn (create / 2 s updates / 8 s `dispose_instance`):* derived from a **verbally communicated operational use case** (100 ops/sec of keyed contact instances updated every 2 s and coming/going with real disposals), formalized in [instance-churn-reconnect-test-plan.md](instance-churn-reconnect-test-plan.md) and `spikes/instance_churn_reconnect/README.md`, and integrated into `harness_v2/sims/platform_sim.py`.
- **Spike workload integrated (`harness_v2/sims/platform_sim.py`):** Ported the deterministic create / update (ages 2, 4, 6 s) / real `dispose_instance` (age 8 s) + 1 stationary contact scheduler into `platform_sim.py` (`ACT_SIM_WORKLOAD_PROFILE=worst_case_100kbps`). First measured at `ACT_SIM_CONTACT_OPS_PER_SEC=16.7` per boat (**100 fleet ops/sec**: 20 creates + 60 updates + 20 disposes/sec, ~160 active fleet contacts, `DATA_PAYLOAD_BYTES=400`), then tuned to the canonical default `10.0 ops/s` per boat (`DATA_PAYLOAD_BYTES=0`, **60 fleet ops/sec**, ~96 active fleet contacts) to sit right at ~100 kbps/boat with ~20% RF headroom.
- **Configuration:** 6 platforms (`TEAM_A` = 30–32, `TEAM_B` = 33–35), **1x clock**, active ORBIT missions, `target_1`/`target_2` visible.

| Metric (7-Node 30 s Average) | Measured Rate | Notes |
|---|---:|---|
| **Application payload TX (user data)** | **905.4 kbps** (**150.9 kbps / boat**) | **47.4%** of total TX (real create/update/dispose churn, no artificial contact padding) |
| **Overhead TX** | **1,002.9 kbps** | **52.6%** of total TX |
| **Discovery TX** | **0.0 kbps** | Steady-state discovery overhead eliminated |
| **Total Ethernet TX** | **1,908.3 kbps** | — |
| **EMANE MAC TX unicast** | **1,980.3 kbps** (`401.3 pps`) | **0 MAC TX drops**; **99.0%** of the 2 Mbps RF Pipe ceiling |
| **Router `ERROR` lines** | **0** | Clean across all 7 containers |

- **Tuned default (`ACT_SIM_CONTACT_OPS_PER_SEC=10.0`, `DATA_PAYLOAD_BYTES=0`, 60 fleet ops/s = 12 creates + 36 updates + 12 disposes/s, ~96 active fleet contacts):**
  - `application_payload TX`: **566.7 kbps** (**94.5 kbps / boat**, 39.3% of TX)
  - `overhead TX`: **874.6 kbps** (60.7% of TX); `discovery TX`: **0.0 kbps**
  - `total Ethernet TX`: **1,441.3 kbps**; `EMANE MAC TX unicast`: **1,604.8 kbps** (`309.0 pps`, **0 drops**, ~80% of 2 Mbps RF Pipe)
  - `router ERROR lines`: **0**

---

## Run 8 — 2026-12-07 · Adversarial DDIL Break-It Suite (against Canonical 94.5 kbps/boat Baseline)

- **Baseline under test:** 6 platforms, 1x clock, `ACT_SIM_WORKLOAD_PROFILE=worst_case_100kbps` (`94.5 kbps/boat` = 40.7 kbps base + 60 fleet ops/s `ContactReport` create/update/dispose churn, `~1.60 Mbps` steady-state MAC TX).
- **Raw JSON artifacts:** `debug/test_reports/ddil_break_it_20261207.json`, `debug/test_reports/ddil_break_it_part2_20261207.json`.

| Scenario | Fault Applied | Result | Key Evidence / Breaks Found |
|---|---|---|---|
| **Stress 1: Sustained Degraded RF** | 20% bidirectional CommEffect loss + **150 kbps** unicast cap + 50 ms latency + 10 ms jitter on all 6 C2 links for 60 s | **FAIL (real defect)** | **Reliable `P2_Event` lost 175 samples on `Platform_35`** (`rs.gateway.history_error family=P2_Event rejected=0 lost=175 last_loss_reason=1` = `LOST_BY_WRITER`); `Platform_35` command ACK spiked to **8,524.5 ms** (vs. 499.9 ms on 30–34); `max_position_age_ms` hit **3,465 ms** (> 2.5 s nav stale threshold) |
| **Stress 2: 120 s Hub Blackout + 60 ops/s Churn Storm** | 150 dB pathloss on all 6 C2 links for 120 s while 60 ops/s `ContactReport` churn continued, then simultaneous restore | **PASS (with DDIL UX gap)** | All 6 `STALE` in **3.59 s**; all 6 returned `ALIVE` in **0.01–1.53 s**; peak MAC TX **2,839.3 kbps** (`0` drops); all 6/6 fresh `replace_route` ACKs in **449.1 ms**; 0 new router errors. **Gap:** `POST /api/mission_commands` rejected mid-outage command queueing with **`HTTP 409 Conflict`** instead of letting `P1_Event` store-and-forward |
| **Stress 3: Asymmetric One-Way Kill** | `Platform_30 -> Control_20` 100% CommEffect loss for 60 s (`Control_20 -> Platform_30` intact) | **PASS** | `Control_20` detected `Platform_30` `STALE` in **1.56 s**; recovered `ALIVE` in **0.32 s** on restore; post-restore `replace_route` ACK in **455.6 ms**; 0 new router errors |
| **Stress 4: 330 s (> 300 s) `DEAD` Threshold + Full Rediscovery** | `Control_20 <-> Platform_30` 150 dB pathloss for 330 s (past 300 s `WAN_TIMEOUT_SEC`), then restore | **RECOVERED (with API race)** | `Platform_30` hit `STALE` at **1.52 s** and **`PRESENCE_DEAD` at `302.02 s`**; after restore at 330 s, full SPDP/SEDP rediscovery restored `PRESENCE_ALIVE` (`pos_age=507 ms`, RTT `43–89 ms`, 0 new router errors). **Gap:** immediate `replace_route` right at `PRESENCE_ALIVE` hit `HTTP 409` because `available` lags `PRESENCE_ALIVE` until the first fresh `PlatformStatus` arrives |

### Top Actionable Breaks to Investigate Next
1. **`P2_Event` `LOST_BY_WRITER` (`lost=175`) under 20% loss + 150 kbps cap — ROOT-CAUSED (2026-12-07):**
   - Verified `last_loss_reason=1` is `DDS_LOST_BY_WRITER` (`dds_c_subscription.h:153`).
   - Audit logs (`debug/platform_35_debug/events.jsonl` & `debug/control_20_debug/events.jsonl`) confirmed **4/4 `PlatformCommandAck`s** for `Platform_35` were delivered (**zero actual commands/ACKs for `Platform_35` were lost**).
   - **Cause:** All 7 routers share `P2_Event` (`VOLATILE` + `KEEP_ALL` + `disable_preemptive_nack=true`). `Platform_35`'s `wan_in_P2_Event` reader is matched with `Control_20` and `Platform_30..34`'s `wan_out_P2_Event` writers while filtering out all other nodes' commands/ACKs via CFT. Under 20% CommEffect loss, dropped `GAP`/heartbeat packets for those filtered-out sequence numbers combined with `VOLATILE` writer reclamation caused `first_sn` to jump past 175 filtered samples, firing `on_sample_lost(lost=175, DDS_LOST_BY_WRITER)`.
   - **Why `Platform_35`'s ACK took 8.52 s:** `wan_event` uses `WAN_HB_PERIOD_SEC=3` + `disable_preemptive_nack=true`, so 2 dropped packets under 20% loss incur ~2–3 heartbeat intervals (~6–9 s) of repair delay. Also noted: `Mission` (`ControlCommand`) currently maps to `P2_Event` (priority 300 / AF41), not `P1_Event` (priority 600 / CS6).
2. **Offline command queueing (`HTTP 409 Conflict`):** Decide whether operators should be allowed to queue C2 commands to `STALE` platforms for `P1_Event` store-and-forward delivery on reconnect.

---

## Run 9 / 9b — 2026-12-07 · `fast_heartbeat_period` + `LIFESPAN` + `PRESENCE_STALE` Store-and-Forward Verification

- **Changes validated:**
  - `harness_v2/qos/act_qos_profiles.xml`: set `fast_heartbeat_period = 0.5 s` + `max_heartbeat_retries = 600` (`600 × 0.5 s = 300 s`, preserving the full 300 s `WAN_TIMEOUT_SEC` window) on `rs_six_topic_p1_event` and `rs_six_topic_p2_event`, plus `<lifespan>600 s</lifespan>` on `rs_six_topic_p2_event`. (`test_wan_policy.py`: **9/9 passed**, `0.184 s`).
  - `gui/mesh_dashboard/server/mesh_bridge.py`: allowed queueing mission commands to `PRESENCE_STALE` peers (still blocking `PRESENCE_DEAD` / missing peers). (`test_emane_config.py`: **11/11 passed**, `0.810 s`).
- **Raw JSON artifacts:** `debug/test_reports/run9_verify_ddil_fixes_20261207.json`, `debug/test_reports/run9b_store_and_forward_20261207.json`.

| Scenario | Result | Key Measurements |
|---|---|---|
| **Run 9 Stress 1 (20% loss + 150 kbps cap + 50 ms latency, 60 s)** | **6/6 ACKed, 3× faster worst ACK** | Worst `replace_route` ACK dropped from **8,524.5 ms → 2,795.0 ms** (`476.7–2,795.0 ms`); 1 CFT-filtered `P2_Event` `LOST_BY_WRITER` log |
| **Run 9 Stress 2 (initial run before raising `max_heartbeat_retries` to 600)** | **Exposed retry-math trap** | With `0.5 s × 100 retries = 50 s < 60 s`, all 6 readers went inactive 10 s before restore and dropped the 6 queued commands — directly proving why `max_heartbeat_retries` must scale with `fast_heartbeat_period` |
| **Run 9b Stress 2 (`max_heartbeat_retries = 600`, 120 s hub blackout + 6 commands queued mid-outage at t=60 s)** | **6/6 STORE-AND-FORWARD DELIVERED!** | All **6/6** commands queued while every peer was `PRESENCE_STALE` (100% blacked out) were **automatically delivered and ACKed in `6.1–623.6 ms`** on restore (`Platform_30/31: 6.1 ms`, `Platform_35: 319.4 ms`, `Platform_32/33/34: 623.6 ms`); all 6 returned `ALIVE` in **0.01 s**. Only 5 CFT-filtered other-platform `P2_Event` `LOST_BY_WRITER` logs (`lost=6,5,4,3,2`) |

---

## Run 10 — 2026-12-08 · `RouterHealth` 5 s Cadence + `routes` Moved to Change-Driven `RouterConfig`

- **Changes validated:**
  - `harness_v2/datamodel/ActTypes.idl` & regenerated `ActTypes.xml`: added `sequence<RouterCompactRouteHealth> routes;` to `RouterConfig` (kept on `RouterHealth` for LAN mesh cache).
  - `router/src/core/PresenceMonitor.hpp` & `PresenceMonitor.cxx`: set `kHeartbeatPeriodMs = 5000` (5 s / 0.2 Hz), stripped `routes` from WAN `RouterHealth` in `shared_status_` mode, published `routes` in change-driven reliable `RouterConfig`, and re-merged them into LAN `ActRouterMeshStatus`.
  - `harness_v2/qos/act_qos_profiles.xml` & `test_wan_policy.py`: raised `wan_union_periodic` writer/reader deadline from `2 s` → `10 s` (2× cadence).
  - **Build & tests:** Rebuilt `router/build` — **10/10 C++ tests passed** (`0.69 s`) and **9/9 native `test_wan_policy.py` passed** (`0.170 s`).
- **Live verification (`Control_20` + 6 platforms, `ACT_SIM_WORKLOAD_PROFILE=worst_case_100kbps`):**
  - LAN `/api/mesh_status` `routes` preserved: `observer=13`, `peers=[18, 18, 18, 18, 18, 18]`.
  - `0x80002102` (`RouterHealth` on `Control_20` `emane0`): dropped from **94.0 kbps (`12.1 pps`, avg 997 B)** → **13.7 kbps (`2.4 pps`, avg 717 B)** (**-85.4%**).

| Active 6-Platform Mission Mode Metric (30 s Avg) | Before (Run 7 tuned: 1 s health + routes) | After (Run 10: 5 s health + routes on `RouterConfig`) | Delta |
|---|---:|---:|---:|
| **Application payload TX** | 566.7 kbps (`94.5 kbps/boat`, 39.3%) | **572.8 kbps** (**`95.5 kbps/boat`**, **48.6%**) | steady |
| **Overhead TX** | 874.6 kbps (60.7%) | **604.6 kbps** (**51.4%**) | **-270.0 kbps (-31%)** |
| **Total Ethernet TX** | 1,441.3 kbps | **1,177.5 kbps** | **-263.8 kbps (-18%)** |
| **EMANE MAC TX unicast** | 1,604.8 kbps (80% of 2 Mbps pipe) | **1,313.9 kbps** (**66% of 2 Mbps pipe**, 0 drops) | **-290.9 kbps (+14% RF headroom)** |
| **Router `ERROR` lines** | 0 | **0** | clean |

---

## Run 11 — 2026-12-08 · Full 6-Platform 330 s (5.5-Min) `DEAD` Blackout & Simultaneous Rediscovery Storm

- **Baseline under test:** 6 platforms (`TEAM_A` = 30–32, `TEAM_B` = 33–35), 1x clock, `ACT_SIM_WORKLOAD_PROFILE=worst_case_100kbps` (`95.5 kbps/boat`, 60 fleet ops/s `ContactReport` churn), 5 s `RouterHealth` + `routes` on `RouterConfig`, `fast_heartbeat_period = 0.5 s` / `max_heartbeat_retries = 600` / `LIFESPAN = 600 s`.
- **Fault applied:** All 6 `Control_20 <-> Platform_30..35` links severed simultaneously (`150 dB` pathloss) for **330 s (5.5 minutes)**, then restored simultaneously (`reset_all: true`, `1.42 s`).
- **Raw JSON artifact:** `debug/test_reports/run11_6node_dead_storm_20261208.json`.

| Metric | Measured Result | Notes |
|---|---|---|
| `ALIVE → STALE` (all 6) | **6.01–10.04 s** | Matches new 5 s `RouterHealth` + 10 s deadline |
| `STALE → DEAD` (all 6) | **294.83–300.84 s** | All 6/6 crossed the 300 s `WAN_TIMEOUT_SEC` discovery lease |
| `DEAD → ALIVE` + fresh position (all 6) | **24.88–27.74 s** | Within one 30 s SPDP2 assertion period (`participant_liveliness_assert_period = 30 s`) |
| Peak recovery MAC TX / drops | **2,675.1 kbps** / **0 drops** | Clean simultaneous 6-node SPDP/SEDP rediscovery |
| Post-`DEAD` `replace_route` ACKs (6/6) | **359.1–1,162.1 ms** | `missing_acks: []` |
| `RouterConfig` re-sync (`routes` / `filters`) | 4/6 immediate, **6/6 (`18` routes / `6` filters)** within next 30 s refresh | `Platform_32`/`33` waited for the 30 s periodic `RouterConfig` refresh because `P1_Event` is `VOLATILE` |
| Router `ERROR` lines | **0** | Completely clean across all 7 containers |

---

## Run 12 — 2026-12-08 · `RouterConfig` Moved to `TRANSIENT_LOCAL` `P2_State` (Change-Only, No 30 s Refresh)

- **Changes validated:**
  - `router/routing_service/GatewayModel.cxx` & `router/routing_service/run.py`: mapped `RouterConfig` in `six_topic_union` from `VOLATILE` `P1_Event` → `TRANSIENT_LOCAL` **`P2_State`** (`KEEP_LAST(1)` writer / `KEEP_ALL` reader).
  - `router/src/core/WanAdapterFactory.hpp`, `router/routing_service/GatewayMonitor.hpp`, `router/src/core/PresenceMonitor.cxx`: added `config_is_transient_local()` so `six_topic_union` publishes `RouterConfig` **strictly on boot + on change** (no 30-second periodic republish; 2-/3-topic `VOLATILE` modes keep their 30 s refresh).
  - `router/routing_service/test_config.py`: updated six-topic `RouterConfig` family/priority/CFT assertions.
- **Validation:** Rebuilt `router/build` — **10/10 C++ tests** (`0.74 s`) and **33/33 `test_config.py`** (`5.021 s`, including all 11 native tests) passed.
- **Live verification (6-platform mesh, `worst_case_100kbps`):**
  - `Control_20`: `ROUTER_OK`, `routes=13`, `filters=6`.
  - All 6 platforms (`Platform_30`–`Platform_35`): `PRESENCE_ALIVE`, `ROUTER_OK`, **`routes=18`**, **`filters=6`** immediately on startup via `P2_State` `TRANSIENT_LOCAL`, **0 router `ERROR` lines**.
  - *(Operational note: cleared 77 GB of overnight `debug/*_debug/` container logs before launch; disk usage back to 37%.)*

---

## Run 13 — 2026-12-08 · Symmetric 3-High / 3-Low Six-Topic WAN Contract (`High_*` / `Low_*`)

- **Topic & QoS matrix (`six_topic_union`, all `WanFrame` + zlib):**
  - `High_Event` (`rs_six_topic_high_event`, DSCP `CS6`, `RELIABLE`/`VOLATILE`/`KEEP_ALL`, `0.5 s` fast HB / `600` retries / `600 s` `LIFESPAN`): `Mission` (`ControlCommand`), `Team`, `PlatformCommandAck`.
  - `High_State` (`rs_six_topic_high_state`, DSCP `CS6`, `RELIABLE`/`TRANSIENT_LOCAL`/`KEEP_LAST(1)` writer): `RouterConfig` (change-only, no 30 s refresh).
  - `High_Periodic` (`rs_six_topic_high_periodic`, DSCP `CS6`, `BEST_EFFORT`/`VOLATILE`/`KEEP_LAST(1)`, 10 s deadline): `RouterHealth` (5 s cadence), `PlatformStatus`.
  - `Low_Event` (`rs_six_topic_low_event`, DSCP `AF31`): low-priority discrete events.
  - `Low_State` (`rs_six_topic_low_state`, DSCP `AF31`, `RELIABLE`/`TRANSIENT_LOCAL`/`KEEP_LAST(1)` writer): `ContactReport` (isolated from `RouterConfig`).
  - `Low_Periodic` (`rs_six_topic_low_periodic`, DSCP `AF31`): `PlatformMissionStatus`, `PlatformData`, `Detail`, `Debug`, `Thruster`, `Power`, `Waypoint`, `ActRouterDiagnostics`.
- **Validation:** Rebuilt `router/build` — **10/10 C++ tests** (`0.70 s`), **9/9 native `test_wan_policy.py`** (`0.170 s`), **33/33 `test_config.py`** (`5.002 s`), and **5/5 `test_mesh_launcher.py`** (`3.384 s`) passed.
- **Live 6-platform mesh verification:** All 7 routers (`Control_20` + `Platform_30`–`35`) report `ROUTER_OK`, all 6 symmetric WAN topics observed (`['High_Event', 'High_Periodic', 'High_State', 'Low_Event', 'Low_Periodic', 'Low_State']`), `routes=18` populated immediately via `High_State`, `High_Event` route command ACKed in **105.5 ms**, **0 router `ERROR` lines**.

---

## Run 14 — 2026-12-08 · Binary `WanFrame` (Schema 5) + `AutoKeyCodec` + `MASK_NONE` Ported to Production Processor

- **Changes ported to C++ Routing Service processor:**
  - `harness_v2/datamodel/ActTypes.idl` & regenerated `ActTypes.xml`: replaced `WanFramePayload` union with `sequence<octet, 65536> payload` on `WanFrame` (schema 5, zero application types/enums on WAN).
  - `router/src/core/WanCodec.hpp` & `WanCodec.cxx`: implemented C++ `AutoKeyCodec` (reversible length-prefixed canonical key encoding supporting strings, ints, enums, booleans, nested structs, unkeyed sentinel, and `ContactReport` authoritative `source_id` restoration) + CDR `to_cdr_buffer`/`from_cdr_buffer` with 8-byte `ACT5` + FNV-1a type-tag integrity header.
  - `router/src/core/PresenceMonitor.cxx`: stamps passive RTT on `RouterHealth` before binary `pack()`.
  - `harness_v2/qos/act_qos_profiles.xml`: set `<enabled_builtin_channels>MASK_NONE</enabled_builtin_channels>` on `rs_six_topic_participant_v6` (disables ServiceRequest & TypeLookup on WAN; LAN keeps defaults).
- **Validation gate:** Rebuilt `router/build` — **10/10 C++ tests** (`0.65 s`), **9/9 native `test_wan_policy.py`** (`0.170 s`), **33/33 `test_config.py`** (`4.863 s`), **43/43 dashboard tests** (`1.140 s`), and **64/64 `test_traffic_accounting.py`** (`2.398 s`) passed.
- **Live 6-platform EMANE verification (canonical `95.4 kbps/boat` Mission mode + 60 fleet ops/s `ContactReport` churn):**

| Metric (7-Node Active Mission Mode) | Run 7 (Union + 1 s health) | Run 10 (Union + 5 s health) | **Run 14 (Binary `WanFrame` + `AutoKeyCodec` + `MASK_NONE`)** |
|---|---:|---:|---:|
| **Application payload TX** | 566.7 kbps (`94.5/boat`, 39.3%) | 572.8 kbps (`95.5/boat`, 48.6%) | **572.6 kbps (`95.4/boat`, 64.1%)** |
| **Overhead TX** | 874.6 kbps (60.7%) | 604.6 kbps (51.4%) | **320.6 kbps (35.9%)** (**-63% vs Run 7**) |
| **Discovery TX** | 0.0 kbps | 0.0 kbps | **0.0 kbps** |
| **Total Ethernet TX** | 1,441.3 kbps | 1,177.5 kbps | **893.3 kbps** (**-38% vs Run 7**) |
| **EMANE MAC TX unicast** | 1,604.8 kbps (80% pipe) | 1,313.9 kbps (66% pipe) | **994.6 kbps (49.7% pipe, 0 drops)** |
| **ServiceRequest / TypeLookup pkts (15 s `emane0`)** | present | present | **0** |
| **6/6 `High_Event` route ACKs** | — | — | **211.4 ms** (all 6) |
| **Router `ERROR` lines** | 0 | 0 | **0** |













