/*
 * (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
 * RTI grants Licensee a license to use, modify, compile, and create derivative
 * works of the software solely for use with RTI Connext DDS. Licensee may
 * redistribute copies of the software provided that all such copies are subject
 * to this license. The software is provided "as is", with no warranty of any
 * type, including any warranty for fitness for any purpose. RTI is under no
 * obligation to maintain or support the software. RTI shall not be liable for
 * any incidental or consequential damages arising out of the use or inability
 * to use the software.
 */

(function () {
  "use strict";

  const STORAGE_KEY = "act_tour_seen_v1";
  const tourBtn = document.getElementById("tour-btn");
  const card = document.getElementById("tour-card");
  const stepBadge = document.getElementById("tour-step-badge");
  const titleEl = document.getElementById("tour-title");
  const bodyEl = document.getElementById("tour-body");
  const tryEl = document.getElementById("tour-try");
  const backBtn = document.getElementById("tour-back");
  const nextBtn = document.getElementById("tour-next");
  const skipBtn = document.getElementById("tour-skip");
  const closeBtn = document.getElementById("tour-close");
  if (!tourBtn || !card) return;

  const STEPS = [
    {
      tab: "mission",
      highlights: ["#peer-summary", "#mission-panel"],
      title: "Welcome to Connext ACT",
      body:
        "This live demo connects Control_20 (C2) to autonomous platforms (Platform_30–35) over a simulated EMANE RF mesh. Each node runs a zero-schema RTI Routing Service gateway that multiplexes local LAN DDS topics across 6 prioritized WAN channels.",
      tryThis:
        "Watch the header peer count and Mission Fleet list to confirm all platforms are connected and reporting fresh positions.",
    },
    {
      tab: "mission",
      highlights: [".mission-scenario-bar", ".mission-card"],
      title: "Mission · Teams, Targets & Freshness",
      body:
        "Mission shows operational state separately from router presence: a reachable router can still show stale coordinates if position traffic is lost. Teams (Alpha, Bravo, Reserve) coordinate shared objectives and DDS team partitions.",
      tryThis:
        "Click (or Shift-click) boats, right-click to assign a team, toggle Target 1, then click Set mission → Validate → Go (try 20× Demo time).",
    },
    {
      tab: "mission",
      highlights: ["#emane-widget", "#radio-config-btn"],
      title: "Network Conditions · Degrade Links Live",
      body:
        "This bar stays visible across Mission, Graph, and Delivery so you can inject directional EMANE CommEffect packet loss, latency, and bandwidth caps while watching Connext adapt. Radio config opens read-only runtime RF parameters.",
      tryThis:
        "Click EMANE · Adjust ▾, select Platform_30 → Control_20, apply Lossy or Degraded, and click Restore all links when done.",
    },
    {
      tab: "mesh",
      highlights: ["#graph", "#legend", "#traffic-panel"],
      title: "Graph · Mesh Topology & WAN Traffic",
      body:
        "Graph displays direct and relayed mesh links colored by live degradation thresholds (loss, NACKs, backlog, RTT). The docked bottom chart defaults to WAN Traffic (kbps) and can switch to Channel Delivery (%) or Recovery Time (ms).",
      tryThis:
        "Click any edge to inspect link stats and activity, or right-click a platform node to toggle Requested topics or Restart platform….",
    },
    {
      tab: "delivery",
      highlights: ["#delivery-panel"],
      title: "Delivery · Connext Reliability Under Loss",
      body:
        "Delivery tracks passive RTPS wire delivery from source WAN interface to destination WAN interface. Compare Reliable channels (High_Event, High_State — recover via retries with Avg recovery time) against Best Effort channels (High_Periodic, Low_Periodic — favor freshest state).",
      tryThis:
        "Switch between By Link and By Channel while a link is Lossy to see Reliable channels recover while Best Effort drops stale updates.",
    },
    {
      tab: "config",
      highlights: ["#gw-builder"],
      title: "Config · Six-Channel Gateway Builder",
      body:
        "Inspect and edit how local LAN topics map to the 6 WAN channels (High/Low × Event/State/Periodic), tune GwLinkThresholds, and expand the read-only reference below for resolved QoS, presence timers, and discovery settings.",
      tryThis:
        "Click Discover LAN Topics, Validate XML & QoS, Apply Live, or Export Bundle (.tar.gz). Click Finish to return to Mission.",
    },
  ];

  let activeIndex = -1;
  let highlighted = [];

  function clearHighlights() {
    for (const el of highlighted) el.classList.remove("tour-highlight");
    highlighted = [];
  }

  function applyHighlights(selectors) {
    clearHighlights();
    for (const sel of selectors || []) {
      const el = document.querySelector(sel);
      if (el) {
        el.classList.add("tour-highlight");
        highlighted.push(el);
      }
    }
  }

  function switchTab(tabName) {
    if (!tabName) return;
    const btn = document.querySelector(`#app-tabs [data-tab="${tabName}"]`);
    if (btn && btn.getAttribute("aria-selected") !== "true") {
      btn.click();
    }
  }

  function renderStep(index) {
    activeIndex = Math.max(0, Math.min(STEPS.length - 1, index));
    const step = STEPS[activeIndex];
    switchTab(step.tab);
    stepBadge.textContent = `Step ${activeIndex + 1} of ${STEPS.length}`;
    titleEl.textContent = step.title;
    bodyEl.textContent = step.body;
    tryEl.textContent = step.tryThis;
    backBtn.disabled = activeIndex === 0;
    nextBtn.textContent = activeIndex === STEPS.length - 1 ? "Finish" : "Next →";
    card.hidden = false;
    tourBtn.setAttribute("aria-expanded", "true");
    requestAnimationFrame(() => applyHighlights(step.highlights));
  }

  function markSeen() {
    try {
      localStorage.setItem(STORAGE_KEY, "1");
    } catch (_) {}
  }

  function closeTour(returnToMission = false) {
    activeIndex = -1;
    clearHighlights();
    card.hidden = true;
    tourBtn.setAttribute("aria-expanded", "false");
    markSeen();
    if (returnToMission) switchTab("mission");
  }

  tourBtn.addEventListener("click", () => {
    if (card.hidden) renderStep(0);
    else closeTour(false);
  });
  backBtn.addEventListener("click", () => {
    if (activeIndex > 0) renderStep(activeIndex - 1);
  });
  nextBtn.addEventListener("click", () => {
    if (activeIndex >= STEPS.length - 1) closeTour(true);
    else renderStep(activeIndex + 1);
  });
  skipBtn.addEventListener("click", () => closeTour(false));
  closeBtn.addEventListener("click", () => closeTour(false));

  document.addEventListener("keydown", (event) => {
    if (card.hidden) return;
    const tag = (document.activeElement?.tagName || "").toUpperCase();
    if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
    if (event.key === "Escape") {
      closeTour(false);
      tourBtn.focus();
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      if (activeIndex >= STEPS.length - 1) closeTour(true);
      else renderStep(activeIndex + 1);
    } else if (event.key === "ArrowLeft" && activeIndex > 0) {
      event.preventDefault();
      renderStep(activeIndex - 1);
    }
  });

  // Auto-open once on first visit (persisted in localStorage)
  let seen = false;
  try {
    seen = Boolean(localStorage.getItem(STORAGE_KEY));
  } catch (_) {}
  if (!seen) {
    renderStep(0);
  }
})();
