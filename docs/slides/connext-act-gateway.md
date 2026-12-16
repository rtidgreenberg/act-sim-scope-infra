---
marp: true
theme: rti
size: landscape
paginate: true
title: Connext ACT Gateway — At a glance
footer: RTI Connext ACT  /  Gateway architecture
style: |
  section h1 { position: absolute; top: 36px; left: 60px; margin: 0; font-size: 41px; }
  section > p { position: absolute; top: 100px; left: 60px; width: 1160px; height: 426px; display: flex; align-items: center; justify-content: center; margin: 0; }
  section img { max-width: 100%; max-height: 100%; }
  section blockquote { position: absolute; left: 60px; right: 60px; bottom: 116px; margin: 0; padding: 12px 18px; color: #163a5c; background: #f2f4f6; }
  section blockquote p { margin: 0; }
---

# Connext ACT Gateway: one gateway per site

![width:1110px](assets/connext-act-overview.svg)

> Each gateway connects a local DDS network to the shared wide area network (WAN).

<!-- Start with the blue blocks. The control site and each edge platform run the same gateway architecture. The optional dashboard is not in the data path. -->

---

# Inside the gateway

![width:1160px](assets/act-gateway-inside.svg)

> Applications keep their existing DDS topics. The gateway handles transport between sites.

<!-- Read the top path left to right and the bottom path right to left. The gateway uses RTI Routing Service. The receiving site needs a compatible application type. -->

---

# A new application changes only local discovery

![width:1160px](v2/assets/discovery.svg)

> Site B discovers Gateway A, not the individual applications behind it.

<!-- The new alarm application can share a channel if selected. Its local discovery traffic does not cross the WAN. -->

---

# Six channels share one bandwidth budget

![width:1160px](assets/act-gateway-lanes.svg)

> The data pattern determines what to deliver. Priority determines what goes first.

<!-- One temperature sensor can generate an alarm, a limit setting and readings. Each pattern has a high and low priority option. A high-priority reading can precede a low-priority reliable event. -->

---

# Each site controls its own gateway

![width:1160px](v2/assets/autonomy.svg)

> A local controller can adjust the send rate as link conditions change.

<!-- The controller reads GwStatus and applies policy through GatewayControl. Both interfaces stay local. Five updates per second is an example limit, not a guaranteed rate. -->

---

# What crosses the link when it returns?

![width:1160px](assets/act-gateway-recovery.svg)

> The gateway retries retained events, replays the latest state and waits for fresh readings.

<!-- This example assumes the sending gateway retains its history across a link outage. It does not imply persistent recovery after a writer restart. State is tracked separately for each item. -->

---

# Send only what each site needs

![width:1160px](v2/assets/return.svg)

> The sensor still publishes ten times a second. Only two readings need to cross the WAN.

<!-- The temperature display at B needs two updates per second. C wants humidity only. Gateway A applies both rate and audience rules before transmission. -->
