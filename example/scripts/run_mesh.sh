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

# run_mesh.sh — canonical topology-driven mesh lifecycle. `--emane` uses Compose-managed EMANE
# nodes; without it, the historical host-process diagnostic mesh remains available.
#
# Usage:
#   ./run_mesh.sh up --platforms <N> [--workdir <dir>] [--verbosity <0-3>] \
#                    [--with-dashboard] [--dashboard-port <port>]
#   ./run_mesh.sh {up|render|smoke|audit|isolation|down} --emane [--platforms <N>] \
#                    [--wan-contract legacy|two_topic_union|three_topic_union|six_channel] \
#                    [--router-backend custom|routing_service] \
#                    [--workdir <dir>] [--verbosity <0-3>] [--test-id <id>]
#   ./run_mesh.sh down [--workdir <dir>]
#
# Both `up` and `down` default to a fixed work directory under debug/mesh_runs -- `up` deletes and
# recreates it each time, so `down` (with no args) always knows where to look. Override
# with --workdir <dir> if you need a custom path.
#
# --with-dashboard launches gui/mesh_dashboard/server/c2_gw_control.py (a small purpose-built
# DDS<->HTTP/WebSocket bridge that replaced RTI Web Integration Service here -- see
# docs/cpp_router/mesh-dashboard-bridge-implementation-plan.md) serving the mesh dashboard
# on --dashboard-port (default 8080, http://localhost:<port>/). It's a single Python
# process (no shell-wrapper/child-process pair to track, unlike WIS) -- one PID goes in
# the same pids.txt, so a single `down` tears down routers + sims + dashboard.
#
# Generated per-platform YAML and lifecycle state go under --workdir. Runtime logs go under
# debug/logs/mesh and are cleared when the mesh starts.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
V2_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${V2_ROOT}/.." && pwd)"

ACTION="${1:-}"
[[ $# -gt 0 ]] && shift

# The Compose runner owns the EMANE node lifecycle. Keep this established command as the
# one public entry point while the host-process path remains available for local diagnosis.
if [[ " $* " == *" --emane "* ]]; then
    if [[ " $* " != *" --with-dashboard "* ]]; then
        exec bash "$SCRIPT_DIR/run_container_baseline.sh" "$ACTION" "$@" --with-dashboard
    fi
    exec bash "$SCRIPT_DIR/run_container_baseline.sh" "$ACTION" "$@"
fi

PLATFORMS=""
WORKDIR="$REPO_ROOT/debug/mesh_runs/host-process"
VERBOSITY=2
WITH_DASHBOARD=true
DASHBOARD_PORT=8080

while [[ $# -gt 0 ]]; do
    case $1 in
        --platforms) PLATFORMS="$2"; shift 2 ;;
        --workdir) WORKDIR="$2"; shift 2 ;;
        --verbosity) VERBOSITY="$2"; shift 2 ;;
        --with-dashboard) WITH_DASHBOARD=true; shift ;;
        --dashboard-port) DASHBOARD_PORT="$2"; shift 2 ;;
        --help) sed -n '2,26p' "$0"; exit 0 ;;
        *) echo "Error: unknown option '$1'" >&2; exit 1 ;;
    esac
done

