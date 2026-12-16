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

  const tabs = [...document.querySelectorAll("#app-tabs [data-tab]")];
  const deliveryTable = document.getElementById("delivery-table");
  const deliveryBody = deliveryTable.querySelector("tbody");
  const deliveryEmpty = document.getElementById("delivery-empty");
  const deliveryWindow = document.getElementById("delivery-window");
  const deliveryModeLinkBtn = document.getElementById("delivery-mode-link");
  const deliveryModeChannelBtn = document.getElementById("delivery-mode-channel");
  const deliveryLinkPicker = document.getElementById("delivery-link-picker");
  const deliveryLinkSelect = document.getElementById("delivery-select-link");
  const deliverySwapBtn = document.getElementById("delivery-swap-link");
  const deliveryChannelPicker = document.getElementById("delivery-channel-picker");
  const deliveryChannelSelect = document.getElementById("delivery-select-channel");
  const deliveryShowIdle = document.getElementById("delivery-show-idle");
  const deliveryMissionFilter = document.getElementById("delivery-mission-filter");
  const deliveryMissionFilterLabel = document.getElementById("delivery-mission-filter-label");
  const deliveryImpairmentPill = document.getElementById("delivery-impairment-pill");
  const deliveryChartCanvas = document.getElementById("delivery-chart-canvas");
  const deliveryChartTitle = document.getElementById("delivery-chart-title");
  const deliveryChartLegend = document.getElementById("delivery-chart-legend");
  const deliveryColPrimary = document.getElementById("delivery-col-primary");
  let deliveryViewMode = "link"; // "link" | "channel"
  let latestImpairments = [];
  const deliveryVersions = new Map();
  // Rolling 2-minute delivery history: key -> Array<{t: ms, pct: number}>
  const deliveryHistory = new Map();
  // Rolling 2-minute per-link EMANE RF state: "src -> dst" -> Array<{t, survivalPct, lossPct, latencyMs, unicastBps}>
  const emaneHistory = new Map();
  const DELIVERY_HISTORY_MS = 120_000;
  const CHANNEL_META = [
    { name: "High_Event",    reliability: "reliable",    badge: "Reliable · High",    color: "#34d399" },
    { name: "High_State",    reliability: "reliable",    badge: "Reliable · High",    color: "#38bdf8" },
    { name: "High_Periodic", reliability: "best_effort", badge: "Best Effort · High", color: "#2dd4bf" },
    { name: "Low_Event",     reliability: "reliable",    badge: "Reliable · Low",     color: "#fbbf24" },
    { name: "Low_State",     reliability: "reliable",    badge: "Reliable · Low",     color: "#a78bfa" },
    { name: "Low_Periodic",  reliability: "best_effort", badge: "Best Effort · Low",  color: "#fb7185" },
  ];
  const CHANNEL_META_BY_NAME = new Map(CHANNEL_META.map((c, idx) => [c.name, { ...c, order: idx }]));
  const LINK_PALETTE = ["#34d399", "#38bdf8", "#fbbf24", "#fb7185", "#a78bfa", "#2dd4bf", "#f97316", "#c084fc"];
  let latestSnapshot = { rows: [], node_modes: {}, window_ms: 30_000 };
  const deliveryUrl = `${location.protocol}//${location.host}/api/delivery_stats`;
  const websocketUrl = `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/ws`;
  const DELIVERY_REFRESH_MS = 1000;
  const experimentState = document.getElementById("experiment-state");
  const experimentSource = document.getElementById("experiment-source");
  const experimentDestination = document.getElementById("experiment-destination");
  const experimentDirection = document.getElementById("experiment-direction");
  const experimentKind = document.getElementById("experiment-kind");
  const experimentPathloss = document.getElementById("experiment-pathloss");
  const experimentLatency = document.getElementById("experiment-latency");
  const experimentJitter = document.getElementById("experiment-jitter");
  const experimentUnicast = document.getElementById("experiment-unicast");
  const experimentBroadcast = document.getElementById("experiment-broadcast");
  const experimentLoss = document.getElementById("experiment-loss");
  const experimentDuplicate = document.getElementById("experiment-duplicate");
  const experimentApply = document.getElementById("experiment-apply");
  const experimentReset = document.getElementById("experiment-reset");
  const experimentCurrentPath = document.getElementById("experiment-current-path");
  const experimentCurrentPathloss = document.getElementById("experiment-current-pathloss");
  const experimentCurrentUpdated = document.getElementById("experiment-current-updated");
  const experimentCurrentNetwork = document.getElementById("experiment-current-network");
  const emaneWidget = document.getElementById("emane-widget");
  const emaneWidgetPill = document.getElementById("emane-widget-pill");
  const emaneWidgetQuickReset = document.getElementById("emane-widget-quick-reset");
  const emaneWidgetPopover = document.getElementById("emane-widget-popover");
  const emaneWidgetClose = document.getElementById("emane-widget-close");
  const emaneWidgetResetAll = document.getElementById("emane-widget-reset-all");
  const emaneWidgetActiveList = document.getElementById("emane-widget-active-list");
  const emaneWidgetSrc = document.getElementById("emane-widget-src");
  const emaneWidgetDst = document.getElementById("emane-widget-dst");
  const emaneWidgetDir = document.getElementById("emane-widget-dir");
  const emaneWidgetLoss = document.getElementById("emane-widget-loss");
  const emaneWidgetLatency = document.getElementById("emane-widget-latency");
  const emaneWidgetKbps = document.getElementById("emane-widget-kbps");
  const emaneWidgetApply = document.getElementById("emane-widget-apply");
  const emaneWidgetStatus = document.getElementById("emane-widget-status");
  let emaneControllerAvailable = false;
  const controllerUrl = `${location.protocol}//${location.host}/api/emane_controller`;
  const configurationUrl = `${location.protocol}//${location.host}/api/emane_configuration`;
  const configurationStatus = document.getElementById("experiment-config-status");
  const configurationValues = document.getElementById("experiment-config-values");
  const configurationDetails = document.getElementById("experiment-config-details");
  const configurationParameters = document.getElementById("experiment-config-parameters");
  let configurationRequestVersion = 0;
  const EXPERIMENT_REFRESH_MS = 2000;
  let experimentRequestVersion = 0;
  let writing = false;
  let selectedPath = "";
  let draft = false;
  let previousConditions = null;
  const networkFocus = document.getElementById("network-focus");
  const changes = [];
  new ResizeObserver(() => {
    document.body.style.setProperty("--workspace-top", `${52 + emaneWidget.offsetHeight}px`);
  }).observe(emaneWidget);
  let missionContext = { selected: [], platforms: [], team: null };
  let missionSelectionKey = "";
  const teamNames = { TEAM_A: "Alpha", TEAM_B: "Bravo", TEAM_C: "Reserve", "": "Unassigned" };
  const experimentMissionLabel = document.createElement("span");
  experimentMissionLabel.className = "mission-instructions";
  experimentSource.parentElement.parentElement.appendChild(experimentMissionLabel);
  window.addEventListener("act-mission-state", (event) => {
    missionContext = event.detail;
    const label = missionContext.selected.length
      ? `Mission selection: ${teamNames[missionContext.team] || "Boats"} · ${missionContext.selected.join(", ")}`
      : "";
    experimentMissionLabel.textContent = label;
    const key = `${missionContext.team}|${[...missionContext.selected].sort().join(",")}`;
    if (key !== missionSelectionKey) {
      missionSelectionKey = key;
      deliveryMissionFilter.checked = missionContext.selected.length > 0;
      deliveryMissionFilterLabel.hidden = !missionContext.selected.length;
      if (missionContext.selected.length && document.body.dataset.activeTab === "mission") {
        selectPath(missionContext.selected[0], "Control_20");
      }
      renderDelivery(latestSnapshot);
    }
  });

  function linkKey(source, recipient) {
    return `${source || "Unknown"} -> ${recipient || "Unknown"}`;
  }

  function rebuildLinkOptions(rows) {
    const previous = selectedPath || deliveryLinkSelect.value;
    const links = new Set();
    if (selectedPath && (!deliveryMissionFilter.checked ||
        selectedPath.split(" -> ").some(node => missionContext.selected.includes(node)))) {
      links.add(selectedPath);
    }
    for (const row of rows) {
      if (row.source && row.recipient) links.add(linkKey(row.source, row.recipient));
    }
    const sorted = [...links].sort((a, b) => {
      const aCtrl = a.startsWith("Control_20 -> ") ? 0 : a.endsWith(" -> Control_20") ? 1 : 2;
      const bCtrl = b.startsWith("Control_20 -> ") ? 0 : b.endsWith(" -> Control_20") ? 1 : 2;
      return aCtrl - bCtrl || a.localeCompare(b);
    });
    const currentOpts = [...deliveryLinkSelect.options].map((o) => o.value);
    if (JSON.stringify(currentOpts) !== JSON.stringify(sorted)) {
      deliveryLinkSelect.replaceChildren(...sorted.map((lk) => {
        const opt = document.createElement("option");
        opt.value = lk;
        opt.textContent = lk.replace(" -> ", " → ");
        return opt;
      }));
    }
    if (previous && sorted.includes(previous)) {
      deliveryLinkSelect.value = previous;
    } else if (sorted.length) {
      deliveryLinkSelect.value = sorted[0];
    }
  }

  function recordDeliveryHistory(rows, nowMs) {
    const cutoff = nowMs - DELIVERY_HISTORY_MS;
    for (const row of rows) {
      if (!row.source || !row.recipient || !row.topic) continue;
      if (row.coverage_complete === false || !row.percentage_ready || !Number.isFinite(row.delivery_percentage)) continue;
      const key = `${row.topic}|${row.source}|${row.recipient}`;
      let series = deliveryHistory.get(key);
      if (!series) { series = []; deliveryHistory.set(key, series); }
      const last = series[series.length - 1];
      if (!last || nowMs - last.t >= 800) {
        series.push({ t: nowMs, pct: Math.max(0, Math.min(100, row.delivery_percentage)) });
      } else {
        last.pct = Math.max(0, Math.min(100, row.delivery_percentage));
      }
      while (series.length && series[0].t < cutoff) series.shift();
    }
  }

  function renderImpairmentPill(selectedLink) {
    if (!emaneControllerAvailable || deliveryViewMode !== "link" || !selectedLink) {
      deliveryImpairmentPill.hidden = true;
      return;
    }
    const summary = previousConditions?.get(selectedLink);
    deliveryImpairmentPill.hidden = !summary;
    if (summary) deliveryImpairmentPill.textContent = `EMANE: ${summary}`;
  }

  function recordEmaneHistory(rows, nowMs) {
    if (!emaneControllerAvailable) return;
    const cutoff = nowMs - DELIVERY_HISTORY_MS;
    const links = new Set();
    for (const row of rows) {
      if (row.source && row.recipient) links.add(linkKey(row.source, row.recipient));
    }
    for (const imp of latestImpairments) {
      if (imp.source && imp.destination) links.add(linkKey(imp.source, imp.destination));
    }
    for (const lk of links) {
      const [src, dst] = lk.split(" -> ");
      const match = latestImpairments.find(imp => imp.kind === "commeffect" && imp.source === src && imp.destination === dst);
      let lossPct = 0;
      let latencyMs = 0;
      let unicastBps = 0;
      if (match && match.kind === "commeffect") {
        lossPct = Math.max(0, Math.min(100, Number(match.loss_percent) || 0));
        latencyMs = Math.max(0, Number(match.latency_ms) || 0);
        unicastBps = Math.max(0, Number(match.unicast_bps) || 0);
      }
      const survivalPct = Math.max(0, Math.min(100, 100 - lossPct));
      let series = emaneHistory.get(lk);
      if (!series) { series = []; emaneHistory.set(lk, series); }
      const last = series[series.length - 1];
      const changed = !last || last.lossPct !== lossPct || last.latencyMs !== latencyMs || last.unicastBps !== unicastBps;
      if (changed || nowMs - last.t >= 800) {
        series.push({ t: nowMs, survivalPct, lossPct, latencyMs, unicastBps });
      }
      while (series.length > 1 && series[1].t < cutoff) series.shift();
    }
  }

  function renderDeliveryChart(seriesList, titleText, nowMs, emanePoints) {
    const markers = changes.filter(change => emanePoints && change.path === deliveryLinkSelect.value &&
      nowMs - change.t <= DELIVERY_HISTORY_MS);
    const lastChange = markers[0];
    if (lastChange) titleText += ` · ${lastChange.action} ${new Date(lastChange.t).toLocaleTimeString()}`;
    deliveryChartTitle.textContent = titleText;
    deliveryChartLegend.replaceChildren();
    for (const s of seriesList) {
      const item = document.createElement("span");
      item.className = "delivery-legend-item";
      const dot = document.createElement("span");
      dot.className = "delivery-legend-dot";
      dot.style.background = s.color;
      const latest = s.points.length ? `${s.points[s.points.length - 1].pct.toFixed(0)}%` : "—";
      const before = lastChange && s.points.findLast(pt => pt.t < lastChange.t);
      const compare = before && s.points.at(-1).t > lastChange.t ? `${before.pct.toFixed(0)}% → ` : "";
      item.append(dot, document.createTextNode(`${s.label} (${compare}${latest})`));
      deliveryChartLegend.appendChild(item);
    }
    const hasEmaneLoss = Array.isArray(emanePoints) && emanePoints.some((pt) => pt.lossPct > 0);
    const hasEmaneOther = Array.isArray(emanePoints) && emanePoints.some((pt) => pt.latencyMs > 0 || pt.unicastBps > 0);
    if (hasEmaneLoss || hasEmaneOther) {
      const latestEmane = emanePoints[emanePoints.length - 1];
      const item = document.createElement("span");
      item.className = "delivery-legend-item";
      const swatch = document.createElement("span");
      swatch.style.cssText = "display:inline-block;width:14px;height:0;border-top:2px dashed #f87171;";
      const desc = `Configured: 100% − loss (${latestEmane.survivalPct}%)`;
      item.append(swatch, document.createTextNode(desc));
      deliveryChartLegend.appendChild(item);
    }

    const dpr = window.devicePixelRatio || 1;
    const rect = deliveryChartCanvas.getBoundingClientRect();
    const width = Math.max(300, Math.round(rect.width || 600));
    const height = Math.max(150, Math.round(rect.height || 180));
    if (deliveryChartCanvas.width !== Math.round(width * dpr) || deliveryChartCanvas.height !== Math.round(height * dpr)) {
      deliveryChartCanvas.width = Math.round(width * dpr);
      deliveryChartCanvas.height = Math.round(height * dpr);
    }
    const ctx = deliveryChartCanvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const pad = { left: 40, right: 12, top: 12, bottom: 24 };
    const plotW = Math.max(10, width - pad.left - pad.right);
    const plotH = Math.max(10, height - pad.top - pad.bottom);
    const tEnd = nowMs;
    const tStart = nowMs - DELIVERY_HISTORY_MS;
    for (const change of markers) {
      const x = pad.left + (change.t - tStart) / DELIVERY_HISTORY_MS * plotW;
      ctx.fillStyle = change.action === "Restored" ? "#75c991" : "#e0b84d";
      ctx.fillRect(x - 1, pad.top, 2, plotH);
    }

    // Draw EMANE RF loss band (shaded from 100% down to survivalPct) behind grid & channel lines
    if (Array.isArray(emanePoints) && emanePoints.length && (hasEmaneLoss || hasEmaneOther)) {
      for (let i = 0; i < emanePoints.length; i++) {
        const pt = emanePoints[i];
        const nextT = i + 1 < emanePoints.length ? emanePoints[i + 1].t : tEnd;
        const segStart = Math.max(tStart, pt.t);
        const segEnd = Math.min(tEnd, nextT);
        if (segEnd <= segStart) continue;
        const x0 = pad.left + ((segStart - tStart) / DELIVERY_HISTORY_MS) * plotW;
        const x1 = pad.left + ((segEnd - tStart) / DELIVERY_HISTORY_MS) * plotW;
        if (pt.lossPct > 0) {
          const yBottom = pad.top + plotH * (1 - pt.survivalPct / 100);
          ctx.fillStyle = "rgba(230, 85, 58, 0.16)";
          ctx.fillRect(x0, pad.top, Math.max(1, x1 - x0), Math.max(0, yBottom - pad.top));
        } else if (pt.unicastBps > 0 || pt.latencyMs > 0) {
          ctx.fillStyle = "rgba(224, 184, 77, 0.08)";
          ctx.fillRect(x0, pad.top, Math.max(1, x1 - x0), plotH);
        }
      }
    }

    // Gridlines at 0, 25, 50, 75, 100%
    ctx.font = "11px system-ui, -apple-system, sans-serif";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (const pct of [0, 25, 50, 75, 100]) {
      const y = pad.top + plotH * (1 - pct / 100);
      ctx.strokeStyle = pct === 100 || pct === 0 ? "#364152" : "#262f3d";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(pad.left + plotW, y);
      ctx.stroke();
      ctx.fillStyle = "#8a94a6";
      ctx.fillText(`${pct}%`, pad.left - 6, y);
    }

    // Time axis labels
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.fillStyle = "#8a94a6";
    for (const [frac, label] of [[0, "-2m"], [0.5, "-1m"], [1, "Now"]]) {
      ctx.fillText(label, pad.left + plotW * frac, pad.top + plotH + 6);
    }

    // Draw dashed EMANE RF survival step-line
    if (hasEmaneLoss) {
      ctx.save();
      ctx.strokeStyle = "#f87171";
      ctx.lineWidth = 1.5;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      let started = false;
      let prevY = null;
      for (let i = 0; i < emanePoints.length; i++) {
        const pt = emanePoints[i];
        const clampedT = Math.max(tStart, pt.t);
        const x = pad.left + ((clampedT - tStart) / DELIVERY_HISTORY_MS) * plotW;
        const y = pad.top + plotH * (1 - pt.survivalPct / 100);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, prevY);
          ctx.lineTo(x, y);
        }
        prevY = y;
      }
      if (started && prevY !== null) {
        ctx.lineTo(pad.left + plotW, prevY);
      }
      ctx.stroke();
      ctx.restore();
    }

    const activeSeries = seriesList.filter((s) => s.points.length > 0);
    if (!activeSeries.length) {
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = "#7b8698";
      ctx.fillText("Waiting for settled samples…", pad.left + plotW / 2, pad.top + plotH / 2);
      return;
    }

    for (const s of activeSeries) {
      ctx.strokeStyle = s.color;
      ctx.lineWidth = s.width || 2;
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.beginPath();
      let started = false;
      for (const pt of s.points) {
        if (pt.t < tStart) continue;
        const x = pad.left + ((pt.t - tStart) / DELIVERY_HISTORY_MS) * plotW;
        const y = pad.top + plotH * (1 - pt.pct / 100);
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
      const last = s.points[s.points.length - 1];
      if (last && last.t >= tStart) {
        const lx = pad.left + ((last.t - tStart) / DELIVERY_HISTORY_MS) * plotW;
        const ly = pad.top + plotH * (1 - last.pct / 100);
        ctx.fillStyle = s.color;
        ctx.beginPath();
        ctx.arc(lx, ly, 3, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }

  function makeRateCell(row) {
    const td = document.createElement("td");
    const wrap = document.createElement("div");
    wrap.className = "delivery-bar-cell";
    const rate = document.createElement("span");
    if (!row) {
      rate.className = "delivery-rate muted";
      rate.textContent = "Idle";
      wrap.appendChild(rate);
      td.appendChild(wrap);
      return td;
    }
    if (row.coverage_complete === false) {
      rate.className = "delivery-rate muted";
      rate.textContent = "Unknown";
      wrap.appendChild(rate);
      td.appendChild(wrap);
      return td;
    }
    if (!row.percentage_ready || !Number.isFinite(row.delivery_percentage)) {
      rate.className = "delivery-rate muted";
      rate.textContent = "Settling…";
      wrap.appendChild(rate);
      td.appendChild(wrap);
      return td;
    }
    const pct = Math.max(0, Math.min(100, row.delivery_percentage));
    const cls = pct >= 99 ? "" : pct >= 80 ? "warn" : "bad";
    const track = document.createElement("div");
    track.className = "delivery-bar-track";
    const fill = document.createElement("div");
    fill.className = `delivery-bar-fill ${cls}`.trim();
    fill.style.width = `${pct.toFixed(1)}%`;
    track.appendChild(fill);
    rate.className = `delivery-rate ${cls}`.trim();
    rate.textContent = `${pct.toFixed(pct === 100 || pct === 0 ? 0 : 1)}%`;
    wrap.append(track, rate);
    td.appendChild(wrap);
    return td;
  }

  function makeRecoveryCell(row, reliability) {
    const td = document.createElement("td");
    td.className = "delivery-recovery";
    td.textContent = "—";
    if (!row || reliability !== "reliable") {
      td.title = reliability === "reliable"
        ? "No confirmed recoveries in this window."
        : "Recovery timing applies only to Reliable channels.";
      return td;
    }
    if (row.coverage_complete === false) {
      td.textContent = "Unknown";
      td.title = "Source or destination WAN capture coverage is incomplete.";
    } else if (Number.isFinite(row.avg_recovery_ms) && row.recovered_samples > 0) {
      const duration = row.avg_recovery_ms >= 1000
        ? `${(row.avg_recovery_ms / 1000).toFixed(2)} s`
        : `${row.avg_recovery_ms.toFixed(1)} ms`;
      td.textContent = `${duration} (${row.recovered_samples})`;
      td.title = `Mean original WAN send to complete receipt for ${row.recovered_samples} recovered samples.`;
    }
    return td;
  }

  function renderDelivery(snapshot) {
    latestSnapshot = snapshot || latestSnapshot;
    const allRows = latestSnapshot?.rows || [];
    const nowMs = Date.now();
    recordDeliveryHistory(allRows, nowMs);
    recordEmaneHistory(allRows, nowMs);
    const rows = deliveryMissionFilter.checked
      ? allRows.filter(row => missionContext.selected.includes(row.source) ||
                              missionContext.selected.includes(row.recipient))
      : allRows;
    rebuildLinkOptions(rows);

    const windowSeconds = Math.round((latestSnapshot?.window_ms || 30_000) / 1000);
    deliveryWindow.textContent = `Rolling ${windowSeconds} s`;
    const capture = latestSnapshot?.capture;
    document.getElementById("delivery-capture-status").textContent =
      `Fleet-wide capture diagnostics: ${capture?.contributors?.length || 0} fresh` +
      (capture?.complete && capture?.capture_complete && capture?.wire_delivery_enabled
        ? " · captures live" : " · incomplete/unavailable coverage") +
      ` · ${capture?.wire_unknown_destinations || 0} unsupported destinations` +
      ` · ${capture?.wire_incomplete_fragments || 0} incomplete RTPS samples` +
      ` · ${latestSnapshot?.invalid_records || 0} invalid observations` +
      ` · ${latestSnapshot?.unknown_qos_flows || 0} Unknown QoS flows`;

    deliveryModeLinkBtn.setAttribute("aria-pressed", String(deliveryViewMode === "link"));
    deliveryModeChannelBtn.setAttribute("aria-pressed", String(deliveryViewMode === "channel"));
    deliveryLinkPicker.hidden = deliveryViewMode !== "link";
    deliveryChannelPicker.hidden = deliveryViewMode !== "channel";
    deliveryShowIdle.parentElement.hidden = deliveryViewMode !== "link";

    deliveryBody.replaceChildren();
    const showIdle = deliveryShowIdle.checked;

    if (deliveryViewMode === "link") {
      deliveryColPrimary.textContent = "Channel";
      const selectedLink = deliveryLinkSelect.value;
      renderImpairmentPill(selectedLink);
      if (!selectedLink) {
        deliveryTable.hidden = true;
        deliveryEmpty.hidden = false;
        deliveryEmpty.textContent = "Waiting for WAN delivery samples…";
        renderDeliveryChart([], "Rolling Delivery % (last 2 min)", nowMs);
        return;
      }
      const [src, dst] = selectedLink.split(" -> ");
      const byChannel = new Map();
      const extraRows = [];
      for (const row of rows) {
        if (row.source === src && row.recipient === dst) {
          if (CHANNEL_META_BY_NAME.has(row.topic)) byChannel.set(row.topic, row);
          else extraRows.push(row);
        }
      }

      const chartSeries = [];
      let renderedCount = 0;
      for (const meta of CHANNEL_META) {
        const row = byChannel.get(meta.name) || null;
        const histKey = `${meta.name}|${src}|${dst}`;
        const pts = deliveryHistory.get(histKey) || [];
        if (row || pts.length) {
          chartSeries.push({
            label: meta.name,
            color: meta.color,
            width: meta.name.startsWith("High_") ? 2.5 : 2,
            points: pts,
          });
        }
        if (!row && !showIdle) continue;
        renderedCount++;
        const tr = document.createElement("tr");
        tr.className = row ? "delivery-topic-row" : "delivery-topic-row idle";
        tr.dataset.reliability = row?.reliability || meta.reliability;

        const chTd = document.createElement("td");
        const chWrap = document.createElement("div");
        chWrap.className = "delivery-channel-cell";
        const dot = document.createElement("span");
        dot.className = "delivery-legend-dot";
        dot.style.background = meta.color;
        const nameSpan = document.createElement("span");
        nameSpan.className = "delivery-channel-name";
        nameSpan.textContent = meta.name;
        const pill = document.createElement("span");
        pill.className = `delivery-pill ${row?.reliability || meta.reliability}`;
        pill.textContent = meta.badge;
        chWrap.append(dot, nameSpan, pill);
        chTd.appendChild(chWrap);
        tr.appendChild(chTd);

        tr.appendChild(makeRateCell(row));

        const sentTd = document.createElement("td");
        const recvTd = document.createElement("td");
        const lostTd = document.createElement("td");
        if (row) {
          sentTd.textContent = String(row.sent ?? row.expected ?? 0);
          recvTd.textContent = String(row.received ?? 0);
          lostTd.textContent = row.coverage_complete === false ? "Unknown" : String(row.lost ?? row.missing ?? 0);
          const flowKey = `${row.topic}|${row.source}|${row.recipient}`;
          const prev = deliveryVersions.get(flowKey);
          if (prev && prev.sent < row.sent_event_version) sentTd.className = "delivery-new";
          if (prev && prev.received < row.received_event_version) recvTd.className = "delivery-new";
          deliveryVersions.set(flowKey, { sent: row.sent_event_version, received: row.received_event_version });
        } else {
          sentTd.textContent = "0";
          recvTd.textContent = "0";
          lostTd.textContent = "0";
        }
        tr.append(sentTd, recvTd, lostTd, makeRecoveryCell(row, row?.reliability || meta.reliability));
        deliveryBody.appendChild(tr);
      }

      for (const row of extraRows) {
        renderedCount++;
        const tr = document.createElement("tr");
        tr.className = "delivery-topic-row";
        tr.dataset.reliability = row.reliability || "unknown";
        const td0 = document.createElement("td");
        td0.textContent = row.topic;
        tr.append(td0, makeRateCell(row));
        const sentTd = document.createElement("td"); sentTd.textContent = String(row.sent ?? 0);
        const recvTd = document.createElement("td"); recvTd.textContent = String(row.received ?? 0);
        const lostTd = document.createElement("td"); lostTd.textContent = row.coverage_complete === false ? "Unknown" : String(row.lost ?? 0);
        tr.append(sentTd, recvTd, lostTd, makeRecoveryCell(row, row.reliability || "unknown"));
        deliveryBody.appendChild(tr);
      }

      deliveryTable.hidden = renderedCount === 0;
      deliveryEmpty.hidden = renderedCount > 0;
      if (renderedCount === 0) deliveryEmpty.textContent = "No active channels on this link yet.";
      renderDeliveryChart(
        chartSeries,
        `Rolling Delivery % — ${selectedLink.replace(" -> ", " → ")}`,
        nowMs,
        emaneControllerAvailable ? emaneHistory.get(selectedLink) || [] : undefined
      );
    } else {
      // By Channel view
      renderImpairmentPill(null);
      const selectedChannel = deliveryChannelSelect.value || "all";
      deliveryColPrimary.textContent = selectedChannel === "all" ? "Channel · Link" : "Link";
      const matching = rows
        .filter((row) => selectedChannel === "all" || row.topic === selectedChannel)
        .sort((a, b) => {
          const aSelected = linkKey(a.source, a.recipient) === selectedPath;
          const bSelected = linkKey(b.source, b.recipient) === selectedPath;
          if (aSelected !== bSelected) return aSelected ? -1 : 1;
          const oa = CHANNEL_META_BY_NAME.get(a.topic)?.order ?? 99;
          const ob = CHANNEL_META_BY_NAME.get(b.topic)?.order ?? 99;
          return oa - ob || linkKey(a.source, a.recipient).localeCompare(linkKey(b.source, b.recipient));
        });

      const chartSeries = [];
      let colorIdx = 0;
      for (const row of matching) {
        const meta = CHANNEL_META_BY_NAME.get(row.topic);
        const lk = linkKey(row.source, row.recipient);
        const color = selectedChannel === "all"
          ? (meta?.color || LINK_PALETTE[colorIdx % LINK_PALETTE.length])
          : LINK_PALETTE[colorIdx % LINK_PALETTE.length];
        colorIdx++;
        const pts = deliveryHistory.get(`${row.topic}|${row.source}|${row.recipient}`) || [];
        if (pts.length && chartSeries.length < 10) {
          chartSeries.push({
            label: selectedChannel === "all" ? `${row.topic} (${lk.replace(" -> ", "→")})` : lk.replace(" -> ", " → "),
            color,
            width: 2,
            points: pts,
          });
        }
        const tr = document.createElement("tr");
        tr.className = "delivery-topic-row";
        tr.classList.toggle("selected", lk === selectedPath);
        tr.dataset.reliability = row.reliability || "unknown";
        const td0 = document.createElement("td");
        const wrap = document.createElement("div");
        wrap.className = "delivery-channel-cell";
        const dot = document.createElement("span");
        dot.className = "delivery-legend-dot";
        dot.style.background = color;
        const nameSpan = document.createElement("span");
        nameSpan.className = "delivery-channel-name";
        nameSpan.textContent = selectedChannel === "all"
          ? `${row.topic} · ${lk.replace(" -> ", " → ")}`
          : lk.replace(" -> ", " → ");
        const pill = document.createElement("span");
        pill.className = `delivery-pill ${row.reliability || "unknown"}`;
        pill.textContent = meta?.badge || (row.reliability === "reliable" ? "Reliable" : "Best Effort");
        wrap.append(dot, nameSpan, pill);
        td0.appendChild(wrap);
        const profile = previousConditions?.get(lk);
        if (profile) {
          const note = document.createElement("div");
          note.className = "delivery-condition";
          note.textContent = `EMANE · ${profile}`;
          td0.appendChild(note);
        }
        tr.append(td0, makeRateCell(row));
        const sentTd = document.createElement("td"); sentTd.textContent = String(row.sent ?? row.expected ?? 0);
        const recvTd = document.createElement("td"); recvTd.textContent = String(row.received ?? 0);
        const lostTd = document.createElement("td"); lostTd.textContent = row.coverage_complete === false ? "Unknown" : String(row.lost ?? row.missing ?? 0);
        tr.append(sentTd, recvTd, lostTd, makeRecoveryCell(row, row.reliability || "unknown"));
        deliveryBody.appendChild(tr);
      }

      deliveryTable.hidden = matching.length === 0;
      deliveryEmpty.hidden = matching.length > 0;
      if (matching.length === 0) deliveryEmpty.textContent = "No active flows for this channel.";
      const chartTitle = selectedChannel === "all"
        ? "Rolling Delivery % — All Channels"
        : `Rolling Delivery % — ${selectedChannel} across links`;
      renderDeliveryChart(chartSeries, chartTitle, nowMs);
    }
  }

  function selectTab(name) {
    document.body.dataset.activeTab = name;
    for (const tab of tabs) {
      tab.setAttribute("aria-selected", String(tab.dataset.tab === name));
    }
    if (name === "delivery") {
      refreshDelivery();
      refreshExperimentController();
    }
    if (name === "experiment") refreshExperimentController();
    window.dispatchEvent(new CustomEvent("act-workspace-change", { detail: { name } }));
  }

  function refreshDelivery() {
    return fetch(deliveryUrl)
      .then((response) => response.ok ? response.json() : Promise.reject(response.status))
      .then(renderDelivery)
      .catch(() => {});
  }

  function setExperimentEnabled(enabled, unavailableReason) {
    experimentApply.disabled = !enabled;
    experimentReset.disabled = !enabled;
    experimentSource.disabled = !enabled;
    experimentDestination.disabled = !enabled;
    experimentDirection.disabled = !enabled;
    experimentKind.disabled = !enabled;
    experimentPathloss.disabled = !enabled;
    experimentLatency.disabled = !enabled;
    experimentJitter.disabled = !enabled;
    experimentUnicast.disabled = !enabled;
    experimentBroadcast.disabled = !enabled;
    experimentLoss.disabled = !enabled;
    experimentDuplicate.disabled = !enabled;
    experimentState.textContent = enabled ? "Controller ready" : (unavailableReason || "Controller unavailable");
    experimentState.classList.toggle("ready", enabled);
    emaneControllerAvailable = enabled;
    emaneWidgetApply.disabled = !enabled || !draft || emaneWidgetSrc.value === emaneWidgetDst.value;
    emaneWidgetResetAll.disabled = !enabled;
    if (!enabled) {
      emaneWidgetPill.dataset.state = "unavailable";
      emaneWidgetPill.textContent = "EMANE unavailable";
      emaneWidgetQuickReset.hidden = true;
      emaneWidgetActiveList.textContent = experimentState.textContent;
      experimentCurrentPath.textContent = "Unknown";
      experimentCurrentNetwork.textContent = experimentCurrentPathloss.textContent = experimentCurrentUpdated.textContent = "—";
      deliveryImpairmentPill.hidden = true;
      emaneHistory.clear();
      previousConditions = null;
      window.dispatchEvent(new CustomEvent("act-network-state", { detail: null }));
    }
  }

  function refreshExperimentController() {
    if (writing) return;
    const version = ++experimentRequestVersion;
    if (document.body.dataset.activeTab === "experiment") refreshExperimentConfiguration();
    const read = async url => {
      const response = await fetch(url, { signal: AbortSignal.timeout(2800) });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json();
    };
    Promise.all([
      read(controllerUrl), read("/api/mesh_status"),
    ]).then(([status, mesh]) => {
      if (version !== experimentRequestVersion) return;
      rebuildExperimentNodeOptions(mesh, status.impairments || []);
      setExperimentEnabled(Boolean(status.available), status.unavailable_reason);
      if (status.available) renderExperimentState(status);
    }).catch(error => {
      if (version === experimentRequestVersion) setExperimentEnabled(false, error.message);
    });
  }

  async function refreshExperimentConfiguration() {
    const version = ++configurationRequestVersion;
    let status;
    try {
      const response = await fetch(configurationUrl);
      if (!response.ok) throw new Error(`Configuration API returned HTTP ${response.status}`);
      status = await response.json();
    } catch (error) {
      status = {available: false, unavailable_reason: error.message};
    }
    if (version !== configurationRequestVersion) return;
    configurationValues.replaceChildren();
    configurationParameters.replaceChildren();
    configurationValues.hidden = !status.available;
    configurationDetails.hidden = !status.available;
    configurationStatus.classList.toggle("ready", Boolean(status.available));
    if (!status.available) {
      configurationStatus.textContent = `Runtime configuration unavailable: ${status.unavailable_reason || "No runtime snapshot provided"}`;
      return;
    }
    configurationStatus.textContent = `${status.observer_node} / NEM ${status.nem_id} only - read ${new Date(status.checked_at_ms).toLocaleTimeString()} (cached up to ${status.cache_ttl_ms / 1000} s). Other nodes may differ.`;
    const components = status.components || {};
    const value = (component, parameter) => components[component]?.[parameter] ?? "Unavailable";
    const scaled = (component, parameter, divisor, unit) => {
      const raw = components[component]?.[parameter];
      if (raw == null || raw.trim() === "" || !Number.isFinite(Number(raw))) return "Unavailable";
      return `${Number((Number(raw) / divisor).toPrecision(8))} ${unit}`;
    };
    const models = status.models || {};
    const modelNames = {rfpipemaclayer: "RF Pipe", transvirtual: "Virtual TAP", commeffectshim: "CommEffect"};
    const model = (component) => {
      const library = models[component];
      return library ? `${modelNames[library] || library} (${library})` : "Not present";
    };
    const rows = [
      ["MAC model", model("mac")],
      ["Transport model", model("transport")],
      ["Shim model", model("shim0")],
      ["MAC nominal rate", scaled("mac", "datarate", 1e6, "Mbps")],
      ["Virtual transport rate", scaled("transport", "bitrate", 1e6, "Mbps")],
      ["RF channel width", scaled("phy", "bandwidth", 1e6, "MHz")],
      ["RF frequency", scaled("phy", "frequency", 1e9, "GHz")],
      ["TX power", scaled("phy", "txpower", 1, "dBm")],
      ["System noise figure", scaled("phy", "systemnoisefigure", 1, "dB")],
      ["MAC delay", scaled("mac", "delay", 0.001, "ms")],
      ["MAC jitter", scaled("mac", "jitter", 0.001, "ms")],
      ["Propagation / fading", `${value("phy", "propagationmodel")} / ${value("phy", "fading.model")}`],
      ["Noise mode", value("phy", "noisemode")],
      ["CommEffect default connectivity", value("shim0", "defaultconnectivitymode")],
      ["CommEffect promiscuous mode", value("shim0", "enablepromiscuousmode")],
    ];
    for (const [label, text] of rows) {
      const entry = document.createElement("div");
      const term = document.createElement("dt");
      const description = document.createElement("dd");
      term.textContent = label;
      description.textContent = text;
      entry.append(term, description);
      configurationValues.appendChild(entry);
    }
    for (const [component, parameters] of Object.entries(components)) {
      for (const [parameter, text] of Object.entries(parameters)) {
        const row = document.createElement("tr");
        for (const cellText of [component, parameter, text || "(empty)"]) {
          const cell = document.createElement("td");
          cell.textContent = cellText;
          row.appendChild(cell);
        }
        configurationParameters.appendChild(row);
      }
    }
  }

  function rebuildExperimentNodeOptions(mesh, impairments) {
    const nodes = new Set(["Control_20"]);
    for (const imp of impairments) {
      nodes.add(imp.source);
      nodes.add(imp.destination);
    }
    if (selectedPath) selectedPath.split(" -> ").forEach(node => nodes.add(node));
    for (const row of mesh || []) {
      const data = row.data || {};
      if (data.observer_node) nodes.add(data.observer_node);
      for (const peer of data.peers || []) {
        const router = peer.health?.router || "";
        const node = router.split("/")[0];
        if (node) nodes.add(node);
      }
    }
    const sorted = [...nodes].sort();
    for (const select of [experimentSource, experimentDestination, emaneWidgetSrc, emaneWidgetDst]) {
      const prev = select.value;
      select.replaceChildren();
      for (const node of sorted) {
        const option = document.createElement("option");
        option.value = node;
        const boat = missionContext.platforms.find((entry) => entry.platform === node);
        option.textContent = boat ? `${node} (${teamNames[boat.squad] || boat.squad || "Unassigned"})` : node;
        select.appendChild(option);
      }
      if (prev && sorted.includes(prev)) select.value = prev;
    }
    if (!selectedPath && sorted.length > 1) {
      selectPath(impairments[0]?.source || "Control_20", impairments[0]?.destination || sorted[1]);
    }
  }

  function selectPath(src, dst, direction = "forward") {
    if (!src || !dst || src === dst) {
      emaneWidgetStatus.textContent = "Choose two different nodes.";
      emaneWidgetApply.disabled = true;
      return;
    }
    selectedPath = linkKey(src, dst);
    for (const [select, node] of [[emaneWidgetSrc, src], [experimentSource, src],
      [emaneWidgetDst, dst], [experimentDestination, dst]]) {
      if (![...select.options].some(option => option.value === node)) select.add(new Option(node, node));
      select.value = node;
    }
    emaneWidgetDir.value = experimentDirection.value = direction;
    networkFocus.textContent = `Selected: ${src} ${direction === "forward" ? "→" : "↔"} ${dst}`;
    draft = false;
    emaneWidgetApply.disabled = true;
    emaneWidgetStatus.textContent = "Choose a preset or edit values, then apply.";
    renderEmaneWidget(latestImpairments);
    if (document.body.dataset.activeTab === "delivery") renderDelivery(latestSnapshot);
  }

  function formatImpairmentShort(imp) {
    if (imp.kind === "commeffect") {
      const parts = [];
      if (Number(imp.loss_percent) > 0) parts.push(`${imp.loss_percent}% loss`);
      if (Number(imp.latency_ms) > 0) parts.push(`${imp.latency_ms} ms`);
      if (Number(imp.jitter_ms) > 0) parts.push(`±${Number(imp.jitter_ms).toFixed(0)} ms`);
      if (Number(imp.unicast_bps) > 0) parts.push(`${imp.unicast_bps / 1000} kbps`);
      if (Number(imp.broadcast_bps) > 0) parts.push(`${imp.broadcast_bps / 1000} kbps broadcast`);
      if (Number(imp.duplicate_percent) > 0) parts.push(`${imp.duplicate_percent}% duplicate`);
      return parts.join(" · ") || "Active";
    }
    return `${Number(imp.pathloss_db).toFixed(0)} dB`;
  }

  function renderEmaneWidget(impairments) {
    if (!emaneControllerAvailable) return;
    const selected = impairments.find(imp => imp.kind === "commeffect" && linkKey(imp.source, imp.destination) === selectedPath);
    if (!draft) {
      emaneWidgetLoss.value = selected?.loss_percent || 0;
      emaneWidgetLatency.value = selected?.latency_ms || 0;
      emaneWidgetKbps.value = (selected?.unicast_bps || 0) / 1000;
    }
    emaneWidgetResetAll.disabled = !impairments.length;
    if (impairments.length === 0) {
      emaneWidgetPill.dataset.state = "nominal";
      emaneWidgetPill.textContent = "EMANE · No impairments applied";
      emaneWidgetQuickReset.hidden = true;
    } else {
      const imp = selected || impairments[0];
      const more = impairments.length > 1 ? ` +${impairments.length - 1} more` : "";
      emaneWidgetPill.dataset.state = "impaired";
      emaneWidgetPill.textContent = `EMANE · ${imp.source} → ${imp.destination} · ${formatImpairmentShort(imp)}${more}`;
      emaneWidgetQuickReset.hidden = !selected || selected.kind !== "commeffect";
      emaneWidgetQuickReset.textContent = emaneWidgetDir.value === "forward" ? "Restore direction" : "Restore both directions";
    }

    emaneWidgetActiveList.replaceChildren();
    if (!impairments.length) {
      const empty = document.createElement("div");
      empty.className = "emane-widget-empty";
      empty.textContent = "No configured impairments. Observed performance may differ.";
      emaneWidgetActiveList.appendChild(empty);
      return;
    }
    for (const imp of impairments) {
      const row = document.createElement("div");
      row.className = "emane-widget-active-row";
      const meta = document.createElement("div");
      meta.className = "emane-widget-active-meta";
      const title = document.createElement("strong");
      title.textContent = `${imp.source} → ${imp.destination}`;
      const detail = document.createElement("span");
      detail.textContent = formatImpairmentShort(imp);
      meta.append(title, detail);
      const resetBtn = document.createElement("button");
      resetBtn.type = "button";
      resetBtn.className = "emane-widget-btn";
      resetBtn.textContent = "Restore";
      resetBtn.addEventListener("click", () => {
        postWidgetImpairment({
          source: imp.source,
          destination: imp.destination,
          direction: "forward",
          kind: imp.kind || "commeffect",
          reset: true,
          pathloss_db: 0,
          loss_percent: 0,
          latency_ms: 0,
          jitter_ms: 0,
          unicast_bps: 0,
          broadcast_bps: 0,
          duplicate_percent: 0,
        }, `Reset ${imp.source} → ${imp.destination}`);
      });
      row.append(meta, resetBtn);
      emaneWidgetActiveList.appendChild(row);
    }
  }

  async function postWidgetImpairment(payload, okMessage) {
    if (writing || !emaneControllerAvailable) return;
    writing = true;
    ++experimentRequestVersion;
    emaneWidgetPopover.inert = true;
    emaneWidgetQuickReset.disabled = experimentApply.disabled = experimentReset.disabled = true;
    emaneWidgetStatus.textContent = "Applying…";
    try {
      const resp = await fetch(controllerUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
      if (!data.available || !Array.isArray(data.impairments)) throw new Error(data.unavailable_reason || "Controller state unavailable");
      draft = false;
      setExperimentEnabled(true);
      renderExperimentState(data);
      if (document.body.dataset.activeTab === "delivery") {
        renderDelivery(latestSnapshot);
      }
      emaneWidgetStatus.textContent = okMessage;
      experimentState.textContent = okMessage;
    } catch (err) {
      emaneWidgetStatus.textContent = `Error: ${err.message}`;
      experimentState.textContent = emaneWidgetStatus.textContent;
      showEditor(true);
      setExperimentEnabled(emaneControllerAvailable, err.message);
    } finally {
      writing = false;
      emaneWidgetPopover.inert = false;
      emaneWidgetQuickReset.disabled = false;
    }
  }

  function renderExperimentState(status) {
    const impairments = status.impairments || [];
    const conditions = new Map();
    for (const imp of impairments) {
      const path = linkKey(imp.source, imp.destination);
      conditions.set(path, [conditions.get(path), formatImpairmentShort(imp)].filter(Boolean).join(" · "));
    }
    if (previousConditions) {
      for (const path of new Set([...conditions.keys(), ...previousConditions.keys()])) {
        if (conditions.get(path) === previousConditions.get(path)) continue;
        changes.unshift({ path, t: Date.now(), action: conditions.has(path) ? "Applied" : "Restored", values: conditions.get(path) });
      }
      changes.splice(100);
      if (changes.length) document.getElementById("experiment-history").replaceChildren(...changes.map(change => {
        const row = document.createElement("div");
        row.textContent = `${new Date(change.t).toLocaleTimeString()} · ${change.action} · ${change.path.replace(" -> ", " → ")} ${change.values || ""}`;
        return row;
      }));
    }
    previousConditions = conditions;
    window.dispatchEvent(new CustomEvent("act-network-state", { detail: conditions }));
    latestImpairments = impairments;
    renderEmaneWidget(impairments);
    if (document.body.dataset.activeTab === "delivery") {
      recordEmaneHistory(latestSnapshot?.rows || [], Date.now());
      renderImpairmentPill(deliveryLinkSelect.value);
    }
    if (impairments.length > 0) {
      experimentCurrentPath.textContent = impairments
        .map((impairment) => `${impairment.source} -> ${impairment.destination}`)
        .join("; ");
      experimentCurrentPathloss.textContent = impairments
        .map((impairment) => impairment.kind === "commeffect"
          ? `${impairment.source} -> ${impairment.destination}: latency ${Number(impairment.latency_ms).toFixed(1)} ms, jitter ${Number(impairment.jitter_ms).toFixed(1)} ms, unicast ${impairment.unicast_bps} bps, broadcast ${impairment.broadcast_bps} bps, loss ${Number(impairment.loss_percent).toFixed(1)}%, duplicate ${Number(impairment.duplicate_percent).toFixed(1)}%`
          : `${impairment.source} -> ${impairment.destination}: ${Number(impairment.pathloss_db).toFixed(1)} dB`)
        .join("; ");
      experimentCurrentUpdated.textContent = new Date(Math.max(...impairments.map((impairment) => impairment.updated_at || 0))).toLocaleTimeString();
    } else {
      experimentCurrentPath.textContent = "No impairment command recorded";
      experimentCurrentPathloss.textContent = "-";
      experimentCurrentUpdated.textContent = "-";
    }
    const observed = status.observed_network;
    experimentCurrentNetwork.textContent = observed && !observed.stale
      ? `MAC, ${observed.contributors.length} nodes${observed.complete ? "" : " (partial)"}: TX ${observed.mac_tx_packets_per_second.toFixed(1)} pkt/s, RX ${observed.mac_rx_packets_per_second.toFixed(1)} pkt/s, drops ${(observed.mac_rx_drops_per_second + observed.mac_tx_drops_per_second).toFixed(1)}/s`
      : "Waiting for EMANE counters";
  }

  function sendExperiment(pathlossDb) {
    const kind = experimentKind.value;
    const source = experimentSource.value;
    const destination = experimentDestination.value;
    const body = {
      kind,
      source,
      destination,
      direction: experimentDirection.value,
      pathloss_db: pathlossDb,
      latency_ms: Number(experimentLatency.value),
      jitter_ms: Number(experimentJitter.value),
      unicast_bps: Number(experimentUnicast.value),
      broadcast_bps: Number(experimentBroadcast.value),
      loss_percent: Number(experimentLoss.value),
      duplicate_percent: Number(experimentDuplicate.value),
    };
    if (source === destination) {
      experimentState.textContent = "Choose two different nodes.";
      return;
    }
    if (body.direction === "reverse") selectPath(destination, source);
    else selectPath(source, destination, body.direction);
    postWidgetImpairment(body, "Advanced settings submitted.");
  }

  function updateExperimentKindFields() {
    const isCommEffect = experimentKind.value === "commeffect";
    for (const element of document.querySelectorAll(".experiment-commeffect-field")) {
      element.hidden = !isCommEffect;
    }
    for (const element of document.querySelectorAll(".experiment-pathloss-field")) {
      element.hidden = isCommEffect;
    }
  }

  experimentApply.addEventListener("click", () => {
    sendExperiment(Number(experimentPathloss.value));
  });
  experimentKind.addEventListener("change", updateExperimentKindFields);

  for (const tab of tabs) {
    tab.addEventListener("click", () => selectTab(tab.dataset.tab));
  }
  deliveryModeLinkBtn.addEventListener("click", () => {
    deliveryViewMode = "link";
    renderDelivery(latestSnapshot);
  });
  deliveryModeChannelBtn.addEventListener("click", () => {
    deliveryViewMode = "channel";
    renderDelivery(latestSnapshot);
  });
  deliveryLinkSelect.addEventListener("change", () => selectPath(...deliveryLinkSelect.value.split(" -> ")));
  deliverySwapBtn.addEventListener("click", () => {
    const cur = deliveryLinkSelect.value;
    if (!cur || !cur.includes(" -> ")) return;
    const [src, dst] = cur.split(" -> ");
    const flipped = linkKey(dst, src);
    if ([...deliveryLinkSelect.options].some((o) => o.value === flipped)) {
      selectPath(dst, src);
    }
  });
  deliveryChannelSelect.addEventListener("change", () => renderDelivery(latestSnapshot));
  deliveryMissionFilter.addEventListener("change", () => renderDelivery(latestSnapshot));
  deliveryShowIdle.addEventListener("change", () => renderDelivery(latestSnapshot));
  window.addEventListener("resize", () => {
    if (document.body.dataset.activeTab === "delivery") renderDelivery(latestSnapshot);
  });
  function showEditor(opening) {
    emaneWidgetPopover.hidden = !opening;
    emaneWidgetPill.setAttribute("aria-expanded", String(opening));
    if (opening) refreshExperimentController();
  }
  emaneWidgetPill.addEventListener("click", () => showEditor(emaneWidgetPopover.hidden));
  emaneWidgetClose.addEventListener("click", () => showEditor(false));
  window.addEventListener("act-select-link", ({detail}) => {
    selectPath(detail.source, detail.destination);
    if (detail.edit) showEditor(true);
  });
  for (const select of [emaneWidgetSrc, emaneWidgetDst]) {
    select.addEventListener("change", () => {
      if (emaneWidgetSrc.value === emaneWidgetDst.value && selectedPath) {
        const [src, dst] = selectedPath.split(" -> ");
        selectPath(dst, src, emaneWidgetDir.value);
      } else selectPath(emaneWidgetSrc.value, emaneWidgetDst.value, emaneWidgetDir.value);
    });
  }
  emaneWidgetDir.addEventListener("change", () => {
    experimentDirection.value = emaneWidgetDir.value;
    networkFocus.textContent = `Selected: ${emaneWidgetSrc.value} ${emaneWidgetDir.value === "forward" ? "→" : "↔"} ${emaneWidgetDst.value}`;
    renderEmaneWidget(latestImpairments);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !emaneWidgetPopover.hidden) {
      showEditor(false);
      emaneWidgetPill.focus();
    }
  });
  const handleResetAll = () => postWidgetImpairment({ reset_all: true }, "All configured impairments removed.");
  emaneWidgetResetAll.addEventListener("click", handleResetAll);
  experimentReset.addEventListener("click", handleResetAll);
  function applyProfile(loss, latency, kbps) {
    const isClean = loss === 0 && latency === 0 && kbps === 0;
    postWidgetImpairment({
      source: emaneWidgetSrc.value,
      destination: emaneWidgetDst.value,
      direction: emaneWidgetDir.value,
      kind: "commeffect",
      reset: isClean,
      loss_percent: loss,
      latency_ms: latency,
      jitter_ms: 0,
      unicast_bps: Math.round(kbps * 1000),
      broadcast_bps: 0,
      duplicate_percent: 0,
    }, `${isClean ? "Removed CommEffect" : "Applied CommEffect"} · ${networkFocus.textContent}`);
  }
  emaneWidgetQuickReset.addEventListener("click", () => applyProfile(0, 0, 0));
  const fields = [emaneWidgetLoss, emaneWidgetLatency, emaneWidgetKbps];
  emaneWidgetApply.addEventListener("click", () => {
    if (fields.every(field => field.reportValidity())) applyProfile(...fields.map(field => field.valueAsNumber));
  });
  function markDraft() {
    draft = true;
    emaneWidgetApply.disabled = !emaneControllerAvailable || !selectedPath;
    emaneWidgetStatus.textContent = "Not applied · Replaces CommEffect settings, including jitter, duplication and broadcast cap.";
  }
  for (const field of fields) field.addEventListener("input", markDraft);
  for (const btn of emaneWidgetPopover.querySelectorAll("[data-preset]")) {
    btn.addEventListener("click", () => {
      const presets = {
        clean:    { loss: 0,   latency: 0,   kbps: 0  },
        lossy:    { loss: 30,  latency: 0,   kbps: 0  },
        delay:    { loss: 0,   latency: 250, kbps: 0  },
        cap:      { loss: 0,   latency: 0,   kbps: 64 },
        degraded: { loss: 30,  latency: 150, kbps: 64 },
        blackout: { loss: 100, latency: 0,   kbps: 0  },
      };
      const preset = presets[btn.dataset.preset];
      if (!preset) return;
      emaneWidgetLoss.value = String(preset.loss);
      emaneWidgetLatency.value = String(preset.latency);
      emaneWidgetKbps.value = String(preset.kbps);
      markDraft();
    });
  }

  selectTab("mesh");
  updateExperimentKindFields();
  refreshExperimentController();

  function connectDeliverySocket() {
    const socket = new WebSocket(websocketUrl);
    socket.onmessage = (event) => {
      try {
        const message = JSON.parse(event.data);
        if (message.type === "delivery_stats") renderDelivery(message.data);
      } catch (_) {}
    };
    socket.onclose = () => setTimeout(connectDeliverySocket, 3000);
  }

  connectDeliverySocket();
  setInterval(() => {
    if (document.body.dataset.activeTab === "delivery") refreshDelivery();
  }, DELIVERY_REFRESH_MS);
  setInterval(() => {
    refreshExperimentController();
  }, 3000);
})();
