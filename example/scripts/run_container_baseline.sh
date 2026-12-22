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

# Internal Compose implementation of the canonical EMANE mesh lifecycle.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
V2_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$V2_ROOT/.." && pwd)"
ACTION="${1:-}"
[[ $# -gt 0 ]] && shift
PLATFORMS=2
PLATFORMS_EXPLICIT=0
WORKDIR=
VERBOSITY=1
TEST_ID=container-baseline
EMANE_ENABLED=0
TOPOLOGY=
WITH_DASHBOARD=0
DASHBOARD_PORT=8080
WAN_CONTRACT=six_channel
ROUTER_BACKEND=routing_service
PLATFORM_IDS=()
declare -A EMANE_NEM_ID EMANE_IP EMANE_CONTROL_IP
WAN_PEERS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --platforms) PLATFORMS="$2"; PLATFORMS_EXPLICIT=1; shift 2 ;;
        --topology) TOPOLOGY="$2"; shift 2 ;;
        --workdir) WORKDIR="$2"; shift 2 ;;
        --verbosity) VERBOSITY="$2"; shift 2 ;;
        --test-id) TEST_ID="$2"; shift 2 ;;
        --emane) EMANE_ENABLED=1; shift ;;
        --with-dashboard) WITH_DASHBOARD=1; shift ;;
        --dashboard-port) DASHBOARD_PORT="$2"; shift 2 ;;
        --wan-contract) WAN_CONTRACT="$2"; shift 2 ;;
        --router-backend) ROUTER_BACKEND="$2"; shift 2 ;;
        --help) echo "Usage: $0 {up|render|smoke|audit|isolation|down} --emane [--topology FILE|--platforms N] [--wan-contract legacy|two_topic_union|three_topic_union|six_channel] [--router-backend custom|routing_service] [--with-dashboard] [--dashboard-port PORT] [--workdir DIR] [--test-id ID] [--verbosity 0-3]"; exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

case "$WAN_CONTRACT" in
    legacy|two_topic_union|three_topic_union|six_channel) ;;
    *) echo "--wan-contract must be legacy, two_topic_union, three_topic_union or six_channel" >&2; exit 1 ;;
esac
case "$ROUTER_BACKEND" in
    custom|routing_service) ;;
    *) echo "--router-backend must be custom or routing_service" >&2; exit 1 ;;
esac
if [[ "$ROUTER_BACKEND" == routing_service && "$WAN_CONTRACT" != six_channel ]]; then
    echo "Routing Service mesh requires --wan-contract six_channel" >&2
    exit 1
fi

