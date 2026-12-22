#!/usr/bin/env bash
# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.
#
# Standalone user-example launcher for a single Connext ACT WAN gateway.
# Configure node identity, WAN peers, and the 6 per-channel topic lists via
# environment variables (or pass `--env /path/to/gateway.env`) and run:
#
#   ./router/start_gateway.sh
#   ROUTER_NAME=Control_20 ROLE=control LAN_DOMAIN=20 ./router/start_gateway.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ "${1:-}" == "--env" ]]; then
    [[ -n "${2:-}" && -f "$2" ]] || { echo "Usage: $0 [--env <file>]" >&2; exit 2; }
    set -a
    # shellcheck source=/dev/null
    source "$2"
    set +a
    shift 2
fi

: "${NDDSHOME:?Set NDDSHOME to your RTI Connext DDS 7.7.0 installation directory}"

# ── Node identity & domains ──────────────────────────────────────────────────
if [[ -n "${NODE_NAME:-}" && "$NODE_NAME" != "${ROUTER_NAME:-}" ]]; then
    echo "Replace NODE_NAME with ROUTER_NAME as the unique system identity" >&2
    exit 2
fi
export ROUTER_NAME="${ROUTER_NAME-Platform_30}"
export ROLE="${ROLE:-platform}"
export LAN_DOMAIN="${LAN_DOMAIN:-30}"
export WAN_DOMAIN="${WAN_DOMAIN:-200}"

# ── Paths & QoS profiles ─────────────────────────────────────────────────────
GATEWAY_XML="${GATEWAY_XML:-${SCRIPT_DIR}/config/gateway.xml}"
QOS_XML="${QOS_XML:-${REPO_ROOT}/example/qos/act_qos_profiles.xml}"
export TYPES_XML="${TYPES_XML:-${REPO_ROOT}/example/datamodel/gen/ActTypes.xml}"
export PLUGIN_LIB="${PLUGIN_LIB:-${SCRIPT_DIR}/build/libact_gateway_processor.so}"
export NDDS_QOS_PROFILES="${NDDS_QOS_PROFILES:-${QOS_XML}}"

if [[ "${ROLE}" == "control" ]]; then
    export LAN_QOS_PROFILE="${LAN_QOS_PROFILE:-ACT_QOS_LIB::lan_control_router_participant}"
else
    export LAN_QOS_PROFILE="${LAN_QOS_PROFILE:-ACT_QOS_LIB::lan_router_participant}"
fi
export WAN_QOS_PROFILE="${WAN_QOS_PROFILE:-ACT_QOS_LIB::rs_six_topic_participant_v6}"

# ── 6 per-channel topic lists (comma-separated, NO spaces around commas) ────
# Concatenated directly into <allow_topic_name_filter> in gateway.xml.
# Wildcards (e.g. Platform*Status) are supported; empty vars are safely ignored.
export HIGH_EVENT_TOPICS="${HIGH_EVENT_TOPICS:-Mission,PlatformCommandAck}"
export LOW_EVENT_TOPICS="${LOW_EVENT_TOPICS:-}"
export HIGH_STATE_TOPICS="${HIGH_STATE_TOPICS:-Team,ContactReport}"
export LOW_STATE_TOPICS="${LOW_STATE_TOPICS:-}"
export HIGH_PERIODIC_TOPICS="${HIGH_PERIODIC_TOPICS:-PlatformStatus}"
export LOW_PERIODIC_TOPICS="${LOW_PERIODIC_TOPICS:-PlatformMissionStatus,PlatformDetailStatus,PlatformWaypointStatus,PlatformDebugStatus,PlatformThrusterStatus,PlatformPowerStatus,PlatformData}"

# ── Global Periodic LAN TX rate cap (ms; 0 = unthrottled) ───────────────────
# Applies only to High_Periodic / Low_Periodic; use runtime RPC for per-topic caps.
export PERIODIC_MIN_SEPARATION_MS="${PERIODIC_MIN_SEPARATION_MS:-1000}"

# ── Connext Routing Service CLI logging ─────────────────────────────────────
# Syntax: <service_level>[:<dds_level>] (SILENT|ERROR|WARN|LOCAL|REMOTE|ALL)
export ROUTER_VERBOSITY="${ROUTER_VERBOSITY:-WARN:ERROR}"
export ROUTER_LOG_FORMAT="${ROUTER_LOG_FORMAT:-TIMESTAMPED}"

[[ -s "${PLUGIN_LIB}" ]] || {
    echo "Missing gateway plugin library: ${PLUGIN_LIB} (build router/build first)" >&2
    exit 1
}

exec "${NDDSHOME}/bin/rtiroutingservice" \
    -cfgFile "${TYPES_XML};${GATEWAY_XML}" \
    -cfgName ACTGateway \
    -verbosity "${ROUTER_VERBOSITY}" \
    -logFormat "${ROUTER_LOG_FORMAT}" \
    "$@"
