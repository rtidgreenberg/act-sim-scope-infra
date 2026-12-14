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

// The dashboard bridge owns restarts. Never address a runtime service directly.
(() => {
  "use strict";
  const endpoint = "/api/platform_restart";
  const tracking = new Map();
  const records = new Map();
  const retiredRuns = new Set();
  let runId, epoch = 0, revision = -1, snapshotRevision = -1;
  let menu = null;

  function pending(record) {
    return record && ["restarting", "recovering"].includes(record.state);
  }

  function awaitingCapture(record) {
    // A terminal status may precede the final capture rows. Missing baseline
    // bytes, however, must not keep this browser polling indefinitely.
    return Number.isFinite(record?.started_at_ms) && record.measurement?.complete === false &&
      Date.now() < record.started_at_ms + (record.measurement.seconds + 5) * 1000;
  }

  function validRecord(record) {
    return typeof record?.platform_node === "string" && Number.isFinite(record.requested_at_ms) &&
      (record.started_at_ms === null || Number.isFinite(record.started_at_ms));
  }

  function validVersion(data) {
    return Number.isSafeInteger(data?.revision) && data.revision >= 0 &&
      (typeof data.run_id === "string" || data.run_id === null);
  }

  function acceptVersion(data, requestEpoch) {
    if (runId !== data.run_id) {
      // An old HTTP response may arrive after a new run's first socket frame.
      if (requestEpoch !== epoch || retiredRuns.has(data.run_id)) return false;
      if (runId) retiredRuns.add(runId);
      runId = data.run_id;
      epoch++;
      revision = snapshotRevision = -1;
      records.clear();
      for (const view of tracking.values()) {
        view.record = null;
        view.available = false;
        view.detailRevision = -1;
        view.actionError = view.error = "";
      }
    }
    if (data.revision < revision) return false;
    revision = data.revision;
    return true;
  }

  function notify() {
    window.dispatchEvent(new Event("act-platform-restart"));
  }

  function applySnapshot(data, requestEpoch) {
    const previousRun = runId;
    if (!validVersion(data) || !Array.isArray(data.experiments) || !data.experiments.every(validRecord) ||
        !acceptVersion(data, requestEpoch) || snapshotRevision === revision) return;
    snapshotRevision = revision;
    records.clear();
    for (const record of data.experiments) records.set(record.platform_node, record);
    for (const view of tracking.values()) {
      if (view.detailRevision === revision) continue;
      const record = records.get(view.id);
      if (record?.requested_at_ms !== view.record?.requested_at_ms) view.actionError = "";
      view.record = record || null;
      render(view);
      if (menu?.view === view && (runId !== previousRun || pending(record)) &&
          !view.timer && !view.request) request(view);
    }
    notify();
  }

  let refreshing = false;
  async function refreshSnapshot() {
    if (refreshing) return;
    refreshing = true;
    const requestEpoch = epoch;
    try {
      const response = await fetch("/api/platform_restarts", {cache: "no-store", signal: AbortSignal.timeout(10000)});
      if (response.ok) applySnapshot(await response.json(), requestEpoch);
    } catch { /* Keep the last known state during bridge outages. */ }
    finally { refreshing = false; }
  }

  function render(view) {
    if (menu?.view !== view) return;
    const {root, ask, confirmation, status} = menu;
    root.hidden = !view.available && !view.record && !view.actionError && !view.error;
    ask.hidden = !view.available || !confirmation.hidden;
    ask.disabled = Boolean(view.request || view.timer || pending(view.record));
    const r = view.record;
    const lines = r ? [`${r.platform_node}: ${r.state}${r.message ? ` — ${r.message}` : ""}`] : [];
    if (r?.measurement) {
      const m = r.measurement;
      lines.push(`Discovery TX (${m.seconds} s each) · node / fleet`);
      for (const [label, period] of [["Before", m.before], ["After", m.after]]) {
        const bytes = value => Number.isFinite(value) ? `${value.toLocaleString()} B` :
          (label === "After" && !m.complete && (pending(r) || awaitingCapture(r)) ?
            "pending / unavailable" : "unavailable");
        lines.push(`${label}: ${bytes(period?.node_bytes)} / ${bytes(period?.fleet_bytes)}`);
      }
    }
    if (view.actionError) lines.push(view.actionError);
    if (view.error) lines.push(view.error);
    status.textContent = lines.join("\n");
  }

  async function request(view, post = false) {
    if (view.request) return;
    view.request = true;
    const requestEpoch = epoch;
    let superseded = false;
    if (post) view.actionError = "";
    render(view);
    try {
      const response = await fetch(post ? endpoint : `${endpoint}?platform_node=${encodeURIComponent(view.id)}`,
        {method: post ? "POST" : "GET", cache: "no-store", signal: AbortSignal.timeout(10000),
          ...(post ? {headers: {"Content-Type": "application/json"},
            body: JSON.stringify({platform_node: view.id})} : {})});
      const data = await response.json().catch(() => null);
      if (!response.ok) throw new Error(data?.error || `HTTP ${response.status}`);
      if (!validVersion(data) || typeof data.available !== "boolean" ||
          (data.experiment !== null && (!validRecord(data.experiment) ||
            data.experiment.platform_node !== view.id))) throw new Error("Invalid restart status");
      if (!acceptVersion(data, requestEpoch)) { superseded = true; return; }
      const previous = view.record;
      view.available = data.available;
      view.record = data.experiment;
      view.detailRevision = revision;
      view.error = "";
      if (view.record?.requested_at_ms !== previous?.requested_at_ms) view.actionError = "";
      if (view.record) records.set(view.id, view.record);
      else records.delete(view.id);
      notify();
    } catch (error) {
      if (post) view.actionError = `Restart not confirmed: ${error.message}`;
      else {
        view.available = false;
        if (view.record) view.error = `Status unavailable: ${error.message}`;
      }
    } finally {
      view.request = false;
      if (pending(view.record) || awaitingCapture(view.record) || (post && view.actionError) ||
          (superseded && menu?.view === view)) {
        view.timer = setTimeout(() => { view.timer = null; request(view); }, 1500);
      } else if (menu?.view !== view) tracking.delete(view.id);
      render(view);
    }
  }

  function close() {
    const view = menu?.view;
    menu = null;
    if (view && !view.request && !view.timer) tracking.delete(view.id);
  }

  function open(parent, id) {
    close();
    const view = tracking.get(id) || {id, record: records.get(id)};
    tracking.set(id, view);
    const root = document.createElement("section");
    root.className = "platform-restart";
    root.innerHTML = `<button type="button">Restart platform…</button>
      <div hidden><p></p><button type="button">Confirm restart</button>
      <button type="button">Cancel</button></div><div role="status"></div>`;
    parent.append(root);
    const [ask, confirm, cancel] = root.querySelectorAll("button");
    const confirmation = confirm.parentElement;
    const status = root.querySelector('[role="status"]');
    confirmation.querySelector("p").textContent = `Restart ${id}? This resets its mission state.`;
    menu = {view, root, ask, confirmation, status};
    ask.onclick = () => { confirmation.hidden = false; render(view); cancel.focus(); };
    cancel.onclick = () => { confirmation.hidden = true; render(view); ask.focus(); };
    confirm.onclick = () => {
      if (menu?.view !== view || confirmation.hidden || !view.available || pending(view.record)) return;
      confirmation.hidden = true;
      request(view, true);
    };
    render(view);
    if (!view.timer) request(view);
  }
  const restartAllBtn = document.getElementById("restart-all-platforms");
  let restartAllArmed = false;
  let restartAllArmTimer = null;
  let restartAllBusy = false;
  let restartAllErrTimer = null;
  let restartAllErr = "";

  function renderRestartAllBtn() {
    if (!restartAllBtn) return;
    const activeCount = Array.from(records.values()).filter(pending).length;
    if (restartAllBusy || activeCount > 0) {
      if (restartAllArmed) {
        restartAllArmed = false;
        if (restartAllArmTimer) { clearTimeout(restartAllArmTimer); restartAllArmTimer = null; }
      }
      restartAllBtn.textContent = activeCount > 0 ? `Restarting (${activeCount})…` : "Restarting…";
      restartAllBtn.disabled = true;
    } else if (restartAllArmed) {
      restartAllBtn.textContent = "Confirm Restart All?";
      restartAllBtn.style.background = "#7f1d1d";
      restartAllBtn.style.color = "#fff";
      restartAllBtn.disabled = false;
      return;
    } else if (restartAllErr) {
      restartAllBtn.textContent = "Restart failed";
      restartAllBtn.style.background = "#4c1d1d";
      restartAllBtn.style.color = "#fca5a5";
      restartAllBtn.disabled = false;
      return;
    } else {
      restartAllBtn.textContent = "Restart All";
      restartAllBtn.disabled = false;
    }
    restartAllBtn.style.background = "#2a1b19";
    restartAllBtn.style.color = "#f3a698";
  }

  function disarmRestartAll() {
    restartAllArmed = false;
    if (restartAllArmTimer) { clearTimeout(restartAllArmTimer); restartAllArmTimer = null; }
    renderRestartAllBtn();
  }

  if (restartAllBtn) {
    restartAllBtn.addEventListener("click", async () => {
      if (restartAllBusy || restartAllBtn.disabled) return;
      if (restartAllErrTimer) { clearTimeout(restartAllErrTimer); restartAllErrTimer = null; restartAllErr = ""; }
      if (!restartAllArmed) {
        restartAllArmed = true;
        renderRestartAllBtn();
        restartAllArmTimer = setTimeout(disarmRestartAll, 8000);
        return;
      }
      restartAllArmed = false;
      if (restartAllArmTimer) { clearTimeout(restartAllArmTimer); restartAllArmTimer = null; }
      restartAllBusy = true;
      renderRestartAllBtn();
      try {
        const resp = await fetch(endpoint, {
          method: "POST",
          cache: "no-store",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ all: true }),
          signal: AbortSignal.timeout(15000),
        });
        const data = await resp.json().catch(() => null);
        if (!resp.ok) throw new Error(data?.error || `HTTP ${resp.status}`);
        restartAllBtn.title = "Restart all active platform nodes simultaneously";
        if (data) applySnapshot(data, epoch);
      } catch (err) {
        restartAllErr = err.message;
        restartAllBtn.title = `Restart All failed: ${err.message}`;
        restartAllErrTimer = setTimeout(() => { restartAllErr = ""; restartAllErrTimer = null; renderRestartAllBtn(); }, 3000);
      } finally {
        restartAllBusy = false;
        renderRestartAllBtn();
      }
    });
  }

  window.ACTPlatformRestart = {open, close, isRestarting: id => Boolean(pending(records.get(id))),
    snapshot: () => ({runId, records: Array.from(records.values())})};
  window.addEventListener("act-platform-restart", renderRestartAllBtn);
  window.addEventListener("act-dashboard-message", ({detail}) => {
    if (detail.type === "platform_restarts") applySnapshot(detail.data, epoch);
  });
  refreshSnapshot();
  setInterval(refreshSnapshot, 3000);
})();
