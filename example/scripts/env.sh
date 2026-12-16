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

# example simulator environment (trimmed v2).
#
# The v2 node sims are LAN-side participants (ACT_QOS_LIB::lan_*_participant), so they
# need only the LAN QoS library plus the ACT datamodel on NDDS_QOS_PROFILES. The legacy ACT
# params/system_params.sh additionally pulled in the WAN and remote-admin QoS libs, the
# legacy routing_service_config.xml, and a large set of WAN/peer/channel vars — none of
# which the LAN sims consume — so they are intentionally omitted here (add later if needed).
#
# Paths resolve relative to this file, so it works from any cwd. Source it, don't exec it.

_V2_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

export NDDS_QOS_PROFILES="${_V2_ROOT}/qos/act_qos_profiles.xml;${_V2_ROOT}/datamodel/gen/ActTypes.xml"

# act_qos_profiles.xml expands these LAN initial-peer vars in <initial_peers>.
# Values mirror the legacy ACT system parameters: multicast + UDP loopback + shmem.
export LAN_MULTICAST_ADDRESS="${LAN_MULTICAST_ADDRESS:-builtin.udpv4://239.255.0.1}"
export PLATFORM_LAN_PEER1="${PLATFORM_LAN_PEER1:-$LAN_MULTICAST_ADDRESS}"
export PLATFORM_LAN_PEER2="${PLATFORM_LAN_PEER2:-builtin.udpv4://127.0.0.1}"
export PLATFORM_LAN_PEER3="${PLATFORM_LAN_PEER3:-builtin.shmem://}"
export CONTROL_LAN_PEER1="${CONTROL_LAN_PEER1:-$LAN_MULTICAST_ADDRESS}"
export CONTROL_LAN_PEER2="${CONTROL_LAN_PEER2:-builtin.udpv4://127.0.0.1}"
export CONTROL_LAN_PEER3="${CONTROL_LAN_PEER3:-builtin.shmem://}"
export WAN_PEER="${WAN_PEER:-builtin.udpv4://127.0.0.1}"
for _wan_peer_index in $(seq 2 11); do
	_wan_peer_name="WAN_PEER${_wan_peer_index}"
	export "${_wan_peer_name}=${!_wan_peer_name:-$WAN_PEER}"
done
unset _wan_peer_index _wan_peer_name

: "${NDDSHOME:=/opt/rti.com/rti_connext_dds-7.7.0}"; export NDDSHOME
: "${RTI_LICENSE_FILE:=${NDDSHOME}/rti_license.dat}"; export RTI_LICENSE_FILE
