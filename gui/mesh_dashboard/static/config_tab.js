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

  const status = document.getElementById("config-status");
  const summary = document.getElementById("config-summary");
  const sections = document.getElementById("config-sections");
  const refresh = document.getElementById("config-refresh");
  let request = null;

  function element(tag, text) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = String(text);
    return node;
  }

  function render(snapshot) {
    if (typeof snapshot.available !== "boolean" || !Array.isArray(snapshot.sections)) {
      throw new Error("Invalid configuration snapshot");
    }
    for (const section of snapshot.sections) {
      if (typeof section.title !== "string" || !Array.isArray(section.columns) ||
          !section.columns.every(column => typeof column === "string") ||
          !Array.isArray(section.rows) || !section.rows.every(row =>
            Array.isArray(row) && row.length === section.columns.length &&
            row.every(value => typeof value === "string" ||
              (typeof value === "number" && Number.isFinite(value))))) {
        throw new Error("Invalid configuration table");
      }
    }
    const loaded = snapshot.loaded_at_ms ? new Date(snapshot.loaded_at_ms).toLocaleString() : "not available";
    status.dataset.error = String(!snapshot.available);
    status.textContent = snapshot.available
      ? `Configuration loaded at dashboard startup: ${loaded}. This is the supplied YAML and resolved QoS, ` +
        "not per-node runtime introspection. Refresh view re-reads this snapshot; it does not reload routers."
      : snapshot.reason || "Router configuration unavailable. Known dashboard settings are shown below.";
    sections.replaceChildren();
    summary.replaceChildren();
    const presence = snapshot.sections.find(section => section.id === "presence");
    for (const label of ["ALIVE to STALE", "Last Status to DEAD", "Last Telemetry to DEAD",
                         "Last Periodic to DEAD", "Last High_Periodic to DEAD", "Last P1_Periodic to DEAD", "STALE to DEAD",
                         "DDS endpoint liveliness lease"]) {
      const row = presence?.rows.find(value => value[0] === label);
      if (!row) continue;
      const card = element("article");
      card.append(element("h2", label), element("strong", row[1]));
      summary.append(card);
    }
    for (const section of snapshot.sections) {
      const container = element("section");
      container.className = "config-section";
      container.dataset.section = section.id;
      container.append(element("h2", section.title), element("p", section.description));
      const wrapper = element("div");
      wrapper.className = "config-table-wrap";
      const table = element("table");
      table.className = `config-table ${section.columns.length === 3 ? "simple" : "wide"}`;
      const caption = element("caption", section.title);
      caption.hidden = true;
      const head = element("thead");
      const headings = element("tr");
      for (const label of section.columns) {
        const heading = element("th", label);
        heading.scope = "col";
        headings.append(heading);
      }
      head.append(headings);
      const body = element("tbody");
      for (const values of section.rows) {
        const row = element("tr");
        for (const value of values) row.append(element("td", value));
        body.append(row);
      }
      table.append(caption, head, body);
      wrapper.append(table);
      container.append(wrapper);
      sections.append(container);
    }
  }

  function load() {
    if (request) return request;
    refresh.disabled = true;
    status.dataset.error = "false";
    status.textContent = "Loading system configuration...";
    request = fetch("/api/system_config", {cache: "no-store"})
      .then(response => {
        if (!response.ok) throw new Error(`Configuration API returned HTTP ${response.status}`);
        return response.json();
      })
      .then(render)
      .catch(error => {
        sections.replaceChildren();
        summary.replaceChildren();
        status.dataset.error = "true";
        status.textContent = `System configuration unavailable: ${error.message}. Use Refresh view to retry.`;
        console.warn("System configuration request failed", error);
      })
      .finally(() => { request = null; refresh.disabled = false; });
    return request;
  }

  const CELLS = [
    { key: "high:event", title: "High_Event", sub: "Reliable · Volatile · KEEP_ALL" },
    { key: "high:state", title: "High_State", sub: "Reliable · Transient Local · KEEP_LAST(1)" },
    { key: "high:periodic", title: "High_Periodic", sub: "Best Effort · Latest · 10 s deadline" },
    { key: "low:event", title: "Low_Event", sub: "Reliable · Volatile · KEEP_ALL" },
    { key: "low:state", title: "Low_State", sub: "Reliable · Transient Local · KEEP_LAST(1)" },
    { key: "low:periodic", title: "Low_Periodic", sub: "Best Effort · Latest" },
  ];

  const builderEl = document.getElementById("gw-builder");
  const presetEl = document.getElementById("gw-preset");
  const nodeNameEl = document.getElementById("gw-node-name");
  const lanDomainEl = document.getElementById("gw-lan-domain");
  const wanDomainEl = document.getElementById("gw-wan-domain");
  const wanBwEl = document.getElementById("gw-wan-bw");
  const wanTimeoutEl = document.getElementById("gw-wan-timeout");
  const wanHbEl = document.getElementById("gw-wan-hb");
  const teamsEl = document.getElementById("gw-teams");
  const teamsWrapEl = document.getElementById("gw-teams-wrap");
  const wanPeersEl = document.getElementById("gw-wan-peers");
  const matrixEl = document.getElementById("gw-matrix");
  const poolBox = document.getElementById("gw-topic-pool");
  const addForm = document.getElementById("gw-add-form");
  const discoverBtn = document.getElementById("gw-discover-btn");
  const discoverResults = document.getElementById("gw-discover-results");
  const validateBtn = document.getElementById("gw-validate-btn");
  const applyLiveBtn = document.getElementById("gw-apply-live-btn");
  const exportBtn = document.getElementById("gw-export-btn");
  const builderStatus = document.getElementById("gw-builder-status");
  const previewEl = document.getElementById("gw-preview");
  const launchCmdEl = document.getElementById("gw-launch-cmd");
  const envPreviewEl = document.getElementById("gw-env-preview");
  const xmlPreviewEl = document.getElementById("gw-xml-preview");

  const roleTabs = Array.from(document.querySelectorAll(".gw-role-tab"));
  const DIRECTION_LABELS = { tx: "LAN → WAN", rx: "WAN → LAN", both: "LAN ↔ WAN" };

  let activeRole = "platform";
  let systemSettings = null; // shared across Platform & C2 (set once)
  const draftsByRole = { platform: null, control: null };
  const initialPrioritiesByRole = { platform: new Map(), control: new Map() };
  let draft = null;
  let initialPriorities = initialPrioritiesByRole.platform;
  let presets = {};
  const discoveredPool = new Map(); // topic_name -> {topic_name, type_name, instance_id, branch, direction, audience}
  let draggedPayload = null;

  function setBuilderStatus(text, state = "") {
    if (!builderStatus) return;
    builderStatus.dataset.state = state;
    builderStatus.textContent = text;
  }

  function readSystemInputs() {
    systemSettings = {
      preset: presetEl.value || "custom",
      wan_domain: Number(wanDomainEl.value),
      wan_bandwidth_bps: Number(wanBwEl.value),
      wan_timeout_sec: Number(wanTimeoutEl.value),
      wan_hb_period_sec: Number(wanHbEl.value),
      wan_peers: wanPeersEl.value.split(/[\n,]+/).map(s => s.trim()).filter(Boolean),
    };
    return systemSettings;
  }

  function applySystemToDraft(target) {
    if (!target || !systemSettings) return target;
    target.preset = systemSettings.preset;
    target.wan_domain = systemSettings.wan_domain;
    target.wan_bandwidth_bps = systemSettings.wan_bandwidth_bps;
    target.wan_timeout_sec = systemSettings.wan_timeout_sec;
    target.wan_hb_period_sec = systemSettings.wan_hb_period_sec;
    target.wan_peers = [...systemSettings.wan_peers];
    return target;
  }

  function syncDraftFromInputs() {
    if (!draft) return null;
    readSystemInputs();
    applySystemToDraft(draft);
    draft.node_name = nodeNameEl.value.trim();
    draft.node_role = activeRole;
    draft.router_name = draft.router_name || "gateway";
    draft.lan_domain = Number(lanDomainEl.value);
    draft.teams = activeRole === "platform"
      ? teamsEl.value.split(",").map(s => s.trim()).filter(Boolean)
      : [];
    return draft;
  }

  const RESERVED_TOPICS = new Set(["Team", "RouterHealth", "RouterConfig"]);

  function returnToPool(binding) {
    if (!draft || !binding || RESERVED_TOPICS.has(binding.topic_name)) return;
    if (!discoveredPool.has(binding.topic_name)) {
      discoveredPool.set(binding.topic_name, {
        topic_name: binding.topic_name,
        type_name: binding.type,
        instance_id: binding.instance_id || "source",
        branch: binding.branch,
        direction: binding.direction,
        audience: binding.audience,
      });
    }
    draft.bindings = draft.bindings.filter(item => item.topic_name !== binding.topic_name);
    renderPool();
    renderMatrix();
    setBuilderStatus(`Returned '${binding.topic_name}' to the Discovered Topics Pool.`, "");
  }

  function assignTopicToCell(topicName, priority, family) {
    if (!draft || !topicName) return;
    const existing = (draft.bindings || []).find(b => b.topic_name === topicName);
    if (existing) {
      if (existing.topic_name === "Team" && (priority !== "high" || family !== "state")) {
        setBuilderStatus("Team is pinned to High_State (TRANSIENT_LOCAL).", "error");
        return;
      }
      const familyChanged = existing.family !== family;
      existing.priority = priority;
      existing.family = family;
      renderPool();
      renderMatrix();
      const targetLabel = `${priority === "high" ? "High" : "Low"}_${family[0].toUpperCase() + family.slice(1)}`;
      setBuilderStatus(
        familyChanged
          ? `Moved '${topicName}' to ${targetLabel}. Data pattern changes require Validate XML & QoS + Export Bundle.`
          : `Moved '${topicName}' to ${targetLabel}. ${activeRole === "control" ? "Click Apply Live to update C2 immediately, or Validate/Export." : "Click Validate XML & QoS or Export Bundle."}`,
        ""
      );
      return;
    }
    const pooled = discoveredPool.get(topicName);
    if (!pooled) return;
    const slug = topicName.replace(/[^a-zA-Z0-9_]/g, "_").toLowerCase();
    draft.bindings.push({
      id: slug,
      topic_name: topicName,
      type: pooled.type_name || "unknown",
      branch: pooled.branch || slug,
      instance_id: pooled.instance_id || "source",
      family,
      priority,
      direction: pooled.direction || "both",
      audience: pooled.audience || "global",
      enabled: true,
    });
    renderPool();
    renderMatrix();
    setBuilderStatus(`Assigned '${topicName}' to ${priority === "high" ? "High" : "Low"}_${family[0].toUpperCase() + family.slice(1)}. Click Validate or Apply Live.`, "ok");
  }

  function renderPool() {
    if (!discoverResults) return;
    discoverResults.replaceChildren();
    const assigned = new Set((draft?.bindings || []).map(b => b.topic_name));
    const available = Array.from(discoveredPool.values())
      .filter(t => !assigned.has(t.topic_name))
      .sort((a, b) => a.topic_name.localeCompare(b.topic_name));
    if (!available.length) {
      const msg = element("span", discoveredPool.size
        ? "All discovered LAN topics are assigned in the matrix below. Click × on any card or drag it here to unassign."
        : "No unassigned LAN topics discovered yet. Click Discover LAN Topics to scan.");
      msg.style.cssText = "font-size:12px;color:#94a3b8;";
      discoverResults.append(msg);
      return;
    }
    for (const t of available) {
      const chip = element("div");
      chip.className = "gw-pool-chip";
      chip.draggable = true;
      chip.title = `Drag '${t.topic_name}' into any High/Low matrix cell (key: ${t.instance_id || "source"})`;
      chip.append(element("strong", t.topic_name), element("code", t.type_name || ""));
      chip.addEventListener("dragstart", ev => {
        draggedPayload = { source: "pool", topic_name: t.topic_name };
        ev.dataTransfer.setData("text/plain", t.topic_name);
        ev.dataTransfer.effectAllowed = "move";
      });
      chip.addEventListener("dragend", () => { draggedPayload = null; });
      discoverResults.append(chip);
    }
  }

  if (poolBox) {
    poolBox.addEventListener("dragover", ev => {
      if (draggedPayload?.source === "matrix") {
        ev.preventDefault();
        ev.dataTransfer.dropEffect = "move";
        poolBox.classList.add("drag-over");
      }
    });
    poolBox.addEventListener("dragleave", () => poolBox.classList.remove("drag-over"));
    poolBox.addEventListener("drop", ev => {
      ev.preventDefault();
      poolBox.classList.remove("drag-over");
      if (draggedPayload?.source === "matrix") {
        const b = (draft?.bindings || []).find(item => item.topic_name === draggedPayload.topic_name);
        if (b) returnToPool(b);
      }
      draggedPayload = null;
    });
  }

  function renderMatrix() {
    if (!matrixEl || !draft) return;
    matrixEl.replaceChildren();
    for (const cell of CELLS) {
      const [cellPriority, cellFamily] = cell.key.split(":");
      const box = element("div");
      box.className = "gw-cell";
      box.dataset.cell = cell.key;
      box.addEventListener("dragover", ev => {
        ev.preventDefault();
        ev.dataTransfer.dropEffect = "move";
        box.classList.add("drag-over");
      });
      box.addEventListener("dragleave", () => box.classList.remove("drag-over"));
      box.addEventListener("drop", ev => {
        ev.preventDefault();
        box.classList.remove("drag-over");
        const topicName = draggedPayload?.topic_name || ev.dataTransfer.getData("text/plain");
        draggedPayload = null;
        if (topicName) assignTopicToCell(topicName, cellPriority, cellFamily);
      });

      const head = element("div");
      head.className = "gw-cell-head";
      head.append(element("strong", cell.title), element("span", cell.sub));
      box.append(head);
      const matches = (draft.bindings || []).filter(b => `${b.priority}:${b.family}` === cell.key);
      if (!matches.length) {
        const empty = element("span", "Drop a topic here");
        empty.style.cssText = "font-size:11px;color:#6d788a;";
        box.append(empty);
      }
      for (const b of matches) {
        const chip = element("div");
        chip.className = "gw-chip";
        const reserved = b.topic_name === "Team" || b.topic_name === "RouterHealth" || b.topic_name === "RouterConfig";
        chip.draggable = !reserved;
        if (!reserved) {
          chip.addEventListener("dragstart", ev => {
            draggedPayload = { source: "matrix", topic_name: b.topic_name };
            ev.dataTransfer.setData("text/plain", b.topic_name);
            ev.dataTransfer.effectAllowed = "move";
          });
          chip.addEventListener("dragend", () => { draggedPayload = null; });
        }

        if (!reserved) {
          const closeBtn = element("button", "×");
          closeBtn.type = "button";
          closeBtn.className = "gw-chip-close";
          closeBtn.title = `Return '${b.topic_name}' to pool`;
          closeBtn.setAttribute("aria-label", `Return ${b.topic_name} to pool`);
          closeBtn.addEventListener("click", () => returnToPool(b));
          chip.append(closeBtn);
        }

        const top = element("div");
        top.className = "gw-chip-top";
        top.append(element("strong", b.topic_name), element("span", b.type));
        const meta = element("div");
        meta.className = "gw-chip-meta";
        for (const [label, cls] of [[DIRECTION_LABELS[b.direction] || b.direction, "dir"], [b.audience, "aud"], [`key:${b.instance_id}`, "key"]]) {
          const badge = element("span", label);
          badge.className = `gw-badge ${cls}`;
          meta.append(badge);
        }
        chip.append(top, meta);
        box.append(chip);
      }
      matrixEl.append(box);
    }
  }

  async function applyAllLive() {
    const payload = syncDraftFromInputs();
    if (!payload || !applyLiveBtn) return;
    applyLiveBtn.disabled = true;
    const targetNode = payload.node_name || "Control_20";
    const applied = [];
    const errors = [];
    let lastRev = null;
    try {
      const reserved = new Set(["Team", "RouterHealth", "RouterConfig"]);
      for (const b of payload.bindings || []) {
        if (reserved.has(b.topic_name)) continue;
        if (initialPriorities.get(b.topic_name) === b.priority) continue;
        const patternTitle = b.pattern
          ? b.pattern.charAt(0).toUpperCase() + b.pattern.slice(1).toLowerCase()
          : "Periodic";
        const prioTitle = b.priority === "high" ? "High" : "Low";
        const wanChannel = `${prioTitle}_${patternTitle}`;
        const resp = await fetch("/api/gateway_config/live_control", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            operation: "set_publications",
            target_node: targetNode,
            replace_all: false,
            publications: [{
              topic_name: b.topic_name,
              enabled: true,
              wan_channel: wanChannel,
              min_separation_ms: -1,
            }],
          }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.accepted) {
          errors.push(`${b.topic_name}: ${data.error || data.message || resp.status}`);
        } else {
          initialPriorities.set(b.topic_name, b.priority);
          applied.push(`${b.topic_name}→${b.priority}`);
          lastRev = data.state_revision;
        }
      }
      if (!applied.length && !errors.length) {
        setBuilderStatus("No live priority changes to apply. Drag a topic between High and Low first.", "");
      } else if (errors.length) {
        setBuilderStatus(`Applied [${applied.join(", ")}] with errors: ${errors.join(" | ")}`, "error");
      } else {
        setBuilderStatus(
          `Applied live on ${targetNode} (rev ${lastRev}): ${applied.join(", ")}`,
          "ok"
        );
      }
    } catch (err) {
      setBuilderStatus(`Live apply failed: ${err.message}`, "error");
    } finally {
      applyLiveBtn.disabled = false;
    }
  }

  if (applyLiveBtn) {
    applyLiveBtn.addEventListener("click", applyAllLive);
  }

  function populateBuilder(data, role = activeRole) {
    activeRole = role;
    if (!systemSettings) {
      systemSettings = {
        preset: data.preset || "custom",
        wan_domain: data.wan_domain ?? 200,
        wan_bandwidth_bps: data.wan_bandwidth_bps ?? 2000000,
        wan_timeout_sec: data.wan_timeout_sec ?? 300,
        wan_hb_period_sec: data.wan_hb_period_sec ?? 1,
        wan_peers: [...(data.wan_peers || [])],
      };
    } else {
      applySystemToDraft(data);
    }
    draft = data;
    draftsByRole[role] = data;
    if (!initialPrioritiesByRole[role].size) {
      initialPrioritiesByRole[role] = new Map((data.bindings || []).map(b => [b.topic_name, b.priority]));
    }
    initialPriorities = initialPrioritiesByRole[role];
    presets = data.presets || presets || {};
    for (const tab of roleTabs) {
      tab.setAttribute("aria-selected", String(tab.dataset.role === role));
    }
    if (!presetEl.childElementCount) {
      for (const [key, spec] of Object.entries(presets)) {
        const opt = element("option", spec.label || key);
        opt.value = key;
        presetEl.append(opt);
      }
      const customOpt = element("option", "Custom");
      customOpt.value = "custom";
      presetEl.append(customOpt);
    }
    presetEl.value = systemSettings.preset || "custom";
    wanDomainEl.value = systemSettings.wan_domain;
    wanBwEl.value = systemSettings.wan_bandwidth_bps;
    wanTimeoutEl.value = systemSettings.wan_timeout_sec;
    wanHbEl.value = systemSettings.wan_hb_period_sec;
    wanPeersEl.value = (systemSettings.wan_peers || []).join(", ");

    nodeNameEl.value = data.node_name || "";
    lanDomainEl.value = data.lan_domain ?? (role === "control" ? 20 : 30);
    if (teamsWrapEl) teamsWrapEl.hidden = role !== "platform";
    teamsEl.value = role === "platform" ? (data.teams || []).join(", ") : "";

    if (applyLiveBtn) {
      const isLocalC2 = role === "control";
      applyLiveBtn.disabled = !isLocalC2;
      applyLiveBtn.title = isLocalC2
        ? "Apply High/Low priority changes live to the local C2 gateway via Connext Request-Reply"
        : "Apply Live targets the local C2 gateway; switch to C2 tab or Export Bundle for platforms";
    }

    renderPool();
    renderMatrix();
    const roleLabel = role === "control" ? "C2 (Control) Gateway" : "Platform Gateway";
    setBuilderStatus(
      `Editing ${roleLabel} (${(data.bindings || []).length} topic bindings). System/WAN settings above apply to both roles.`,
      ""
    );
  }

  async function switchRole(role, forceReload = false) {
    if (draft) syncDraftFromInputs();
    activeRole = role;
    for (const tab of roleTabs) {
      tab.setAttribute("aria-selected", String(tab.dataset.role === role));
    }
    if (!forceReload && draftsByRole[role]) {
      populateBuilder(draftsByRole[role], role);
      return;
    }
    await loadDraft(role);
  }

  for (const tab of roleTabs) {
    tab.addEventListener("click", () => switchRole(tab.dataset.role));
  }

  async function refreshDiscoveredPool(announce = false) {
    if (!discoverBtn) return;
    discoverBtn.disabled = true;
    if (announce) setBuilderStatus("Discovering live DDS topics on LAN…");
    try {
      const resp = await fetch("/api/gateway_config/discover", { cache: "no-store" });
      const data = await resp.json();
      const topics = data.topics || [];
      for (const t of topics) {
        discoveredPool.set(t.topic_name, {
          topic_name: t.topic_name,
          type_name: t.type_name,
          instance_id: t.instance_id || "source",
        });
      }
      renderPool();
      if (announce) {
        setBuilderStatus(`Discovered ${topics.length} live LAN topic(s). Drag any topic from the pool into a High/Low cell.`, "ok");
      }
    } catch (err) {
      if (announce) setBuilderStatus(`LAN discovery failed: ${err.message}`, "error");
    } finally {
      discoverBtn.disabled = false;
    }
  }

  async function loadDraft(role = activeRole) {
    if (!builderEl) return;
    try {
      const resp = await fetch(`/api/gateway_config/draft?role=${encodeURIComponent(role)}`, { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      initialPrioritiesByRole[role] = new Map();
      populateBuilder(await resp.json(), role);
      refreshDiscoveredPool(false);
    } catch (err) {
      setBuilderStatus(`Gateway builder draft unavailable: ${err.message}`, "error");
    }
  }

  if (presetEl) {
    presetEl.addEventListener("change", () => {
      const spec = presets[presetEl.value];
      if (!spec) return;
      wanBwEl.value = spec.wan_bandwidth_bps;
      wanTimeoutEl.value = spec.wan_timeout_sec;
      wanHbEl.value = spec.wan_hb_period_sec;
      syncDraftFromInputs();
      setBuilderStatus(`Applied preset "${spec.label}": ${spec.description}`, "");
    });
  }

  if (addForm) {
    addForm.addEventListener("submit", event => {
      event.preventDefault();
      if (!draft) return;
      const topic = document.getElementById("gw-add-topic").value.trim();
      const type = document.getElementById("gw-add-type").value.trim();
      const key = document.getElementById("gw-add-key").value.trim();
      const family = document.getElementById("gw-add-family").value;
      const priority = document.getElementById("gw-add-priority").value;
      const direction = document.getElementById("gw-add-direction").value;
      const audience = document.getElementById("gw-add-audience").value;
      if (!topic || !type || !key) return;
      if (draft.bindings.some(b => b.topic_name === topic)) {
        setBuilderStatus(`Topic '${topic}' is already in the matrix.`, "error");
        return;
      }
      const slug = topic.replace(/[^a-zA-Z0-9_]/g, "_").toLowerCase();
      draft.bindings.push({
        id: slug,
        topic_name: topic,
        type,
        branch: slug,
        instance_id: key,
        family,
        priority,
        direction,
        audience,
        enabled: true,
      });
      renderPool();
      renderMatrix();
      addForm.reset();
      setBuilderStatus(`Added '${topic}' to ${priority}_${family}. Click Validate XML & QoS to verify.`, "");
    });
  }

  if (discoverBtn) {
    discoverBtn.addEventListener("click", () => refreshDiscoveredPool(true));
  }

  if (validateBtn) {
    validateBtn.addEventListener("click", async () => {
      const payload = syncDraftFromInputs();
      if (!payload) return;
      validateBtn.disabled = true;
      setBuilderStatus("Validating gateway XML and QosProvider profiles…");
      try {
        const resp = await fetch("/api/gateway_config/validate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const result = await resp.json();
        if (!result.valid) {
          previewEl.hidden = true;
          setBuilderStatus(`Validation failed: ${(result.errors || []).join(" | ")}`, "error");
          return;
        }
        setBuilderStatus(`Valid! Passed gateway XML and QosProvider validation.`, "ok");
        launchCmdEl.textContent = `Launch command: ${result.launch_command}`;
        envPreviewEl.textContent = result.env_preview;
        xmlPreviewEl.textContent = result.xml_preview;
        previewEl.hidden = false;
        previewEl.open = true;
      } catch (err) {
        setBuilderStatus(`Validation request failed: ${err.message}`, "error");
      } finally {
        validateBtn.disabled = false;
      }
    });
  }

  if (exportBtn) {
    exportBtn.addEventListener("click", async () => {
      const payload = syncDraftFromInputs();
      if (!payload) return;
      exportBtn.disabled = true;
      setBuilderStatus("Validating and packaging runnable .tar.gz bundle…");
      try {
        const resp = await fetch("/api/gateway_config/export", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({ error: `HTTP ${resp.status}` }));
          setBuilderStatus(`Export failed: ${err.error || resp.status}`, "error");
          return;
        }
        const blob = await resp.blob();
        const cd = resp.headers.get("Content-Disposition") || "";
        const match = cd.match(/filename="([^"]+)"/);
        const filename = match ? match[1] : "gateway-bundle.tar.gz";
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = filename;
        document.body.append(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
        setBuilderStatus(`Exported runnable bundle: ${filename}`, "ok");
      } catch (err) {
        setBuilderStatus(`Export failed: ${err.message}`, "error");
      } finally {
        exportBtn.disabled = false;
      }
    });
  }

  const thrFields = {
    low_loss_pct: document.getElementById("gw-thr-low-loss"),
    low_nacks_per_interval: document.getElementById("gw-thr-low-nacks"),
    low_uncommitted: document.getElementById("gw-thr-low-uncomm"),
    low_rtt_ms: document.getElementById("gw-thr-low-rtt"),
    medium_loss_pct: document.getElementById("gw-thr-med-loss"),
    medium_nacks_per_interval: document.getElementById("gw-thr-med-nacks"),
    medium_uncommitted: document.getElementById("gw-thr-med-uncomm"),
    medium_rtt_ms: document.getElementById("gw-thr-med-rtt"),
  };
  const saveThresholdsBtn = document.getElementById("gw-save-thresholds-btn");

  function fillThresholds(data) {
    if (!data || typeof data !== "object") return;
    for (const [key, input] of Object.entries(thrFields)) {
      if (input && data[key] != null) input.value = data[key];
    }
  }

  async function loadThresholds() {
    try {
      const resp = await fetch("/api/link_thresholds", { cache: "no-store" });
      if (resp.ok) fillThresholds(await resp.json());
    } catch (_err) {
      // keep defaults
    }
  }

  window.addEventListener("act-dashboard-message", ({ detail: msg }) => {
    if (msg && msg.type === "link_thresholds" && msg.data) fillThresholds(msg.data);
  });

  if (saveThresholdsBtn) {
    saveThresholdsBtn.addEventListener("click", async () => {
      saveThresholdsBtn.disabled = true;
      const body = {};
      for (const [key, input] of Object.entries(thrFields)) {
        if (input) body[key] = Number(input.value);
      }
      try {
        const resp = await fetch("/api/link_thresholds", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const data = await resp.json();
        if (!resp.ok) {
          setBuilderStatus(`Threshold update rejected: ${data.error || resp.status}`, "error");
          return;
        }
        fillThresholds(data);
        setBuilderStatus(
          `Published GwLinkThresholds rev ${data.revision}: Yellow (${data.low_loss_pct}% / ${data.low_nacks_per_interval} NACK / ${data.low_rtt_ms}ms), Orange (${data.medium_loss_pct}% / ${data.medium_nacks_per_interval} NACK / ${data.medium_rtt_ms}ms).`,
          "ok"
        );
      } catch (err) {
        setBuilderStatus(`Failed to publish thresholds: ${err.message}`, "error");
      } finally {
        saveThresholdsBtn.disabled = false;
      }
    });
  }

  window.addEventListener("act-workspace-change", event => {
    if (event.detail.name === "config") {
      load();
      loadThresholds();
      if (!draft) loadDraft();
    }
  });
  refresh.addEventListener("click", () => {
    load();
    loadThresholds();
    loadDraft();
  });
})();
