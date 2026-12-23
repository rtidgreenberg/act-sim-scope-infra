# ACT WAN Gateway (RTI Routing Service Plugin)

Application-agnostic RTI Connext DDS 7.7.0 Routing Service gateway that
auto-discovers local LAN topics via native `<auto_topic_route>` and bridges them
across 6 shared WAN channels (`High`/`Low` × `Event`/`State`/`Periodic`) using
binary `WanFrame` envelopes (ZLIB-compressed on the wire via Connext
`DataRepresentation` QoS in `act_qos_profiles.xml`) with sender-side
Content-Filtered Topic (CFT) enforcement.

## Processor Plugin Architecture (Connext Reference Overview)

- **`ActGatewayPlugin`** (`ProcessorPlugin` in `src/GatewayProcessor.cxx`):
  Creates one `HubProcessor` and a `LanProcessor` for each generated LAN
  route. Both share the same `GatewayHub`.
- **`wan_hub` (`route_role=hub`, `IMMEDIATE`)**:
  Owns the 6 shared `WanFrame` inputs/outputs, `GatewayMonitor` (`GwStatus` +
  `GatewayControl` Request-Reply replier), and the 50 ms `pump()` loop.
- **`lan_auto` (`route_role=auto_lan`, `ON_DOMAIN_MATCH`)**:
  Delegates LAN topic discovery, TypeLookup, and QoS matching to Routing
  Service's native `<auto_topic_route>`, attaching/detaching the underlying
  `DynamicData` `DataReader` / `DataWriter` handles in `GatewayPorts`.
  Each port remains attached until its own disable callback or route
  deletion. Losing a local subscriber must leave the publisher path
  running, and losing a publisher must leave the subscriber path running.
  A hub stop releases the monitor and WAN reader state. LAN ports that
  remain enabled keep their handles. The hub reinstalls receive filters
  on the first pump after restart.

The hub polls enabled LAN inputs on WAN activity and the 50 ms timer.
Keep the explicit KEEP_ALL history override. After discovery, an enabled
subscription retains its WAN interest during a local reader gap. A
matched output is required to drain application samples. Retention is
bounded by native history and resource limits. Detaching the writer
clears its local instance handles. An explicit policy disable survives
rediscovery.

[S09](../spikes/rs_capabilities/s09_adapter/REPORT.md) is the preferred
experiment if a measured performance requirement justifies revisiting
polling. Production uses no adapter wakeup worker.

## Key Properties

- **Zero application schemas in router config:** [config/gateway.xml](./config/gateway.xml)
  registers only `WanFrame` (WAN) and `RouterStatus` (LAN `GwStatus`). Any LAN
  `DynamicData` topic matching the 6 per-channel `ACT_*_TOPICS` lists (minus
  `EXCLUDED_LAN_TOPICS`) is auto-discovered via TypeLookup, QoS-matched by RTI
  Routing Service, and routed onto its assigned WAN channel.
- **Offline build:** Uses RTI Connext DDS 7.7.0 and OpenSSL `libcrypto`
  (no `yaml-cpp`, no network fetch).
- **LAN-only control plane:**
  - **Control In:** `GatewayControl` Request-Reply service (5-op union:
    `GW_SET_TEAMS`, `GW_SET_SUBSCRIPTIONS`, `GW_SET_PUBLICATIONS`,
    `GW_SET_BANDWIDTH_BPS`, `GW_GET_TOPICS`).
  - **Status Out:** Unified `GwStatus` topic (`RouterStatus` including active
    policy, local health, peer presence/RTT, and RTPS link stats).

## Application metadata and audiences

Set `ROUTER_NAME` once per system, for example `Robot_30`. Use that exact
case-sensitive name as the robot's direct address, WAN source, control target
and peer identity. Keep names unique across the mesh and distinct from team
IDs. Team changes do not change the robot's address. The ACT mesh launcher
uses `Control_20` and `Platform_<id>` and passes the same names to the sims.

Teams are additional destination IDs, not a separate routing mechanism.
For example, set `ROUTER_NAME=Robot_30` and `TEAMS=SEARCH,SQUAD_1` in the
launch environment or the XML configuration variables. An addressed sample
can name any one of those three IDs. Give multiple robots the same additional
ID for group delivery. No team registry is needed.

`TEAMS` defaults to empty. Specify up to 15 distinct additional IDs, separated
by commas without spaces. On platforms, `GW_SET_TEAMS` replaces the list at
runtime; an empty list clears it without removing `ROUTER_NAME`. Restarting
reloads the startup list. The names reported in `active_teams` exclude the
permanent address.

At discovery, a top-level string named `act_dest` makes both publications
and subscriptions `addressed` by default. The gateway caches its member
index. For example, `Robot_30` in `TEAM_A` receives samples addressed to
`Robot_30` or `TEAM_A`, not `Robot_31`. No control request is needed.