load_topology() {
    PLATFORM_IDS=()
    EMANE_NEM_ID=()
    EMANE_IP=()
    EMANE_CONTROL_IP=()
    local identifier role lan_domain nem_id rf_ip control_ip id
    if [[ -z "$TOPOLOGY" ]]; then
        EMANE_NEM_ID[control_20]=1
        EMANE_IP[control_20]=10.88.0.1
        EMANE_CONTROL_IP[control_20]=192.168.250.11
        for id in $(seq 30 $((29 + PLATFORMS))); do
            PLATFORM_IDS+=("$id")
            identifier="platform_${id}"
            EMANE_NEM_ID["$identifier"]=$((id - 28))
            EMANE_IP["$identifier"]="10.88.0.$((id - 28))"
            EMANE_CONTROL_IP["$identifier"]="192.168.250.$((id - 18))"
        done
        return
    fi
    [[ "$EMANE_ENABLED" == 1 ]] || {
        echo "--topology requires --emane" >&2
        exit 1
    }
    [[ "$PLATFORMS_EXPLICIT" == 0 ]] || {
        echo "--topology and --platforms cannot be combined" >&2
        exit 1
    }
    while IFS=$'\t' read -r identifier role lan_domain nem_id rf_ip control_ip; do
        EMANE_NEM_ID["$identifier"]=$nem_id
        EMANE_IP["$identifier"]=$rf_ip
        EMANE_CONTROL_IP["$identifier"]=$control_ip
        if [[ "$role" == platform ]]; then
            PLATFORM_IDS+=("$lan_domain")
        fi
    done < <(python3 "$V2_ROOT/scripts/compile_mesh_topology.py" --topology "$TOPOLOGY")
    PLATFORMS=${#PLATFORM_IDS[@]}
}

load_topology

if [[ -z "$WORKDIR" ]]; then
    if [[ "$EMANE_ENABLED" == 1 ]]; then
        WORKDIR="$REPO_ROOT/debug/mesh_runs/emane"
    else
        WORKDIR="$REPO_ROOT/debug/mesh_runs/container"
    fi
fi

WORKDIR="$(realpath -m "$WORKDIR")"
DEBUG_ROOT="$(realpath -m "$REPO_ROOT/debug")"
case "$WORKDIR" in
    "$DEBUG_ROOT"/*) ;;
    *) echo "--workdir must be beneath $DEBUG_ROOT" >&2; exit 1 ;;
esac

compose() {
    local project=act-container-baseline
    [[ "$EMANE_ENABLED" == 1 ]] && project=act-emane-container-baseline
    docker compose -p "$project" -f "$WORKDIR/compose.yaml" "$@"
}

platform_ids() {
    printf '%s\n' "${PLATFORM_IDS[@]}"
}

ensure_no_active_baseline() {
    local project=act-container-baseline
    [[ "$EMANE_ENABLED" == 1 ]] && project=act-emane-container-baseline
    if docker ps -q --filter "label=com.docker.compose.project=$project" | grep -q .; then
        echo "Error: an $project run is active; run its owned down action first" >&2
        exit 1
    fi
}

clear_debug_dir() {
    local directory=$1
    mkdir -p "$directory"
    if [[ "$EMANE_ENABLED" == 1 ]]; then
        docker run --rm -v "$directory":/node-debug connext:7.7.0 \
            find /node-debug -mindepth 1 -maxdepth 1 -exec rm -rf {} +
    else
        find "$directory" -mindepth 1 -delete
    fi
}

apply_wan_contract() {
    [[ "$WAN_CONTRACT" != legacy ]] || return 0
    sed -i -e '/^router:$/a\  wan_contract: two_topic_union' \
        -e 's/ACT_QOS_LIB::wan_router_participant_emane\b/ACT_QOS_LIB::wan_two_topic_participant_emane/g' \
        -e 's/ACT_QOS_LIB::wan_router_participant\b/ACT_QOS_LIB::wan_two_topic_participant/g' \
        -e 's/ACT_QOS_LIB::wan_periodic\b/ACT_QOS_LIB::wan_union_periodic/g' "$1"
    [[ "$WAN_CONTRACT" == three_topic_union || "$WAN_CONTRACT" == six_channel ]] || return 0
    python3 - "$1" "$WAN_CONTRACT" <<'PY'
import sys
import yaml

path, contract = sys.argv[1], sys.argv[2]
with open(path) as source:
    config = yaml.safe_load(source)
config["router"]["wan_contract"] = contract
aliases = config["qos_profiles"]
if contract == "six_channel":
    for alias, profile in aliases.items():
        if profile == "ACT_QOS_LIB::wan_two_topic_participant_emane":
            aliases[alias] = "ACT_QOS_LIB::rs_six_topic_participant_emane_v6"
        elif profile == "ACT_QOS_LIB::wan_two_topic_participant":
            aliases[alias] = "ACT_QOS_LIB::rs_six_topic_participant_v6"
else:
    for alias, profile in aliases.items():
        aliases[alias] = profile.replace("wan_two_topic_participant", "wan_three_topic_participant")
aliases["wan_event"] = "ACT_QOS_LIB::wan_three_topic_event"
aliases["wan_contacts"] = "ACT_QOS_LIB::wan_union_contacts"
with open(path, "w") as destination:
    yaml.safe_dump(config, destination, sort_keys=False)
PY
}

render_config() {
    [[ "$ROUTER_BACKEND" == custom ]] || return 0
    local id="$1" output="$2"
    sed -e "s/Platform_30/Platform_${id}/g" \
        -e "s/platform-30-control-platform/platform-${id}-control-platform/g" \
        -e "0,/domain: 30/s//domain: ${id}/" \
        "$REPO_ROOT/custom_router/config/control-platform.yaml" > "$output"
    if [[ "$EMANE_ENABLED" == 1 ]]; then
        sed -i 's/qos: wan_participant\b/qos: wan_participant_emane/' "$output"
    fi
    apply_wan_contract "$output"
}

render_control_config() {
    [[ "$ROUTER_BACKEND" == custom ]] || return 0
    local output=$1
    cp "$REPO_ROOT/custom_router/config/control-platform.yaml" "$output"
    if [[ "$EMANE_ENABLED" == 1 ]]; then
        sed -i 's/qos: wan_participant\b/qos: wan_participant_emane/' "$output"
    fi
    apply_wan_contract "$output"
}

node_config_mount_yaml() {
    [[ "$ROUTER_BACKEND" == custom ]] || return 0
    printf '      - %s/control-platform-%s.yaml:/run/node-config.yaml:ro\n' "$WORKDIR" "$1"
}

emane_runtime_yaml() {
    [[ "$EMANE_ENABLED" == 1 ]] || return 0
    printf '%s\n' '    cap_add:' '      - NET_ADMIN' '      - SYS_NICE' '    devices:' '      - /dev/net/tun:/dev/net/tun'
}

container_user_yaml() {
    [[ "$EMANE_ENABLED" == 1 ]] && return 0
    printf '    user: "%s:%s"\n' "${ACT_CONTAINER_UID:-$(id -u)}" \
        "${ACT_CONTAINER_GID:-$(id -g)}"
}

wan_peer_yaml() {
    local index peer peer_v6
    for index in $(seq 1 11); do
        peer="${WAN_PEERS[$((index - 1))]:-${WAN_PEERS[0]}}"
        peer_v6="${WAN_PEERS_V6[$((index - 1))]:-${WAN_PEERS_V6[0]}}"
        if [[ "$index" == 1 ]]; then
            printf '      WAN_PEER: %s\n' "$peer"
            printf '      WAN_PEER_V6: %s\n' "$peer_v6"
        else
            printf '      WAN_PEER%s: %s\n' "$index" "$peer"
            printf '      WAN_PEER_V6_%s: %s\n' "$index" "$peer_v6"
        fi
    done
}

node_identity_yaml() {
    if [[ "$ROUTER_BACKEND" == routing_service ]]; then
        printf '      ROUTER_NAME: %s_%s\n' "$1" "$2"
    else
        printf '      NODE_NAME: %s_%s\n' "$1" "$2"
        if [[ "$1" == Platform ]]; then
            printf '      NODE_ROUTER_NAME: platform-%s-control-platform\n' "$2"
        fi
    fi
}

emane_environment_yaml() {
    local nem_id=$1 emane_ip=$2
    [[ "$EMANE_ENABLED" == 1 ]] || return 0
    printf '%s\n' '      EMANE_ENABLED: "1"' "      EMANE_NEM_ID: \"$nem_id\"" \
        "      EMANE_IP: $emane_ip" "      EMANE_IPV6: fd42:88::${nem_id}"
}

emane_network_yaml() {
    local address=$1
    [[ "$EMANE_ENABLED" == 1 ]] || return 0
    printf '%s\n' '    networks:' '      emane_ctrl:' "        ipv4_address: $address"
}

dashboard_environment_yaml() {
    [[ "$WITH_DASHBOARD" == 1 ]] || return 0
    local observers=Control_20 id
    for id in $(platform_ids); do
        observers+=",Platform_${id}"
    done
    printf '%s\n' '      MESH_DASHBOARD: "1"' '      MESH_DASHBOARD_PORT: "8080"' \
        "      MESH_TRAFFIC_OBSERVERS: ${observers}"
}

traffic_monitor_environment_yaml() {
    [[ "$EMANE_ENABLED" == 1 ]] || return 0
    local nodes="Control_20=${EMANE_IP[control_20]}" id
    for id in $(platform_ids); do
        nodes+=",Platform_${id}=${EMANE_IP[platform_${id}]}"
    done
    if [[ "$WAN_CONTRACT" == six_channel ]]; then
        nodes+=",Control_20=fd42:88::${EMANE_NEM_ID[control_20]}"
        for id in $(platform_ids); do
            nodes+=",Platform_${id}=fd42:88::${EMANE_NEM_ID[platform_${id}]}"
        done
    fi
    printf '%s\n' '      EMANE_TRAFFIC_MONITOR: "1"' \
        "      WAN_DELIVERY_NODES: \"$nodes\"" \
        "      MESH_DASHBOARD_URL: http://${EMANE_CONTROL_IP[control_20]}:8080"
}

dashboard_port_yaml() {
    [[ "$WITH_DASHBOARD" == 1 ]] || return 0
    printf '%s\n' '    ports:' "      - \"${DASHBOARD_PORT}:8080\""
}

startup_delay_sec() {
    local slot=$1 count=${#PLATFORM_IDS[@]}
    printf '%d.%09d' "$((slot / count))" "$(((slot % count) * 1000000000 / count))"
}

system_config_environment_yaml() {
    cat <<EOF
      DESTINATION_FIELD: "${DESTINATION_FIELD:-destination}"
      HIGH_EVENT_TOPICS: "${HIGH_EVENT_TOPICS:-Mission,PlatformCommandAck}"
      LOW_EVENT_TOPICS: "${LOW_EVENT_TOPICS:-}"
      HIGH_STATE_TOPICS: "${HIGH_STATE_TOPICS:-Team,ContactReport}"
      LOW_STATE_TOPICS: "${LOW_STATE_TOPICS:-}"
      HIGH_PERIODIC_TOPICS: "${HIGH_PERIODIC_TOPICS:-PlatformStatus}"
      LOW_PERIODIC_TOPICS: "${LOW_PERIODIC_TOPICS:-PlatformMissionStatus,PlatformDetailStatus,PlatformWaypointStatus,PlatformDebugStatus,PlatformThrusterStatus,PlatformPowerStatus,PlatformData}"
      PERIODIC_MIN_SEPARATION_MS: "${PERIODIC_MIN_SEPARATION_MS:-1000}"
      EXCLUDED_LAN_TOPICS: "${EXCLUDED_LAN_TOPICS:-GwStatus,GatewayControlRequest,GatewayControlReply,GwLinkThresholds,DCPS*}"
      RS_FLOW_BYTES_PER_PERIOD: "${RS_FLOW_BYTES_PER_PERIOD:-5000}"
      RS_FLOW_PERIOD_SEC: "${RS_FLOW_PERIOD_SEC:-0}"
      RS_FLOW_PERIOD_NANOSEC: "${RS_FLOW_PERIOD_NANOSEC:-10000000}"
      ROUTER_VERBOSITY: "${ROUTER_VERBOSITY:-WARN:ERROR}"
      ROUTER_LOG_FORMAT: "${ROUTER_LOG_FORMAT:-TIMESTAMPED}"
EOF
}

write_compose() {
    local compose_file="$WORKDIR/compose.yaml" id policy_environment
    policy_environment="$(python3 "$REPO_ROOT/example/qos/wan_policy.py")"
    source /dev/stdin <<< "$policy_environment"
    WAN_PEERS=()
    WAN_PEERS_V6=()
    if [[ "$EMANE_ENABLED" == 1 ]]; then
        WAN_PEERS+=("1@builtin.udpv4://${EMANE_IP[control_20]}")
        WAN_PEERS_V6+=("fd42:88::${EMANE_NEM_ID[control_20]}")
        for id in $(platform_ids); do
            WAN_PEERS+=("1@builtin.udpv4://${EMANE_IP[platform_${id}]}")
            WAN_PEERS_V6+=("fd42:88::${EMANE_NEM_ID[platform_${id}]}")
        done
    else
        WAN_PEERS+=("1@control-20")
        WAN_PEERS_V6+=("control-20")
        for id in $(platform_ids); do
            WAN_PEERS+=("1@platform-${id}")
            WAN_PEERS_V6+=("platform-${id}")
        done
    fi
    cat > "$compose_file" <<EOF
services:
  control-20:
    image: connext:7.7.0
    hostname: control-20
    init: true
$(emane_runtime_yaml)
$(container_user_yaml)
    entrypoint: ["bash", "/workspace/docker/connext-7.7/node-entrypoint.sh"]
    environment:
      NODE_ROLE: control
      NODE_ID: "20"
$(node_identity_yaml Control 20)
      NODE_DEBUG_DIR: /node-debug
      NODE_CONFIG_PATH: /run/node-config.yaml
      ROUTER_BACKEND: ${ROUTER_BACKEND}
$(system_config_environment_yaml)
      WAN_STARTUP_DELAY_SEC: "0"
      SIM_DESTINATION: Platform_30
      SIM_VERBOSITY: "${VERBOSITY}"
      NDDSHOME: /opt/rti.com/rti_connext_dds-7.7.0
      RTI_LICENSE_FILE: /shared/rti_license.dat
      CONTROL_LAN_PEER1: 127.0.0.1
      CONTROL_LAN_PEER2: 127.0.0.1
      CONTROL_LAN_PEER3: 127.0.0.1
      PLATFORM_LAN_PEER1: 127.0.0.1
      PLATFORM_LAN_PEER2: 127.0.0.1
      PLATFORM_LAN_PEER3: 127.0.0.1
$(wan_peer_yaml)
      WAN_RECEIVE_MULTICAST: "0"
      WAN_TIMEOUT_SEC: "${WAN_TIMEOUT_SEC:-300}"
      WAN_HB_PERIOD_SEC: "${WAN_HB_PERIOD_SEC:-3}"
      WAN_MESSAGE_SIZE_MAX: "${WAN_MESSAGE_SIZE_MAX:-1400}"
$(emane_environment_yaml "${EMANE_NEM_ID[control_20]}" "${EMANE_IP[control_20]}")
$(dashboard_environment_yaml)
$(traffic_monitor_environment_yaml)
    volumes:
      - ${REPO_ROOT}:/workspace:ro
      - ${CONNEXT_SHARED_DIR:?Set CONNEXT_SHARED_DIR to the license directory}:/shared:ro
$(node_config_mount_yaml 20)
      - ${WORKDIR}:/run/mesh-config:ro
      - ${REPO_ROOT}/debug/control_20_debug:/node-debug
$(dashboard_port_yaml)
$(emane_network_yaml "${EMANE_CONTROL_IP[control_20]}")
EOF
    local id slot=0
    for id in $(platform_ids); do
        slot=$((slot + 1))
        cat >> "$compose_file" <<EOF
  platform-${id}:
    image: connext:7.7.0
    hostname: platform-${id}
    init: true
$(emane_runtime_yaml)
$(container_user_yaml)
    entrypoint: ["bash", "/workspace/docker/connext-7.7/node-entrypoint.sh"]
    environment:
      NODE_ROLE: platform
      NODE_ID: "${id}"
$(node_identity_yaml Platform "$id")
      PLATFORM_DDS_RESTART: "$((EMANE_ENABLED && WITH_DASHBOARD))"
      NODE_DEBUG_DIR: /node-debug
      NODE_CONFIG_PATH: /run/node-config.yaml
      ROUTER_BACKEND: ${ROUTER_BACKEND}
$(system_config_environment_yaml)
      WAN_STARTUP_DELAY_SEC: "$(startup_delay_sec "$slot")"
      ACT_SIM_WORKLOAD_PROFILE: "${ACT_SIM_WORKLOAD_PROFILE:-nominal}"
      ACT_SIM_CONTACT_PAYLOAD_BYTES: "${ACT_SIM_CONTACT_PAYLOAD_BYTES:-}"
      ACT_SIM_DATA_PAYLOAD_BYTES: "${ACT_SIM_DATA_PAYLOAD_BYTES:-}"
      ACT_SIM_CONTACT_OPS_PER_SEC: "${ACT_SIM_CONTACT_OPS_PER_SEC:-}"
      SIM_DESTINATION: Control_20
      SIM_VERBOSITY: "${VERBOSITY}"
      NDDSHOME: /opt/rti.com/rti_connext_dds-7.7.0
      RTI_LICENSE_FILE: /shared/rti_license.dat
      CONTROL_LAN_PEER1: 127.0.0.1
      CONTROL_LAN_PEER2: 127.0.0.1
      CONTROL_LAN_PEER3: 127.0.0.1
      PLATFORM_LAN_PEER1: 127.0.0.1
      PLATFORM_LAN_PEER2: 127.0.0.1
      PLATFORM_LAN_PEER3: 127.0.0.1
$(wan_peer_yaml)
      WAN_RECEIVE_MULTICAST: "0"
      WAN_TIMEOUT_SEC: "${WAN_TIMEOUT_SEC:-300}"
      WAN_HB_PERIOD_SEC: "${WAN_HB_PERIOD_SEC:-3}"
      WAN_MESSAGE_SIZE_MAX: "${WAN_MESSAGE_SIZE_MAX:-1400}"
$(emane_environment_yaml "${EMANE_NEM_ID[platform_${id}]}" "${EMANE_IP[platform_${id}]}")
$(traffic_monitor_environment_yaml)
    volumes:
      - ${REPO_ROOT}:/workspace:ro
      - ${CONNEXT_SHARED_DIR:?Set CONNEXT_SHARED_DIR to the license directory}:/shared:ro
$(node_config_mount_yaml "$id")
      - ${WORKDIR}:/run/mesh-config:ro
      - ${REPO_ROOT}/debug/platform_${id}_debug:/node-debug
$(emane_network_yaml "${EMANE_CONTROL_IP[platform_${id}]}")
EOF
    done
    if [[ "$EMANE_ENABLED" == 1 ]]; then
        cat >> "$compose_file" <<'EOF'
networks:
  emane_ctrl:
    name: act-emane-container-baseline
    ipam:
      config:
        - subnet: 192.168.250.0/24
EOF
    fi
}

establish_nominal_rf_links() {
    [[ "$EMANE_ENABLED" == 1 ]] || return 0
    local id max_nem="${EMANE_NEM_ID[control_20]}"
    for id in $(platform_ids); do
        local nem="${EMANE_NEM_ID[platform_${id}]}"
        (( nem > max_nem )) && max_nem="$nem"
        compose exec -T control-20 emaneevent-pathloss -i eth0 -g 224.1.2.8 -p 45702 \
            "${EMANE_NEM_ID[control_20]}:${nem}" 0
    done
    # Pre-seed atomic zero-effect CommEffect profiles for all NEMs so later single-link
    # impairments never cause transient 'No Profile' drops on unrelated peers.
    compose exec -T control-20 emaneevent-commeffect -i eth0 -g 224.1.2.8 -p 45702 \
        "${EMANE_NEM_ID[control_20]}:${max_nem}" \
        latency=0 jitter=0 loss=0 duplicate=0 unicast=0 broadcast=0
}

wait_for_emane_interfaces() {
    [[ "$EMANE_ENABLED" == 1 ]] || return 0
    local deadline=$((SECONDS + 30)) service id ready
    while (( SECONDS < deadline )); do
        ready=true
        for service in control-20; do
            compose exec -T "$service" ip -4 addr show dev emane0 2>/dev/null \
                | grep -q "${EMANE_IP[control_20]}" || ready=false
        done
        for id in $(platform_ids); do
            service="platform-${id}"
            compose exec -T "$service" ip -4 addr show dev emane0 2>/dev/null \
                | grep -q "${EMANE_IP[platform_${id}]}" || ready=false
        done
        [[ "$ready" == true ]] && return 0
        sleep 1
    done
    echo "Timed out waiting for EMANE virtual interfaces" >&2
    return 1
}

release_audit_start() {
    local deadline=$((SECONDS + 45)) id ready=true
    local ready_event=route_entities_created
    [[ "$WAN_CONTRACT" != legacy ]] && ready_event=wan_interest_applied
    while (( SECONDS < deadline )); do
        ready=true
        [[ -f "$REPO_ROOT/debug/control_20_debug/simulator_ready" ]] || ready=false
        for id in $(platform_ids); do
            [[ -f "$REPO_ROOT/debug/platform_${id}_debug/simulator_ready" ]] || ready=false
        done
        local log
        for log in "$REPO_ROOT/debug/control_20_debug/logs/router.log"; do
            if [[ "$ROUTER_BACKEND" == routing_service ]]; then
                grep -q 'event=rs.gateway.started .*mode=mesh' "$log" 2>/dev/null || ready=false
                grep -q '"event":"routing_snapshot"' "$REPO_ROOT/debug/control_20_debug/events.jsonl" 2>/dev/null || ready=false
            else
                grep -q "$ready_event .*route=control_command" "$log" 2>/dev/null || ready=false
                grep -q "$ready_event .*route=platform_init_status" "$log" 2>/dev/null || ready=false
            fi
        done
        for id in $(platform_ids); do
            log="$REPO_ROOT/debug/platform_${id}_debug/logs/router.log"
            if [[ "$ROUTER_BACKEND" == routing_service ]]; then
                grep -q 'event=rs.gateway.started .*mode=mesh' "$log" 2>/dev/null || ready=false
                grep -q '"event":"routing_snapshot"' "$REPO_ROOT/debug/platform_${id}_debug/events.jsonl" 2>/dev/null || ready=false
            else
                grep -q "$ready_event .*route=control_command" "$log" 2>/dev/null || ready=false
                grep -q "$ready_event .*route=platform_init_status" "$log" 2>/dev/null || ready=false
            fi
        done
        [[ "$ready" == true ]] && break
        sleep 1
    done
    [[ "$ready" == true ]] || { echo "Timed out waiting for routers and simulators to become audit-ready" >&2; exit 1; }
    sleep 2
    printf 'start\n' > "$REPO_ROOT/debug/control_20_debug/audit-start"
    for id in $(platform_ids); do
        printf 'start\n' > "$REPO_ROOT/debug/platform_${id}_debug/audit-start"
    done
}

prepare_routing_service_configs() {
    [[ "$ROUTER_BACKEND" == routing_service ]] || return 0
    [[ -s "$REPO_ROOT/router/build/libact_gateway_processor.so" ]] || {
        echo "Build the Routing Service processor plugin before launching this backend" >&2
        exit 1
    }
    local xml
    for xml in \
        "$REPO_ROOT/example/datamodel/gen/ActTypes.xml" \
        "$REPO_ROOT/example/qos/act_qos_profiles.xml" \
        "$REPO_ROOT/router/config/gateway.xml"; do
        [[ -s "$xml" ]] || {
            echo "Missing static gateway XML: $xml" >&2
            exit 1
        }
    done
}

up() {
    [[ "$PLATFORMS" =~ ^[0-9]+$ ]] && (( PLATFORMS >= 1 && PLATFORMS <= 70 )) || {
        echo "--platforms must be 1-70" >&2; exit 1; }
    if [[ "$WITH_DASHBOARD" == 1 ]] && ss -tln 2>/dev/null | grep -q ":${DASHBOARD_PORT} "; then
        echo "Dashboard port $DASHBOARD_PORT is already in use" >&2
        exit 1
    fi
    : "${CONNEXT_SHARED_DIR:?Set CONNEXT_SHARED_DIR to the license directory}"
    [[ -f "$CONNEXT_SHARED_DIR/rti_license.dat" ]] || {
        echo "Missing $CONNEXT_SHARED_DIR/rti_license.dat (set CONNEXT_SHARED_DIR to the directory containing your RTI license)" >&2
        exit 1
    }
    if ! docker image inspect connext:7.7.0 >/dev/null 2>&1; then
        echo "[run_mesh] Building connext:7.7.0 container image (first run)..."
        docker compose -f "$REPO_ROOT/docker/connext-7.7/compose.yaml" build
    fi
    if [[ "$ROUTER_BACKEND" == routing_service && ! -s "$REPO_ROOT/router/build/libact_gateway_processor.so" ]]; then
        echo "[run_mesh] Building router/build/libact_gateway_processor.so inside connext:7.7.0 (first run)..."
        docker run --rm \
            -v "$REPO_ROOT":/workspace \
            -v "$CONNEXT_SHARED_DIR":/shared:ro \
            -w /workspace \
            -e NDDSHOME=/opt/rti.com/rti_connext_dds-7.7.0 \
            -e RTI_LICENSE_FILE=/shared/rti_license.dat \
            connext:7.7.0 sh -lc 'cmake -S router -B router/build && cmake --build router/build -j4'
    fi
    if [[ "$ROUTER_BACKEND" == custom ]]; then
        [[ -x "$REPO_ROOT/custom_router/build/router_main" ]] || {
            echo "Build custom_router/build/router_main before launching the custom router backend" >&2; exit 1; }
    fi
    ensure_no_active_baseline
    rm -rf "$WORKDIR"
    mkdir -p "$WORKDIR" "$REPO_ROOT/debug/control_20_debug" "$REPO_ROOT/debug/test_controller_debug"
    printf 'container-%(%Y%m%dT%H%M%S)T-%s\n' -1 "$$" > "$WORKDIR/run_id"
    clear_debug_dir "$REPO_ROOT/debug/control_20_debug"
    clear_debug_dir "$REPO_ROOT/debug/test_controller_debug"
    cp "$WORKDIR/run_id" "$REPO_ROOT/debug/control_20_debug/run_id"
    printf '{"schema_version":1,"run_id":"%s","test_id":"%s","nodes":["control_20"' \
        "$(cat "$WORKDIR/run_id")" "$TEST_ID" > "$REPO_ROOT/debug/test_controller_debug/manifest.json"
    render_control_config "$WORKDIR/control-platform-20.yaml"
    local id
    for id in $(platform_ids); do
        mkdir -p "$REPO_ROOT/debug/platform_${id}_debug"
        clear_debug_dir "$REPO_ROOT/debug/platform_${id}_debug"
        cp "$WORKDIR/run_id" "$REPO_ROOT/debug/platform_${id}_debug/run_id"
        render_config "$id" "$WORKDIR/control-platform-${id}.yaml"
        printf ',"platform_%s"' "$id" >> "$REPO_ROOT/debug/test_controller_debug/manifest.json"
    done
    local shared_locations=true receive_policy=static routing_snapshots=false
    [[ "$ROUTER_BACKEND" != "routing_service" ]] || {
        shared_locations=false
        receive_policy=mission
        routing_snapshots=true
    }
    printf '],"routing_snapshots":%s,"shared_platform_locations":%s,"platform_receive_policy":"%s","router_health_scope":"full_mesh","topics":{"Mission":{"priority":"high","minimum_sent":3,"completion_threshold_percent":100},"PlatformStatus":{"priority":"normal","minimum_sent":3,"completion_threshold_percent":100}}}\n' \
        "$routing_snapshots" "$shared_locations" "$receive_policy" \
        >> "$REPO_ROOT/debug/test_controller_debug/manifest.json"
    python3 "$V2_ROOT/scripts/compile_delivery_expectations.py" \
        --manifest "$REPO_ROOT/debug/test_controller_debug/manifest.json" \
        --output "$REPO_ROOT/debug/test_controller_debug/expectations.json"
    write_compose
    prepare_routing_service_configs
    compose up -d --remove-orphans
    trap 'compose down --remove-orphans >/dev/null 2>&1 || true' ERR
    wait_for_emane_interfaces
    establish_nominal_rf_links
    printf 'ready\n' > "$REPO_ROOT/debug/control_20_debug/rf-ready"
    for id in $(platform_ids); do
        printf 'ready\n' > "$REPO_ROOT/debug/platform_${id}_debug/rf-ready"
    done
    release_audit_start
    trap - ERR
    compose ps
}

render() {
    [[ "$PLATFORMS" =~ ^[0-9]+$ ]] && (( PLATFORMS >= 1 && PLATFORMS <= 70 )) || {
        echo "--platforms must be 1-70" >&2; exit 1; }
    : "${CONNEXT_SHARED_DIR:?Set CONNEXT_SHARED_DIR to the license directory}"
    rm -rf "$WORKDIR"
    mkdir -p "$WORKDIR"
    render_control_config "$WORKDIR/control-platform-20.yaml"
    local id
    for id in $(platform_ids); do
        render_config "$id" "$WORKDIR/control-platform-${id}.yaml"
    done
    write_compose
    prepare_routing_service_configs
    echo "$WORKDIR/compose.yaml"
}

smoke() {
    compose ps --status running --format '{{.Service}}' | sort > "$WORKDIR/running-services.txt"
    local expected=$((PLATFORMS + 1)) actual
    actual=$(wc -l < "$WORKDIR/running-services.txt")
    [[ "$actual" -eq "$expected" ]] || {
        compose ps >&2; echo "Expected $expected running nodes, found $actual" >&2; exit 1; }
    grep -qx 'control-20' "$WORKDIR/running-services.txt"
    local id
    for id in $(platform_ids); do
        grep -qx "platform-${id}" "$WORKDIR/running-services.txt"
        [[ -s "$REPO_ROOT/debug/platform_${id}_debug/logs/router.log" ]] || {
            echo "platform-${id} router log is missing" >&2; exit 1; }
    done
    [[ -s "$REPO_ROOT/debug/control_20_debug/logs/router.log" ]] || {
        echo "control router log is missing" >&2; exit 1; }
    if [[ "$WITH_DASHBOARD" == 1 ]]; then
        compose exec -T control-20 python3 -c \
            'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8080/api/mesh_status", timeout=3)'
    fi
    echo "container baseline smoke: PASS ($expected nodes running)"
}

wait_for_audit_samples() {
    local deadline=$((SECONDS + 15)) topic minimum count id
    local event_paths=("$REPO_ROOT/debug/control_20_debug/events.jsonl")
    for id in $(platform_ids); do
        event_paths+=("$REPO_ROOT/debug/platform_${id}_debug/events.jsonl")
    done
    while (( SECONDS < deadline )); do
        local ready=true
        while IFS=$'\t' read -r topic minimum; do
            count=$(grep -h -E "\"event\": \"sent\".*\"topic\": \"$topic\"" \
                "${event_paths[@]}" 2>/dev/null | wc -l)
            (( count >= minimum )) || ready=false
        done < <(python3 - "$REPO_ROOT/debug/test_controller_debug/manifest.json" <<'PY'
import json
import sys

for topic, requirement in json.load(open(sys.argv[1], encoding="utf-8"))["topics"].items():
    print(f"{topic}\t{requirement['minimum_sent']}")
PY
)
        [[ "$ready" == true ]] && return 0
        sleep 1
    done
    echo "Timed out waiting for manifest-declared audit sample minima" >&2
    return 1
}

audit() {
    [[ -f "$WORKDIR/run_id" ]] || { echo "No run identity at $WORKDIR/run_id" >&2; exit 1; }
    wait_for_audit_samples
    python3 "$V2_ROOT/scripts/delivery_audit_report.py" --debug-root "$REPO_ROOT/debug" \
        --run-id "$(cat "$WORKDIR/run_id")" --test-id "$TEST_ID" \
        --manifest "$REPO_ROOT/debug/test_controller_debug/manifest.json" \
        --expectations "$REPO_ROOT/debug/test_controller_debug/expectations.json"
}

isolation() {
    [[ "$EMANE_ENABLED" == 1 ]] || {
        echo "The isolation capture requires --emane" >&2
        exit 1
    }

    local service debug_dir capture output id
    for service in control-20; do
        debug_dir="$REPO_ROOT/debug/control_20_debug"
        capture="$debug_dir/emane0-isolation.pcap"
        compose exec -T "$service" dumpcap -i emane0 -a duration:6 -w /tmp/emane0-isolation.pcap
        compose exec -T "$service" cp /tmp/emane0-isolation.pcap /node-debug/emane0-isolation.pcap
        output=$(compose exec -T "$service" tshark -n -r /tmp/emane0-isolation.pcap \
            -Y 'rtps && rtps.domain_id' -T fields -e rtps.domain_id 2>/dev/null | sort -un)
        [[ "$output" == '200' ]] || {
            echo "$service capture contained RTPS domains other than WAN domain 200: $output" >&2
            exit 1
        }
        printf '%s\n' "$output" > "$debug_dir/emane0-isolation-domains.txt"
    done
    for id in $(platform_ids); do
        service="platform-${id}"
        debug_dir="$REPO_ROOT/debug/platform_${id}_debug"
        capture="$debug_dir/emane0-isolation.pcap"
        compose exec -T "$service" dumpcap -i emane0 -a duration:6 -w /tmp/emane0-isolation.pcap
        compose exec -T "$service" cp /tmp/emane0-isolation.pcap /node-debug/emane0-isolation.pcap
        output=$(compose exec -T "$service" tshark -n -r /tmp/emane0-isolation.pcap \
            -Y 'rtps && rtps.domain_id' -T fields -e rtps.domain_id 2>/dev/null | sort -un)
        [[ "$output" == '200' ]] || {
            echo "$service capture contained RTPS domains other than WAN domain 200: $output" >&2
            exit 1
        }
        printf '%s\n' "$output" > "$debug_dir/emane0-isolation-domains.txt"
    done
    echo "EMANE interface isolation: PASS (WAN domain 200 only)"
}

down() {
    [[ -f "$WORKDIR/compose.yaml" ]] || { echo "No generated compose file at $WORKDIR" >&2; exit 1; }
    compose down --remove-orphans
}

clear() {
    ensure_no_active_baseline
    rm -rf "$WORKDIR"
    clear_debug_dir "$REPO_ROOT/debug/control_20_debug"
    clear_debug_dir "$REPO_ROOT/debug/test_controller_debug"
    local id
    for id in $(platform_ids); do
        clear_debug_dir "$REPO_ROOT/debug/platform_${id}_debug"
    done
    rm -f "$REPO_ROOT/debug/test_reports/${TEST_ID}.json" \
        "$REPO_ROOT/debug/test_reports/${TEST_ID}.html"
    echo "Cleared mesh artifacts for $TEST_ID"
}

case "$ACTION" in
    up) up ;;
    render) render ;;
    smoke) smoke ;;
    audit) audit ;;
    isolation) isolation ;;
    down) down ;;
    clear) clear ;;
    *) echo "Usage: $0 {up|render|smoke|audit|isolation|down|clear} [--platforms N] [--workdir DIR] [--test-id ID] [--verbosity 0-3] [--emane]" >&2; exit 1 ;;
esac