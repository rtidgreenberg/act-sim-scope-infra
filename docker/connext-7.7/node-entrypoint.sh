#!/bin/bash
# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

set -euo pipefail

: "${NODE_ROLE:?NODE_ROLE is required (control or platform)}"
: "${NODE_ID:?NODE_ID is required}"
: "${NODE_DEBUG_DIR:?NODE_DEBUG_DIR is required}"

WORKSPACE="${ACT_WORKSPACE:-/workspace}"
ROUTER_BINARY="${WORKSPACE}/custom_router/build/router_main"
CONFIG_PATH="${NODE_CONFIG_PATH:-/run/node-config.yaml}"
ROUTER_BACKEND="${ROUTER_BACKEND:-custom}"
WAN_STARTUP_DELAY_SEC="${WAN_STARTUP_DELAY_SEC-0}"
if [[ ! "$WAN_STARTUP_DELAY_SEC" =~ ^(0(\.[0-9]{1,9})?|1(\.0{1,9})?)$ ]]; then
    echo "WAN_STARTUP_DELAY_SEC must be between 0 and 1 second" >&2
    exit 1
fi
case "$ROUTER_BACKEND" in
    custom) : "${NODE_NAME:?NODE_NAME is required}" ;;
    routing_service)
        CONFIG_PATH="${GATEWAY_XML_PATH:-${WORKSPACE}/router/config/gateway.xml}"
        export NODE_NAME="${ROUTER_NAME:?ROUTER_NAME is required}"
        export ROLE="${ROLE:-$NODE_ROLE}"
        export LAN_DOMAIN="${LAN_DOMAIN:-$NODE_ID}"
        export WAN_DOMAIN="${WAN_DOMAIN:-200}"
        if [[ "$NODE_ROLE" == control ]]; then
            export LAN_QOS_PROFILE="${LAN_QOS_PROFILE:-ACT_QOS_LIB::lan_control_router_participant}"
        else
            export LAN_QOS_PROFILE="${LAN_QOS_PROFILE:-ACT_QOS_LIB::lan_router_participant}"
        fi
        if [[ "${EMANE_ENABLED:-0}" == "1" ]]; then
            export WAN_QOS_PROFILE="${WAN_QOS_PROFILE:-ACT_QOS_LIB::rs_six_topic_participant_emane_v6}"
        else
            export WAN_QOS_PROFILE="${WAN_QOS_PROFILE:-ACT_QOS_LIB::rs_six_topic_participant_v6}"
        fi
        export TYPES_XML="${TYPES_XML:-${WORKSPACE}/example/datamodel/gen/ActTypes.xml}"
        export PLUGIN_LIB="${PLUGIN_LIB:-${WORKSPACE}/router/build/libact_gateway_processor.so}"
        export EXCLUDED_LAN_TOPICS="${EXCLUDED_LAN_TOPICS:-GwStatus,GatewayControlRequest,GatewayControlReply,GwLinkThresholds,DCPS*}"
        ;;
    *) echo "Unsupported ROUTER_BACKEND: $ROUTER_BACKEND" >&2; exit 1 ;;
esac
LOG_DIR="${NODE_DEBUG_DIR}/logs"
PIDS=()
RUN_ID="${ACT_RUN_ID:-}"
export PYTHONUNBUFFERED=1
export RTI_MONITORING2_ENABLE="${RTI_MONITORING2_ENABLE:-false}"

if [[ -z "$RUN_ID" && -f "$NODE_DEBUG_DIR/run_id" ]]; then
    RUN_ID="$(<"$NODE_DEBUG_DIR/run_id")"
fi

mkdir -p "$LOG_DIR"