To use an existing field, change this entry in `configuration_variables`
in [gateway.xml](config/gateway.xml) on all peers, or set `DESTINATION_FIELD`
in their launch environments:

```xml
<element>
  <name>DESTINATION_FIELD</name>
  <value>target_robot</value>
</element>
```

This sets the hub processor property `destination_field` for all topics.
It replaces `act_dest`; there is no fallback list or nested path lookup.
The ACT mesh launcher uses `destination` for Mission and PlatformCommandAck.
Regenerate bundles with the matching plugin and check the chosen field
before deployment: **types without it default to `global`**. A matching
non-string field fails registration. Explicit `addressed` policies on a
type without the field fail when applied, including at discovery for staged
rules. Other explicit audience policies override the discovery default.

The model resolves routing policy without reading application samples. `GwStatus`
and `GW_GET_TOPICS` return the configured audience selectors, not the list of
IDs they happen to resolve to today. For example, `exact:TEAM_A` stays fixed
when membership changes; `teams` follows the local node and its current teams.
Selectors separated by `;` are additive. `none` must stand alone.

[ApplicationMetadata.hpp](src/ApplicationMetadata.hpp) reads the configured
destination field without changing the application payload.

- An empty string or absent optional member adds no destination. The gateway
  skips the write if no other audience remains. The payload is not changed
  by address extraction.
- Application audit fields travel only inside the original payload. Schema-5
  outer run ID stays empty; sequence and time remain available for internal
  health/config checks. The gateway no longer writes test logs. Upgrade the
  [external observer](../docs/external-delivery-verification.md) with the
  gateway; consumers must not rely on application audit headers.
- The gateway no longer overwrites `ContactReport.source`. Like other LAN
  keys, `(source, contact_id)` must distinguish independent instances on the
  receiving LAN. Producers sharing a contact ID can use distinct sources such
  as `Platform_30/Radar` and `Platform_30/Camera`. Before upgrading, update
  producers that relied on the gateway to supply `source`.
  The WAN key still uses the originating `ROUTER_NAME`, original topic and
  LAN instance-handle key hash. It does not change the receiving LAN's keys.

## Migrating application routes

`lan_auto` is the only application route. Use the six channel topic lists
and `EXCLUDED_LAN_TOPICS` for selection, and `GatewayControl` for runtime
publication, subscription and audience changes. The local endpoints must
provide enough type information for Routing Service to create a route.
There is no application type catalog fallback. The six WAN pairs and LAN
status output remain explicitly configured and start without LAN applications.

Routing Service admits topics using the combined allow-list and exclusions.
For an admitted topic, an exact channel assignment wins over a wildcard.
Use `*` and bracket patterns such as `Sensor[12]Status`. Routing Service
7.7 rejects `?` in `allow_topic_name_filter`. Overlapping patterns use
the first match in this order:
`High_Event`, `High_State`, `High_Periodic`, `Low_Event`, `Low_State`,
`Low_Periodic`. The processor uses POSIX `fnmatch` for this selection.
Route status reports the local WAN writer's `publish_mode.priority` from
its resolved QoS, not the transport priority or a remote writer's priority.

The model uses the same publication and subscription batches as `GatewayControl`.
To change a single topic, send a one-entry batch with `replace_all=false`.
With `replace_all=true`, omitted topics are disabled, including topics discovered
later. Rules for named topics not yet discovered are staged until registration.
For a listed topic, an empty channel or audience preserves the prior
selection, including before discovery. The enabled flag and subscription
source selection are explicit on each update. Empty topic names and
publication rates below `-1` reject the batch.
If type validation, policy validation or reader configuration fails, the
gateway discards the new endpoint and any new type or policy entries.
If a WAN filter update fails, the gateway attempts to restore all six
expressions and parameter lists from the last successful installation.
`ROLLBACK FAILED` identifies channels that could not be restored. A successful
full update clears the diagnostic.
Publication and subscription updates share a topic's WAN channel.
Clear a positive publication rate cap before selecting an Event channel
or set `min_separation_ms=0` in the same publication update. A value of
`-1` retains the existing cap. If a staged subscription selects an Event
channel and a publication requests a positive cap, the gateway rejects
whichever update introduces the conflict, even before discovery. The
previously accepted policy stays in effect. Channels that depend on LAN
discovery are checked again at registration.

For live publication changes the gateway saves the affected LAN reader
QoS, sets the new rates and then installs the WAN filters and model.
On failure it attempts to restore each touched reader, including a reader
whose setter threw. A rejection reporting a reader QoS rollback failure
means the named readers may differ from the model. Reapply the intended
rates after correcting the native error. Detached readers receive the
committed policy on reattachment.

### Choose where to limit the rate

