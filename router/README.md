# ACT WAN Gateway (RTI Routing Service Plugin)

Application-agnostic RTI Connext DDS 7.7.0 Routing Service gateway that
auto-discovers local LAN topics via native `<auto_topic_route>` and bridges them
across 6 shared WAN channels (`High`/`Low` × `Event`/`State`/`Periodic`) using
binary `WanFrame` envelopes (ZLIB-compressed on the wire via Connext
`DataRepresentation` QoS in `act_qos_profiles.xml`) with sender-side
Content-Filtered Topic (CFT) enforcement.

## Processor Plugin Architecture (Connext Reference Overview)

- **`ActGatewayPlugin`** (`ProcessorPlugin` in `src/GatewayProcessor.cxx`):
  Instantiates one lightweight **`GatewayRouteProcessor`** (`NoOpProcessor`) per
  configured `<topic_route>` / `<auto_topic_route>`, sharing a single
  **`GatewayHub`** instance across the process.
- **`wan_hub` (`route_role=hub`, `IMMEDIATE`)**:
  Owns the 6 shared `WanFrame` inputs/outputs, `GatewayMonitor` (`GwStatus` +
  `GatewayControl` Request-Reply replier), and the 50 ms `pump()` loop.
- **`lan_auto` (`route_role=auto_lan`, `ON_DOMAIN_MATCH`)**:
  Delegates LAN topic discovery, TypeLookup, and QoS matching to Routing
  Service's native `<auto_topic_route>`, attaching/detaching the underlying
  `DynamicData` `DataReader` / `DataWriter` handles in `GatewayPorts`.

## Key Properties

- **Zero application schemas in router config:** [config/gateway.xml](./config/gateway.xml)
  registers only `WanFrame` (WAN) and `RouterStatus` (LAN `GwStatus`). Any LAN
  `DynamicData` topic matching the 6 per-channel `ACT_*_TOPICS` lists (minus
  `EXCLUDED_LAN_TOPICS`) is auto-discovered via TypeLookup, QoS-matched by RTI
  Routing Service, and routed onto its assigned WAN channel.
- **Zero third-party build dependencies:** Builds offline against RTI Connext
  DDS 7.7.0 only (no `yaml-cpp`, no network fetch).
- **LAN-only control plane:**
  - **Control In:** `GatewayControl` Request-Reply service (5-op union:
    `GW_SET_TEAMS`, `GW_SET_SUBSCRIPTIONS`, `GW_SET_PUBLICATIONS`,
    `GW_SET_BANDWIDTH_BPS`, `GW_GET_TOPICS`).
  - **Status Out:** Unified `GwStatus` topic (`RouterStatus` including active
    policy, local health, peer presence/RTT, and RTPS link stats).

## Directory Layout

- `CMakeLists.txt` — builds `libact_gateway_processor.so` and `test_full_type_bindings`
- `config/gateway.xml` — single static Routing Service config shared by control and platform nodes
- `start_gateway.sh` — standalone user-example launcher for a single gateway node
- `src/` — `GatewayProcessor.cxx`, `GatewayModel.{hpp,cxx}`, `GatewayMonitor.{hpp,cxx}`, `GatewayPorts.hpp`, plus `src/config/Sha256.*` and `src/core/*`
- `tests/` — C++ unit test (`test_full_type_bindings.cxx`), launcher tests (`test_mesh_launcher.py`), and live Routing Service E2E test (`test_gateway_e2e.py`)
- `run_tests.sh` — CTest runner for `router/build`

## Build & Test

```bash
# Build (inside connext:7.7.0 or any host with NDDSHOME set to Connext 7.7.0)
cmake -S router -B router/build
cmake --build router/build -j4

# C++ unit test
bash router/run_tests.sh

# Launcher & live Routing Service E2E tests
python3 -m unittest discover -s router/tests -v
```

## Running Directly with `rtiroutingservice`

Use the standalone example launcher [start_gateway.sh](./start_gateway.sh) (supports
environment overrides or `--env <file>`):

```bash
# Default Platform_30 gateway
./router/start_gateway.sh

# Control node override
NODE_NAME=Control_20 ROLE=control LAN_DOMAIN=20 ./router/start_gateway.sh
```

Or invoke `rtiroutingservice` directly with the 6 per-channel topic lists
(comma-separated, no spaces around commas) and optional global periodic rate cap:

```bash
export NDDS_QOS_PROFILES=/workspace/example/qos/act_qos_profiles.xml
export NODE_NAME=Platform_30
export ROLE=platform
export ROUTER_NAME=platform-30-gateway
export LAN_DOMAIN=30
export WAN_DOMAIN=200
export LAN_QOS_PROFILE=ACT_QOS_LIB::lan_router_participant
export WAN_QOS_PROFILE=ACT_QOS_LIB::rs_six_topic_participant_v6
export TYPES_XML=/workspace/example/datamodel/gen/ActTypes.xml
export PLUGIN_LIB=/workspace/router/build/libact_gateway_processor.so
export HIGH_EVENT_TOPICS="Mission,PlatformCommandAck"
export LOW_EVENT_TOPICS=""
export HIGH_STATE_TOPICS="Team,ContactReport"
export LOW_STATE_TOPICS=""
export HIGH_PERIODIC_TOPICS="PlatformStatus"
export LOW_PERIODIC_TOPICS="PlatformMissionStatus,PlatformDetailStatus,PlatformWaypointStatus,PlatformDebugStatus,PlatformThrusterStatus,PlatformPowerStatus,PlatformData"
export PERIODIC_MIN_SEPARATION_MS="1000"

"$NDDSHOME/bin/rtiroutingservice" \
  -cfgFile "${TYPES_XML};/workspace/router/config/gateway.xml" \
  -cfgName ACTGateway -verbosity WARN
```
