# Full System Test & Breakage Review Findings (2026-12-14)

## Scope & Environment

- **Commit tested:** `1ce3dfe` (`main`, post-QoS profile cleanup and `system_config.yaml` addition)
- **Runtime:** Connext DDS 7.7.0 (`connext:7.7.0` Docker image) + 5-node containerized EMANE mesh (`Control_20` + `Platform_30..33`, IPv6 `fd42:88::*`, CommEffect shim active)
- **Validation phases:**
  1. Full existing C++ and Python test suites (`router/`, `example/tests/`, `gui/mesh_dashboard/tests/`)
  2. Live EMANE containerized mesh baseline + 7 stress/breakage scenarios (`S1`–`S7`)

---

## 1. Existing Test Suite Results

| Suite | Command / Target | Result |
|---|---|---|
| Router C++ build & unit tests | `cmake --build router/build && bash router/run_tests.sh` | **1/1 passed** (`full_type_bindings`) |
| Router Python & live `rtiroutingservice` E2E | `router.tests.test_mesh_launcher`, `router.tests.test_gateway_e2e` | **6/6 passed** |
| Example Python unit & native QoS tests | `example/tests/test_*.py` (5 modules) | **35/35 passed** *(see #9 below for read-only mount note)* |
| Dashboard Python tests | `gui/mesh_dashboard/tests/test_*.py` (9 modules) | **41 passed**, 11 skipped *(Playwright browser tests not installed in container/host)* |

---

## 2. Live EMANE Stress & Breakage Scenarios

| Scenario | Test Setup | Observed Result |
|---|---|---|
| **Baseline** | 5-node EMANE mesh, `TEAM_A`, `reset_all` verified empty | All 4 platforms `PRESENCE_ALIVE` / `ROUTER_OK`, 100% nominal delivery across 44 rows; **caught Bug #1** on `GET /api/gateway_config/draft`. |
| **S1A / S1B — Asymmetric One-Way Loss** | 50% loss + 400 ms latency + 50 ms jitter on `Control_20 → Platform_30`, then reversed (`Platform_30 → Control_20`) | **Passed.** Only impaired direction's best-effort `High_Periodic` dropped (66.7% forward, 0% settled reverse). Reliable `High_Event` delivered **3/3 (100%)** in both directions (including 50% ACKNACK loss). Unrelated `Platform_32` stayed **100%**. |
| **S2 — Bidir 40% Loss + 64 kbps Cap** | `set_bandwidth_bps(64000)` + bidirectional 40% loss / 200 ms latency / 64 kbps EMANE cap + live team change | All peers stayed `PRESENCE_ALIVE`; `Low_State` team change delivered 1/1. **Caught Bugs #2, #3, and #4.** |
| **S3 — 100% Blackout → Recovery** | 100% bidirectional loss on `Control_20 ↔ Platform_30` + team change during blackout | **Passed.** `Platform_30` transitioned to `PRESENCE_STALE` at **10.0 s** (exact 10 s deadline); unrelated peers stayed `PRESENCE_ALIVE` (186–277 ms delta). Recovered to `PRESENCE_ALIVE` in **1.7 s** after reset. `High_Event` delivered **6/6 (100%)** and `Low_State` **1/1 (100%)** via store-and-forward. *(See Caveat #8.)* |
| **S4 — Rapid Link Flap + Churn** | 4× rapid 3 s blackout/restore cycles on `Platform_31` with simultaneous team (`TEAM_A→B→C→A`) and bandwidth (`128k→512k→64k→4M`) churn | **Passed.** All API calls returned 200/204; all 4 peers settled `PRESENCE_ALIVE`. |
| **S5 — Overlapping Multi-Profile + Partial Reset** | 3 simultaneous directional impairments (`C20→P30` 30%, `P31→C20` 35%, `P32→P33` 40%), then partial reset of `C20→P30` only | **Passed.** Partial reset removed only `C20→P30` while preserving the other 2; all 4 peers remained `PRESENCE_ALIVE` (zero EMANE `No Profile` drops). |
| **S6 — Extreme / Invalid Inputs** | `set_bandwidth_bps` (`0`, `-100`, `1000`, `8000`, `100M`), invalid EMANE loss/latency/self-pair/unknown node, invalid `delivery_stats` windows, empty config validate | `8 kbps` and `100 Mbps` succeeded; `0`/`1000` cleanly rejected (HTTP 409 `>= 8000`); invalid loss/latency/self-pair/windows/draft cleanly rejected (HTTP 400). **Caught Bugs #5 and #6.** |
| **S7 — Live Container Restart** | `docker restart act-emane-container-baseline-platform-33-1` | **Caught Caveat #7:** `Platform_33` never rejoined the EMANE mesh (`PRESENCE_STALE` at 55.5 s, 0 delivery). |

---

## 3. Prioritized Findings

### Bug #1 [HIGH] — `GET /api/gateway_config/draft` returns HTTP 500 on live mesh
- **Observed:** `HTTP 500` with `{"error": "invalid literal for int() with base 10: '$(ACT_LAN_DOMAIN)'"}`.
- **Root cause:** `router/config/gateway.xml` uses Connext XML configuration variable `$(ACT_LAN_DOMAIN)`. The draft loader in `gui/mesh_dashboard/server/gateway_config.py` calls `int(...)` without expanding `<configuration_variables>` / environment variables.
- **Impact:** Opening the Config tab draft fails on a live mesh.

### Bug #2 [HIGH] — `ACT_TOPIC_CHANNELS` is ignored during `auto_topic_route` discovery
- **Observed:** Inside `control-20`, `ACT_TOPIC_CHANNELS` is set to `Mission=High_Event,PlatformCommandAck=High_Event,Team=High_State,ContactReport=High_State,PlatformStatus=High_Periodic:1000,...`, yet `router.log` and `GwStatus` both show `Team → Low_State`, `ContactReport → Low_State`, and `PlatformStatus → Low_Periodic` on all nodes.
- **Root cause:** In `router/config/gateway.xml`, `act.topic_channels` is passed to the `wan_hub` processor (`<route name="wan_hub">`), whereas `<auto_topic_route name="lan_auto">` has its own `<processor>` property block without `act.topic_channels` (and/or discovers topics before/independently of `wan_hub`'s channel map).
- **Impact:** High-priority state and periodic topics (`Team`, `ContactReport`, `PlatformStatus`) silently route over `Low_*` channels instead of `High_*`.
- **Note:** Under evaluation via XML-only 6-channel env-var spike (`spikes/xml_channel_env_vars/`) before deciding whether to keep YAML topic config for Routing Service.

### Bug #3 [MEDIUM] — `set_bandwidth_bps` logs 4 Connext `ERROR`s per call in `router.log`
- **Observed:** Every `set_bandwidth_bps` RPC returns `HTTP 200 accepted: True`, yet `router.log` emits:
  ```
  ERROR [...|DELETE FlowController] PRESParticipant_destroyFlowController:!delete flowController
  ERROR [...|DELETE FlowController] DDS_FlowController_destroyI:!delete PRESFlowController
  ```
- **Root cause:** Attempting to destroy a `FlowController` while active WAN DataWriters still reference it during live bandwidth updates.

### Bug #4 [MEDIUM] — Negative `bandwidth_bps` returns HTTP 503 with raw pybind11 C++ error
- **Observed:** `POST /api/gateway_config/live_control` with `{"operation": "set_bandwidth_bps", "bandwidth_bps": -100}` returns `HTTP 503: Unable to cast Python instance of type <class 'int'> to C++ type '?'`.
- **Root cause:** `gui/mesh_dashboard/server/c2_gw_control.py` does not validate `bandwidth_bps >= 0` before writing to the unsigned IDL field. Should return `HTTP 400`.

### Bug #5 [MEDIUM] — `POST /api/gateway_config/live_control` silently ignores `target_router`
- **Observed:** Passing `"target_router": "Platform_30/platform-30-control-platform"` returned `HTTP 200` with `source_node: "Control_20"` and incremented `Control_20`'s `state_revision`.
- **Impact:** Callers attempting to target a remote platform via `target_router` silently mutate `Control_20` instead of receiving a validation error or remote forwarding.

### Bug #6 [LOW] — `POST /api/emane_controller` accepts non-existent nodes with HTTP 200
- **Observed:** Applying a CommEffect impairment to `Control_20 → Platform_99` returned `HTTP 200` and recorded `Platform_99` in active `impairments`.
- **Root cause:** `_emane_nem_id` derives a NEM ID from the `Platform_<N>` naming pattern without checking whether the node exists in the active mesh roster.

### Caveat #7 [OPERATIONAL] — `docker restart <platform>` permanently isolates the node in EMANE
- **Observed:** After `docker restart act-emane-container-baseline-platform-33-1`, `Platform_33`'s gateway restarted and auto-discovered all 12 LAN topics in <1 s, but never discovered any WAN peers (`PRESENCE_STALE` >55 s).
- **Root cause:** `example/scripts/run_container_baseline.sh` broadcasts `emaneevent-pathloss 1:N 0` only once during `up`. A restarted container launches a fresh EMANE process with default infinite RF pathloss. In-container restarts (`/api/platform_restart`) keep EMANE alive and recover cleanly; container restarts require re-broadcasting the nominal pathloss event (or `run_mesh.sh down && up`).

### Caveat #8 [OPERATIONAL] — Superseded `KEEP_LAST(1)` state samples during blackouts show as "Lost" (`0.0%`) in Delivery tab
- **Observed:** In S3, `High_State` (`Control_20 → Platform_30`) reported `sent=5, received=1, lost=3 (0.0%)` after blackout recovery.
- **Root cause:** Expected DDS `KEEP_LAST(1)` semantics (intermediate state writes during blackout are superseded and only the latest snapshot is replayed), but operators viewing the Delivery tab may misinterpret superseded state writes as reliability failures.

### Hygiene #9 [MINOR] — `example/tests/test_platform_dds_owner.py` creates temp dirs in repo root
- **Observed:** `test_platform_dds_owner.py:54` creates `.dds-owner-*` directly in `REPO_ROOT`, causing `OSError: [Errno 30] Read-only file system` when running inside a `:ro`-mounted test container. Should use `tempfile.TemporaryDirectory()` under `/tmp`.