Avoid applying the same rate limit at the publisher and the gateway.
If every update from a paced publisher should cross the WAN, set
`min_separation_ms=0` for that publication. Scheduling jitter can make
two writes spaced a second apart arrive less than a second apart at
the gateway. A 1000 ms reader filter can then discard a wanted update.

Use a gateway cap when the LAN needs fresher data than the WAN.
The [platform simulator](../example/sims/platform_sim.py) publishes
`PlatformStatus` at 2 Hz. The example gateway's existing 1000 ms
periodic separation limits forwarding to at most 1 Hz per instance.
This demonstrates deliberate downsampling. The filter does not guarantee
that exactly every other sequence reaches the WAN.

The [WAN delivery monitor](../docs/external-delivery-verification.md)
counts each sample leaving the source WAN interface once per destination
and checks for complete receipt at the remote WAN interface. Filtered
LAN writes never enter this count. Use a separate uncapped end-to-end
test when you need to verify every application sequence.

Set `LAN_DOMAIN` and `WAN_DOMAIN` (0-232) on the native participants.
Their XML `participant_name` QoS expands `$(ROUTER_NAME)/lan`
and `$(ROUTER_NAME)` respectively. The gateway checks the WAN name against
the same `router` property at startup. `GwStatus` retains both `target_node`
and `target_router` for compatibility; both contain the same ID. LAN routes must share
the actual participant used by the status writer, not just its name.
`GwStatus` keeps the logical aliases `lan` and `wan` and reports their
live DDS domains. No processor property duplicates the participant domains.

The configuration fingerprint changes once on migration. It is SHA-256 of
the lowercase hex processor-property digest (excluding `route_role`), a colon,
the LAN domain, a colon and the WAN domain. It detects configuration drift,
not changes to every QoS setting.

Regenerate older XML bundles from [gateway.xml](config/gateway.xml) with the
matching plugin. Set `ROUTER_NAME` to the former `NODE_NAME` (not the old
gateway suffix), remove `NODE_NAME` and the `node` processor property, and
upgrade peers together: older health records use `node/router` identities.
Remove `binding.*`, `route_topic`, static `tx`/`rx` routes,
`runtime_mode`, `auto_discover` and the old processor properties
`admin_participant`, `lan_participant`, `wan_participant`, `lan_domain` and
`wan_domain`. Keep `route_role=hub` on `wan_hub` and
only `route_role=auto_lan` on the automatic route. The gateway accepts only
the schema-5 binary `WanFrame`, not older union envelopes.

## Reading and updating gateway policy

`GatewayModel` distinguishes a LAN delivery family (for example, `Periodic`)
from the physical WAN channel selected for a topic (for example,
`High_Periodic`). Both directions share that channel. `publications()` and
`subscriptions()` expose read-only views of discovered policies, including
disabled entries. Read `enabled` first: an enabled subscription with no
`allowed_sources(topic)` restriction accepts every source. An explicit
empty allow-list with `all_sources=false` disables the subscription.

Use `apply_publications()` or `apply_subscriptions()` for changes. A patch
keeps unlisted policies; `replace_all` disables omitted topics and discards
omitted pending rules in that direction. Discovery applies a pending rule
before validating and committing the new topic. Reacquire views after updates.

## Directory Layout

- `CMakeLists.txt` — builds `libact_gateway_processor.so` and `test_full_type_bindings`
- `config/gateway.xml` — single static Routing Service config shared by control and platform nodes
- `start_gateway.sh` — standalone user-example launcher for a single gateway node
- `src/` — `GatewayProcessor.cxx`, `GatewayModel.{hpp,cxx}`, `GatewayMonitor.{hpp,cxx}`, `GatewayPorts.hpp`, `ApplicationMetadata.hpp`, plus `src/core/*`
- `tests/` — C++ unit test (`test_full_type_bindings.cxx`), launcher tests (`test_mesh_launcher.py`), and live Routing Service E2E test (`test_gateway_e2e.py`)
- `run_tests.sh` — CTest runner for `router/build`

## Build & Test

The plugin uses OpenSSL `libcrypto` for SHA-256. CMake looks for the
Connext SDK's bundled OpenSSL release for the selected architecture or a
system development installation. Set `OPENSSL_ROOT_DIR` to select one
explicitly. Make its shared library available to Routing Service at runtime.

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
ROUTER_NAME=Control_20 ROLE=control LAN_DOMAIN=20 ./router/start_gateway.sh
```

Or invoke `rtiroutingservice` directly with the 6 per-channel topic lists
(comma-separated, no spaces around commas) and optional global periodic rate cap:

```bash
export NDDS_QOS_PROFILES=/workspace/example/qos/act_qos_profiles.xml
export ROUTER_NAME=Platform_30
export DESTINATION_FIELD=destination
export ROLE=platform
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