dds_worker() {
    case "$1" in
        router)
            if [[ "$ROUTER_BACKEND" == routing_service ]]; then
                export NDDS_QOS_PROFILES="${WORKSPACE}/example/qos/act_qos_profiles.xml"
                if [[ "${EMANE_ENABLED:-0}" == "1" && -n "${EMANE_IPV6:-}" ]]; then
                    ip -6 addr show dev emane0 2>/dev/null | grep -q "${EMANE_IPV6}" \
                        || ip -6 addr replace "${EMANE_IPV6}/64" dev emane0 nodad
                fi
                # Skip rticommon.sh's first-run copy of SDK examples into $HOME/rti_workspace.
                mkdir -p "${HOME:-/root}/rti_workspace/7.7.0/examples" \
                         "${HOME:-/root}/rti_workspace/7.7.0/user_config"
                exec "${NDDSHOME}/bin/rtiroutingservice" \
                    -cfgFile "${TYPES_XML};${CONFIG_PATH}" -cfgName ACTGateway \
                    -verbosity "${ROUTER_VERBOSITY:-WARN:ERROR}" \
                    -logFormat "${ROUTER_LOG_FORMAT:-TIMESTAMPED}"
            fi
            exec -a "${NODE_NAME}-router-main" "$ROUTER_BINARY" --config "$CONFIG_PATH" \
                --role "$NODE_ROLE" --node-name "$NODE_NAME" --admin-participant "${NODE_ROLE}_lan"
            ;;
        journal_subscriber)
            local audit_args=()
            if [[ "$ROUTER_BACKEND" == routing_service && -n "$RUN_ID" ]]; then
                audit_args=(--audit-run "$RUN_ID" --wait 0)
            fi
            export ACT_PARTICIPANT_NAME="${NODE_NAME}/router_journal_subscriber"
            export ACT_PARTICIPANT_ROLE="act.journal_subscriber"
            exec -a "${NODE_NAME}-journal-subscriber" python3 "$WORKSPACE/example/scripts/monitors/router_journal_subscriber.py" \
                --domain "$NODE_ID" --node-name "$NODE_NAME" --participant-name "$ACT_PARTICIPANT_NAME" \
                --participant-role "$ACT_PARTICIPANT_ROLE" --output "$NODE_DEBUG_DIR/journal.jsonl" \
                "${audit_args[@]}"
            ;;
        simulator)
            export ACT_PROCESS_NAME="${NODE_NAME}-${NODE_ROLE}-sim"
            export ACT_PARTICIPANT_NAME="${NODE_NAME}/${NODE_ROLE}_sim"
            export ACT_PARTICIPANT_ROLE="act.${NODE_ROLE}_sim"
            if [[ "$NODE_ROLE" == control ]]; then
                exec bash "$WORKSPACE/example/scripts/start_control_sim.sh" --id "$NODE_ID" \
                    --router-name "$NODE_NAME" \
                    --destination "${SIM_DESTINATION:-Platform_30}" --verbosity "${SIM_VERBOSITY:-1}" \
                    --run-id "$RUN_ID" --audit-start-file "$NODE_DEBUG_DIR/audit-start"
            fi
            exec bash "$WORKSPACE/example/scripts/start_platform_sim.sh" --id "$NODE_ID" \
                --router-name "$NODE_NAME" \
                --destination "${SIM_DESTINATION:-Control_20}" --verbosity "${SIM_VERBOSITY:-1}" \
                --run-id "$RUN_ID" --audit-start-file "$NODE_DEBUG_DIR/audit-start"
            ;;
        mesh_control)
            export NDDS_QOS_PROFILES="${WORKSPACE}/example/qos/act_qos_profiles.xml;${WORKSPACE}/example/datamodel/gen/ActTypes.xml"
            export ACT_PARTICIPANT_NAME="${NODE_NAME}/platform_gw_control"
            export ACT_PARTICIPANT_ROLE="gw.platform_control"
            exec -a "${NODE_NAME}-gw-control" python3 "$WORKSPACE/example/scripts/platform_gw_control.py" \
                --domain "$NODE_ID" --node "$NODE_NAME" --router-name "${NODE_ROUTER_NAME:-$NODE_NAME}"
            ;;
        *) return 2 ;;
    esac
}

if [[ "${1:-}" == --dds-worker && "$#" == 2 ]]; then
    dds_worker "$2"
    exit 2
fi

