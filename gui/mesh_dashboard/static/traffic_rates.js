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

// Shared capture-time rate validation and duration-weighted averages.
(function () {
  "use strict";
  const WINDOW_MS = 3000;

  function captureIssue(sample, network = false) {
    if (!sample || sample.schema_version < 3 || sample.timestamp_basis !== "capture") {
      return "Capture-time monitor required";
    }
    if (!Number.isFinite(sample.interval_ms) || sample.interval_ms <= 0 ||
        !Number.isFinite(sample.capture_timestamp) ||
        sample.capture_window_start_ms !== sample.capture_timestamp - sample.interval_ms ||
        !Number.isFinite(sample.reported_at_ms) || sample.reported_at_ms < sample.capture_timestamp) {
      return "Invalid capture window";
    }
    if (sample.capture_timing_valid !== true) return "Late capture rows";
    if (sample.kernel_drop_count > 0 || sample.capture_loss_status === "detected") {
      return "DDS capture incomplete";
    }
    if (network) {
      if (!sample.complete || !sample.windows_aligned) return "Waiting for aligned DDS captures";
      if (!(sample.tx_capture_complete ?? sample.capture_complete)) return "DDS capture incomplete";
    } else if (sample.capture_status !== "live" || sample.capture_gap ||
               sample.capture_invalid_rows_interval !== 0 ||
               sample.late_capture_packets_interval !== 0 ||
               sample.orphan_fragment_packets_interval !== 0 ||
               sample.incomplete_fragment_packets !== 0) {
      return "DDS capture incomplete";
    }
    return null;
  }

  function issue(sample, network = false, now = Date.now()) {
    const problem = captureIssue(sample, network);
    if (!sample) return problem;
    const expires = network ? sample.fresh_until_ms
      : Math.min(sample.reported_at_ms, sample.capture_timestamp + 3000) +
        Math.max(5000, sample.interval_ms * 3);
    if (sample.stale || (Number.isFinite(expires) && now > expires)) return "DDS capture stale";
    return problem || (Number.isFinite(expires) ? null : "Invalid capture window");
  }

  class History {
    constructor(windowMs = WINDOW_MS, minWindowMs = windowMs) {
      this.windowMs = windowMs;
      this.minWindowMs = Math.min(windowMs, minWindowMs);
      this.entries = [];
      this.restart = null;
      this.problem = `Warming ${Math.round(this.windowMs / 1000)}s capture window`;
    }

    add(sample, values, problem = issue(sample)) {
      const previous = this.entries.at(-1);
      if (previous && sample.capture_timestamp < previous.end) return false;
      if (problem || !Object.values(values).every(value => Number.isFinite(value) && value >= 0)) {
        this.entries = [];
        this.problem = problem || "DDS counters unavailable";
        return false;
      }
      const replace = previous && sample.capture_timestamp === previous.end;
      if (sample.capture_restarts !== this.restart ||
          (previous && !replace && sample.capture_window_start_ms !== previous.end)) {
        this.entries = [];
      }
      const row = {start: sample.capture_window_start_ms, end: sample.capture_timestamp, values};
      if (replace && this.entries.length) this.entries[this.entries.length - 1] = row;
      else this.entries.push(row);
      this.entries = this.entries.filter(entry => entry.end > row.end - this.windowMs);
      this.restart = sample.capture_restarts;
      this.problem = row.end - this.entries[0].start < this.minWindowMs
        ? `Warming ${Math.round(this.windowMs / 1000)}s capture window` : null;
      return true;
    }

    rate(field) {
      if (this.problem) return null;
      const latestEnd = this.entries.at(-1).end;
      const cutoff = latestEnd - this.windowMs;
      let totalDuration = 0;
      let weighted = 0;
      for (const entry of this.entries) {
        const dur = entry.end - Math.max(cutoff, entry.start);
        if (dur > 0) {
          totalDuration += dur;
          weighted += entry.values[field] * dur;
        }
      }
      return totalDuration > 0 ? weighted / totalDuration : null;
    }
  }

  window.ACTTrafficRates = {captureIssue, issue, History};
})();
