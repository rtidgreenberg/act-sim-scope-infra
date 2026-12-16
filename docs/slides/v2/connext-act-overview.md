---
marp: true
theme: rti
size: landscape
paginate: true
title: Connext ACT — Architecture Overview
footer: RTI Connext ACT   /   Architecture overview
style: |
  section { justify-content:flex-start; color:#203951; padding:50px 64px 120px }
  section::before { background-image:url("../assets/rti-logo.svg") }
  section.lead::before { background-image:url("../assets/rti-logo-white.svg") }
  section.lead { justify-content:center }
  section.lead h1 { font-size:78px }
  section.lead h2 { font-weight:400; font-size:34px }
  section.lead h6 { color:white; border-left:6px solid #ed8b00; padding-left:16px; margin-bottom:32px }
  section h6 { color:#526b80; font-size:17px; letter-spacing:3px; text-transform:uppercase; margin:0 0 16px }
  section h1 { font-size:43px; margin:0 0 18px }
  section blockquote { position:absolute; bottom:119px; left:64px; right:64px; font-size:26px; color:#163a5c; background:#f4f7fa; padding:14px 20px }
  section blockquote p { margin:0 }
  section img { display:block; width:100% }
  section:not(.ref,.lead,.overview) > p { margin:0; position:absolute; top:149px; left:64px }
  section:not(.ref,.lead,.overview) h6 { position:absolute; top:38px; left:64px }
  section:not(.ref,.lead,.overview) h1 { position:absolute; top:76px; left:64px; margin:0 }
  section.overview h1 { position:absolute; top:36px; left:60px; margin:0; font-size:41px }
  section.overview > p { position:absolute; top:100px; left:60px; width:1160px; height:426px; display:flex; align-items:center; justify-content:center; margin:0 }
  section.overview img { width:auto; max-width:100%; max-height:100% }
  section.overview blockquote { left:60px; right:60px; bottom:116px; margin:0; padding:12px 18px; background:#f2f4f6 }
  section table { font-size:24px; margin-top:35px }
  section.ref table { font-size:21px; margin-top:20px }
  section.ref td, section.ref th { padding:12px }
  section.ref p { font-size:23px }
---

<!-- _class: lead -->
###### Connext ACT Gateway

# Overview

## How gateways connect DDS applications across intermittent links

---

<!-- _class: overview -->

# Connext ACT Gateway: one gateway per site

![width:1110px](../assets/connext-act-overview.svg)

> Each gateway connects a local DDS network to the shared wide area network (WAN).

<!-- Start with the blue blocks. The control site and each edge platform run the same gateway architecture. The optional dashboard is not in the data path. -->

---

<!-- _class: overview -->

# Inside the gateway

![width:1160px](../assets/act-gateway-inside.svg)

> Applications keep their existing DDS topics. The gateway handles transport between sites.

<!-- Read the top path left to right and the bottom path right to left. The gateway uses RTI Routing Service. The receiving site needs a compatible application type. -->

---

<!-- _class: lead -->
###### Connext ACT Gateway  /  01

# Discovery

---

###### 01  /  Discovery

# A new application changes only local discovery

![width:1152px](assets/discovery.svg)

> Site B discovers Gateway A, not the individual applications behind it.

<!-- The new alarm application can share a channel if selected. Its local discovery traffic does not cross the WAN. -->

---

###### 01  /  Discovery

# Where does Gateway A get Gateway B’s address?

![width:1152px](assets/peer-addresses.svg)

> Both paths use direct unicast discovery. The difference is when A learns B’s address.

<!-- The current WAN uses configured initial peers. In the proof of concept, the client starts with only C2, receives a directory and adds the new peer. DDS must still discover that participant. C2 is not a relay. See ../../cpp_router/c2-peer-bootstrap-report.md. -->

---

###### 01  /  Discovery

# Spread discovery traffic over time

![width:1152px](assets/discovery-timing.svg)

> Staggering starts and replies reduces the initial burst, but discovery can take longer.

<!-- The launcher offsets gateway starts over one second. Separately, SEDP and SPDP2 configuration readers can delay heartbeat responses by 0–1 second. Each row has its own clock. These are examples, not packet schedules or a discovery deadline. See ../startup-optimization.md. -->

---

<!-- _class: lead -->
###### Connext ACT Gateway  /  02

# Bandwidth optimization

## What goes first, who needs it and how often?

---

###### 02  /  Topic selection

# The gateway forwards only selected topics

![width:1152px](assets/selection.svg)

> Temperature crosses the WAN. Diagnostics stay on the LAN.

<!-- Allow and deny rules select topics without changing either application. -->

---

###### 02  /  Sender-side filtering

# Who asked for this temperature reading?

![width:1152px](assets/audience.svg)

> The sender skips Site C before the sample reaches the radio.

---

###### 02  /  Team filtering

# The gateway forwards samples only to the intended team

![width:1152px](assets/team-audience.svg)

> Gateway A sends the 23 °C sample to B and C. It sends no copy to Team Bravo.

<!-- Gateway A sends a sample for Team Alpha. B and C belong to Alpha. D belongs only to Bravo, so A sends no WAN copy to D. -->

---

###### 02  /  Rate control

# Ten readings in. Two updates out.

![width:1152px](assets/sampling.svg)

> A 500 ms minimum interval limits the remote feed, not the local sensor.

---

###### 02  /  Selective delivery

# Send only what each site needs

![width:1152px](assets/return.svg)

> The sensor still publishes ten times a second. Only two readings need to cross the WAN.

<!-- The temperature display at B needs two updates per second. C wants humidity only. Gateway A applies both rate and audience rules before transmission. -->

---

###### 02  /  Autonomous rate control

# Each platform sets its own send rate

![width:1152px](assets/live.svg)

> As the link improves, the platform raises the limit. Its gateway enforces the new rate.

<!-- Example local policy: the platform uses link health to decide when to restore the higher limit. The rates are illustrative, not commands from a remote operator. -->

---

###### 02  /  Data delivery

# One sensor tells three different stories

![width:1152px](assets/sensor.svg)

> Missing an alarm matters. Missing an old reading may not.

---

###### 02  /  Delivery patterns

# What does the receiver need to remember?

![width:1152px](assets/patterns.svg)

> Event and State use retries. Periodic skips retries to favor fresh data.

---

###### 02  /  Channels

# Six channels share one bandwidth budget

![width:1152px](../assets/act-gateway-lanes.svg)

> The data pattern determines what to deliver. Priority determines what goes first.

<!-- One temperature sensor can generate an alarm, a limit setting and readings. Each pattern has a high and low priority option. A high-priority reading can precede a low-priority reliable event. -->

---

###### 02  /  Prioritization

# When bandwidth is tight, high priority goes first

![width:1152px](assets/merge.svg)

> A live reading can go ahead of a reliable notice. The notice still needs delivery.

---

###### 02  /  Bandwidth management

# One send budget covers all six channels

![width:1152px](assets/budget.svg)

> The gateway limits the total rate. These example shares change with demand.

---

###### 02  /  Encapsulation

# WanFrame wraps each sample for the WAN

![width:1152px](assets/frame.svg)

> The gateway can read the address without unpacking the sample.

---

###### 02  /  End-to-end example

# A 23 °C reading travels from sensor to display

![width:1152px](assets/journey.svg)

> Gateway A wraps the reading. Gateway B restores the original DDS type.

---

<!-- _class: lead -->
###### Connext ACT Gateway  /  03

# DDIL

## How does the gateway adapt when a link slows down, drops or returns?

---

###### 03  /  Local autonomy

# Each site controls its own gateway

![width:1152px](assets/autonomy.svg)

> A local controller can adjust the send rate as link conditions change.

<!-- The controller reads GwStatus and applies policy through GatewayControl. Both interfaces stay local. Five updates per second is an example limit, not a guaranteed rate. -->

---

###### 03  /  Link awareness

# RTT excludes the wait between heartbeats

![width:1152px](assets/health.svg)

> Estimated round-trip time: **725 ms elapsed − 680 ms waiting = 45 ms RTT.**

<!-- Both gateways publish RouterHealth independently. B includes A's session, sequence and time since receipt. A matches that sequence to its own send time, then subtracts B's reported duration. No shared clock or extra reply is needed. Example: custom_router/test/test_heartbeat_rtt.cxx, with 20 ms outbound and 25 ms inbound. Calculation: router/src/core/HeartbeatRtt.hpp, measure(). -->

---

###### 03  /  Adaptation

# As delay rises, the controller can send less

![width:1152px](assets/adapt.svg)

> Example policy: slow routine traffic, then restore detail when the link recovers.

---

###### 03  /  Recovery

# What crosses the link when it returns?

![width:1152px](../assets/act-gateway-recovery.svg)

> The gateway retries retained events, replays the latest state and waits for fresh readings.

<!-- This example assumes the sending gateway retains its history across a link outage. It does not imply persistent recovery after a writer restart. State is tracked separately for each item. -->

---

###### 03  /  Recovery

# Event: retry every retained alarm

![width:1152px](assets/recovery-event.svg)

> Alarms B, C and D occur during the outage. The gateway retries all three in order.

---

###### 03  /  Recovery

# State: resend only the latest value per item

![width:1152px](assets/recovery-state.svg)

> The gateway resends the last saved limit, 45 °C, even without a new update.

---

###### 03  /  Recovery

# Periodic: resume with the next fresh reading

![width:1152px](assets/recovery-periodic.svg)

> The gateway skips the missed readings. The receiver waits for the next sample, 25 °C.

---

<!-- _class: lead -->
###### Connext ACT Gateway

# Technical appendix

## Delivery policies, control interfaces, link health and recovery tests

---

<!-- class: ref -->

###### Technical appendix  /  A
# Discovery and startup

| Boundary | Mechanism |
|---|---|
| Local domain | `auto_topic_route` applies allow and deny rules. Application type lookup stays local. |
| WAN domain | One participant per gateway advertises six reader/writer pairs to configured unicast peers. |
| Endpoint discovery | Keeping SEDP lets writers learn the remote readers’ content filters. |
| Startup | The design suppresses preemptive application NACKs and spreads discovery responses over 0–1 s. |

> The endpoint count is fixed per gateway. Discovery traffic still depends on peer count.

---

###### Technical appendix  /  B
# Delivery policies and scheduling

| WAN pattern | Reliability and history | What that means |
|---|---|---|
| Event | Reliable · Keep All | Retry outstanding occurrences within resource limits. |
| State | Reliable · Keep Last per key | New values replace older values for the same item. |
| Periodic | Best effort | Do not retransmit missed readings. |

The shared token bucket paces outgoing data. The scheduler favors waiting High traffic over Low traffic when both compete for the budget.

> Priority affects scheduling. It does not turn a best-effort channel into a reliable one.

---

###### Technical appendix  /  C
# How WanFrame preserves identity

| Frame component | Role |
|---|---|
| `source_id`, `original_topic`, `instance_id` | Distinguish items sharing a channel so one item’s update does not replace another’s state. |
| `audience` | Lets the sender evaluate reader interests against the header. |
| Binary payload | Carries the serialized application sample with ZLIB compression. |

The destination gateway decompresses the payload and republishes the native type.

> The WAN envelope stays fixed. The destination still needs a compatible local type.

---

###### Technical appendix  /  D
# GatewayControl operations stay on the LAN

| Request | Purpose |
|---|---|
| `GW_GET_TOPICS` | Read current publications, subscriptions, teams and pacing. |
| `GW_SET_PUBLICATIONS` | Set transmit enablement, channel, audience and minimum interval. |
| `GW_SET_SUBSCRIPTIONS` | Select incoming topics and sources. |
| `GW_SET_TEAMS` | Update active team membership. |
| `GW_SET_BANDWIDTH_BPS` | Change the shared send ceiling. |

> Check the reply’s acceptance flag and state revision before assuming a change took effect.

---

###### Technical appendix  /  E
# Reading gateway health

| Local GwStatus section | What to check |
|---|---|
| Active routes | Publications, subscriptions, teams, bandwidth and revision |
| Process health | CPU, memory, dispatch time and queue depth |
| Peer presence | Last contact, presence state and passive round-trip time |
| Link statistics | Repair requests, retransmissions, backlog and drops |

`RouterHealth` carries compact peer health information across the WAN. The full `GwStatus` report stays local.

> Compare local queue growth with peer statistics before attributing a delay to the link.

---

###### Technical appendix  /  F
# Example link-health thresholds

| Tier | Loss | NACKs per interval | Uncommitted | Round trip |
|---|---:|---:|---:|---:|
| Healthy | < 5% | 0 | 0 | < 350 ms |
| Low degradation | ≥ 5% | ≥ 1 | ≥ 1 | ≥ 350 ms |
| Medium degradation | ≥ 25% | ≥ 3 | ≥ 5 | ≥ 750 ms |

Use the highest degradation tier triggered by any metric. A peer marked `DEAD` is classified as timed out.

> These settings come from the reference configuration. Controllers can use different thresholds.

---

###### Technical appendix  /  G
# Recovery results and limits

| Emulated scenario | Reported outcome |
|---|---|
| One edge disconnected | Stale in 9.1 s, alive 0.51 s after return. Five other peers stayed alive. |
| Central outage | All six stale in 9.8 s, alive 0.54 s after return. Six acknowledgments in 254 ms. |
| Team reassignment | New assignment took effect in 0.51 s. |
| Six edge restarts | All six rejoined their teams in 18.0 s without a central resend. |

The restart test retained the central writer. It did not establish recovery after losing the writer’s history.

> Test deletions separately: a restarted reader or expired history can miss a deletion.

<!-- Results: ../connext-act-overview.md, Measured DDIL resilience. Recovery limitations: ../../instance-state-through-ddil.md. -->
