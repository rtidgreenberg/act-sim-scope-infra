---
marp: true
theme: rti
size: landscape
paginate: true
title: Connext ACT — Multiple autonomous systems. One shared network.
footer: RTI Connext ACT
style: |
  section { text-align:center; justify-content:flex-start; padding:0 60px }
  section h1 { position:absolute; top:46px; left:60px; width:1160px; font-size:60px; letter-spacing:-1.6px; margin:0; line-height:1.15 }
  section.opening h1 { font-size:48px }
  section > p { margin:0; position:absolute; top:145px; left:60px; width:1160px }
  section > p:last-of-type { top:549px; color:#163a5c; font-size:29px }
  section strong { color:#004c97 }
---

# Autonomous systems must work together.

![width:1160px](assets/act-fleet.svg#dock)

During a port inspection, a drone spots a blocked road. The ground robot needs a detour.

<!-- The boat checks the pier from the water while the ground robot inspects the dock. The drone can see a barrier beyond the robot’s line of sight. How does it get that warning to the robot? -->

---

# More data than the network can handle.

![width:1160px](assets/act-fleet.svg#traffic)

When the fleet shares one wireless link, video and routine updates can delay the warning.

<!-- The drone’s camera, the vessel’s sensors and the vehicles’ position reports all compete for space. The ground robot needs the warning more than it needs another image. -->

---

<!-- _class: opening -->
# Multiple autonomous systems. One shared network.

![width:1160px](assets/act-fleet.svg#fleet)

Each system runs a **Connext ACT Gateway** to share the right data with the right robots.

<!-- Each blue block represents software running onboard. The drone spots the barrier. Its gateway sends the warning to the ground robot’s gateway, not to the entire fleet. The robot plans the detour. -->

---

# Important information goes first.

![width:1160px](assets/act-fleet.svg#priority)

When the network gets busy, ACT sends a blocked-route alert ahead of routine updates.

<!-- The drone spots a blocked path. The ground robot can plan a detour. Its next battery report can wait. -->

---

# Share only what’s needed.

![width:1160px](assets/act-fleet.svg#filter)

The drone shares the obstacle’s location but keeps raw images and motor data onboard.

<!-- The drone identifies the obstacle. ACT shares the result with the robot assigned to this route, not the whole fleet. -->

---

# Send less. Stay informed.

![width:1160px](assets/act-fleet.svg#rate)

The drone still checks its position ten times a second. The robot only needs two updates.

<!-- Each dot represents one position reading in the same second. Sending two instead of ten means 80% fewer position updates in this example, not 80% less total network traffic. -->

---

# Adapt as needs change.

![width:1160px](assets/act-fleet.svg#adapt)

ACT shares map details only when the robot asks for them, without stopping work.

<!-- The robot’s own software changes what it asks for while it works. Once the detour is complete, map sharing stops and alerts continue. No operator has to change the settings. -->