WORKDIR="$(realpath -m "$WORKDIR")"
DEBUG_ROOT="$(realpath -m "$REPO_ROOT/debug")"
case "$WORKDIR" in
    "$DEBUG_ROOT"/*) ;;
    *) echo "--workdir must be beneath $DEBUG_ROOT" >&2; exit 1 ;;
esac

do_up() {
    # router_main resolves qos_libraries paths relative to the repository root.
    # The harness may be invoked from a container exec whose default cwd is `/`.
    cd "$REPO_ROOT"

    if [[ "$EUID" -eq 0 ]]; then
        echo "Error: refuse to launch the mesh as root; run it as the checkout owner" >&2
        exit 1
    fi

    if [[ -z "$PLATFORMS" ]]; then
        echo "Error: --platforms <N> is required for 'up'" >&2; exit 1
    fi
    if [[ "$PLATFORMS" -lt 1 ]] || [[ "$PLATFORMS" -gt 70 ]]; then
        # platform id range is 30-99 (start_platform_sim.sh) -- 30 + 70 - 1 = 99
        echo "Error: --platforms must be 1-70 (got: $PLATFORMS)" >&2; exit 1
    fi

    if [[ -z "$WORKDIR" ]]; then
        echo "Error: --workdir cannot be empty" >&2; exit 1
    fi
    # Wipe and recreate -- ensures a clean slate each run.
    rm -rf "$WORKDIR"
    mkdir -p "$WORKDIR"
    LOG_ROOT="$REPO_ROOT/debug/logs/mesh"
    rm -rf "$LOG_ROOT"
    mkdir -p "$LOG_ROOT"
    JOURNAL_ROOT="$REPO_ROOT/debug/logs/journal"
    rm -rf "$JOURNAL_ROOT"
    mkdir -p "$JOURNAL_ROOT"
    NETWORK_LOG_ROOT="$REPO_ROOT/debug/logs/network_monitor"
    mkdir -p "$NETWORK_LOG_ROOT"
    find "$NETWORK_LOG_ROOT" -type f ! -name .gitkeep -delete
    find "$NETWORK_LOG_ROOT" -mindepth 1 -type d -empty -delete
    # filesystem-safety guard: prove $WORKDIR is a real local fs, not the vboxsf share.
    if ! (mkfifo "$WORKDIR/.probe" 2>/dev/null && rm -f "$WORKDIR/.probe"); then
        echo "Error: $WORKDIR failed the mkfifo probe -- refusing to use a vboxsf/non-local path" >&2
        exit 1
    fi
    : > "$WORKDIR/pids.txt"

    if [[ ! -x "$REPO_ROOT/custom_router/build/router_main" ]]; then
        echo "Error: $REPO_ROOT/custom_router/build/router_main not found -- build it first" >&2
        exit 1
    fi

    # Fail fast, before launching anything, if --dashboard-port is already bound -- this
    # VM runs concurrent sessions, and two `up --with-dashboard` runs defaulting to the
    # same port (or a stray leftover bridge/WIS process from a prior run) would otherwise
    # let a later poll latch onto a PID this invocation never started, which `down` would
    # later kill as if it were its own. Checked here (not just right before launching the
    # bridge) so a doomed run doesn't waste time standing up the mesh first.
    if [[ "$WITH_DASHBOARD" == true ]] && ss -tln 2>/dev/null | grep -q ":${DASHBOARD_PORT} "; then
        echo "Error: --dashboard-port $DASHBOARD_PORT is already in use -- pick a" >&2
        echo "  different --dashboard-port, or find and stop whatever's using it" >&2
        echo "  ('ss -tlnp | grep :$DASHBOARD_PORT') before retrying" >&2
        exit 1
    fi

    export NDDSHOME="${NDDSHOME:-/opt/rti.com/rti_connext_dds-7.7.0}"
    export RTI_LICENSE_FILE="${RTI_LICENSE_FILE:-$NDDSHOME/rti_license.dat}"
    # WAN_PEER seeds discovery on domain 200 (platform_wan +
    # control_wan -- team_wan retired, its role folded into platform_wan, D103), which
    # every platform shares -- a bare "127.0.0.1" peer descriptor implies Connext's
    # default max participant id of 4 (probes ids 0..4 only, confirmed against RTI's
    # KB). Each platform contributes 1 domain-200 participant post-D103 (was 2 before
    # team_wan's retirement), so ids climb past 4 as --platforms grows, just half as
    # fast as before. Two platforms that BOTH land with every one of their domain-200
    # participants above id 4 go mutually invisible -- reproduced live pre-D103: a
    # 5-platform run (2 domain-200 participants/platform then) put Platform_32 (ids
    # 9,10) and Platform_33 (ids 5,6) outside the window and they never discovered each
    # other, while every other pair (each having at least one participant inside 0..4)
    # was fine. "10@127.0.0.1" raises the probed range to ids 0..10 (11 slots) -- covers
    # control_wan (1) + up to 10 platforms x 1 domain-200 participant each post-D103
    # (was up to 5 platforms x 2 before); kept at 10 rather than shrunk since a larger
    # window is required headroom for co-located nodes. The container mesh uses
    # 1@ per distinct node host to avoid probing this larger unused port range.
    export CONTROL_LAN_PEER1=127.0.0.1 CONTROL_LAN_PEER2=127.0.0.1 CONTROL_LAN_PEER3=127.0.0.1 WAN_PEER=10@127.0.0.1
    export PLATFORM_LAN_PEER1=127.0.0.1 PLATFORM_LAN_PEER2=127.0.0.1 PLATFORM_LAN_PEER3=127.0.0.1
    export WAN_MAX_BLOCKING_SEC=1 WAN_TTL=1 WAN_RECEIVE_MULTICAST=0
    policy_environment="$(python3 "$REPO_ROOT/example/qos/wan_policy.py")"
    source /dev/stdin <<< "$policy_environment"

    echo "[run_mesh up] workdir: $WORKDIR"
    echo "[run_mesh up] launching control node..."
    # No subshell/"cd &&" wrapping around these nohup calls -- bash forks an extra layer to
    # run a backgrounded compound list, so $! ends up naming that wrapper, not the real
    # router_main/python3 process (found the hard way: pids.txt pointed at stale wrapper
    # shells while the actual router_main processes ran one PID higher, untracked). Plain
    # absolute-path nohup calls at this level exec directly, so $! is the real PID.
    nohup "$REPO_ROOT/custom_router/build/router_main" --config "$REPO_ROOT/custom_router/config/control-platform.yaml" \
        --role control --node-name Control_20 --name control-platform-run \
        --admin-participant control_lan > "$LOG_ROOT/control.log" 2>&1 &
    echo "control $!" >> "$WORKDIR/pids.txt"

    LAST_ID=$((30 + PLATFORMS - 1))
    echo "[run_mesh up] launching $PLATFORMS platform router(s): Platform_30..Platform_${LAST_ID}..."
    for ID in $(seq 30 "$LAST_ID"); do
        sed -e "s/Platform_30/Platform_${ID}/g" \
            -e "s/platform-30-control-platform/platform-${ID}-control-platform/g" \
            -e "0,/domain: 30/s//domain: ${ID}/" \
            "$REPO_ROOT/custom_router/config/control-platform.yaml" > "$WORKDIR/control-platform-${ID}.yaml"
        # Verify the substitutions actually fired -- sed exits 0 on a no-op match just as
        # happily as a real one, so a reformatted control-platform.yaml (whitespace change,
        # a second "domain: 30"-shaped string added earlier in the file) could otherwise
        # silently leave a platform on the wrong name/domain with no error anywhere, e.g.
        # two "isolated" platforms colliding on the same platform_lan domain.
        if ! grep -q "Platform_${ID}" "$WORKDIR/control-platform-${ID}.yaml" \
           || ! grep -q "platform-${ID}-control-platform" "$WORKDIR/control-platform-${ID}.yaml" \
           || ! grep -q "domain: ${ID}" "$WORKDIR/control-platform-${ID}.yaml"; then
            echo "Error: templating control-platform-${ID}.yaml didn't produce the expected" >&2
            echo "  Platform_${ID} / platform-${ID}-control-platform / domain: ${ID} strings --" >&2
            echo "  control-platform.yaml may have changed shape; check the sed patterns in $0" >&2
            exit 1
        fi
        nohup "$REPO_ROOT/custom_router/build/router_main" --config "$WORKDIR/control-platform-${ID}.yaml" \
            --role platform --node-name "Platform_${ID}" --name "platform-${ID}-control-platform" \
            --admin-participant platform_lan > "$LOG_ROOT/platform${ID}.log" 2>&1 &
        echo "platform${ID}_router $!" >> "$WORKDIR/pids.txt"
    done

    echo "[run_mesh up] launching $PLATFORMS platform_sim(s)..."
    for ID in $(seq 30 "$LAST_ID"); do
        # start_platform_sim.sh ships without the execute bit in this repo (same as its
        # sibling scripts) -- invoke via `bash`, not direct exec, or nohup fails silently
        # with "Permission denied" (found testing this script: 3/3 sims failed that way,
        # while router_main -- which IS +x -- launched fine).
        nohup bash "$V2_ROOT/scripts/start_platform_sim.sh" --id "$ID" --destination Control_20 \
            --verbosity "$VERBOSITY" > "$LOG_ROOT/platform${ID}_sim.log" 2>&1 &
        echo "platform${ID}_sim $!" >> "$WORKDIR/pids.txt"
    done

    echo "[run_mesh up] launching $PLATFORMS platform_gw_control process(es)..."
    export NDDS_QOS_PROFILES="${V2_ROOT}/qos/act_qos_profiles.xml;${V2_ROOT}/datamodel/gen/ActTypes.xml"
    for ID in $(seq 30 "$LAST_ID"); do
        nohup python3 "$V2_ROOT/scripts/platform_gw_control.py" \
            --domain "$ID" --node "Platform_${ID}" \
            --router-name "platform-${ID}-control-platform" \
            > "$LOG_ROOT/platform${ID}_gw_control.log" 2>&1 &
        echo "platform${ID}_gw_control $!" >> "$WORKDIR/pids.txt"
    done

    # Capture each node's controller journal and status streams as flushed JSONL for
    # postmortem debugging without requiring a live DDS reader.
    nohup python3 "$REPO_ROOT/example/scripts/monitors/router_journal_subscriber.py" \
        --domain 20 --output "$JOURNAL_ROOT/control.jsonl" \
        > "$LOG_ROOT/control_journal.log" 2>&1 &
    echo "control_journal $!" >> "$WORKDIR/pids.txt"
    for ID in $(seq 30 "$LAST_ID"); do
        nohup python3 "$REPO_ROOT/example/scripts/monitors/router_journal_subscriber.py" \
            --domain "$ID" --output "$JOURNAL_ROOT/platform${ID}.jsonl" \
            > "$LOG_ROOT/platform${ID}_journal.log" 2>&1 &
        echo "platform${ID}_journal $!" >> "$WORKDIR/pids.txt"
    done

    if [[ "$WITH_DASHBOARD" == true ]]; then
        export ACT_RUN_ID="host-$(date -u +%Y%m%dT%H%M%S)-$$"
        echo "[run_mesh up] launching dashboard (c2_gw_control.py) on port $DASHBOARD_PORT..."
        nohup python3 "$REPO_ROOT/gui/mesh_dashboard/server/c2_gw_control.py" \
            --domain 20 --port "$DASHBOARD_PORT" \
            --router-config "$REPO_ROOT/router/config/gateway.xml" \
            > "$LOG_ROOT/c2_gw_control.log" 2>&1 &
        echo "c2_gw_control $!" >> "$WORKDIR/pids.txt"
        echo "[run_mesh up] dashboard: http://localhost:${DASHBOARD_PORT}/"

        # Traffic monitor: capture only the shared WAN domain and split its RTPS traffic
        # into discovery versus user-data for the dashboard and diagnostic JSONL output.
        MONITOR_DOMAINS="200"
        echo "[run_mesh up] launching traffic monitor (domains: $MONITOR_DOMAINS)..."
        nohup python3 "$REPO_ROOT/example/scripts/monitors/domain_traffic_monitor.py" \
            --domains "$MONITOR_DOMAINS" --dashboard-url "http://localhost:${DASHBOARD_PORT}" \
            --interval 0.1 \
            > "$LOG_ROOT/traffic_monitor.log" 2>&1 &
        echo "traffic_monitor $!" >> "$WORKDIR/pids.txt"
    fi

    sleep 3
    echo "[run_mesh up] done. control.log tail:"
    tail -5 "$LOG_ROOT/control.log"
    echo "[run_mesh up] WORKDIR=$WORKDIR"
    echo "[run_mesh up] LOG_ROOT=$LOG_ROOT"
}

do_down() {
    if [[ ! -f "$WORKDIR/pids.txt" ]]; then
        echo "Error: $WORKDIR/pids.txt not found -- wrong --workdir or no prior 'up'?" >&2; exit 1
    fi

    echo "[run_mesh down] killing tracked PIDs from $WORKDIR/pids.txt..."
    while read -r label pid; do
        [[ -z "$pid" ]] && continue
        if kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null && echo "  killed $label (pid $pid)" \
                || echo "  WARN: failed to kill $label (pid $pid)"
        else
            echo "  $label (pid $pid) already gone"
        fi
    done < "$WORKDIR/pids.txt"

    # DDS participant teardown (writer/reader cleanup) can take a couple seconds past the
    # SIGTERM -- poll instead of guessing a fixed delay (found testing this script: a plain
    # `sleep 1` still showed all 4 router_main processes alive in a ps check right after).
    for _ in $(seq 1 10); do
        any_alive=false
        while read -r _ pid; do
            [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null && any_alive=true
        done < "$WORKDIR/pids.txt"
        [[ "$any_alive" == false ]] && break
        sleep 1
    done

    echo "[run_mesh down] stray /dev/shm segments:"
    ls /dev/shm 2>/dev/null | grep -E "^(RTI|dds)" || echo "  none"
    echo "[run_mesh down] done. configs left in $WORKDIR; logs are in $REPO_ROOT/debug/logs/mesh."
}

case "$ACTION" in
    up) do_up ;;
    down) do_down ;;
    *) echo "Usage: $0 {up --platforms <N> [--workdir <dir>] [--verbosity <0-3>] [--with-dashboard] [--dashboard-port <port>] | down [--workdir <dir>]}" >&2
       exit 1 ;;
esac
