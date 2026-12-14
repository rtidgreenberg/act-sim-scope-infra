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

# example PLATFORM simulator launcher (trimmed v2 copy of the legacy ACT scripts).
#
# Usage:
#   ./start_platform_sim.sh --id <platform_id> [options]
# Options:
#   --id <num>            Platform ID (required, range: 30-99)
#   --destination <name>  Control station destination (default: Control_20)
#   --domain <num>        Override platform domain ID (default: same as platform ID)
#   --router-name <name>  Override source/router name (default: Platform_<id>)
#   --verbosity <0-3>     Simulator verbosity (default: 2)
#   --print-config        Print resolved config and exit
#   --help                Show this help

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
V2_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=env.sh
source "${SCRIPT_DIR}/env.sh"

PLATFORM_ID=""
DESTINATION="Control_20"
PLATFORM_DOMAIN=""
ROUTER_NAME=""
VERBOSITY=2
RUN_ID=""
AUDIT_START_FILE=""
PRINT_CONFIG=false

while [[ $# -gt 0 ]]; do
    case $1 in
        --id) PLATFORM_ID="$2"; shift 2 ;;
        --destination) DESTINATION="$2"; shift 2 ;;
        --domain) PLATFORM_DOMAIN="$2"; shift 2 ;;
        --router-name) ROUTER_NAME="$2"; shift 2 ;;
        --verbosity) VERBOSITY="$2"; shift 2 ;;
        --run-id) RUN_ID="$2"; shift 2 ;;
        --audit-start-file) AUDIT_START_FILE="$2"; shift 2 ;;
        --print-config) PRINT_CONFIG=true; shift ;;
        --help) sed -n '2,14p' "$0"; exit 0 ;;
        *) echo "Error: Unknown option '$1'"; echo "Use --help for usage"; exit 1 ;;
    esac
done

if [[ -z "$PLATFORM_ID" ]]; then
    echo "Error: --id <platform_id> is required"; echo "Use --help for usage"; exit 1
fi
if [[ "$PLATFORM_ID" -lt 30 ]] || [[ "$PLATFORM_ID" -gt 99 ]]; then
    echo "Error: Platform ID must be in range 30-99 (got: $PLATFORM_ID)"; exit 1
fi
[[ -z "$PLATFORM_DOMAIN" ]] && PLATFORM_DOMAIN=$PLATFORM_ID
[[ -z "$ROUTER_NAME" ]] && ROUTER_NAME="Platform_${PLATFORM_ID}"

LAN_QOS_PROFILE="ACT_QOS_LIB::lan_platform_participant"
DOMAIN_ID=$PLATFORM_DOMAIN
: "${ACT_PROCESS_NAME:=${ROUTER_NAME}-platform-sim}"
: "${ACT_PARTICIPANT_NAME:=${ROUTER_NAME}/platform_sim}"
: "${ACT_PARTICIPANT_ROLE:=act.platform_sim}"
export ACT_PARTICIPANT_NAME ACT_PARTICIPANT_ROLE

echo "
================================ PLATFORM SIM CONFIG ================================
PLATFORM_ID:       $PLATFORM_ID
ROUTER_NAME:       $ROUTER_NAME
DOMAIN_ID:         $DOMAIN_ID
DESTINATION:       $DESTINATION
LAN_QOS_PROFILE:   $LAN_QOS_PROFILE
NDDS_QOS_PROFILES: $NDDS_QOS_PROFILES
VERBOSITY:         $VERBOSITY
PROCESS_NAME:      $ACT_PROCESS_NAME
PARTICIPANT_NAME:  $ACT_PARTICIPANT_NAME
PARTICIPANT_ROLE:  $ACT_PARTICIPANT_ROLE
===================================================================================="
[[ "$PRINT_CONFIG" == true ]] && exit 0

exec -a "$ACT_PROCESS_NAME" python3 "${V2_ROOT}/sims/platform_sim.py" --qos_profile "${LAN_QOS_PROFILE}" \
    --domain_id "${DOMAIN_ID}" \
    --source "${ROUTER_NAME}" \
    --destination "${DESTINATION}" \
    --session "${PLATFORM_ID}" \
    --run-id "${RUN_ID}" \
    --audit-start-file "${AUDIT_START_FILE}" \
    --verbosity "${VERBOSITY}"
