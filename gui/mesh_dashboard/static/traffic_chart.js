// traffic_chart.js — WAN DDS traffic time-series sparklines (domain 200).
// Subscribes to "traffic_stats" WebSocket messages from mesh_bridge.py (which reads
// DomainTrafficStats published by debug/scripts/domain_traffic_monitor.py). Renders small canvas
// DDS/RTPS Ethernet frame rates when Infrastructure stats is enabled.
// The entire panel is hidden by default.

(function () {
  "use strict";

  const MAX_POINTS = 300;  // rolling visual history
  const SERIES = [
    {key: "tx", label: "Total DDS/RTPS TX", color: "#e0ce64"},
    {key: "discovery_payload_tx", label: "Discovery TX", color: "#3aa655"},
    {key: "overhead_tx", label: "Mesh overhead TX", color: "#e0944c"},
    {key: "application_payload_tx", label: "Application data TX", color: "#3a7bd9"},
  ];
  const GRID_COLOR = "#232a34";
  const TEXT_COLOR = "#8a94a6";

  const panel = document.getElementById("traffic-panel");
  const graphEl = document.getElementById("graph");
  const statusbarEl = document.getElementById("statusbar");
  const infraToggle = document.getElementById("toggle-infrastructure-stats");
  let showInfrastructure = false;
  if (!panel) return;
  panel.hidden = true;

  function syncGraphBottomToPanel() {
    if (!graphEl) return;
    const statusHeight = statusbarEl ? statusbarEl.getBoundingClientRect().height : 0;
    panel.style.bottom = `${Math.ceil(statusHeight)}px`;
    const panelHeight = panel.children.length ? panel.getBoundingClientRect().height : 0;
    const bottom = Math.max(0, Math.ceil(panelHeight + statusHeight));
    graphEl.style.bottom = `${bottom}px`;
    document.documentElement.style.setProperty("--mesh-bottom-inset", `${bottom}px`);
  }

  const domains = new Map();
  const restartMarkers = new Map();
  let markerRun;

  function ensureDomain(domainId) {
    if (domains.has(domainId)) return domains.get(domainId);

    const el = document.createElement("div");
    el.className = "tp-domain";

    const combinedSubplot = document.createElement("div");
    combinedSubplot.className = "tp-subplot";
    const legendDiv = document.createElement("div");
    legendDiv.className = "tp-subplot-label";
    legendDiv.innerHTML = SERIES.map(s =>
      `<span data-series="${s.key}" style="color:${s.color}">${s.label} ` +
      `<span class="tp-subplot-average">waiting</span></span>`).join("");
    combinedSubplot.appendChild(legendDiv);
    const chartCanvas = document.createElement("canvas");
    chartCanvas.height = 132;
    chartCanvas.title = "Capture time (UTC). Click to pin a time, then hover to measure. Escape clears.";
    chartCanvas.tabIndex = 0;
    chartCanvas.setAttribute("aria-label", chartCanvas.title);
    combinedSubplot.appendChild(chartCanvas);
    el.appendChild(combinedSubplot);

    const accountingDiv = document.createElement("div");
    accountingDiv.className = "tp-frame-accounting";
    accountingDiv.textContent = "Waiting for traffic accounting";
    el.appendChild(accountingDiv);

    panel.appendChild(el);

    const entry = {
      labels: Object.fromEntries(SERIES.map(s =>
        [s.key, legendDiv.querySelector(`[data-series="${s.key}"]`)])),
      el,
      chartCanvas,
      accountingEl: accountingDiv,
      windows: new Map(),
      pendingMarkers: [],
      cursor: null,
      pin: null,
    };
    const pointer = event => {
      const rect = chartCanvas.getBoundingClientRect();
      return Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
    };
    const scheduleCursor = cursor => {
      entry.cursor = cursor;
      if (entry.cursorFrame) return;
      entry.cursorFrame = requestAnimationFrame(() => { entry.cursorFrame = null; redraw(entry); });
    };
    chartCanvas.addEventListener("pointermove", e => scheduleCursor(pointer(e)));
    chartCanvas.addEventListener("pointerleave", () => scheduleCursor(null));
    chartCanvas.addEventListener("click", e => {
      entry.cursor = pointer(e);
      redraw(entry);
      entry.pin = entry.cursorTime;
      redraw(entry);
    });
    chartCanvas.addEventListener("keydown", e => {
      if (e.key === "Escape") { entry.pin = null; entry.cursor = null; redraw(entry); }
    });
    domains.set(domainId, entry);
    redraw(entry);
    syncGraphBottomToPanel();
    return entry;
  }

  function formatRate(bytesPerSec) {
    return `${(bytesPerSec * 8 / 1000).toFixed(1)} kb/s`;
  }

  function drawCombinedSparkline(entry, series, times, startTime, markers) {
    const canvas = entry.chartCanvas;
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.round(rect.width * dpr);
    const fullHeight = Math.round(rect.height * dpr);
    const h = fullHeight - 16 * dpr;
    if (canvas.width !== w || canvas.height !== fullHeight) {
      canvas.width = w;
      canvas.height = fullHeight;
    }
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, w, fullHeight);

    const endTime = times.at(-1);
    if (!(endTime > startTime)) return;

    const scaleMax = scaleCeiling(Math.max(0, ...series.map(s => s.peakRate)));
    const scaleMin = 0;

    const xAt = time => (time - startTime) / (endTime - startTime) * w;
    const topPad = 12 * dpr;
    const span = endTime - startTime;
    const tick = span <= 30000 ? 1000 : span <= 90000 ? 5000 : 10000 * Math.max(1, Math.ceil(span / 600000));
    const labelEvery = tick * 3 * Math.max(1, Math.ceil(62 * span / (Math.max(1, rect.width) * tick * 3)));
    ctx.font = `${10 * dpr}px sans-serif`;
    ctx.textAlign = "center";
    for (let t = Math.ceil(startTime / tick) * tick; t <= endTime; t += tick) {
      const x = xAt(t);
      ctx.strokeStyle = GRID_COLOR;
      ctx.beginPath();
      ctx.moveTo(x, topPad);
      ctx.lineTo(x, h + 3 * dpr);
      ctx.stroke();
      if (t % labelEvery === 0 && x > 26 * dpr && x < w - 26 * dpr) {
        ctx.fillStyle = TEXT_COLOR;
        ctx.fillText(new Date(t).toISOString().slice(11, 19), x, fullHeight - 2 * dpr);
      }
    }

    // Draw event markers first (behind the line)
    if (markers.length) {
      ctx.save();
      for (const ev of markers) {
        if (ev.time < startTime || ev.time > endTime) continue;
        const x = xAt(ev.time);
        // Vertical dashed line
        ctx.strokeStyle = "#e0b84d";
        ctx.lineWidth = 1 * dpr;
        ctx.setLineDash([3 * dpr, 3 * dpr]);
        ctx.beginPath();
        ctx.moveTo(x, 0);
        ctx.lineTo(x, h);
        ctx.stroke();
        ctx.setLineDash([]);
        // Small label at top
        ctx.fillStyle = "#e0b84d";
        ctx.font = `bold ${8 * dpr}px sans-serif`;
        ctx.textAlign = "center";
        const half = ctx.measureText(ev.label).width / 2;
        ctx.fillText(ev.label, Math.max(half, Math.min(w - half, x)), 8 * dpr);
      }
      ctx.restore();
    }

    // Draw horizontal grid lines (3 lines: min, mid, max)
    ctx.strokeStyle = GRID_COLOR;
    ctx.lineWidth = 1;
    for (let i = 0; i <= 2; i++) {
      const frac = i / 2;
      const gy = h - frac * (h - topPad);
      ctx.beginPath();
      ctx.moveTo(0, gy);
      ctx.lineTo(w, gy);
      ctx.stroke();
    }

      for (const s of series) {
        if (!(s.peakRate > 0 && s.peakRate >= scaleMin && s.peakRate <= scaleMax)) continue;
        const peakY = h - ((s.peakRate - scaleMin) / scaleMax) * (h - topPad);
        ctx.save();
        ctx.strokeStyle = s.color;
        ctx.globalAlpha = 0.65;
        ctx.lineWidth = dpr;
        ctx.setLineDash([4 * dpr, 3 * dpr]);
        ctx.beginPath();
        ctx.moveTo(0, peakY);
        ctx.lineTo(w, peakY);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = s.color;
        ctx.font = `bold ${8 * dpr}px sans-serif`;
        ctx.textAlign = "left";
        ctx.fillText(`${s.label} peak ${formatRate(s.peakRate)}`, 3 * dpr, Math.max(topPad + 8 * dpr, peakY - 3 * dpr));
        ctx.restore();
      }

    // Discovery and user data share one zero-based scale for direct comparison.
    ctx.fillStyle = TEXT_COLOR;
    ctx.font = `${8 * dpr}px sans-serif`;
    ctx.textAlign = "left";
    ctx.fillText(formatRate(scaleMin), 2 * dpr, h - 2 * dpr);
    ctx.textAlign = "right";
    ctx.fillText(`shared scale ${formatRate(scaleMax)}`, w - 2 * dpr, topPad + 2 * dpr);

    for (const s of series) {
      if (s.points.length < 2) continue;
      const yOf = (value) => h - (value / scaleMax) * (h - topPad);

      for (let start = 0; start < s.points.length;) {
        if (!Number.isFinite(s.points[start])) { start++; continue; }
        let end = start + 1;
        while (end < s.points.length && Number.isFinite(s.points[end])) end++;
        ctx.beginPath();
        ctx.moveTo(xAt(times[start]), h);
        for (let i = start; i < end; i++) {
          ctx.lineTo(xAt(times[i]), yOf(s.points[i]));
        }
        ctx.lineTo(xAt(times[end - 1]), h);
        ctx.closePath();
        ctx.fillStyle = s.color + "14";
        ctx.fill();
        ctx.strokeStyle = s.color;
        ctx.lineWidth = 1.5 * dpr;
        ctx.lineJoin = "round";
        ctx.beginPath();
        for (let i = start; i < end; i++) {
          const x = xAt(times[i]);
          if (i === start) ctx.moveTo(x, yOf(s.points[i]));
          else ctx.lineTo(x, yOf(s.points[i]));
        }
        ctx.stroke();
        start = end;
      }
    }
    if (entry.pin < startTime) entry.pin = null;
    entry.cursorTime = null;
    if (entry.cursor !== null) {
      const time = startTime + entry.cursor * span;
      const nearest = markers.filter(m => m.time >= startTime && m.time <= endTime)
        .reduce((a, m) => (!a || Math.abs(m.time - time) < Math.abs(a.time - time)) ? m : a, null);
      entry.cursorTime = nearest && Math.abs(xAt(nearest.time) - xAt(time)) <= 4 * dpr
        ? nearest.time : Math.max(startTime, Math.min(endTime, Math.round(time / 1000) * 1000));
    }
    for (const t of new Set([entry.pin, entry.cursorTime])) {
      if (t == null) continue;
      ctx.strokeStyle = "#d7efff";
      ctx.beginPath(); ctx.moveTo(xAt(t), topPad); ctx.lineTo(xAt(t), h); ctx.stroke();
    }
    const t = entry.cursorTime ?? entry.pin;
    if (t != null) {
      const clock = new Date(t).toISOString().slice(11, 19);
      const delta = entry.pin == null ? "" : ` · Δt: ${+(Math.abs(t - entry.pin) / 1000).toFixed(1)} s`;
      const text = `${clock} UTC${delta}`;
      ctx.font = `bold ${11 * dpr}px sans-serif`;
      const width = ctx.measureText(text).width + 8 * dpr;
      const left = Math.max(0, Math.min(w - width, xAt(t) + 4 * dpr));
      ctx.fillStyle = "#171d25"; ctx.fillRect(left, topPad, width, 16 * dpr);
      ctx.textAlign = "left"; ctx.fillStyle = "#d7efff";
      ctx.fillText(text, left + 4 * dpr, topPad + 12 * dpr);
    }
  }

  function scaleCeiling(bytesPerSecond) {
    if (bytesPerSecond <= 0) return 1;
    const kbps = bytesPerSecond * 8 / 1000;
    const step = 10 ** Math.floor(Math.log10(kbps)) / 4;
    return Math.ceil(kbps / step) * step * 125;
  }

  const REST_URL = "/api/traffic_stats?history=1";
  function redraw(entry) {
    const visible = SERIES.filter(s => showInfrastructure || s.key === "tx");
    for (const spec of SERIES) {
      entry.labels[spec.key].style.display =
        showInfrastructure || spec.key === "tx" ? "" : "none";
    }
    const times = [...entry.windows.keys()].sort((a, b) => a - b);
    const s = entry.windows.get(times.at(-1))?.sample;
    if (!s) return;
    const series = visible.map(spec => ({...spec, points: [], peakRate: 0}));
    const markers = !entry.runId || entry.runId === markerRun ? [...restartMarkers.values()] : [];
    const pointTimes = [];
    const rates = new window.ACTTrafficRates.History();
    let previousEnd = null;
    for (const end of times) {
      const {sample, values, valid, captureProblem, labels} = entry.windows.get(end);
      const gap = previousEnd !== null && previousEnd !== sample.capture_window_start_ms;
      if (gap) pointTimes.push(null);
      pointTimes.push(end);
      for (const line of series) {
        if (gap) line.points.push(null);
        line.points.push(valid ? values[line.key] : null);
        if (valid) line.peakRate = Math.max(line.peakRate, values[line.key]);
      }
      for (const label of labels) markers.push({label, time: end});
      if (end > s.capture_timestamp - 3000) rates.add(sample, values, captureProblem);
      previousEnd = end;
    }
    const first = entry.windows.get(times[0]).sample;
    drawCombinedSparkline(entry, series, pointTimes,
      first.capture_window_start_ms ?? times[0], markers);
    const warnings = [];
    const problem = window.ACTTrafficRates.issue(s, true) || rates.problem;
    const coverage = s.expected_observer_count == null ? "" :
      `${s.observer_count}/${s.expected_observer_count} nodes`;
    const drops = s.kernel_drop_count != null ? `Capture drops: ${s.kernel_drop_count}` :
      (s.capture_loss_status === "detected" ? "Capture drops detected; total unknown" : "Capture drops: unknown");
    entry.labels.tx.title = [coverage, drops].filter(Boolean).join(" | ");
    if (problem) warnings.push(problem);
    if (s.tx_capture_complete && !s.capture_complete) {
      warnings.push("Receive fragments incomplete; sender TX rates shown");
    }
    if (coverage && s.observer_count !== s.expected_observer_count) warnings.push(coverage);
    if (s.kernel_drop_count > 0 || s.capture_loss_status === "detected") warnings.push(drops);
    if (s.schema_version < 4) warnings.push("Updated traffic monitor required for TX breakdown");
    else if (!s.classification_complete && Number.isFinite(s.unclassified_tx_bytes_per_second)) {
      warnings.push(`Unclassified TX: ${formatRate(s.unclassified_tx_bytes_per_second)}; excluded from categories`);
    } else if (!rates.problem && rates.entries.some(row => row.values.unclassified > 0)) {
      warnings.push("Three-second average includes unclassified TX; excluded from categories");
    }
    entry.accountingEl.textContent = warnings.join(" | ");
    entry.accountingEl.style.display = entry.accountingEl.textContent ? "" : "none";
    for (const spec of SERIES) {
      entry.labels[spec.key].querySelector(".tp-subplot-average").textContent = problem
        ? "unavailable" : `3s avg ${formatRate(rates.rate(spec.key))}`;
    }
  }

  const MODE_LABELS = { debug: "D", mission: "M", init: "I" };

  function syncRestartMarkers() {
    const snapshot = window.ACTPlatformRestart?.snapshot();
    if (!snapshot) return;
    let changed = markerRun !== snapshot.runId;
    if (changed) restartMarkers.clear();
    markerRun = snapshot.runId;
    for (const record of snapshot.records) {
      const time = record.started_at_ms;
      if (!Number.isFinite(time)) continue;
      const label = `${record.platform_node} restart`;
      const key = `${time}:${label}`;
      if (restartMarkers.has(key)) continue;
      restartMarkers.set(key, {time, label});
      if (restartMarkers.size > MAX_POINTS) restartMarkers.delete(restartMarkers.keys().next().value);
      changed = true;
    }
    if (changed) domains.forEach(redraw);
  }
  window.addEventListener("act-platform-restart", syncRestartMarkers);
  syncRestartMarkers();

  function handleTrafficSamples(samples) {
    const changed = new Set();
    for (const sample of samples) {
      if ((sample.scope && sample.scope !== "network") || sample.domain_id == null) continue;
      const entry = ensureDomain(sample.domain_id);
      const end = sample.capture_timestamp;
      if (sample.run_id && entry.runId && entry.runId !== sample.run_id) {
        if (end < entry.latestEnd) continue;
        entry.windows.clear();
        entry.pin = null;
        entry.pendingMarkers.length = 0;
        entry.latestEnd = null;
      }
      if (sample.run_id) entry.runId = sample.run_id;
      const old = entry.windows.get(end);
      if (old && sample.aggregated_at_ms < old.sample.aggregated_at_ms) continue;
      if (old?.sample.run_id === sample.run_id && old?.sample.capture_timing_valid === false &&
          sample.capture_timing_valid === true) continue;
      // The bridge's stale latest-node fallback isn't a correction to a completed window.
      if (old?.valid && sample.stale && !sample.complete && sample.capture_timing_valid === true &&
          !(sample.kernel_drop_count > 0) && sample.capture_loss_status !== "detected") continue;
      const values = Object.fromEntries(SERIES.map(spec => [spec.key, sample[`${spec.key}_bytes_per_second`]]));
      if (Number.isFinite(sample.unclassified_tx_bytes_per_second)) {
        values.unclassified = sample.unclassified_tx_bytes_per_second;
      }
      const captureProblem = window.ACTTrafficRates.captureIssue(sample, true);
      const valid = !captureProblem &&
        Object.values(values).every(v => Number.isFinite(v) && v >= 0);
      const latest = entry.latestEnd ?? -Infinity;
      const labels = old?.labels || (end > latest ? entry.pendingMarkers.splice(0) : []);
      entry.windows.set(end, {sample, values, valid, captureProblem, labels});
      entry.latestEnd = Math.max(latest, end);
      if (entry.windows.size > MAX_POINTS) entry.windows.delete(Math.min(...entry.windows.keys()));
      changed.add(entry);
    }
    changed.forEach(redraw);
    if (changed.size) syncGraphBottomToPanel();
  }

  window.addEventListener("act-dashboard-message", ({detail: msg}) => {
    if (msg.type === "traffic_stats" && msg.data) {
      handleTrafficSamples([msg.data]);
    } else if (msg.type === "resolution_change") {
      const mode = (msg.resolution_mode || "").toLowerCase();
      domains.forEach(entry => entry.pendingMarkers.push(MODE_LABELS[mode] || mode.charAt(0).toUpperCase()));
    }
  });

  let refreshing = false;
  async function refreshTraffic() {
    if (refreshing) return;
    refreshing = true;
    try {
      const response = await fetch(REST_URL + (showInfrastructure ? "&nodes=1" : ""), {cache: "no-store"});
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      if (Array.isArray(data.node_windows)) {
        window.dispatchEvent(new CustomEvent("act-node-rate-windows", {detail: data.node_windows}));
      }
      // Older bridges return only the latest snapshot.
      handleTrafficSamples(data.windows ?? data);
    } catch (error) {
      console.warn("Traffic refresh failed", error);
    } finally {
      refreshing = false;
    }
  }

  window.addEventListener("resize", syncGraphBottomToPanel);
  if (infraToggle) {
    infraToggle.checked = false;
    infraToggle.addEventListener("change", () => {
      showInfrastructure = infraToggle.checked;
      panel.hidden = !showInfrastructure;
      domains.forEach(redraw);
      syncGraphBottomToPanel();
    });
  }
  setInterval(() => {
    refreshTraffic();
    domains.forEach(redraw);
    syncGraphBottomToPanel();
  }, 2000);
  syncGraphBottomToPanel();

  refreshTraffic();
})();