start_emane() {
        : "${EMANE_NEM_ID:?EMANE_NEM_ID is required when EMANE_ENABLED=1}"
        : "${EMANE_IP:?EMANE_IP is required when EMANE_ENABLED=1}"
        local config_dir=/tmp/emane
        mkdir -p "$config_dir"

        cat > "$config_dir/platform.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE platform SYSTEM "file:///usr/share/emane/dtd/platform.dtd">
<platform name="${NODE_NAME}-emane">
    <param name="controlportendpoint" value="0.0.0.0:47000"/>
    <param name="eventservicedevice" value="eth0"/>
    <param name="eventservicegroup" value="224.1.2.8:45702"/>
    <param name="otamanagerdevice" value="eth0"/>
    <param name="otamanagergroup" value="224.1.2.8:45703"/>
    <nem id="$EMANE_NEM_ID" definition="nem.xml"/>
</platform>
EOF
        cat > "$config_dir/nem.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE nem SYSTEM "file:///usr/share/emane/dtd/nem.dtd">
<nem name="${NODE_NAME} RF Pipe NEM">
    <transport definition="transvirtual.xml"/>
    <shim definition="commeffectshim.xml"/>
    <mac definition="rfpipemac.xml"/>
    <phy>
        <param name="fixedantennagain" value="0.0"/>
        <param name="fixedantennagainenable" value="on"/>
        <param name="bandwidth" value="1M"/>
        <param name="noisemode" value="outofband"/>
        <param name="propagationmodel" value="precomputed"/>
        <param name="systemnoisefigure" value="4.0"/>
        <param name="subid" value="2"/>
        <param name="txpower" value="0.0"/>
    </phy>
</nem>
EOF
        cat > "$config_dir/transvirtual.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE transport SYSTEM "file:///usr/share/emane/dtd/transport.dtd">
<transport name="${NODE_NAME} virtual transport" library="transvirtual">
    <!-- RF Pipe limits the radio; a TAP cap also throttles aggregate RX + TX. -->
    <param name="bitrate" value="0"/>
    <param name="devicepath" value="/dev/net/tun"/>
    <param name="device" value="emane0"/>
    <param name="address" value="$EMANE_IP"/>
    <param name="mask" value="255.255.255.0"/>
</transport>
EOF
    cat > "$config_dir/commeffectshim.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE shim SYSTEM "file:///usr/share/emane/dtd/shim.dtd">
<shim name="CommEffect shim" library="commeffectshim">
    <param name="defaultconnectivitymode" value="on"/>
    <param name="enablepromiscuousmode" value="off"/>
</shim>
EOF
        cat > "$config_dir/rfpipemac.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE mac SYSTEM "file:///usr/share/emane/dtd/mac.dtd">
<mac name="RF Pipe MAC" library="rfpipemaclayer">
    <param name="enablepromiscuousmode" value="off"/>
    <param name="datarate" value="2M"/>
    <param name="jitter" value="0"/>
    <param name="delay" value="0"/>
    <param name="flowcontrolenable" value="off"/>
    <param name="flowcontroltokens" value="10"/>
    <param name="pcrcurveuri" value="file:///usr/share/emane/xml/models/mac/rfpipe/rfpipepcr.xml"/>
</mac>
EOF
        emane -l 3 "$config_dir/platform.xml" > "$LOG_DIR/emane.log" 2>&1 &
        PIDS+=("$!")
        for _ in {1..30}; do
                if ip -4 addr show dev emane0 up 2>/dev/null | grep -q "$EMANE_IP"; then
                        if [[ -n "${EMANE_IPV6:-}" ]]; then
                                ip -6 addr replace "${EMANE_IPV6}/64" dev emane0 nodad
                                for _ in {1..30}; do
                                        if ip -6 addr show dev emane0 up 2>/dev/null | grep -q "${EMANE_IPV6}" \
                                           && ! ip -6 addr show dev emane0 tentative 2>/dev/null | grep -q inet6; then
                                                break
                                        fi
                                        sleep 0.1
                                done
                        fi
                        return 0
                fi
                sleep 1
        done
        echo "EMANE did not create emane0 with $EMANE_IP" >&2
        return 1
}

