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

// traffic_chart.js — WAN DDS traffic time-series sparklines (domain 200).
// Subscribes to "traffic_stats" WebSocket messages from mesh_bridge.py (which reads
// DomainTrafficStats published by debug/scripts/domain_traffic_monitor.py). Renders small canvas
// DDS/RTPS Ethernet frame rates when Infrastructure stats is enabled.
// The entire panel is hidden by default.

(function () {
  "use strict";

  const MAX_POINTS = 300;  // rolling visual history
  const RAW_HISTORY_LIMIT = MAX_POINTS + 15;  // extra raw seconds to seed 10s moving average at left edge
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
  const chartSelect = document.getElementById("bottom-chart-select");
  let showInfrastructure = false;
  let activeChartMode = "none"; // "none" | "delivery" | "recovery" | "traffic"
  if (!panel) return;
  panel.hidden = true;

  const CHANNEL_SPECS = [
    { key: "High_Event", label: "High_Event", color: "#f97316", dashed: false, reliable: true },
    { key: "High_State", label: "High_State", color: "#fbbf24", dashed: false, reliable: true },
    { key: "High_Periodic", label: "High_Periodic", color: "#fb7185", dashed: false, reliable: false },
    { key: "Low_Event", label: "Low_Event", color: "#38bdf8", dashed: true, reliable: true },
    { key: "Low_State", label: "Low_State", color: "#60a5fa", dashed: true, reliable: true },
    { key: "Low_Periodic", label: "Low_Periodic", color: "#818cf8", dashed: true, reliable: false },
  ];

  // Shared top toolbar inside #traffic-panel
  const toolbar = document.createElement("div");
  toolbar.className = "tp-toolbar";
  toolbar.innerHTML =
    `<div class="tp-mode-tabs" role="tablist" aria-label="Bottom chart mode">` +
      `<button type="button" class="tp-mode-tab" data-mode="delivery" role="tab" aria-selected="false">Channel Delivery (%)</button>` +
      `<button type="button" class="tp-mode-tab" data-mode="recovery" role="tab" aria-selected="false">Recovery Time (ms)</button>` +
      `<button type="button" class="tp-mode-tab" data-mode="traffic" role="tab" aria-selected="false">WAN Traffic (kbps)</button>` +
    `</div>` +
    `<div class="tp-toolbar-right">` +
      `<select class="tp-scope-select" aria-label="Filter chart by link"><option value="all">All links</option></select>` +
      `<button type="button" class="tp-close" title="Hide chart" aria-label="Hide chart">×</button>` +
    `</div>`;
  panel.appendChild(toolbar);

  const modeButtons = Array.from(toolbar.querySelectorAll(".tp-mode-tab"));
  const scopeSelect = toolbar.querySelector(".tp-scope-select");
  const closeBtn = toolbar.querySelector(".tp-close");

  // Channel Delivery (%) and Recovery Time (ms) view
  const channelView = document.createElement("div");
  channelView.className = "tp-channel-view";
  channelView.hidden = true;
  const channelLegend = document.createElement("div");
  channelLegend.className = "tp-subplot-label";
  const channelCanvas = document.createElement("canvas");
  channelCanvas.height = 132;
  channelCanvas.title = "Per-channel rolling 30s delivery completion (%) / recovery latency (ms)";
  channelView.append(channelLegend, channelCanvas);
  panel.appendChild(channelView);

  const DELIVERY_HISTORY_LIMIT = 150;
  const deliveryHistory = []; // [{ts, byScope: {all: {...}, "A|B": {...}}}]
  let selectedLinkScope = "all";
  let knownScopes = [];

  function syncGraphBottomToPanel() {
    if (!graphEl) return;
    const statusHeight = statusbarEl ? statusbarEl.getBoundingClientRect().height : 0;
    panel.style.bottom = `${Math.ceil(statusHeight)}px`;
    const panelHeight = !panel.hidden && panel.children.length ? panel.getBoundingClientRect().height : 0;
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
    el.hidden = activeChartMode !== "traffic";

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

    panel.appendChild(el);

    const entry = {
      labels: Object.fromEntries(SERIES.map(s =>
        [s.key, legendDiv.querySelector(`[data-series="${s.key}"]`)])),
      el,
      chartCanvas,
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
      let nearestIdx = -1;
      let nearestDist = Infinity;
      for (let i = 0; i < times.length; i++) {
        if (times[i] == null) continue;
        const dist = Math.abs(times[i] - t);
        if (dist < nearestDist) {
          nearestDist = dist;
          nearestIdx = i;
        }
      }
      const hasPoint = nearestIdx >= 0 && nearestDist <= 5000;
      const yOfVal = (value) => h - (value / scaleMax) * (h - topPad);
      const valueRows = [];
      if (hasPoint) {
        const px = xAt(times[nearestIdx]);
        for (const s of series) {
          const val = s.points[nearestIdx];
          if (Number.isFinite(val)) {
            const py = yOfVal(val);
            ctx.save();
            ctx.fillStyle = s.color;
            ctx.strokeStyle = "#171d25";
            ctx.lineWidth = 1.5 * dpr;
            ctx.beginPath();
            ctx.arc(px, py, 3 * dpr, 0, Math.PI * 2);
            ctx.fill();
            ctx.stroke();
            ctx.restore();
            valueRows.push({ color: s.color, text: `${s.label}: ${formatRate(val)}` });
          } else {
            valueRows.push({ color: s.color, text: `${s.label}: —` });
          }
        }
      }
      const clock = new Date(t).toISOString().slice(11, 19);
      const delta = entry.pin == null ? "" : ` · Δt: ${+(Math.abs(t - entry.pin) / 1000).toFixed(1)} s`;
      const headerText = `${clock} UTC${delta}`;
      ctx.font = `bold ${10 * dpr}px sans-serif`;
      let boxW = ctx.measureText(headerText).width;
      ctx.font = `${9.5 * dpr}px sans-serif`;
      for (const row of valueRows) {
        boxW = Math.max(boxW, ctx.measureText(row.text).width + 10 * dpr);
      }
      const padX = 6 * dpr;
      const padY = 4 * dpr;
      const lineH = 12 * dpr;
      const width = boxW + padX * 2;
      const boxH = padY * 2 + lineH * (1 + valueRows.length);
      const preferRight = xAt(t) + 6 * dpr;
      const left = preferRight + width <= w
        ? Math.max(0, preferRight)
        : Math.max(0, xAt(t) - width - 6 * dpr);
      const top = Math.max(2 * dpr, Math.min(h - boxH - 2 * dpr, topPad));
      ctx.save();
      ctx.fillStyle = "rgba(23, 29, 37, 0.94)";
      ctx.strokeStyle = "#3a4658";
      ctx.lineWidth = 1 * dpr;
      ctx.fillRect(left, top, width, boxH);
      ctx.strokeRect(left, top, width, boxH);
      ctx.textAlign = "left";
      ctx.font = `bold ${10 * dpr}px sans-serif`;
      ctx.fillStyle = "#d7efff";
      ctx.fillText(headerText, left + padX, top + padY + 9 * dpr);
      ctx.font = `${9.5 * dpr}px sans-serif`;
      valueRows.forEach((row, idx) => {
        const ry = top + padY + lineH * (idx + 1) + 9 * dpr;
        ctx.fillStyle = row.color;
        ctx.fillRect(left + padX, ry - 6 * dpr, 6 * dpr, 6 * dpr);
        ctx.fillStyle = "#e6edf5";
        ctx.fillText(row.text, left + padX + 10 * dpr, ry);
      });
      ctx.restore();
    }
  }

  function scaleCeiling(bytesPerSecond) {
    if (bytesPerSecond <= 0) return 1;
    const kbps = bytesPerSecond * 8 / 1000;
    const step = 10 ** Math.floor(Math.log10(kbps)) / 4;
    return Math.ceil(kbps / step) * step * 125;
  }

  const REST_URL = "/api/traffic_stats?history=1";
  const TRAFFIC_AVG_WINDOW_MS = 10000;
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
    const pointCovered = [];
    const rates = new window.ACTTrafficRates.History(TRAFFIC_AVG_WINDOW_MS, 3000);
    let recentValid = [];
    let prevRestarts = null;
    let previousEnd = null;
    let fullWindowPoints = 0;
    for (const end of times) {
      const {sample, values, valid, captureProblem, labels} = entry.windows.get(end);
      const gap = previousEnd !== null && previousEnd !== sample.capture_window_start_ms;
      if (gap) {
        pointTimes.push(null);
        pointCovered.push(0);
        recentValid = [];
      }
      pointTimes.push(end);
      let coveredDur = 0;
      if (valid) {
        if (sample.capture_restarts !== prevRestarts) recentValid = [];
        prevRestarts = sample.capture_restarts;
        const winStart = Number.isFinite(sample.capture_window_start_ms)
          ? sample.capture_window_start_ms : (end - (sample.interval_ms || 1000));
        recentValid.push({ start: winStart, end, values });
        const cutoff = end - TRAFFIC_AVG_WINDOW_MS;
        recentValid = recentValid.filter(w => w.end > cutoff);
        for (const w of recentValid) {
          const dur = w.end - Math.max(cutoff, w.start);
          if (dur > 0) coveredDur += dur;
        }
        if (coveredDur >= TRAFFIC_AVG_WINDOW_MS) fullWindowPoints++;
      } else {
        recentValid = [];
        prevRestarts = null;
      }
      pointCovered.push(coveredDur);
      for (const line of series) {
        if (gap) line.points.push(null);
        if (!valid) {
          line.points.push(null);
          continue;
        }
        const cutoff = end - TRAFFIC_AVG_WINDOW_MS;
        let totalDur = 0;
        let weighted = 0;
        for (const w of recentValid) {
          const dur = w.end - Math.max(cutoff, w.start);
          if (dur > 0) {
            totalDur += dur;
            weighted += w.values[line.key] * dur;
          }
        }
        const smoothed = totalDur > 0 ? weighted / totalDur : values[line.key];
        line.points.push(smoothed);
      }
      for (const label of labels) markers.push({label, time: end});
      if (end > s.capture_timestamp - TRAFFIC_AVG_WINDOW_MS) rates.add(sample, values, captureProblem);
      previousEnd = end;
    }
    // Once full 10s-averaged points exist, trim the under-averaged left warm-up prefix
    // so a raw 1s burst at the left edge never spikes the Y-axis scale.
    let plotTimes = pointTimes;
    let plotStartTime = entry.windows.get(times[0]).sample.capture_window_start_ms ?? times[0];
    if (fullWindowPoints >= 2) {
      const firstFullIdx = pointCovered.findIndex(d => d >= TRAFFIC_AVG_WINDOW_MS);
      if (firstFullIdx > 0) {
        plotTimes = pointTimes.slice(firstFullIdx);
        for (const line of series) line.points = line.points.slice(firstFullIdx);
        const firstPlotted = plotTimes.find(t => t != null);
        if (firstPlotted != null) {
          const firstSample = entry.windows.get(firstPlotted)?.sample;
          plotStartTime = firstSample?.capture_window_start_ms ?? firstPlotted;
        }
      }
    }
    for (const line of series) {
      for (const v of line.points) {
        if (Number.isFinite(v)) line.peakRate = Math.max(line.peakRate, v);
      }
    }
    drawCombinedSparkline(entry, series, plotTimes, plotStartTime, markers);
    const problem = window.ACTTrafficRates.issue(s, true) || rates.problem;
    const coverage = s.expected_observer_count == null ? "" :
      `${s.observer_count}/${s.expected_observer_count} nodes`;
    const drops = s.kernel_drop_count != null ? `Capture drops: ${s.kernel_drop_count}` :
      (s.capture_loss_status === "detected" ? "Capture drops detected; total unknown" : "Capture drops: unknown");
    entry.labels.tx.title = [coverage, drops].filter(Boolean).join(" | ");
    for (const spec of SERIES) {
      entry.labels[spec.key].querySelector(".tp-subplot-average").textContent = problem
        ? "unavailable" : `10s avg ${formatRate(rates.rate(spec.key))}`;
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
      if (entry.windows.size > RAW_HISTORY_LIMIT) entry.windows.delete(Math.min(...entry.windows.keys()));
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

  function setChartMode(mode) {
    activeChartMode = (mode === "delivery" || mode === "recovery" || mode === "traffic") ? mode : "none";
    showInfrastructure = activeChartMode === "traffic";
    if (infraToggle && infraToggle.checked !== showInfrastructure) {
      infraToggle.checked = showInfrastructure;
      infraToggle.dispatchEvent(new Event("change"));
    }
    if (chartSelect && chartSelect.value !== activeChartMode) chartSelect.value = activeChartMode;
    panel.hidden = activeChartMode === "none";
    modeButtons.forEach(btn => btn.setAttribute("aria-selected", String(btn.dataset.mode === activeChartMode)));
    scopeSelect.hidden = activeChartMode === "traffic";
    channelView.hidden = !(activeChartMode === "delivery" || activeChartMode === "recovery");
    domains.forEach(entry => {
      entry.el.hidden = activeChartMode !== "traffic";
      if (activeChartMode === "traffic") redraw(entry);
    });
    if (activeChartMode === "delivery" || activeChartMode === "recovery") {
      refreshDeliveryHistory().then(drawChannelChart);
    }
    syncGraphBottomToPanel();
  }

  modeButtons.forEach(btn => btn.addEventListener("click", () => setChartMode(btn.dataset.mode)));
  closeBtn.addEventListener("click", () => setChartMode("none"));
  if (chartSelect) {
    chartSelect.addEventListener("change", () => setChartMode(chartSelect.value));
  }
  scopeSelect.addEventListener("change", () => {
    selectedLinkScope = scopeSelect.value || "all";
    drawChannelChart();
  });

  function pairScopeKey(a, b) {
    return a < b ? `${a}|${b}` : `${b}|${a}`;
  }

  function aggregateDeliveryRows(rows) {
    const scopes = { all: {} };
    const scopeNames = new Set();
    for (const row of rows || []) {
      if (row.coverage_complete !== true) continue;
      const topic = row.topic;
      if (!CHANNEL_SPECS.some(c => c.key === topic)) continue;
      const src = row.source || "";
      const dst = row.recipient || "";
      const keys = ["all"];
      if (src && dst) {
        const pkey = pairScopeKey(src, dst);
        keys.push(pkey);
        scopeNames.add(pkey);
      }
      for (const k of keys) {
        const map = scopes[k] || (scopes[k] = {});
        const cur = map[topic] || (map[topic] = { settled: 0, rx: 0, recSamples: 0, recWeightedMs: 0 });
        cur.settled += Number(row.settled || 0);
        cur.rx += Number(row.settled_received || 0);
        const rec = Number(row.recovered_samples || 0);
        if (rec > 0 && Number.isFinite(row.avg_recovery_ms)) {
          cur.recSamples += rec;
          cur.recWeightedMs += rec * Number(row.avg_recovery_ms);
        }
      }
    }
    const result = {};
    for (const [scopeKey, topicMap] of Object.entries(scopes)) {
      result[scopeKey] = {};
      for (const [topic, agg] of Object.entries(topicMap)) {
        result[scopeKey][topic] = {
          pct: agg.settled > 0 ? Math.min(100, Math.max(0, (100 * agg.rx) / agg.settled)) : null,
          recoveryMs: agg.recSamples > 0 ? agg.recWeightedMs / agg.recSamples : null,
          settled: agg.settled,
          recSamples: agg.recSamples,
        };
      }
    }
    return { byScope: result, scopeNames: Array.from(scopeNames).sort() };
  }

  function syncScopeOptions(names) {
    const joined = names.join(",");
    if (joined === knownScopes.join(",")) return;
    knownScopes = names;
    const prev = selectedLinkScope;
    scopeSelect.replaceChildren();
    const allOpt = document.createElement("option");
    allOpt.value = "all";
    allOpt.textContent = "All links";
    scopeSelect.appendChild(allOpt);
    for (const key of names) {
      const [a, b] = key.split("|");
      const opt = document.createElement("option");
      opt.value = key;
      opt.textContent = `${a} ↔ ${b}`;
      scopeSelect.appendChild(opt);
    }
    selectedLinkScope = names.includes(prev) ? prev : "all";
    scopeSelect.value = selectedLinkScope;
  }

  let deliveryRefreshing = false;
  async function refreshDeliveryHistory() {
    if (deliveryRefreshing) return;
    deliveryRefreshing = true;
    try {
      const resp = await fetch("/api/delivery_stats?window_ms=30000", { cache: "no-store" });
      if (!resp.ok) return;
      const data = await resp.json();
      const { byScope, scopeNames } = aggregateDeliveryRows(data.rows || []);
      syncScopeOptions(scopeNames);
      deliveryHistory.push({ ts: Date.now(), byScope });
      if (deliveryHistory.length > DELIVERY_HISTORY_LIMIT) deliveryHistory.shift();
      if (activeChartMode === "delivery" || activeChartMode === "recovery") drawChannelChart();
    } catch (_err) {
      // keep existing history on transient fetch error
    } finally {
      deliveryRefreshing = false;
    }
  }

  function drawChannelChart() {
    if (activeChartMode !== "delivery" && activeChartMode !== "recovery") return;
    const isRecovery = activeChartMode === "recovery";
    const specs = isRecovery ? CHANNEL_SPECS.filter(s => s.reliable) : CHANNEL_SPECS;
    const latest = deliveryHistory.length ? (deliveryHistory[deliveryHistory.length - 1].byScope[selectedLinkScope] || {}) : {};

    channelLegend.innerHTML = specs.map(spec => {
      const m = latest[spec.key];
      const valText = isRecovery
        ? (m && m.recoveryMs != null ? `${Math.round(m.recoveryMs)} ms` : "no retries")
        : (m && m.pct != null ? `${m.pct.toFixed(1)}%` : "idle");
      return `<span style="color:${spec.color}">${spec.label} <span class="tp-subplot-average">${valText}</span></span>`;
    }).join("");

    const dpr = window.devicePixelRatio || 1;
    const width = Math.max(300, Math.floor(channelCanvas.clientWidth || panel.clientWidth - 24));
    const height = 132;
    if (channelCanvas.width !== Math.floor(width * dpr) || channelCanvas.height !== Math.floor(height * dpr)) {
      channelCanvas.width = Math.floor(width * dpr);
      channelCanvas.height = Math.floor(height * dpr);
    }
    const ctx = channelCanvas.getContext("2d");
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, width, height);

    const padL = 44, padR = 12, padT = 10, padB = 20;
    const plotW = Math.max(10, width - padL - padR);
    const plotH = Math.max(10, height - padT - padB);

    let maxY = isRecovery ? 1000 : 100;
    if (isRecovery) {
      for (const pt of deliveryHistory) {
        const sc = pt.byScope[selectedLinkScope] || {};
        for (const spec of specs) {
          const v = sc[spec.key]?.recoveryMs;
          if (Number.isFinite(v) && v > maxY) maxY = v;
        }
      }
      maxY = Math.ceil(maxY / 500) * 500;
    }

    ctx.strokeStyle = GRID_COLOR;
    ctx.lineWidth = 1;
    ctx.fillStyle = TEXT_COLOR;
    ctx.font = "10px sans-serif";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    const ticks = isRecovery ? [0, maxY / 2, maxY] : [0, 50, 100];
    for (const tick of ticks) {
      const y = padT + plotH * (1 - tick / maxY);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();
      ctx.fillText(isRecovery ? `${Math.round(tick)}ms` : `${tick}%`, padL - 6, y);
    }

    const n = deliveryHistory.length;
    if (n > 0) {
      const xFor = i => padL + (n === 1 ? plotW : (i / (n - 1)) * plotW);
      for (const spec of specs) {
        ctx.save();
        ctx.strokeStyle = spec.color;
        ctx.lineWidth = spec.dashed ? 1.8 : 2.4;
        if (spec.dashed) ctx.setLineDash([5, 4]);
        ctx.beginPath();
        let started = false;
        for (let i = 0; i < n; i++) {
          const entry = deliveryHistory[i].byScope[selectedLinkScope]?.[spec.key];
          const val = isRecovery ? entry?.recoveryMs : entry?.pct;
          if (val == null || !Number.isFinite(val)) {
            started = false;
            continue;
          }
          const x = xFor(i);
          const y = padT + plotH * (1 - Math.max(0, Math.min(maxY, val)) / maxY);
          if (!started) { ctx.moveTo(x, y); started = true; }
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
        ctx.restore();
      }
      const firstTs = new Date(deliveryHistory[0].ts).toISOString().slice(11, 19);
      const lastTs = new Date(deliveryHistory[n - 1].ts).toISOString().slice(11, 19);
      ctx.fillStyle = TEXT_COLOR;
      ctx.textAlign = "left";
      ctx.textBaseline = "top";
      ctx.fillText(firstTs + "Z", padL, padT + plotH + 5);
      ctx.textAlign = "right";
      ctx.fillText(lastTs + "Z", width - padR, padT + plotH + 5);
    }
    ctx.restore();
  }

  new ResizeObserver(syncGraphBottomToPanel).observe(panel);
  window.addEventListener("resize", () => {
    if (activeChartMode === "delivery" || activeChartMode === "recovery") drawChannelChart();
    syncGraphBottomToPanel();
  });
  if (infraToggle) {
    infraToggle.checked = false;
    infraToggle.addEventListener("change", () => {
      setChartMode(infraToggle.checked ? "traffic" : "none");
    });
  }
  refreshDeliveryHistory();
  setInterval(() => {
    refreshTraffic();
    refreshDeliveryHistory();
    if (activeChartMode === "traffic") domains.forEach(redraw);
    syncGraphBottomToPanel();
  }, 2000);
  syncGraphBottomToPanel();

  refreshTraffic();
})();
