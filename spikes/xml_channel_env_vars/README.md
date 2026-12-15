# Spike: 6 Per-Channel XML Env Vars Concatenated into `<allow_topic_name_filter>`

## Goal

Verify empirically in RTI Routing Service 7.7.0 whether `<auto_topic_route>` can define
6 per-channel `<configuration_variables>` (`ACT_HIGH_EVENT_TOPICS`, `ACT_LOW_EVENT_TOPICS`,
`ACT_HIGH_STATE_TOPICS`, `ACT_LOW_STATE_TOPICS`, `ACT_HIGH_PERIODIC_TOPICS`,
`ACT_LOW_PERIODIC_TOPICS`) and concatenate them directly inside XML:

```xml
<allow_topic_name_filter>$(ACT_HIGH_EVENT_TOPICS),$(ACT_LOW_EVENT_TOPICS),$(ACT_HIGH_STATE_TOPICS),$(ACT_LOW_STATE_TOPICS),$(ACT_HIGH_PERIODIC_TOPICS),$(ACT_LOW_PERIODIC_TOPICS)</allow_topic_name_filter>
```

without needing YAML or a start-script concatenator.

## How to Run

```bash
docker run --rm \
  -v "$PWD":/workspace:ro \
  -v /home/dgreenberg/rti_connext_dds-7.7.0:/shared:ro \
  -w /workspace \
  -e NDDSHOME=/opt/rti.com/rti_connext_dds-7.7.0 \
  -e RTI_LICENSE_FILE=/shared/rti_license.dat \
  -e PYTHONPYCACHEPREFIX=/tmp/pycache \
  -e TMPDIR=/tmp \
  connext:7.7.0 python3 /workspace/spikes/xml_channel_env_vars/run_spike.py
```

## Empirical Results (RTI Routing Service 7.7.0)

| Case | Expanded `<allow_topic_name_filter>` | Expected | Actual | Result |
|---|---|---|---|---|
| 1. All 6 populated | `Mission,PlatformCommandAck,LowEvt,Team,ContactReport,LowSt,PlatformStatus,PlatformDetailStatus,PlatformData` | 9 listed topics (blocks `UnlistedTopic`) | Exact 9 topics | **PASS** |
| 2. Sparse / empty vars (leading, consecutive, trailing commas) | `,,Team,ContactReport,,PlatformStatus,` | `ContactReport`, `PlatformStatus`, `Team` | Exact 3 topics (zero errors/warnings) | **PASS** |
| 3. Wildcard in channel var | `Mission,,,,,Platform*Status` | `Mission`, `PlatformStatus`, `PlatformDetailStatus`, `PlatformPowerStatus` | Exact 4 topics (blocks `PlatformData`, `UnlistedTopic`) | **PASS** |
| 4. All 6 empty | `,,,,,` | `[]` (must NOT fall back to `*`) | `[]` (starts cleanly, routes nothing) | **PASS** |
| 5. Spaces around commas | `Mission, PlatformCommandAck,, Team , ContactReport ,,,` | 4 topics | **Only `Mission`** — other 3 silently dropped with **zero RS warnings** | **GOTCHA** |

## Conclusions & Recommendations

1. **Direct XML concatenation works cleanly in Routing Service 7.7.0.** Comma (`,`) is the separator, and empty tokens (`,,`, leading/trailing commas, and all-empty `,,,,,`) are safely ignored with zero warnings or errors. No start-script concatenation or YAML is required for Routing Service topic-to-channel configuration.
2. **Whitespace is NOT trimmed by Routing Service.** Spaces around commas (e.g. `"Mission, PlatformCommandAck"`) silently fail to match with no RS warning.
3. **Validation placement:** Validate the 6 channel properties inside `GatewayProcessor` at startup (fail or log an explicit `ERROR` on whitespace around commas, invalid characters, or a topic assigned to multiple channels). That keeps XML-only deployment simple (zero required start-script logic) while still catching formatting mistakes loudly.
4. **Rate caps (`min_separation_ms`):** Do NOT append `:1000` inside the 6 `<allow_topic_name_filter>` topic-list variables (since `PlatformStatus:1000` would not match topic name `PlatformStatus`). Keep optional rate caps in a separate XML variable (e.g. `ACT_TOPIC_MIN_SEPARATION_MS="PlatformStatus=1000,PlatformDetailStatus=1000"`).