if [[ "$ROUTER_BACKEND" == custom && ! -x "$ROUTER_BINARY" ]]; then
    echo "router_main is not executable at $ROUTER_BINARY; build router/build first" >&2
    exit 1
fi

cd "$WORKSPACE"

policy_environment="$(python3 example/qos/wan_policy.py)"
source /dev/stdin <<< "$policy_environment"

if [[ "${EMANE_ENABLED:-0}" == "1" ]]; then
    start_emane
fi

stop_children() {
    local pid
    for pid in "${PIDS[@]:-}"; do
        kill "$pid" 2>/dev/null || true
    done
    wait || true
}
trap stop_children TERM INT EXIT

if [[ "${EMANE_TRAFFIC_MONITOR:-0}" == "1" ]]; then
    ACT_RUN_ID="$RUN_ID" python3 "$WORKSPACE/example/scripts/monitors/domain_traffic_monitor.py" --domains 200 \
        --interface emane0 --observer "$NODE_NAME" \
        --emane-nem-id "${EMANE_NEM_ID:?EMANE_NEM_ID is required for EMANE monitoring}" \
        --dashboard-url "${MESH_DASHBOARD_URL:?MESH_DASHBOARD_URL is required}" \
        --interval "${EMANE_TRAFFIC_MONITOR_INTERVAL:-1}" \
        --ready-file /tmp/traffic-monitor.ready \
        --output "$NODE_DEBUG_DIR/traffic_stats.jsonl" \
        > "$LOG_DIR/traffic_monitor.log" 2>&1 &
    PIDS+=("$!")
    for _ in {1..50}; do
        [[ -s /tmp/traffic-monitor.ready ]] && break
        sleep 0.1
    done
    [[ -s /tmp/traffic-monitor.ready ]] || {
        echo "Traffic capture did not become ready before DDS startup" >&2
        exit 1
    }
fi

if [[ "${EMANE_ENABLED:-0}" == "1" ]]; then
    for _ in {1..1200}; do
        [[ -s "$NODE_DEBUG_DIR/rf-ready" ]] && break
        sleep 0.1
    done
    [[ -s "$NODE_DEBUG_DIR/rf-ready" ]] || {
        echo "Nominal RF matrix was not released before DDS startup" >&2
        exit 1
    }
fi

printf 'WAN gateway startup delay: %ss\n' "$WAN_STARTUP_DELAY_SEC"
sleep "$WAN_STARTUP_DELAY_SEC"

workers=(router journal_subscriber simulator)
if [[ "$NODE_ROLE" == platform ]]; then
    workers+=(mesh_control)
fi
if [[ "$NODE_ROLE" == platform && "${EMANE_ENABLED:-0}" == 1 && "${PLATFORM_DDS_RESTART:-0}" == 1 ]]; then
    ACT_RUN_ID="$RUN_ID" python3 "$WORKSPACE/example/scripts/platform_dds_owner.py" &
    PIDS+=("$!")
else
    for worker in "${workers[@]}"; do
        dds_worker "$worker" > "$LOG_DIR/$worker.log" 2>&1 &
        PIDS+=("$!")
    done
fi

if [[ "${MESH_DASHBOARD:-0}" == "1" ]]; then
    ACT_RUN_ID="$RUN_ID" ACT_PARTICIPANT_NAME="${NODE_NAME}/c2_gw_control" \
    ACT_PARTICIPANT_ROLE="gw.c2_control" \
        bash -c 'exec -a "$0" python3 "$@"' "${NODE_NAME}-c2-gw-control" \
        "$WORKSPACE/gui/mesh_dashboard/server/c2_gw_control.py" --domain 20 \
        --port "${MESH_DASHBOARD_PORT:-8080}" \
        --participant-qos-profile ACT_QOS_LIB::lan_control_participant \
        --traffic-observers "${MESH_TRAFFIC_OBSERVERS:-}" \
        --router-config "$CONFIG_PATH" \
        > "$LOG_DIR/mesh_dashboard.log" 2>&1 &
    PIDS+=("$!")
fi

wait -n "${PIDS[@]}"
status=$?
echo "node process exited with status $status" >&2
exit "$status"