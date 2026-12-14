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

// mesh_graph.js — Phase 16 v1 mesh dashboard (docs/cpp_router/implementation-plan.md#phase-16,
// design: docs/cpp_router/gui-visualization.md). Renders the router mesh as seen from ONE
// node's admin LAN participant (colocated deployment, control_lan by default): one node per
// router identity ("<node>/<router>"), edges from the "who reports whom" relationships in
// ActRouterMeshStatus, arrows drawn in the direction the underlying RouterHealth/heartbeat
// traffic actually flows -- reporter <- subject, i.e. into whichever node received/"heard"
// it (2026-07-23; see upsertEdge's comment) -- not observer -> peer as a query/ownership
// arrow would read. Trusts presence/overall_state as authoritative -- never recomputes
// liveliness timing client-side (Tenet 9).
//
// LAN-side, not WAN (scope correction, 2026-07-21 -- see docs/cpp_router/gui-visualization.md
// for why): ActRouterMeshStatus is the LAN aggregate roster -- each entry is a
// peer's COMPLETE last RouterHealth summary (not the WAN topic's trimmed peers_seen refs),
// so this page gets "full resolution" per-node detail plus, as a bonus, each peer's own
// embedded peers_seen roster -- enough to reconstruct the fuller multi-hop graph, not just
// a star centered on the observing node, from a single LAN vantage point.
//
// Data source: gui/mesh_dashboard/server/mesh_bridge.py, a small purpose-built DDS<->HTTP
// bridge that replaced RTI Web Integration Service (WIS) here -- see
// docs/cpp_router/mesh-dashboard-bridge-implementation-plan.md for why (three real WIS
// bugs: an XML config-parser name collision, a REST seed that could silently return stale
// empty data, and PUT/POST verb inconsistency). REST GET seed + WebSocket push, same as
// before, but a plain `{"data": {...}}` envelope on both instead of WIS's REST1/bind-HELLO
// protocol. Assumes this page is served by the bridge's own static handler (same-origin), so
// host/port are read from window.location rather than hardcoded.

(function () {
  "use strict";

  const HTTP_ORIGIN = `${location.protocol}//${location.host}`;
  const WS_ORIGIN = `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}`;
  const REST_URL = `${HTTP_ORIGIN}/api/mesh_status`;
  const LINK_STATS_URL = `${HTTP_ORIGIN}/api/link_stats`;
  const WIRE_DELIVERY_URL = `${HTTP_ORIGIN}/api/delivery_stats`;
  const LINK_THRESHOLDS_URL = `${HTTP_ORIGIN}/api/link_thresholds`;
  let linkThresholds = {
    low_loss_pct: 5.0,
    low_nacks_per_interval: 1,
    low_uncommitted: 1,
    low_rtt_ms: 350,
    medium_loss_pct: 25.0,
    medium_nacks_per_interval: 3,
    medium_uncommitted: 5,
    medium_rtt_ms: 750,
  };
  let wireLossByPair = new Map();
  let wireLossFreshUntil = 0;
  const timeoutValidUntil = new Map();
  const WS_URL = `${WS_ORIGIN}/ws`;
  const ASSIGN_URL = `${HTTP_ORIGIN}/api/team_assignment`;
  const PLATFORM_TOPICS_URL = `${HTTP_ORIGIN}/api/platform_topics`;
  const REST_REFRESH_MS = 500;
  let websocketConnected = false;

  // Topology source is line style / metadata; edge color carries observed link state from
  // ActRouterLinkStats so operators can tell who is receiving traffic and whether counters
  // show degradation.
  const EDGE_SOURCE_COLOR = {
    mesh_status: "#3aa655",
    peers_seen: "#3a7bd9",
  };
  const EDGE_HEALTH_COLOR = {
    healthy: "#75c991",
    degraded: "#e0b84d",
    reliable: "#ff9138",
    impaired: "#e6553a",
    unknown: "#8a94a6",
  };
  // Node color reuses the exact same hue mapping as edge color (2026-07-23, user ask): green
  // always means "direct" (this dashboard has the node's own RouterHealth, same as a
  // mesh_status edge), blue always means "relayed/secondhand" (only known via another peer's
  // embedded peers_seen roster, same as a peers_seen edge) -- one consistent color language
  // across nodes and edges instead of two unrelated palettes.
  const OBSERVER_NODE_COLOR = "#e0b84d";
  const KNOWN_NODE_COLOR = EDGE_SOURCE_COLOR.mesh_status;
  const PLACEHOLDER_NODE_COLOR = EDGE_SOURCE_COLOR.peers_seen;
  const RECONNECT_DELAY_MS = 3000;
  const WAN_FILTER_REPORT_STALE_MS = 8000;
  const WAN_FILTER_SNAPSHOT_STALE_MS = 35000;
  const LINK_MESSAGE_AGE_WARN_MS = 5000;
  const HEARTBEAT_RTT_MAX_AGE_MS = 32000;

  const topicViews = new Map();
  const pendingWrites = new Set();
  let latestLinkStatsRows = [];
  const knownLinkPairs = new Map();
  const MAX_ACTIVITY_ENTRIES = 100;
  const ACTIVITY_SAMPLE_LIMIT = 500;
  const ACTIVITY_STORAGE_KEY = "act.mesh.linkActivity.v1";
  const activityEntries = loadPersistedActivity();
  const seenActivitySamples = new Set(activityEntries.map((entry) => entry.sampleKey).filter(Boolean));
  const seenActivityTopics = new Set(activityEntries.map((entry) => entry.topicName).filter(Boolean));
  let activitySequence = activityEntries.reduce((maxId, entry) => Math.max(maxId, Number(entry.id || 0)), 0);
  let activityFilter = "all";
  let activityTopicFilter = "all";
  let activityPlatformFilter = "all";

  // Edge decay: fade an edge toward EDGE_MIN_OPACITY as it ages, floor reached at the
  // configured system presence timeout (populated from /api/system_config, defaulting to
  // 300 s to match WAN_TIMEOUT_SEC). asOfMs is the wall-clock point the edge's data was
  // last known-current, not when a 500 ms mesh-status tick arrived.
  const DEFAULT_EDGE_DECAY_WINDOW_MS = 300000;
  let edgeDecayWindowMs = DEFAULT_EDGE_DECAY_WINDOW_MS;
  const EDGE_MIN_OPACITY = 0.15;
  const EDGE_DECAY_TICK_MS = 1000;

  function parsePresenceTimeoutMs(config) {
    const sections = Array.isArray(config?.sections) ? config.sections : [];
    const presence = sections.find((s) => s && s.id === "presence");
    const rows = Array.isArray(presence?.rows) ? presence.rows : [];
    const row = rows.find((r) => Array.isArray(r) && /to DEAD\b/i.test(String(r[0] || "")));
    if (!row) return null;
    const text = String(row[1] || "");
    const parens = text.match(/\((\d+(?:\.\d+)?)\s*s\)/i);
    if (parens) return Math.round(Number(parens[1]) * 1000);
    const secs = text.match(/(\d+(?:\.\d+)?)\s*s\b/i);
    if (secs) return Math.round(Number(secs[1]) * 1000);
    const mins = text.match(/(\d+(?:\.\d+)?)\s*min\b/i);
    if (mins) return Math.round(Number(mins[1]) * 60000);
    return null;
  }

  function edgeOpacityFor(asOfMs, healthState, now = Date.now()) {
    if (asOfMs == null) return 1;
    const windowMs = edgeDecayWindowMs > 0 ? edgeDecayWindowMs : DEFAULT_EDGE_DECAY_WINDOW_MS;
    const frac = Math.max(0, Math.min(1, (now - asOfMs) / windowMs));
    return Math.max(1 - frac * (1 - EDGE_MIN_OPACITY), minOpacityForHealth(healthState));
  }

  // Pin the C2/control node at a fixed spot above the force-directed layout, per the
  // user's "simplify the GUI" ask -- a minimal anchor rather than switching the whole
  // graph to vis's hierarchical layout (which would misrepresent this mesh's peer-to-peer
  // edges as parent/child ranks). The observer node IS the C2/control node here, always --
  // mesh_bridge.py defaults to control_lan (domain 20), so whichever router's admin LAN
  // participant the bridge subscribes to is definitionally the control node (see
  // mesh-dashboard-bridge-implementation-plan.md). RouterHealth.role ("control" vs
  // "platform", RouterAdminTypes.idl) is also checked on peers as a defense-in-depth
  // fallback, though in this dashboard's fixed control_lan deployment a peer can never
  // legitimately carry role "control" -- only the observer can. x for the peer-role case
  // is a deterministic hash of the node id (same technique as colorForTeam) so multiple
  // control-role nodes don't land on top of each other.
  const C2_PIN_X = 0;
  const C2_PIN_Y = -91;
  const C2_PIN_X_SLOTS = 5;
  const C2_PIN_X_SPACING = 220;
  const OBSERVER_PIN_FIELDS = { x: C2_PIN_X, y: C2_PIN_Y, fixed: { x: true, y: true } };

  function c2PinFields(health) {
    if (!health || health.role !== "control") return null;
    const id = health.router;
    let hash = 0;
    for (let i = 0; i < id.length; i++) hash = (hash * 31 + id.charCodeAt(i)) >>> 0;
    const slot = (hash % C2_PIN_X_SLOTS) - Math.floor(C2_PIN_X_SLOTS / 2);
    return { x: slot * C2_PIN_X_SPACING, y: C2_PIN_Y, fixed: { x: true, y: true } };
  }

  // Two-tier hierarchy (2026-07-23, "C2 on top, platforms below"): pin every non-control
  // node's y into a fixed band below C2, same anchor-not-engine approach as C2_PIN_Y above
  // and for the same reason -- vis's real hierarchical layout mode derives rank from edge
  // direction, which would misrepresent a platform-to-platform peers_seen edge as a
  // parent/child relationship instead of a peer one.
  //
  // x used to be left physics-driven (barnesHut) so nodes would spread out within the row,
  // but with physics running continuously that meant nodes visibly jittered back and forth
  // forever hunting for equilibrium (reported 2026-07-23). Physics is now fully disabled
  // (see the `physics: { enabled: false }` network option below) and x is instead pinned
  // explicitly.
  //
  // First tried a center-out INSERTION-order scheme (2026-07-23, user ask: "start center,
  // left right alternate") -- 1st node seen at x=0, 2nd one slot right, 3rd one slot left,
  // etc. Reverted same day (user report: "not center aligned") -- that scheme is only
  // symmetric for an ODD node count; caught mid-discovery (or with an even final count) it's
  // off by exactly one slot, biased right, because "start at center" for node #1 leaves
  // nothing placed on the left until node #3 arrives. Sorting by id and recomputing every
  // node's x from scratch on every ingest (relayoutPlatformRow) instead guarantees a row
  // that's symmetric around C2's x=0 at ANY node count, not just odd ones, and it's
  // deterministic (same node set -> same layout) rather than dependent on discovery-order
  // timing. Nodes are never removed from the DataSet once seen (no nodes.remove() anywhere
  // in this file) -- the row only ever grows, so relayouting on every ingest is cheap and
  // simply idempotent when the set hasn't changed.
  const PLATFORM_PIN_Y = 35;
  const PLATFORM_PIN_X_SPACING = 210; // 140 * 1.5 (2026-07-23, user ask: widen 50%)
  const PLATFORM_ROW_Y_FIELDS = { y: PLATFORM_PIN_Y, fixed: { x: true, y: true } };
  const nodeRates = new Map(); // node name -> capture-time DDS rate history
  function reportedMissionState(node) {
    const view = topicViews.get(node.id);
    if (view && view.snapshot?.mission_state) return missionLabel(view.snapshot.mission_state);
    if (node.presence !== "PRESENCE_ALIVE") return "Unknown";
    const boat = missionFleet.get(node.id);
    const phase = boat?.mission?.phase || boat?.mission?.navigation_state || node.health?.receive_state;
    if (["TRANSIT", "ORBIT", "RTB", "HOLDING"].includes(phase)) return "Mission";
    if (["IDLE", "COMPLETE", "CANCELLED", "Init"].includes(phase)) return "Idle";
    return "Unknown";
  }

  function missionLabel(state) {
    return state === "Idle" || state === "Mission" ? state : "Unknown";
  }

  function relayoutPlatformRow() {
    const rowNodes = nodes.get({ filter: (node) => node.kind === "peer" || node.kind === "placeholder" });
    rowNodes.sort((left, right) => {
      const leftTeam = (left.teamNames || [])[0] || "";
      const rightTeam = (right.teamNames || [])[0] || "";
      if (!leftTeam && rightTeam) return 1;
      if (leftTeam && !rightTeam) return -1;
      return leftTeam.localeCompare(rightTeam) || String(left.id).localeCompare(String(right.id));
    });
    const n = rowNodes.length;
    if (!n) return;
    nodes.update(
      rowNodes.map((node, i) => ({
        id: node.id,
        x: (i - (n - 1) / 2) * PLATFORM_PIN_X_SPACING,
        y: PLATFORM_PIN_Y,
        fixed: { x: true, y: true },
      }))
    );
  }

  // Team-membership ring (follow-on to v1's presence-only graph, 2026-07-21). RouterHealth
  // now carries team_partition -- platform_wan's raw participant-partition set (D83's
  // single-mechanism design, absorbed from team_wan under D103, means it mixes the node's
  // own protected identity, an optional
  // team name, and any ad-hoc direct-peer-tap names, with NO structural tag telling them
  // apart). Classification happens here, not on the wire: subtract every identity we know
  // to be a node's own ("<node>/<router>" split on "/") and whatever's left is treated as
  // team name(s). A team deliberately or accidentally named the same as a real node's own
  // identity string will misclassify as "no team" -- a known, accepted edge case (see the
  // IDL comment on RouterHealth.team_partition), not a bug to chase here.
  const NO_TEAM_BORDER = "#3a3f4a";
  const TEAM_PALETTE = [
    "#e6553a", "#3aa1e6", "#e6c53a", "#8a4ae6",
    "#3ae6a1", "#e63a8a", "#a1e63a", "#3ae6e6",
  ];
  const FIXED_TEAM_COLORS = { A: "#3aa1e6", B: "#e6c53a", C: "#8a4ae6",
    TEAM_A: "#3aa1e6", TEAM_B: "#d2bd65", TEAM_C: "#a481d5" };
  const teamColors = new Map(); // team name -> assigned palette color
  const teamLegendEl = document.getElementById("team-legend");
  let lastTeamLegendSignature = "";
  const directLinksToggle = document.getElementById("toggle-direct-links");
  const relayedLinksToggle = document.getElementById("toggle-relayed-links");
  const infrastructureStatsToggle = document.getElementById("toggle-infrastructure-stats");
  infrastructureStatsToggle.checked = false;

  // Team filter (interactivity, 2026-07-21): click a team's legend chip to highlight only
  // that team's nodes (others dimmed). Multi-select — click several to widen the set;
  // click an active one to remove it; empty set = show everything. Filtering is a pure
  // client-side view over the same samples — it never changes what's subscribed.
  const activeTeamFilter = new Set();
  let selectedId = null;
  let selectedEdgeId = null;
  let selectedLinkKey = null;
  const DIM_OPACITY = 0.2;
  const HIGHLIGHT_DIM_OPACITY = 0.18;

  function edgeVisibleBySource(edge) {
    if (edge.source === "mesh_status") return directLinksToggle.checked;
    if (edge.source === "peers_seen") return relayedLinksToggle.checked;
    return true;
  }

  function minOpacityForHealth(state) {
    if (state === "impaired") return 0.75;
    if (state === "reliable") return 0.70;
    if (state === "degraded") return 0.55;
    return EDGE_MIN_OPACITY;
  }

  function widthForHealth(state) {
    if (state === "impaired") return 4;
    if (state === "degraded" || state === "reliable") return 3;
    return 2;
  }

  function selectedNeighborhood() {
    if (!selectedId) return null;
    const nodeIds = new Set([selectedId]);
    const edgeIds = new Set();
    // First pass: collect direct neighbors (edges touching the selected node).
    edges.get().forEach((e) => {
      if (e.from === selectedId || e.to === selectedId) {
        nodeIds.add(e.from);
        nodeIds.add(e.to);
        edgeIds.add(e.id);
      }
    });
    // Second pass: include edges BETWEEN neighbors (2-hop closure). This makes
    // inter-peer peers_seen links visible when the observer is selected — e.g.
    // clicking Control_20 shows the dashed Platform_30↔Platform_31 edge if both
    // are in the same team / WAN partition and can see each other.
    edges.get().forEach((e) => {
      if (nodeIds.has(e.from) && nodeIds.has(e.to)) {
        edgeIds.add(e.id);
      }
    });
    return { nodeIds, edgeIds };
  }

  function colorForTeam(team) {
    if (teamColors.has(team)) return teamColors.get(team);
    let hash = 0;
    for (let i = 0; i < team.length; i++) hash = (hash * 31 + team.charCodeAt(i)) >>> 0;
    const color = FIXED_TEAM_COLORS[team] || TEAM_PALETTE[hash % TEAM_PALETTE.length];
    teamColors.set(team, color);
    return color;
  }

  function formatTeamLabel(team) {
    if (team === "TEAM_A") return "Team A";
    if (team === "TEAM_B") return "Team B";
    if (team === "TEAM_C") return "Team C";
    return team.replace(/^TEAM_/, "Team ");
  }

  function syncTeamLegend() {
    if (!teamLegendEl) return;
    const counts = new Map();
    nodes.get().forEach((n) => {
      if (n.kind === "observer") return;
      (n.teamNames || []).forEach((team) => {
        counts.set(team, (counts.get(team) || 0) + 1);
      });
    });
    const activeTeams = [...counts.keys()].sort();
    for (const filtered of [...activeTeamFilter]) {
      if (!counts.has(filtered)) activeTeamFilter.delete(filtered);
    }
    const sig = activeTeams.map((t) => `${t}:${counts.get(t)}:${activeTeamFilter.has(t) ? 1 : 0}`).join("|");
    if (sig === lastTeamLegendSignature) return;
    lastTeamLegendSignature = sig;
    teamLegendEl.replaceChildren();
    activeTeams.forEach((team) => {
      const span = document.createElement("span");
      span.dataset.team = team;
      if (activeTeamFilter.has(team)) span.classList.add("active");
      const dot = document.createElement("i");
      dot.style.background = colorForTeam(team);
      span.append(dot, document.createTextNode(` ${formatTeamLabel(team)} (${counts.get(team)})`));
      span.addEventListener("click", () => {
        if (activeTeamFilter.has(team)) {
          activeTeamFilter.delete(team);
          span.classList.remove("active");
        } else {
          activeTeamFilter.add(team);
          span.classList.add("active");
        }
        lastTeamLegendSignature = "";
        applyViewFilters();
      });
      teamLegendEl.append(span);
    });
  }

  // Dim every node whose team set doesn't intersect the active filter. The observer node
  // (this vantage point) is always kept full — it's "you", relevant regardless of filter.
  // Empty filter = everything full. Called after every ingest so newly-arrived nodes
  // respect the current filter too.
  function applyViewFilters() {
    const nodeUpdates = [];
    const edgeUpdates = [];
    const neighborhood = selectedNeighborhood();
    nodes.get().forEach((n) => {
      let full = true;
      if (activeTeamFilter.size > 0 && n.kind !== "observer") {
        const teams = n.teamNames || [];
        full = teams.some((t) => activeTeamFilter.has(t));
      }
      if (neighborhood && !neighborhood.nodeIds.has(n.id)) full = false;
      nodeUpdates.push({ id: n.id, opacity: full ? 1 : (neighborhood ? HIGHLIGHT_DIM_OPACITY : DIM_OPACITY) });
    });
    edges.get().forEach((e) => {
      const sourceVisible = edgeVisibleBySource(e);
      const selectedVisible = !neighborhood || neighborhood.edgeIds.has(e.id);
      edgeUpdates.push({
        id: e.id,
        hidden: !(sourceVisible && selectedVisible),
        color: { color: e.baseColor, opacity: sourceVisible && selectedVisible ? e.currentOpacity || 1 : HIGHLIGHT_DIM_OPACITY },
        width: widthForHealth(e.healthState),
      });
    });
    if (nodeUpdates.length) nodes.update(nodeUpdates);
    if (edgeUpdates.length) edges.update(edgeUpdates);
  }

  function pairMatches(a, b, source, destination) {
    return (source === a && destination === b) || (source === b && destination === a);
  }

  function rejectionCount(row) {
    return Number(row.samples_rejected_local || 0) + Number(row.samples_rejected_remote || 0) + Number(row.out_of_range_rejected || 0);
  }

  function linkStatsIssueScore(row) {
    const t = linkThresholds;
    const rejects = rejectionCount(row);
    const nacks = nackCount(row);
    const pulled = Number(row.pulled_samples || 0);
    const uncomm = Number(row.uncommitted_samples || 0);
    const rttMs = (row.rtt_valid === true && row.rtt_last_us != null) ? Number(row.rtt_last_us) / 1000 : null;
    if (row.topic_stats?.some(s => s.reliable_match === true && rejectionCount(s) > 0)) return 2;
    if ((nacks > 0 && nacks >= t.medium_nacks_per_interval) ||
        (uncomm > 0 && uncomm >= t.medium_uncommitted) ||
        (rttMs != null && rttMs >= t.medium_rtt_ms)) return 2;
    if ((nacks > 0 && nacks >= t.low_nacks_per_interval) ||
        (uncomm > 0 && uncomm >= t.low_uncommitted) || pulled > 0 ||
        rejects > 0 || row.fragments_dropped > 0 ||
        (rttMs != null && rttMs >= t.low_rtt_ms)) return 1;
    return 0;
  }

  function receivedCount(row) {
    return Number(row.samples_received || 0) + Number(row.heartbeats_received || 0);
  }

  function sentCount(row) {
    return Number(row.pushed_samples || 0) + Number(row.heartbeats_sent || 0);
  }

  function directionSummariesForPair(a, b) {
    return linkRowsForPair(a, b).map((row) => {
      const observer = nodeNameOf(row.observer_router || "?");
      const peer = nodeNameOf(row.peer_router || "?");
      const issues = linkStatsIssueScore(row);
      const received = receivedCount(row);
      const sent = sentCount(row);
      const ageMs = linkStatsAgeMs(row);
      return { observer, peer, issues, received, sent, ageMs, row };
    });
  }

  function directionSummaryText(summary) {
    const state = summary.received > 0 ? "receiving" : "no receives this interval";
    const issueText = summary.issues >= 2 ? ", reliable repair/backlog" : summary.issues === 1 ? ", drops/rejections" : "";
    const ageText = summary.ageMs == null ? "" : `, age ${Math.round(summary.ageMs)} ms`;
    return `${summary.observer} received from ${summary.peer}: ${summary.received} rx, ${summary.sent} tx${issueText}${ageText} (${state})`;
  }

  function directionSummaryHtml(summary) {
    const state = summary.received > 0 ? "receiving" : "no receives this interval";
    const issueText = summary.issues >= 2 ? ", reliable repair/backlog" : summary.issues === 1 ? ", drops/rejections" : "";
    const ageText = summary.ageMs == null
      ? ""
      : `, <span class="message-age${summary.ageMs > LINK_MESSAGE_AGE_WARN_MS ? " warn" : ""}">age ${escHtml(Math.round(summary.ageMs))} ms</span>`;
    return `${escHtml(summary.observer)} received from ${escHtml(summary.peer)}: ${escHtml(summary.received)} rx, ${escHtml(summary.sent)} tx${escHtml(issueText)}${ageText} (${escHtml(state)})`;
  }

  function healthForPair(a, b) {
    const t = linkThresholds;
    const key = linkPairKey(a, b);
    if (performance.now() <= timeoutValidUntil.get(key)) return { state: "impaired", color: EDGE_HEALTH_COLOR.impaired, label: "peer timed out" };
    const directions = directionSummariesForPair(a, b);
    const wire = performance.now() < wireLossFreshUntil && wireLossByPair.get(key);
    const fresh = directions.filter(d => d.ageMs != null && d.ageMs <= LINK_MESSAGE_AGE_WARN_MS);
    const wireLossPct = wire && wire.settled > 0 ? (100 * wire.lost) / wire.settled : 0;
    if (wire?.reliableLost || (wireLossPct > 0 && wireLossPct >= t.medium_loss_pct) || fresh.some(d => d.issues === 2)) {
      const label = wire?.reliableLost ? `medium degradation (${wire.reliableLost} reliable missing)`
        : (wireLossPct > 0 && wireLossPct >= t.medium_loss_pct) ? `medium degradation (${wireLossPct.toFixed(0)}% wire loss)`
        : "medium degradation (NACKs / backlog / RTT)";
      return { state: "reliable", color: EDGE_HEALTH_COLOR.reliable, label };
    }
    if ((wireLossPct > 0 && wireLossPct >= t.low_loss_pct) || wire?.recovered || fresh.some(d => d.issues === 1)) {
      const label = (wireLossPct > 0 && wireLossPct >= t.low_loss_pct) ? `low degradation (${wireLossPct.toFixed(0)}% wire loss)`
        : wire?.recovered ? `low degradation (${wire.recovered} reliable recovered)`
        : "low degradation (light retries / RTT)";
      return { state: "degraded", color: EDGE_HEALTH_COLOR.degraded, label };
    }
    const receiving = fresh.filter(d => d.received > 0).length;
    if (!receiving) return { state: "unknown", color: EDGE_HEALTH_COLOR.unknown, label: !fresh.length ? "no fresh link stats" : "no receives this interval" };
    return { state: "healthy", color: EDGE_HEALTH_COLOR.healthy, label: `${receiving}/${directions.length} directions receiving` };
  }

  function topologyEvidenceForPair(a, b) {
    const sources = new Set();
    edges.get().forEach((edge) => {
      if (pairMatches(a, b, String(edge.from), String(edge.to)) && edge.source) sources.add(edge.source);
    });
    return sources;
  }

  function topologySourceLabel(source) {
    if (source === "mesh_status") return "direct mesh_status";
    if (source === "peers_seen") return "relayed peers_seen";
    return source || "link";
  }

  function edgeTitle(a, b, source, health = healthForPair(a, b)) {
    const directions = directionSummariesForPair(a, b);
    const directionText = directions.length ? `\n${directions.map(directionSummaryText).join("\n")}` : "";
    return `${a} <-> ${b}\nobserved health: ${health.label}\ntopology evidence: ${topologySourceLabel(source)}${directionText}`;
  }

  function restyleEdgesForHealth() {
    const updates = edges.get().map((edge) => {
      const health = healthForPair(String(edge.from), String(edge.to));
      return {
        id: edge.id,
        baseColor: health.color,
        healthState: health.state,
        healthLabel: health.label,
        title: edgeTitle(String(edge.from), String(edge.to), edge.source),
        currentOpacity: Math.max(edge.currentOpacity || 1, minOpacityForHealth(health.state)),
        color: { color: health.color, opacity: Math.max(edge.currentOpacity || 1, minOpacityForHealth(health.state)) },
        width: widthForHealth(health.state),
      };
    });
    if (updates.length) edges.update(updates);
    applyViewFilters();
  }

  // The wire's RouterHealth.router / observer_node+observer_router carry the full D79
  // "<node>/<router>" name-only identity, but this dashboard's graph nodes are keyed on just
  // the node half (2026-07-23, user ask: "only use node name as unique identifier -- we don't
  // need router name as well") -- valid here because this deployment is one router per node
  // (D79), so the node half alone is already unique. nodeNameOf() is the one place that split
  // happens, applied wherever a wire router-identity string becomes (or is looked up as) a
  // graph node id.
  function nodeNameOf(routerId) {
    const slash = String(routerId).indexOf("/");
    return slash > 0 ? routerId.slice(0, slash) : String(routerId);
  }

  function routerLabel(id) {
    return String(id);
  }

  function platformCircleLabel(id) {
    const match = /^Platform_(\d+)$/.exec(String(id));
    return match ? `P${match[1]}` : "";
  }

  function observerCircleLabel(id) {
    const match = /^Control_(\d+)$/.exec(String(id));
    return match ? "C2" : "";
  }

  window.ActMissionStyle = {
    teamColor: colorForTeam, unassignedColor: KNOWN_NODE_COLOR, controlColor: OBSERVER_NODE_COLOR,
  };

  // Every node id in the graph is now just the node name (nodeNameOf, above) -- which is
  // exactly what team_partition's protected/direct-tap entries contain too (D83:
  // "${node.name}"), so this is just "every id currently in the DataSet", no splitting needed.
  function knownNodeNames() {
    const names = new Set();
    nodes.get().forEach((n) => names.add(String(n.id)));
    return names;
  }

  // extraNodeNames covers this same sample's peers before they're written into `nodes`
  // (upsertMeshStatusSample processes one sample's peers in one pass, so the dataset may
  // not yet contain a sibling peer this one's team_partition happens to name as a direct tap).
  function deriveTeamNames(health, extraNodeNames) {
    if (!health || !Array.isArray(health.team_partition)) return [];
    const ownNode = health.router.slice(0, health.router.indexOf("/"));
    const known = knownNodeNames();
    return health.team_partition.filter(
      (entry) => entry !== ownNode && !known.has(entry) && !extraNodeNames.has(entry)
    );
  }

  function teamFill(teamNames) {
    return teamNames.length ? colorForTeam(teamNames[0]) : KNOWN_NODE_COLOR;
  }

  const statusEl = document.getElementById("status-text");
  const transportBadge = document.getElementById("transport-badge");
  let topologyStatus = "connecting…";
  function setStatus(text) {
    statusEl.textContent = text;
  }

  function setTransportState(state, label) {
    transportBadge.dataset.state = state;
    transportBadge.textContent = label;
  }

  const nodes = new vis.DataSet();
  const edges = new vis.DataSet();
  const network = new vis.Network(
    document.getElementById("graph"),
    { nodes, edges },
    {
      nodes: { shape: "dot", size: 16, font: { size: 13, color: "#e6e8eb" } },
      edges: { width: 2, smooth: { enabled: false } },
      physics: { enabled: false },
      interaction: { hover: false, selectConnectedEdges: false },
    }
  );
  // Expose for headless Playwright e2e tests (test_team_assignment_e2e.py) — lets
  // page.evaluate() call network.getPositions() / canvasToDOM() to find node coords.
  window.__network = network;
  infrastructureStatsToggle.addEventListener("change", () => network.redraw());
  window.addEventListener("act-platform-restart", () => network.redraw());

  function updateNodeRates(samples) {
    const changed = new Set();
    for (const sample of samples) {
      if (!sample?.observer || sample.domain_id !== 200) continue;
      const end = sample.capture_timestamp;
      let rates = nodeRates.get(sample.observer);
      if (rates && rates.sample.run_id !== sample.run_id) {
        if (end < rates.sample.capture_timestamp) continue;
        rates = null;
      }
      if (!rates) {
        rates = {sample, windows: new Map()};
        nodeRates.set(sample.observer, rates);
      }
      if (end <= rates.sample.capture_timestamp - 3000) continue;
      const old = rates.windows.get(end);
      // Finalized windows are immutable except for explicit late-frame invalidation.
      if (old && !(old.capture_timing_valid && sample.capture_timing_valid === false)) continue;
      rates.windows.set(end, sample);
      if (end >= rates.sample.capture_timestamp) rates.sample = sample;
      changed.add(rates);
    }
    for (const rates of changed) {
      rates.history = new window.ACTTrafficRates.History();
      for (const end of [...rates.windows.keys()].sort((a, b) => a - b)) {
        if (end <= rates.sample.capture_timestamp - 3000) {
          rates.windows.delete(end);
          continue;
        }
        const row = rates.windows.get(end);
        rates.history.add(row, {
          tx: Number.isFinite(row.tx_bytes) ? row.tx_bytes * 1000 / row.interval_ms : NaN,
          rx: Number.isFinite(row.rx_bytes) ? row.rx_bytes * 1000 / row.interval_ms : NaN,
        }, window.ACTTrafficRates.captureIssue(row));
      }
    }
    if (changed.size) network.redraw();
  }
  window.addEventListener("act-node-rate-windows", ({detail}) => updateNodeRates(detail));

  function formatNodeRate(bitsPerSec) {
    return `${(bitsPerSec / 1000).toFixed(0)} kb/s`;
  }

  function formatNodeRatePair(txBitsPerSec, rxBitsPerSec) {
    return `${(txBitsPerSec / 1000).toFixed(0)}/${(rxBitsPerSec / 1000).toFixed(0)} kbps`;
  }

  function nodeRateOverlayPosition(node, position, width, height) {
    if (node.kind === "observer") {
      // Keep C2 stats above the control node and out of the link fan-out.
      return { x: position.x - width / 2, y: position.y - (height + 30) };
    }
    // Keep platform stats below the node with extra clearance from curved peer links.
    return { x: position.x - width / 2, y: position.y + 82 };
  }

  let missionFleet = new Map();
  let missionSelected = new Set();
  window.addEventListener("act-mission-state", (event) => {
    missionFleet = new Map(event.detail.platforms.map((boat) => [boat.platform, boat]));
    missionSelected = new Set(event.detail.selected);
    network.redraw();
  });

  network.on("afterDrawing", (ctx) => {
    nodes.get({ filter: (node) => node.kind === "peer" }).forEach((node) => {
      const boat = missionFleet.get(node.id);
      const position = network.getPositions([node.id])[node.id];
      if (!boat || !position) return;
      ctx.save();
      ctx.strokeStyle = boat.squad ? colorForTeam(boat.squad) : KNOWN_NODE_COLOR;
      ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(position.x, position.y, 21, 0, Math.PI * 2); ctx.stroke();
      if (missionSelected.has(node.id)) {
        ctx.strokeStyle = "#d7efff"; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.arc(position.x, position.y, 25, 0, Math.PI * 2); ctx.stroke();
      }
      ctx.restore();
    });
    nodes.get({ filter: isPlatform }).forEach((node) => {
      const state = window.ACTPlatformRestart?.isRestarting(node.id) ? "Restarting" : reportedMissionState(node);
      const label = state.toUpperCase();
      const position = network.getPositions([node.id])[node.id];
      if (!position) return;
      ctx.save();
      ctx.font = "bold 9px sans-serif";
      const width = ctx.measureText(label).width + 12;
      const height = 17;
      const x = position.x - width / 2;
      const y = position.y - 34;
      ctx.fillStyle = state === "Mission" ? "#705a19" : "#505869";
      ctx.beginPath();
      ctx.roundRect(x, y, width, height, 4);
      ctx.fill();
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(label, position.x, y + height / 2);
      ctx.restore();
    });
    nodes.get({ filter: (node) => node.kind === "peer" }).forEach((node) => {
      const label = platformCircleLabel(node.id);
      const position = network.getPositions([node.id])[node.id];
      if (!label || !position) return;
      ctx.save();
      ctx.font = "bold 10px sans-serif";
      ctx.fillStyle = "#14181f";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(label, position.x, position.y);
      ctx.restore();
    });
    nodes.get({ filter: (node) => node.kind === "observer" }).forEach((node) => {
      const label = observerCircleLabel(node.id);
      const position = network.getPositions([node.id])[node.id];
      if (!label || !position) return;
      ctx.save();
      ctx.font = "bold 10px sans-serif";
      ctx.fillStyle = "#14181f";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(label, position.x, position.y);
      ctx.restore();
    });
    if (!infrastructureStatsToggle.checked) return;
    nodes.get({ filter: (node) => node.kind === "observer" || node.kind === "peer" }).forEach((node) => {
      const rates = nodeRates.get(node.id);
      const position = network.getPositions([node.id])[node.id];
      if (!position) return;
      const problem = window.ACTTrafficRates.issue(rates?.sample) || rates?.history.problem;
      const lines = [
        "DDS TX/RX",
        problem || `${formatNodeRatePair(rates.history.rate("tx") * 8, rates.history.rate("rx") * 8)} (3s)`,
      ];
      ctx.save();
      ctx.font = "10px monospace";
      const width = Math.max(...lines.map((line) => ctx.measureText(line).width)) + 10;
      const height = 28;
      const overlayPos = nodeRateOverlayPosition(node, position, width, height);
      const x = overlayPos.x;
      const y = overlayPos.y;
      ctx.fillStyle = "rgba(24, 28, 36, 0.9)";
      ctx.fillRect(x, y, width, height);
      ctx.fillStyle = "#e0b84d";
      ctx.fillText(lines[0], x + 5, y + 11);
      ctx.fillStyle = "#75c991";
      ctx.fillText(lines[1], x + 5, y + 23);
      ctx.restore();
    });
  });

  // --- Detail panel (interactivity, 2026-07-21) ---------------------------------------
  // Click a node -> side panel with its full RouterHealth. All fields already live on the
  // node object (stashed in upsertMeshStatusSample), so this reads the DataSet, not the
  // wire. selectedId lets an in-place sample update refresh the open panel live.

  function escHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  const detailEl = document.getElementById("detail");
  const expandedDetailSections = new Set();

  function detailRow(k, v) {
    return `<div class="detail-row"><span class="k">${k}</span>` +
           `<span class="v">${v}</span></div>`;
  }

  function edgeDetailRow(k, v, stateClass) {
    return `<div class="edge-detail-row${stateClass ? ` ${stateClass}` : ""}">` +
           `<span class="k" title="${escHtml(k)}">${escHtml(k)}</span>` +
           `<span class="v" title="${escHtml(v)}">${escHtml(v)}</span></div>`;
  }

  function formatCount(value) {
    const n = Number(value || 0);
    return Number.isFinite(n) ? n.toLocaleString() : "0";
  }

  function formatRtt(value) {
    if (value == null) return "-";
    const n = Number(value);
    if (!Number.isFinite(n) || n < 0) return "-";
    if (n >= 1000) return `${(n / 1000).toFixed(1)} ms`;
    return `${Math.round(n)} us`;
  }

  function statsClass(value) {
    const n = Number(value || 0);
    return n > 0 ? "warn" : "";
  }

  function detailSection(nodeId, sectionId, title, content) {
    const key = `${nodeId}:${sectionId}`;
    const expanded = expandedDetailSections.has(key);
    const state = expanded ? " expanded" : "";
    return `<section class="detail-section${state}" data-section-key="${key}">` +
      `<button type="button" class="detail-section-toggle" aria-expanded="${expanded}">${title}</button>` +
      `<div class="detail-section-content">${content}</div></section>`;
  }

  function renderWanFilters(node) {
    const observations = node.health?.wan_writer_filters;
    if (!Array.isArray(observations) || !observations.length) {
      return detailSection(node.id, "wan-filters", "Observed WAN filters",
        `<div class="detail-note">No writer filter observations reported.</div>`);
    }
    const snapshotAge = node.wanFilterAgeMs === undefined ? node.healthAgeMs : node.wanFilterAgeMs;
    const staleAfter = node.wanFilterAgeMs === undefined
      ? WAN_FILTER_REPORT_STALE_MS : WAN_FILTER_SNAPSHOT_STALE_MS;
    const age = Number.isFinite(snapshotAge) && snapshotAge >= 0
      ? Math.round(snapshotAge + Math.max(0, performance.now() - node.meshReceivedAtMs))
      : null;
    let html = detailRow("report age", age == null ? "unknown" :
      `${age} ms${age > staleAfter ? " (stale)" : ""}`);
    html += `<div class="detail-note wan-filter-scope">Remote reader interests seen by this router's WAN writers.</div>`;
    for (const writer of observations) {
      html += `<h4 class="wan-filter-family">${escHtml(writer.topic_name || "?")}` +
        `<span>${formatCount(writer.matched_readers)} matched readers</span></h4>`;
      if (!writer.poll_ok || writer.truncated) {
        html += `<div class="detail-note">Incomplete observation${writer.truncated ? " (truncated)" : ""}` +
          `${writer.last_error ? `: ${escHtml(writer.last_error)}` : ""}</div>`;
      }
      const readers = writer.reader_filters || [];
      if (!readers.length) {
        html += `<div class="detail-note">${writer.poll_ok ? "No matched readers." : "Reader state unknown."}</div>`;
      }
      for (const reader of readers) {
        const peer = reader.peer_router || `Unidentified reader (${reader.reader_id || "?"})`;
        const label = reader.peer_router ? nodeNameOf(reader.peer_router) : peer;
        html += `<div class="wan-filter-reader"><strong title="${escHtml(peer)}">${escHtml(label)}</strong>`;
        if (reader.last_error) {
          html += `<div class="detail-note">Unknown: ${escHtml(reader.last_error)}</div>`;
        } else if (!reader.has_filter) {
          html += `<div class="detail-note">Unfiltered reader.</div>`;
        } else {
          const expression = reader.expression || "";
          const parameters = reader.parameters || [];
          const topics = [...new Set(Array.from(
            expression.matchAll(/\boriginal_topic\s*=\s*'([^']*)'/g), match => match[1]
          ))];
          if (topics.length) {
            html += `<div class="wan-filter-caption">Topic filters</div><div class="wan-filter-topics">` +
              topics.map(topic => `<span>${escHtml(topic || "(none)")}</span>`).join("") + `</div>`;
          } else {
            html += `<div class="detail-note">SQL filter; no named topic selectors.</div>`;
          }
          const values = [...new Set(parameters.map(value => String(value).replace(/^'(.*)'$/, "$1")))];
          if (values.length) {
            html += `<div class="wan-filter-values"><span>Audience filters:</span> ${values.map(escHtml).join(", ")}</div>`;
          }
          const formatted = expression.split(/('[^']*')/).map((part, index) =>
            index % 2 ? part : part.replace(/\s+(AND|OR)\s+/g, "\n$1 ")
          ).join("");
          let body = `<div class="detail-note">${escHtml(peer)}</div>` +
            `<pre class="wan-filter-sql">${escHtml(formatted)}</pre>`;
          if (parameters.length) {
            body += `<div class="wan-filter-caption">SQL parameters</div>` +
              parameters.map((value, index) => detailRow(`%${index}`, escHtml(String(value)))).join("");
          }
          const key = encodeURIComponent(`${writer.topic_name}:${reader.reader_id || peer}`);
          html += detailSection(node.id, `wan-filter:${key}`, "View SQL filter", body);
        }
        html += `</div>`;
      }
    }
    return detailSection(node.id, "wan-filters", "Observed WAN filters", html);
  }

  function isPlatform(node) {
    return node?.kind === "peer" && node.health?.role === "platform";
  }

  const routerDiagnosticsCache = new Map();
  let routerDiagnosticsRequest = 0;
  async function refreshRouterDiagnostics() {
    const request = ++routerDiagnosticsRequest;
    try {
      const response = await fetch("/api/router_diagnostics");
      if (!response.ok) throw new Error(`Diagnostics HTTP ${response.status}`);
      const snapshot = await response.json();
      if (request !== routerDiagnosticsRequest) return;
      routerDiagnosticsCache.clear();
      for (const row of snapshot.rows) routerDiagnosticsCache.set(row.router, row);
    } catch (error) {
      if (request !== routerDiagnosticsRequest) return;
      routerDiagnosticsCache.clear();
      console.warn("Router diagnostics refresh failed", error);
    } finally {
      if (request === routerDiagnosticsRequest && selectedId !== null) renderDetail(selectedId);
    }
  }
  setInterval(() => {
    if (selectedId !== null) renderDetail(selectedId);
    refreshRouterDiagnostics();
  }, 2000);
  refreshRouterDiagnostics();

  function writerEvidence(topic) {
    if (topic.observed != null && !currentWriterEvidence(topic)) return "WAN filter unknown: observation expired";
    if (topic.verification === "verified" && topic.observed === topic.selected) {
      return `WAN filter verified ${topic.observed ? "on" : "off"}`;
    }
    if (topic.verification === "mismatch" && typeof topic.observed === "boolean") {
      return `Mismatch: WAN filter ${topic.observed ? "on" : "off"}, requested ${topic.selected ? "on" : "off"}`;
    }
    return `WAN filter unknown${topic.verification_reason ? ": " + topic.verification_reason : ""}`;
  }

  function currentWriterEvidence(topic) {
    return Number.isFinite(topic.evidenceUntil) && performance.now() < topic.evidenceUntil;
  }

  function renderPlatformDataSection(nodeId) {
    const nodeObj = nodes.get(nodeId);
    const health = nodeObj && nodeObj.health;
    const view = topicViews.get(nodeId);
    let platformHtml = detailRow("Mission state", reportedMissionState(nodeObj));
    if (health && health.receive_profile) {
      platformHtml += detailRow("WAN receive profile", escHtml(health.receive_profile));
      if (health.receive_state) platformHtml += detailRow("Platform-reported phase", escHtml(health.receive_state));
      if (health.receive_profile === "Init" || health.receive_profile === "ActiveMission") {
        const interests = health.receive_profile === "ActiveMission"
          ? "C2: Mission, Team; fleet navigation: PlatformStatus; same-team peers: PlatformMissionStatus, ContactReport"
          : "C2: Mission, Team";
        platformHtml += detailRow("application interests", escHtml(interests));
      }
      if (health.receive_filter_error) {
        platformHtml += detailRow("receive filter error", escHtml(health.receive_filter_error));
      }
    }

    if (view?.message) platformHtml += `<p role="status">${escHtml(view.message)}</p>`;
    if (view?.snapshot) {
      const verified = view.snapshot.topics.filter(t =>
        t.selected && t.verification === "verified" && t.observed === true && currentWriterEvidence(t));
      platformHtml += detailRow("Verified enabled",
        verified.length ? verified.map(t => escHtml(t.name)).join(", ") : "None verified");
      const selected = view.snapshot.topics.filter(topic => topic.selected);
      const mismatches = view.snapshot.topics.filter(topic => !topic.selected && topic.verification === "mismatch");
      for (const topic of mismatches) {
        platformHtml += detailRow(escHtml(topic.name), escHtml(writerEvidence(topic)));
      }
      if (!selected.length) platformHtml += `<p>No topics requested.</p>`;
      for (const topic of selected) {
        platformHtml += `<strong>Requested: ${escHtml(topic.name)}</strong><p>${escHtml(writerEvidence(topic))}</p>`;
        if (topic.sample_available === false) {
          platformHtml += `<p>${escHtml(topic.reason || "Original sample unavailable.")}</p>`;
        } else if (typeof topic.sample_json !== "string") {
          platformHtml += `<p>Waiting for fresh data…</p>`;
        } else {
          platformHtml += `<pre class="platform-sample">${escHtml(topic.sample_json)}</pre>`;
        }
      }
    }

    let html = isPlatform(nodeObj) ? detailSection(nodeId, "platform-data", "Platform Data", platformHtml) : "";

    // Route detail table (when routes array is available from health)
    if (health && Array.isArray(health.routes) && health.routes.length) {
      const diagnostics = routerDiagnosticsCache.get(health.router);
      let diagnosticState = diagnostics && diagnostics.state;
      if (diagnosticState === "live") {
        if (diagnostics.data.config_hash !== health.config_hash) {
          diagnosticState = "configuration mismatch";
        } else if (diagnostics.data.state_revision !== health.state_revision) {
          diagnosticState = "awaiting matching health revision";
        } else if (Date.now() - diagnostics.received_at > 5000 ||
                   Date.now() - diagnostics.data.send_timestamp / 1e6 > 5000) {
          diagnosticState = "stale";
        }
      }
      const diagnosticRoutes = diagnosticState === "live" ? diagnostics.data.routes : [];
      let routeHtml = detailRow("full diagnostics",
        diagnostics ? escHtml(diagnosticState) : "unavailable (enable debug for platform detail)");
      health.routes.forEach((summary) => {
        const detail = diagnosticRoutes.find(route => route.route_name === summary.route_name);
        const rs = {...(detail || {}), ...summary};
        const stateShort = (rs.state || "").replace("ROUTE_", "");
        const fwd = rs.samples_forwarded != null ? rs.samples_forwarded : "?";
        const isUnhealthy = rs.state === "ROUTE_ERROR" || rs.state === "ROUTE_DEGRADED";
        const stateColor = isUnhealthy ? "#cc4444" : (rs.state === "ROUTE_ENABLED" ? "#3aa655" : "#c9a227");
        const stateHtml = `<span style="color:${stateColor};font-weight:bold;">${stateShort}</span> · ${fwd} fwd`;
        routeHtml += detailRow(rs.route_name, stateHtml);

        // Show route-level error and discovery details when not healthy.
        if (isUnhealthy || rs.state === "ROUTE_WAITING_FOR_DISCOVERY" || rs.state === "ROUTE_RESOLVING") {
          const disc = (rs.discovery_state || "").replace("DISCOVERY_", "");
          if (disc && disc !== "READY") {
            routeHtml += detailRow("  discovery", `<span style="color:#c9a227;">${disc}</span>`);
          }
          if (rs.last_error) {
            routeHtml += detailRow("  error", `<span style="color:#cc6666;word-break:break-all;">${escHtml(rs.last_error)}</span>`);
          }
        }

        // Per-topic breakdown — always show topics in error; collapse healthy ones.
        if (Array.isArray(rs.topic_status)) {
          rs.topic_status.forEach((ts) => {
            const topicUnhealthy = ts.topic_state === "TOPIC_ERROR" || ts.last_error || ts.qos_warning || !ts.type_resolved;
            if (!topicUnhealthy && rs.state === "ROUTE_ENABLED") return; // skip noise for healthy topics
            const topicState = (ts.topic_state || "").replace("TOPIC_", "");
            const typeOk = ts.type_resolved ? "✓type" : `<span style="color:#cc4444;">✗type</span>`;
            const matched = `in=${ts.input_matched != null ? ts.input_matched : "?"}→out=${ts.output_matched != null ? ts.output_matched : "?"}`;
            let topicHtml = `${topicState} ${typeOk} ${matched}`;
            if (ts.qos_warning) {
              topicHtml += `<br><span style="color:#c9a227;font-size:11px;">⚠ QoS: ${escHtml(ts.qos_warning)}</span>`;
            }
            if (ts.last_error) {
              topicHtml += `<br><span style="color:#cc6666;font-size:11px;">✗ ${escHtml(ts.last_error)}</span>`;
            }
            if (ts.match_reason && ts.match_reason !== "ok") {
              topicHtml += `<br><span style="color:#c9a227;font-size:11px;">match: ${escHtml(ts.match_reason)}</span>`;
            }
            routeHtml += detailRow(`  topic: ${escHtml(ts.name || "?")}`, topicHtml);
          });
        }
      });
      html += detailSection(nodeId, "route-status", "Route Status", routeHtml);
      if (diagnosticRoutes.length) {
        html += detailSection(nodeId, "router-diagnostics", "Full router diagnostics",
          `<pre style="white-space:pre-wrap;overflow-wrap:anywhere;font-size:11px;">` +
          `${escHtml(JSON.stringify(diagnostics.data, null, 2))}</pre>`);
      }
    }

    return html;
  }

  function renderProcessMetrics(routerId) {
    if (!routerId) return "";
    const diagEntry = routerDiagnosticsCache.get(routerId);
    const diagData = diagEntry && diagEntry.state === "live" ? diagEntry.data : null;
    if (!diagData || diagData.process_rss_kib == null) return "";
    return (
      detailRow("process CPU / RAM", `${Number(diagData.process_cpu_pct || 0).toFixed(1)}% · ${(Number(diagData.process_rss_kib) / 1024).toFixed(1)} MiB`) +
      detailRow("dispatch latency", `avg ${diagData.dispatch_avg_us ?? 0} µs · max ${diagData.dispatch_max_us ?? 0} µs`) +
      detailRow("WAN queues (wr / rd)", `${diagData.wan_writer_queue_depth ?? 0} / ${diagData.wan_reader_queue_depth ?? 0}`)
    );
  }

  function renderDetail(id) {
    const n = nodes.get(id);
    if (!n) { hideDetail(); return; }
    if (selectedId !== id) {
      selectedId = id;
      syncTopicViews();
    }
    let body = "";
    if (n.kind === "observer") {
      body = `<div class="detail-note">This dashboard's own vantage point.</div>` +
        renderProcessMetrics(n.health?.router) +
        renderWanFilters(n);
    } else if (n.kind === "placeholder") {
      body = `<div class="detail-note">Known only via another router's roster` +
             (n.knownVia ? ` (${n.knownVia})` : "") + `, not heard directly — no ` +
             `RouterHealth summary available.</div>`;
    } else if (n.health) {
      const h = n.health;
      const teams = (n.teamNames && n.teamNames.length)
        ? n.teamNames.join(", ") : "(no team)";
      const raw = (h.team_partition || []).join(", ") || "(none)";
      const peersSeen = (h.peers_seen || []).map((p) => {
        const name = nodeNameOf(p.router || "?");
        const pres = (p.presence || "").replace("PRESENCE_", "");
        const ago = p.last_seen_delta_ms != null ? `${p.last_seen_delta_ms}ms` : "?";
        return `${name} (${pres}, ${ago})`;
      }).join(", ") || "(none)";
      const procRows = renderProcessMetrics(h.router);
      body =
        detailRow("role", h.role) +
        detailRow("overall_state", h.overall_state) +
        detailRow("presence", n.presence != null ? n.presence : "?") +
        detailRow("last seen", n.lastSeenMs != null ? `${n.lastSeenMs} ms ago` : "?") +
        detailRow("routes", `${h.n_routes} (${h.n_degraded} degraded, ${h.n_error} error)`) +
        procRows +
        detailRow("team", teams) +
        detailRow("reported team names", `[${raw}]`) +
        detailRow("peers_seen", peersSeen) +
        detailRow("heartbeat_seq", h.heartbeat_seq) +
        detailRow("config_hash", h.config_hash ? String(h.config_hash).slice(0, 12) + "…" : "?") +
        renderWanFilters(n) +
        `<hr style="border:0;border-top:1px solid #3a3f4a;margin:10px 0;">` +
        renderPlatformDataSection(id);
    }
    detailEl.innerHTML =
      `<span class="detail-close" title="close">×</span>` +
      `<div class="detail-title">${id}</div>` + body;
    detailEl.querySelector(".detail-close").addEventListener("click", hideDetail);
    detailEl.querySelectorAll(".detail-section").forEach((section) => {
      const toggle = section.querySelector(".detail-section-toggle");
      toggle.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        const expanded = !section.classList.contains("expanded");
        section.classList.toggle("expanded", expanded);
        toggle.setAttribute("aria-expanded", String(expanded));
        if (expanded) {
          expandedDetailSections.add(section.dataset.sectionKey);
        } else {
          expandedDetailSections.delete(section.dataset.sectionKey);
        }
      });
    });
    detailEl.style.display = "block";
  }

  function hideDetail() {
    detailEl.style.display = "none";
    selectedId = null;
    syncTopicViews();
    applyViewFilters();
  }

  const edgeDetailPanelEl = document.getElementById("edge-detail-panel");
  const edgeDetailEl = document.getElementById("edge-detail");
  const edgeDetailTitleEl = document.getElementById("ed-title");
  const edgeActivityPaneEl = document.getElementById("edge-activity-pane");
  const edgeInspectorTabs = Array.from(edgeDetailPanelEl.querySelectorAll(".ed-tab"));
  let activeEdgeInspectorTab = "stats";
  const activityPanelEl = null;
  const activityLogEl = document.getElementById("activity-log");
  const activityToggleEl = null;
  const activityLinkSelectEl = null;
  const activityFilterEl = document.getElementById("activity-filter");
  const activityTopicFilterEl = document.getElementById("activity-topic-filter");
  const activityPlatformFilterEl = null;
  const activityCountEl = document.getElementById("activity-count");
  const trafficPanelEl = document.getElementById("traffic-panel");
  const statusbarEl = document.getElementById("statusbar");

  function setEdgeInspectorTab(name) {
    activeEdgeInspectorTab = name === "activity" ? "activity" : "stats";
    edgeInspectorTabs.forEach((btn) => {
      btn.setAttribute("aria-selected", String(btn.dataset.edTab === activeEdgeInspectorTab));
    });
    if (edgeDetailEl) edgeDetailEl.hidden = activeEdgeInspectorTab !== "stats";
    if (edgeActivityPaneEl) edgeActivityPaneEl.hidden = activeEdgeInspectorTab !== "activity";
    if (activeEdgeInspectorTab === "activity") renderActivityLog();
  }
  edgeInspectorTabs.forEach((btn) => {
    btn.addEventListener("click", () => setEdgeInspectorTab(btn.dataset.edTab));
  });

  function linkPairKey(a, b) {
    const left = String(a);
    const right = String(b);
    return left < right ? `${left}|${right}` : `${right}|${left}`;
  }

  function rememberLinkPair(a, b, source) {
    const key = linkPairKey(a, b);
    const existing = knownLinkPairs.get(key) || {};
    knownLinkPairs.set(key, { key, a: existing.a || String(a), b: existing.b || String(b), source: source || existing.source || "link" });
    return key;
  }

  function linkLabel(pair) {
    return `${pair.a} <-> ${pair.b}`;
  }

  function syncEdgeDetailHeight() {
    if (!edgeDetailPanelEl || edgeDetailPanelEl.style.display === "none") return;
    const panelTop = edgeDetailPanelEl.getBoundingClientRect().top;
    const headerH = (edgeDetailPanelEl.querySelector(".ed-header")?.getBoundingClientRect().height || 34) +
      (edgeDetailPanelEl.querySelector(".ed-tabs")?.getBoundingClientRect().height || 34);
    const trafficRect = trafficPanelEl?.getBoundingClientRect();
    const trafficTop = trafficRect?.height ? trafficRect.top
      : window.innerHeight - (statusbarEl?.getBoundingClientRect().height || 0);
    const height = Math.max(180, Math.floor(trafficTop - panelTop - headerH - 12));
    edgeDetailPanelEl.style.setProperty("--edge-detail-height", `${height}px`);
  }

  function syncActivityLayout() {
    if (!activityPanelEl) return;
    const width = activityPanelEl.getBoundingClientRect().width;
    document.documentElement.style.setProperty("--mesh-right-inset", `${width ? Math.ceil(width) + 8 : 0}px`);
  }

  function linkRowsForPair(a, b) {
    return latestLinkStatsRows.filter((row) => {
      const observer = nodeNameOf(row.observer_router || "");
      const peer = nodeNameOf(row.peer_router || "");
      return (observer === a && peer === b) || (observer === b && peer === a);
    }).sort((left, right) => String(left.observer_router).localeCompare(String(right.observer_router)));
  }

  function linkRowsForEdge(edge) {
    if (!edge) return [];
    return linkRowsForPair(String(edge.from), String(edge.to));
  }

  function endpointLabel(side, observer, peer) {
    if (side === "writer") return `Writer: ${observer} → ${peer}`;
    if (side === "reader") return `Reader: ${observer} ← ${peer}`;
    return "Endpoint not reported";
  }

  function renderStatsSection(row) {
    const observer = nodeNameOf(row.observer_router || "?");
    const peer = nodeNameOf(row.peer_router || "?");
    const ageMs = linkStatsAgeMs(row);
    const sampleAgeMs = row.rtt_valid !== true || row.rtt_last_sample_age_ms == null || ageMs == null
      ? null : Number(row.rtt_last_sample_age_ms) + ageMs;
    const fresh = sampleAgeMs != null && Number.isFinite(sampleAgeMs) &&
      sampleAgeMs >= 0 && sampleAgeMs <= HEARTBEAT_RTT_MAX_AGE_MS;
    const telemetryFresh = ageMs != null && ageMs <= LINK_MESSAGE_AGE_WARN_MS;
    const rttState = row.rtt_valid !== true ? "-"
      : sampleAgeMs == null ? "unavailable (freshness unknown)"
      : !fresh || !telemetryFresh ? "unavailable (stale)"
      : "available";
    const intervalAvailable = rttState === "available" && Number(row.rtt_count) > 0;
    const lastRtt = rttState === "available" ? formatRtt(row.rtt_last_us) : rttState;
    const nacks = nackCount(row);
    const rejects = Number(row.samples_rejected_local || 0) + Number(row.out_of_range_rejected || 0);
    return `<section class="edge-detail-section">` +
      `<div class="edge-detail-title">Measured by ${escHtml(observer)} <span class="edge-detail-subtitle">${escHtml(row.network || "wan")}</span></div>` +
      `<div class="edge-detail-side">${escHtml(endpointLabel("writer", observer, peer))}</div>` +
      `<div class="edge-detail-grid">` +
        edgeDetailRow("pushed", formatCount(row.pushed_samples)) +
        edgeDetailRow("pulled/repair", formatCount(row.pulled_samples), statsClass(row.pulled_samples)) +
        edgeDetailRow("NACKs received", formatCount(row.nacks_received), statsClass(row.nacks_received)) +
        edgeDetailRow("NACK frags", formatCount(row.nack_frags_received), statsClass(row.nack_frags_received)) +
        edgeDetailRow("heartbeats sent", formatCount(row.heartbeats_sent)) +
        edgeDetailRow("remote rejects", formatCount(row.samples_rejected_remote), statsClass(row.samples_rejected_remote)) +
      `</div><div class="edge-detail-side">${escHtml(endpointLabel("reader", observer, peer))}</div><div class="edge-detail-grid">` +
        edgeDetailRow("received", formatCount(row.samples_received)) +
        edgeDetailRow("fragments received", optionalCount(row.fragments_received)) +
        edgeDetailRow("fragments dropped", optionalCount(row.fragments_dropped), statsClass(row.fragments_dropped)) +
        edgeDetailRow("fragment NACKs sent", optionalCount(row.nack_frags_sent), statsClass(row.nack_frags_sent)) +
        edgeDetailRow("duplicates", formatCount(row.duplicates_received)) +
        edgeDetailRow("NACKs sent", formatCount(row.nacks_sent), statsClass(row.nacks_sent)) +
        edgeDetailRow("uncommitted", formatCount(row.uncommitted_samples), statsClass(row.uncommitted_samples)) +
        edgeDetailRow("heartbeats received", formatCount(row.heartbeats_received)) +
        edgeDetailRow("local rejects", formatCount(rejects), statsClass(rejects)) +
      `</div><div class="edge-detail-side">Round trip and link status</div><div class="edge-detail-grid">` +
        edgeDetailRow("Last heartbeat RTT", rttState === "available" && lastRtt !== "-"
          ? `${lastRtt} · ${(sampleAgeMs / 1000).toFixed(1)} s ago` : lastRtt,
          rttState.startsWith("unavailable") ? "warn" : "") +
        edgeDetailRow("Samples this interval", formatCount(row.rtt_count)) +
        edgeDetailRow("Heartbeat RTT mean", intervalAvailable ? formatRtt(row.rtt_mean_us) : "-") +
        edgeDetailRow("Heartbeat RTT min/max", intervalAvailable
          ? `${formatRtt(row.rtt_min_us)} / ${formatRtt(row.rtt_max_us)}` : "-") +
        edgeDetailRow("RTT last sample age", sampleAgeMs == null || !Number.isFinite(sampleAgeMs) || sampleAgeMs < 0
          ? "-" : `${Math.round(sampleAgeMs)} ms`, fresh ? "" : "warn") +
        edgeDetailRow("Last heartbeat ack age", row.rtt_valid === true
          ? formatRtt(row.rtt_last_ack_age_us) : "-") +
        edgeDetailRow("rediscovery", row.rediscovery_in_interval ? "yes" : "no", row.rediscovery_in_interval ? "bad" : "") +
        edgeDetailRow("age", ageMs == null ? "-" : `${Math.round(ageMs)} ms`, ageMs != null && ageMs > LINK_MESSAGE_AGE_WARN_MS ? "warn" : "") +
      `</div>` +
      `<div class="edge-detail-subtitle" style="margin-top:6px;">Heartbeat RTT is application-observed round-trip elapsed time minus the remote peer's wait before its scheduled heartbeat. Ack age is that subtracted wait, not RTT; receive dispatch and send queueing can remain. Interval RTT is unavailable without samples, when the last measurement is over 32 s old, or when stats telemetry is over 5 s old.</div>` +
      `<div class="edge-detail-subtitle edge-detail-repair-note">${nacks > 0 ? "NACK/repair activity in the latest interval." : ""}</div>` +
      `</section>`;
  }

  function linkStatsAgeMs(row) {
    return row._telemetryAgeMs == null ? null
      : row._telemetryAgeMs + Math.max(0, performance.now() - row._telemetryReceivedAt);
  }

  function topicStatTotal(row, fields) {
    return fields.reduce((sum, field) => sum + Number(row[field] || 0), 0);
  }

  function nackCount(row) {
    return topicStatTotal(row, ["nacks_received", "nack_frags_received", "nacks_sent", "nack_frags_sent"]);
  }

  function optionalCount(value) {
    return value == null ? "—" : formatCount(value);
  }

  function renderTopicStatsTable(linkRows) {
    const topicRows = [];
    linkRows.forEach((linkRow) => {
      (linkRow.topic_stats || []).forEach((topicRow) => {
        const direction = topicRow.direction || "";
        topicRows.push({
          topic: topicRow.topic_name || "-",
          endpoint: endpointLabel(direction, nodeNameOf(linkRow.observer_router || "?"),
            nodeNameOf(linkRow.peer_router || "?")),
          nacks: nackCount(topicRow),
          fragments: direction === "reader"
            ? [topicRow.fragments_received, topicRow.fragments_dropped, topicRow.nack_frags_sent].map(optionalCount).join(" / ")
            : "—",
          repair: Number(topicRow.pulled_samples || 0),
          duplicates: Number(topicRow.duplicates_received || 0),
          heartbeats: topicStatTotal(topicRow, ["heartbeats_sent", "heartbeats_received"]),
          samples: topicStatTotal(topicRow, ["pushed_samples", "samples_received"]),
          uncommitted: Number(topicRow.uncommitted_samples || 0),
          readerLost: direction === "reader" && topicRow.reader_samples_lost_total != null
            ? `${nodeNameOf(linkRow.observer_router)}: ${formatCount(topicRow.reader_samples_lost_total)}` : "—",
        });
      });
    });
    if (!topicRows.length) {
      return `<div class="edge-detail-empty">Per-topic link counters have not arrived on GwStatus yet.</div>`;
    }

    const metric = (label, value, warn = false) =>
      `<div class="edge-topic-metric${warn ? " warn" : ""}"><span class="mk">${label}</span><span class="mv">${escHtml(formatCount(value))}</span></div>`;
    const cards = topicRows.map((row) => {
      const extra = [];
      if (row.fragments !== "—") extra.push(`<span>Frags RX/drop/NACK: ${escHtml(row.fragments)}</span>`);
      if (row.readerLost !== "—") extra.push(`<span>Lost: ${escHtml(row.readerLost)}</span>`);
      return `<div class="edge-topic-card">` +
        `<div class="edge-topic-card-head"><strong>${escHtml(row.topic)}</strong><span>${escHtml(row.endpoint)}</span></div>` +
        `<div class="edge-topic-metrics">` +
          metric("Samples", row.samples) +
          metric("NACKs", row.nacks, row.nacks > 0) +
          metric("Repair", row.repair, row.repair > 0) +
          metric("HB", row.heartbeats) +
          metric("Backlog", row.uncommitted, row.uncommitted > 0) +
          metric("Dups", row.duplicates, row.duplicates > 0) +
        `</div>` +
        (extra.length ? `<div class="edge-topic-extra">${extra.join("")}</div>` : "") +
      `</div>`;
    }).join("");
    return `<div class="edge-topic-cards">${cards}</div>`;
  }

  edgeDetailEl.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-pan]");
    if (!button) return;
    const table = edgeDetailEl.querySelector(".edge-detail-table-scroll");
    table.scrollLeft += Number(button.dataset.pan) * table.clientWidth;
  });

  function renderProtocolDetails(rows, openKeys) {
    const details = [];
    for (const link of rows) {
      for (const row of link.topic_stats || []) {
        const snapshot = row[`${row.direction}_protocol`]?.[0];
        if (!snapshot) continue;
        const endpoint = endpointLabel(row.direction, nodeNameOf(link.observer_router), nodeNameOf(link.peer_router));
        const key = JSON.stringify([link.observer_router, link.peer_router, row.route_name, row.topic_name, row.direction]);
        const fields = Object.entries(snapshot).map(([field, value]) => edgeDetailRow(field, value)).join("");
        details.push(`<details data-protocol="${escHtml(key)}"${openKeys.has(key) ? " open" : ""}>` +
          `<summary>${escHtml(row.topic_name)} · ${escHtml(endpoint)}</summary>${fields}</details>`);
      }
    }
    return details.length ? `<section class="edge-detail-section"><div class="edge-detail-title">Full protocol statistics</div>${details.join("")}</section>` : "";
  }

  function loadPersistedActivity() {
    try {
      const parsed = JSON.parse(localStorage.getItem(ACTIVITY_STORAGE_KEY) || "[]");
      return Array.isArray(parsed) ? pruneActivityArchive(parsed) : [];
    } catch (_err) {
      return [];
    }
  }

  function pruneActivityArchive(entries) {
    const countsByTopic = new Map();
    return entries.filter((entry) => {
      const topic = entry.topicName || "-";
      const count = countsByTopic.get(topic) || 0;
      if (count >= MAX_ACTIVITY_ENTRIES) return false;
      countsByTopic.set(topic, count + 1);
      return true;
    });
  }

  function persistActivityLog() {
    try {
      localStorage.setItem(ACTIVITY_STORAGE_KEY, JSON.stringify(pruneActivityArchive(activityEntries)));
    } catch (_err) {
      // Activity history is best-effort UI state.
    }
  }

  function activityTimestamp(row) {
    const timestamp = Number(row.capture_timestamp || 0);
    return timestamp > 0 ? new Date(timestamp / 1_000_000).toLocaleTimeString() : new Date().toLocaleTimeString();
  }

  function activityDirection(row, topicRow) {
    const observer = nodeNameOf(row.observer_router || "?");
    const peer = nodeNameOf(row.peer_router || "?");
    return topicRow.direction === "reader" ? `${peer} -> ${observer}` : `${observer} -> ${peer}`;
  }

  function activityEndpoints(row, topicRow) {
    const observer = nodeNameOf(row.observer_router || "?");
    const peer = nodeNameOf(row.peer_router || "?");
    return topicRow.direction === "reader" ? { source: peer, destination: observer } : { source: observer, destination: peer };
  }

  function activityTopicLabel(topicRow) {
    const suffix = topicRow.direction === "writer" ? " (w)" : topicRow.direction === "reader" ? " (r)" : "";
    return `${topicRow.topic_name || "-"}${suffix}`;
  }

  function topicActivityBuckets(topicRow) {
    const nacks = nackCount(topicRow);
    const repair = Number(topicRow.pulled_samples || 0);
    const rejected = topicStatTotal(topicRow, ["samples_rejected_remote", "out_of_range_rejected", "samples_rejected_local"]);
    const buckets = [
      { label: "sample", value: topicStatTotal(topicRow, ["pushed_samples", "samples_received"]) },
      { label: "hb", value: topicStatTotal(topicRow, ["heartbeats_sent", "heartbeats_received"]) },
      { label: "nack", value: nacks, state: "bad" },
      { label: "repair", value: repair, state: repair > 0 ? "warn" : "" },
      { label: "duplicate", value: Number(topicRow.duplicates_received || 0) },
      { label: "reject", value: rejected, state: "bad" },
      { label: "uncommitted", value: Number(topicRow.uncommitted_samples || 0), state: "warn" },
    ];
    if (topicRow.rediscovery_in_interval) buckets.push({ label: "rediscovery", value: 1, state: "warn" });
    return buckets.filter((bucket) => bucket.value > 0);
  }

  function appendActivityEntry(row, topicRow, bucket) {
    const endpoints = activityEndpoints(row, topicRow);
    activityEntries.unshift({
      id: ++activitySequence,
      sampleKey: [row.observer_router, row.peer_router, row.network, row.capture_timestamp].join("|"),
      topicName: topicRow.topic_name || "-",
      topic: activityTopicLabel(topicRow),
      metric: bucket.label,
      filterGroup: bucket.filterGroup || bucket.label,
      value: bucket.value,
      state: bucket.state || "",
      direction: `${endpoints.source} -> ${endpoints.destination}`,
      source: endpoints.source,
      destination: endpoints.destination,
      network: row.network || "wan",
      time: activityTimestamp(row),
    });
    activityEntries.splice(0, activityEntries.length, ...pruneActivityArchive(activityEntries));
  }

  function setSelectOptions(selectEl, values, allLabel, currentValue) {
    if (!selectEl) return "all";
    const sorted = Array.from(values).sort((left, right) => left.localeCompare(right));
    const nextValue = currentValue !== "all" && values.has(currentValue) ? currentValue : "all";
    selectEl.innerHTML = `<option value="all">${escHtml(allLabel)}</option>` +
      sorted.map((value) => `<option value="${escHtml(value)}">${escHtml(value)}</option>`).join("");
    selectEl.value = nextValue;
    return nextValue;
  }

  function syncActivityFilterOptions() {
    const platforms = new Set();
    activityEntries.forEach((entry) => {
      if (entry.source) platforms.add(entry.source);
      if (entry.destination) platforms.add(entry.destination);
    });
    activityTopicFilter = setSelectOptions(activityTopicFilterEl, seenActivityTopics, "All topics", activityTopicFilter);
    activityPlatformFilter = setSelectOptions(activityPlatformFilterEl, platforms, "All platforms", activityPlatformFilter);
  }

  function syncLinkInspectorOptions() {
    if (!activityLinkSelectEl) return;
    const pairs = Array.from(knownLinkPairs.values()).sort((left, right) => linkLabel(left).localeCompare(linkLabel(right)));
    const keepValue = selectedLinkKey && knownLinkPairs.has(selectedLinkKey) ? selectedLinkKey : "";
    activityLinkSelectEl.innerHTML = `<option value="">Inspect link</option>` +
      pairs.map((pair) => `<option value="${escHtml(pair.key)}">${escHtml(linkLabel(pair))}</option>`).join("");
    activityLinkSelectEl.value = keepValue;
  }

  function renderActivityLog() {
    if (!activityLogEl) return;
    syncActivityFilterOptions();
    const selectedPair = selectedLinkKey ? knownLinkPairs.get(selectedLinkKey) : null;
    const matching = activityEntries.filter((entry) => {
      if (selectedPair) {
        const pairMatch = (entry.source === selectedPair.a && entry.destination === selectedPair.b) ||
          (entry.source === selectedPair.b && entry.destination === selectedPair.a);
        if (!pairMatch) return false;
      }
      if (activityFilter === "all") return true;
      if (activityFilter === "issue") return entry.state === "bad" || entry.state === "warn";
      return entry.filterGroup === activityFilter;
    }).filter((entry) => {
      if (activityTopicFilter !== "all" && entry.topicName !== activityTopicFilter) return false;
      return true;
    });
    const filtered = matching.slice(0, MAX_ACTIVITY_ENTRIES);
    if (activityCountEl) {
      const hasActiveFilter = activityFilter !== "all" || activityTopicFilter !== "all" || activityPlatformFilter !== "all";
      activityCountEl.textContent = !hasActiveFilter
        ? String(filtered.length) : `${filtered.length}/${matching.length}`;
    }
    if (!activityEntries.length) {
      activityLogEl.innerHTML = `<div class="activity-empty">Waiting for link activity.</div>`;
      syncActivityLayout();
      return;
    }
    if (!filtered.length) {
      activityLogEl.innerHTML = `<div class="activity-empty">No matching link activity.</div>`;
      syncActivityLayout();
      return;
    }
    activityLogEl.innerHTML = filtered.map((entry) =>
      `<div class="activity-entry${entry.state ? ` ${entry.state}` : ""}">` +
        `<div class="activity-main"><span class="activity-topic">${escHtml(entry.topic)} ${escHtml(entry.metric)}</span>` +
        `<span class="activity-value">${formatCount(entry.value)}</span></div>` +
        `<div class="activity-meta">${escHtml(entry.direction)} · ${escHtml(entry.network)} · ${escHtml(entry.time)}</div>` +
      `</div>`
    ).join("");
    syncActivityLayout();
  }

  function ingestLinkActivity(snapshot) {
    let changed = false;
    (snapshot?.rows || []).forEach((row) => {
      const sampleKey = [row.observer_router, row.peer_router, row.network, row.capture_timestamp].join("|");
      if (seenActivitySamples.has(sampleKey)) return;
      seenActivitySamples.add(sampleKey);
      if (seenActivitySamples.size > ACTIVITY_SAMPLE_LIMIT) {
        const oldest = seenActivitySamples.values().next().value;
        seenActivitySamples.delete(oldest);
      }
      (row.topic_stats || []).forEach((topicRow) => {
        if (topicRow.topic_name) seenActivityTopics.add(topicRow.topic_name);
        topicActivityBuckets(topicRow).forEach((bucket) => {
          appendActivityEntry(row, topicRow, bucket);
          changed = true;
        });
      });
    });
    if (changed) persistActivityLog();
    renderActivityLog();
  }

  function renderLinkDetail(pair, source) {
    if (!pair) {
      hideEdgeDetail();
      return;
    }
    const scrollTop = selectedLinkKey === pair.key ? edgeDetailEl.scrollTop : 0;
    const scrollLeft = selectedLinkKey === pair.key
      ? (edgeDetailEl.querySelector(".edge-detail-table-scroll")?.scrollLeft ?? 0) : 0;
    const tableWasFocused = selectedLinkKey === pair.key &&
      edgeDetailEl.querySelector(".edge-detail-table-scroll") === document.activeElement;
    const focusedPan = selectedLinkKey === pair.key && edgeDetailEl.contains(document.activeElement)
      ? document.activeElement.dataset.pan : null;
    selectedLinkKey = pair.key;
    selectedEdgeId = null;
    const a = String(pair.a);
    const b = String(pair.b);
    const rows = linkRowsForPair(a, b);
    const health = healthForPair(a, b);
    const evidence = topologyEvidenceForPair(a, b);
    const evidenceText = evidence.size ? Array.from(evidence).map(topologySourceLabel).join(", ") : "no current topology edge";
    const directions = directionSummariesForPair(a, b);
    const statsHtml = rows.length
      ? rows.map(renderStatsSection).join("")
      : `<div class="edge-detail-empty">No GwLinkStats sample has arrived yet for ${escHtml(a)} <-> ${escHtml(b)}.</div>`;
    const openProtocols = new Set(Array.from(edgeDetailEl.querySelectorAll("details[data-protocol][open]"), el => el.dataset.protocol));
    edgeDetailEl.innerHTML =
      `<section class="edge-detail-section">` +
        `<div class="edge-detail-title">${escHtml(a)} <span class="edge-detail-subtitle"><-></span> ${escHtml(b)}</div>` +
        `<div class="edge-detail-grid">` +
          edgeDetailRow("health", health.label, ({ impaired: "bad", reliable: "repair", degraded: "warn" })[health.state]) +
          edgeDetailRow("topology evidence", evidenceText) +
        `</div>` +
        (directions.length
          ? `<div class="edge-detail-subtitle" style="margin-top:6px;">${directions.map((direction) =>
              `<div class="edge-detail-direction" title="${escHtml(directionSummaryText(direction))}">${directionSummaryHtml(direction)}</div>`).join("")}</div>`
          : `<div class="edge-detail-subtitle" style="margin-top:6px;">No directional receive counters observed for this pair.</div>`) +
      `</section>` +
      statsHtml +
      `<section class="edge-detail-section">` +
        `<div class="edge-detail-title">Per-topic link counters</div>` +
        renderTopicStatsTable(rows) +
      `</section>` + renderProtocolDetails(rows, openProtocols);
    edgeDetailPanelEl.style.display = "block";
    if (edgeDetailTitleEl) edgeDetailTitleEl.textContent = `${pair.a} ↔ ${pair.b}`;
    syncLinkInspectorOptions();
    syncEdgeDetailHeight();
    renderActivityLog();
    edgeDetailEl.scrollTop = scrollTop;
    const tableScroll = edgeDetailEl.querySelector(".edge-detail-table-scroll");
    if (tableScroll) {
      tableScroll.scrollLeft = scrollLeft;
      if (tableWasFocused) tableScroll.focus({ preventScroll: true });
      if (focusedPan) edgeDetailEl.querySelector(`button[data-pan="${focusedPan}"]`)?.focus({ preventScroll: true });
    }
  }

  function renderEdgeDetail(edgeId) {
    selectedEdgeId = edgeId;
    const edge = edges.get(edgeId);
    if (!edge) {
      hideEdgeDetail();
      return;
    }
    const key = rememberLinkPair(edge.from, edge.to, edge.source);
    selectedEdgeId = edgeId;
    renderLinkDetail(knownLinkPairs.get(key), edge.source);
  }

  function ingestLinkStats(snapshot) {
    ingestLinkActivity(snapshot);
    const keyOf = row => JSON.stringify([row.observer_router, row.peer_router, row.network]);
    const previous = new Map(latestLinkStatsRows.map(row => [keyOf(row), row]));
    const now = performance.now();
    latestLinkStatsRows = (Array.isArray(snapshot?.rows) ? snapshot.rows : []).map(row => {
      const old = previous.get(keyOf(row));
      let age = typeof row.telemetry_sample_id === "string" && row.telemetry_sample_id &&
        Number.isFinite(row.telemetry_age_ms) && row.telemetry_age_ms >= 0
        ? row.telemetry_age_ms : null;
      if (age != null && old && old._telemetryAgeMs != null &&
          old.telemetry_sample_id === row.telemetry_sample_id) {
        // Repeated REST/WS cache snapshots must never rejuvenate the same sample.
        age = Math.max(age, old._telemetryAgeMs +
          Math.max(0, now - old._telemetryReceivedAt));
      }
      return {...row, _telemetryAgeMs: age, _telemetryReceivedAt: now};
    });
    latestLinkStatsRows.forEach((row) => {
      const observer = nodeNameOf(row.observer_router || "");
      const peer = nodeNameOf(row.peer_router || "");
      if (observer && peer) rememberLinkPair(observer, peer, row.network || "link");
    });
    syncLinkInspectorOptions();
    if (selectedLinkKey) renderLinkDetail(knownLinkPairs.get(selectedLinkKey));
    restyleEdgesForHealth();
  }

  function ingestLinkThresholds(data) {
    if (!data || typeof data !== "object") return;
    linkThresholds = {
      low_loss_pct: Number(data.low_loss_pct ?? linkThresholds.low_loss_pct),
      low_nacks_per_interval: Number(data.low_nacks_per_interval ?? linkThresholds.low_nacks_per_interval),
      low_uncommitted: Number(data.low_uncommitted ?? linkThresholds.low_uncommitted),
      low_rtt_ms: Number(data.low_rtt_ms ?? linkThresholds.low_rtt_ms),
      medium_loss_pct: Number(data.medium_loss_pct ?? linkThresholds.medium_loss_pct),
      medium_nacks_per_interval: Number(data.medium_nacks_per_interval ?? linkThresholds.medium_nacks_per_interval),
      medium_uncommitted: Number(data.medium_uncommitted ?? linkThresholds.medium_uncommitted),
      medium_rtt_ms: Number(data.medium_rtt_ms ?? linkThresholds.medium_rtt_ms),
    };
    restyleEdgesForHealth();
    if (selectedLinkKey) renderLinkDetail(knownLinkPairs.get(selectedLinkKey));
  }

  function ingestWireLoss(snapshot) {
    const next = new Map();
    if (snapshot?.scope === "wan_wire" && snapshot.window_ms === 30000) {
      for (const row of snapshot.rows) {
        if (row.coverage_complete !== true || !Number.isSafeInteger(row.lost) || row.lost < 0) continue;
        const reliable = row.reliability === "reliable";
        const recovered = reliable && Number.isSafeInteger(row.recovered_samples) ? row.recovered_samples : 0;
        const settled = Number.isSafeInteger(row.settled) && row.settled >= 0 ? row.settled : 0;
        const key = linkPairKey(row.source, row.recipient);
        const totals = next.get(key) || { lost: 0, settled: 0, reliableLost: 0, recovered: 0 };
        totals.lost += row.lost;
        totals.settled += settled;
        totals.reliableLost += reliable ? row.lost : 0;
        totals.recovered += recovered;
        next.set(key, totals);
      }
    }
    const changed = next.size !== wireLossByPair.size ||
      [...next].some(([key, v]) => {
        const old = wireLossByPair.get(key);
        return !old || v.lost !== old.lost || v.reliableLost !== old.reliableLost || v.recovered !== old.recovered;
      });
    wireLossByPair = next;
    wireLossFreshUntil = performance.now() + LINK_MESSAGE_AGE_WARN_MS;
    if (changed) {
      restyleEdgesForHealth();
      if (selectedLinkKey) renderLinkDetail(knownLinkPairs.get(selectedLinkKey));
    }
  }

  window.addEventListener("resize", syncEdgeDetailHeight);
  window.addEventListener("resize", syncActivityLayout);
  if (trafficPanelEl && typeof ResizeObserver !== "undefined") {
    new ResizeObserver(syncEdgeDetailHeight).observe(trafficPanelEl);
  }
  if (activityPanelEl && typeof ResizeObserver !== "undefined") {
    new ResizeObserver(syncActivityLayout).observe(activityPanelEl);
  }
  syncEdgeDetailHeight();
  syncActivityLayout();

  if (activityFilterEl) {
    activityFilterEl.addEventListener("change", () => {
      activityFilter = activityFilterEl.value;
      renderActivityLog();
    });
  }
  if (activityTopicFilterEl) {
    activityTopicFilterEl.addEventListener("change", () => {
      activityTopicFilter = activityTopicFilterEl.value;
      renderActivityLog();
    });
  }
  if (activityPlatformFilterEl) {
    activityPlatformFilterEl.addEventListener("change", () => {
      activityPlatformFilter = activityPlatformFilterEl.value;
      renderActivityLog();
    });
  }
  if (activityLinkSelectEl) {
    activityLinkSelectEl.addEventListener("change", () => {
      const key = activityLinkSelectEl.value;
      if (!key) {
        hideEdgeDetail();
        return;
      }
      hideDetail();
      renderLinkDetail(knownLinkPairs.get(key));
    });
  }
  if (activityToggleEl) {
    activityToggleEl.addEventListener("click", () => {
      const collapsed = !activityPanelEl.classList.contains("collapsed");
      activityPanelEl.classList.toggle("collapsed", collapsed);
      activityToggleEl.querySelector(".activity-toggle-icon").textContent = collapsed ? "◂" : "▸";
      activityToggleEl.title = `${collapsed ? "Expand" : "Collapse"} link activity drawer`;
      activityToggleEl.setAttribute("aria-expanded", String(!collapsed));
      syncActivityLayout();
    });
  }
  renderActivityLog();

  function hideEdgeDetail() {
    selectedEdgeId = null;
    selectedLinkKey = null;
    edgeDetailEl.innerHTML = "";
    edgeDetailPanelEl.style.display = "none";
    if (activityLinkSelectEl) activityLinkSelectEl.value = "";
    syncEdgeDetailHeight();
  }

  const edgeDetailClose = edgeDetailPanelEl.querySelector(".ed-close");
  if (edgeDetailClose) edgeDetailClose.addEventListener("click", hideEdgeDetail);

  network.on("selectNode", (p) => {
    if (p.nodes.length) {
      hideEdgeDetail();
      renderDetail(p.nodes[0]);
      applyViewFilters();
    }
  });
  network.on("deselectNode", () => hideDetail());

  network.on("selectEdge", (p) => {
    if (p.nodes && p.nodes.length) return;
    if (p.edges.length) {
      hideDetail();
      renderEdgeDetail(p.edges[0]);
      applyViewFilters();
    }
  });
  network.on("deselectEdge", () => {
    if (!network.getSelection().edges.length) hideEdgeDetail();
  });

  directLinksToggle.addEventListener("change", applyViewFilters);
  relayedLinksToggle.addEventListener("change", applyViewFilters);

  // reporterId is whichever node's roster produced this entry (the observer's own
  // mesh_status peers list, or a peer's embedded peers_seen roster); subjectId is the node
  // that roster entry is ABOUT. reporterId only learns subjectId's presence because
  // subjectId's RouterHealth/heartbeat traffic actually reached it -- the arrow (2026-07-23,
  // "point the way the message actually flows, not who's asking about whom") is drawn
  // subjectId -> reporterId to show that: reporterId "hears"/receives from subjectId. The
  // edge id/pruning key stays reporterId->subjectId (unchanged from before this fix) --
  // only the DataSet's visual from/to swap relative to that key, everything else (decay,
  // color, id-based upsert) is unaffected by which end the arrowhead is drawn at.
  //
  // opts.source labels which relationship produced this edge, drives the color
  // (EDGE_SOURCE_COLOR) -- "mesh_status" (observer's own direct peers list) vs "peers_seen"
  // (a peer's own embedded roster, one hop further out). No persistent on-canvas text label
  // (2026-07-23, dropped a prior attempt) -- vis has no reliable way to offset two edges'
  // labels apart when they overlap (the common reciprocal mesh_status/peers_seen case,
  // straight-only per the arrow-direction fix above), so labels ended up left/right of the
  // line inconsistently or floating disconnected from any visible edge. Color + the legend
  // already convey source; opts.source is folded into the hover title instead, so the
  // source remains internal edge metadata instead of fighting for on-canvas placement.
  // opts.asOfMs anchors decay, derived the same way for both: the wire's own
  // last_seen_delta_ms (D97 added this to RouterPeerRef too -- a duration, not a timestamp,
  // so no clock-sync assumption either way).
  function upsertEdge(reporterId, subjectId, presence, opts) {
    opts = opts || {};
    const isRelayed = opts.source === "peers_seen";
    const reporter = nodes.get(reporterId);
    const subject = nodes.get(subjectId);
    const isPlatformEdge = reporter && subject && reporter.kind !== "observer" &&
      subject.kind !== "observer";
    const sharedTeam = isPlatformEdge && (reporter.teamNames || []).find((team) =>
      (subject.teamNames || []).includes(team));
    const health = healthForPair(reporterId, subjectId);
    const baseColor = health.color;
    const asOfMs = opts.asOfMs != null ? opts.asOfMs : Date.now();
    const opacity = edgeOpacityFor(asOfMs, health.state);
    const curveType = reporterId < subjectId ? "curvedCW" : "curvedCCW";
    edges.update({
      id: `${reporterId}->${subjectId}`, from: subjectId, to: reporterId, arrows: "to",
      label: "",
      dashes: isRelayed ? [8, 6] : false,
      isPlatformEdge, curveType,
      smooth: isPlatformEdge ? { enabled: true, type: curveType, roundness: 0.18 } :
        { enabled: false },
      source: opts.source,
      topologyColor: sharedTeam ? colorForTeam(sharedTeam) : (EDGE_SOURCE_COLOR[opts.source] || "#999999"),
      healthState: health.state,
      healthLabel: health.label,
      width: widthForHealth(health.state),
      color: { color: baseColor, opacity },
      title: edgeTitle(reporterId, subjectId, opts.source),
      hidden: opts.source ? !edgeVisibleBySource({ source: opts.source }) : false,
      baseColor, asOfMs,
      currentOpacity: opacity,
      prunedDead: false,
    });
    refreshParallelEdges(subjectId, reporterId);
  }

  // Platform-to-platform edges arc in opposite deterministic directions so reciprocal peer
  // observations remain separately visible. Control-to-platform edges remain straight.
  function undirectedPairKey(a, b) {
    return a < b ? `${a} ${b}` : `${b} ${a}`;
  }

  function refreshParallelEdges(a, b) {
    const key = undirectedPairKey(a, b);
    const siblings = edges.get({ filter: (e) => undirectedPairKey(e.from, e.to) === key });
    edges.update(siblings.map((e) => ({
      id: e.id,
      smooth: siblings.length > 1 && e.isPlatformEdge ?
        { enabled: true, type: e.curveType, roundness: e.isPlatformEdge ? 0.18 : 0.14 } :
        { enabled: false },
    })));
  }

  // reporterId here matches upsertEdge's reporterId (id/pruning key); the visual `to` field
  // (not `from`) is what now holds it, per the arrow-direction swap above.
  function pruneStaleEdgesFrom(reporterId, currentTargets) {
    edges.get({ filter: (e) => e.to === reporterId }).forEach((e) => {
      if (!currentTargets.has(e.from)) {
        // Keep direct observer-to-platform links as permanent clickable red lines when dead/timed out
        // so operators can always click the link to inspect its Stats & Activity.
        if (e.source === "mesh_status") {
          edges.update({
            id: e.id,
            prunedDead: true,
            healthState: "impaired",
            healthLabel: "link dead / timed out",
            baseColor: EDGE_HEALTH_COLOR.impaired,
            color: { color: EDGE_HEALTH_COLOR.impaired, opacity: 0.85 },
            currentOpacity: 0.85,
            width: widthForHealth("impaired"),
            title: `${e.from} ↔ ${e.to}: link dead / timed out (click to inspect)`,
          });
          return;
        }
        const other = e.from;
        edges.remove(e.id);
        refreshParallelEdges(other, reporterId);
      }
    });
  }

  // Runs independently of sample ingest -- a roster that's gone quiet (no new sample, so no
  // upsertEdge call) still needs its edges to visibly age between updates, not just jump
  // stale the instant the next sample finally arrives.
  function tickEdgeDecay() {
    if (wireLossByPair.size && performance.now() >= wireLossFreshUntil) ingestWireLoss(null);
    const now = Date.now();
    const updates = [];
    edges.get().forEach((e) => {
      if (e.prunedDead || e.asOfMs == null || !e.baseColor) return;
      const health = healthForPair(e.from, e.to);
      const opacity = edgeOpacityFor(e.asOfMs, health.state, now);
      const width = widthForHealth(health.state);
      const title = edgeTitle(e.from, e.to, e.source, health);
      if (Math.abs((e.currentOpacity ?? 1) - opacity) < 0.005 &&
          e.healthState === health.state && e.healthLabel === health.label &&
          e.baseColor === health.color && e.width === width && e.title === title) {
        return;
      }
      updates.push({
        id: e.id,
        currentOpacity: opacity,
        healthState: health.state, healthLabel: health.label, baseColor: health.color,
        title,
        color: { color: health.color, opacity },
        width,
      });
    });
    if (updates.length) edges.update(updates);
    applyViewFilters();
    if (selectedLinkKey !== null) renderLinkDetail(knownLinkPairs.get(selectedLinkKey));
  }
  setInterval(tickEdgeDecay, EDGE_DECAY_TICK_MS);

  // data is one ActRouterMeshStatus sample: {observer_node, observer_router, state_revision,
  // peers: [{health: <full RouterHealth>, presence, last_seen_delta_ms}, ...]}.
  function upsertMeshStatusSample(data, telemetryAgeMs = 0) {
    if (!data || !data.observer_node || !data.observer_router) return;
    const reportAge = age => Number.isFinite(age) && age >= 0 &&
      Number.isFinite(telemetryAgeMs) && telemetryAgeMs >= 0 ? age + telemetryAgeMs : null;
    const observerId = data.observer_node; // already just the node name (RouterMeshStatus)
    timeoutValidUntil.clear();
    const now = performance.now();
    function recordTimeout(a, b, age) {
      if (age == null) return;
      const key = linkPairKey(a, b);
      timeoutValidUntil.set(key, Math.max(timeoutValidUntil.get(key) ?? -Infinity,
        now + LINK_MESSAGE_AGE_WARN_MS - age));
    }
    for (const peer of data.peers || []) {
      if (!peer.health?.router) continue;
      const name = nodeNameOf(peer.health.router);
      if (peer.presence === "PRESENCE_DEAD") recordTimeout(observerId, name, reportAge(0));
      if (peer.presence !== "PRESENCE_ALIVE") continue;
      for (const other of peer.health.peers_seen || []) {
        if (other.presence === "PRESENCE_DEAD" && other.router)
          recordTimeout(name, nodeNameOf(other.router), reportAge(peer.health_age_ms));
      }
    }
    nodes.update({ id: observerId, label: routerLabel(observerId), color: OBSERVER_NODE_COLOR,
             size: 22, font: { color: "transparent" }, kind: "observer",
             health: data.observer_health,
             healthAgeMs: reportAge(data.observer_health_age_ms),
             wanFilterAgeMs: data.observer_wan_writer_filters_age_ms === undefined
               ? undefined : reportAge(data.observer_wan_writer_filters_age_ms),
             meshReceivedAtMs: performance.now(),
             ...OBSERVER_PIN_FIELDS });

    const directPeers = new Set();
    const sampleNodeNames = new Set(
      (data.peers || [])
        .map((p) => p && p.health && p.health.router)
        .filter(Boolean)
        .map((r) => r.slice(0, r.indexOf("/")))
    );
    (data.peers || []).forEach((peerEntry) => {
      const health = peerEntry && peerEntry.health;
      if (!health || !health.router) return;
      const peerId = nodeNameOf(health.router);
      directPeers.add(peerId);

      // Full per-peer detail -- the "full resolution" ActRouterMeshStatus carries that the
      // WAN RouterHealth topic's trimmed peers_seen refs don't.
      const teamNames = deriveTeamNames(health, sampleNodeNames);
      nodes.update({
        id: peerId, label: routerLabel(peerId),
        color: { background: teamFill(teamNames), border: KNOWN_NODE_COLOR },
        borderWidth: 4, size: 22, font: { color: "transparent" },
        // Stashed for the detail panel (interactivity) + team filter — read back from the
        // DataSet on click, so the panel never re-parses the wire.
        kind: "peer", health: health, teamNames: teamNames,
        presence: peerEntry.presence, lastSeenMs: peerEntry.last_seen_delta_ms,
        healthAgeMs: reportAge(peerEntry.health_age_ms), meshReceivedAtMs: performance.now(),
        wanFilterAgeMs: peerEntry.wan_writer_filters_age_ms === undefined
          ? undefined : reportAge(peerEntry.wan_writer_filters_age_ms),
        ...PLATFORM_ROW_Y_FIELDS,
        ...(c2PinFields(health) || {}),
      });
      upsertEdge(observerId, peerId, peerEntry.presence, {
        source: "mesh_status",
        asOfMs: Date.now() - (peerEntry.last_seen_delta_ms || 0),
      });

      // Bonus: each peer's own embedded heartbeat (health) carries ITS OWN peers_seen
      // roster -- reconstructs the fuller multi-hop mesh graph from one LAN vantage point,
      // not just a star centered on the observer.
      const subPeers = new Set();
      (health.peers_seen || []).forEach((subPeer) => {
        if (!subPeer || !subPeer.router) return;
        const subId = nodeNameOf(subPeer.router);
        subPeers.add(subId);
        if (!nodes.get(subId)) {
          nodes.add({ id: subId, label: routerLabel(subId), color: PLACEHOLDER_NODE_COLOR,
                       kind: "placeholder", knownVia: peerId, ...PLATFORM_ROW_Y_FIELDS });
        }
        upsertEdge(peerId, subId, subPeer.presence, {
          source: "peers_seen",
          asOfMs: Date.now() - (subPeer.last_seen_delta_ms || 0),
        });
      });
      pruneStaleEdgesFrom(peerId, subPeers);
    });
    pruneStaleEdgesFrom(observerId, directPeers);
    syncTeamLegend();
    relayoutPlatformRow();
    updateTopologyStatus(data);
  }

  function updateTopologyStatus(data) {
    const directCount = (data.peers || []).length;
    const aliveCount = (data.peers || []).filter((p) => p && p.presence === "PRESENCE_ALIVE").length;
    const relayedCount = edges.get({ filter: (e) => e.source === "peers_seen" }).length;
    const revision = data.state_revision != null ? ` · rev ${data.state_revision}` : "";
        topologyStatus = `View from ${data.observer_node} · control_lan · ${aliveCount}/${directCount} direct alive · ` +
          `${relayedCount} relayed${revision}`;
        setStatus(topologyStatus);
  }

  function ingestSampleArray(samples) {
    if (!Array.isArray(samples)) return 0;
    let n = 0;
    samples.forEach((s) => {
      if (s && s.data) {
        upsertMeshStatusSample(s.data, s.telemetry_age_ms);
        n++;
      }
    });
    if (n) {
      applyViewFilters();                      // new nodes respect active filters/highlight
    }
    return n;
  }

  async function seedFromRest() {
    try {
      const n = await refreshFromRest();
      setStatus(`Seeded ${n} sample(s) from REST — connecting WebSocket…`);
    } catch (err) {
      setTransportState("error", "REST unavailable");
      setStatus(`REST seed error: ${err} — connecting WebSocket…`);
    }
  }

  async function refreshFromRest() {
    fetch(WIRE_DELIVERY_URL).then(resp => {
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      return resp.json();
    }).then(snapshot => {
      if (!websocketConnected) ingestWireLoss(snapshot);
    }).catch(err => console.warn("Wire delivery refresh failed", err));
    const [meshResponse, linkResponse] = await Promise.all([
      fetch(REST_URL),
      fetch(LINK_STATS_URL),
    ]);
    if (!meshResponse.ok) throw new Error(`mesh REST HTTP ${meshResponse.status}`);
    const n = ingestSampleArray(await meshResponse.json());
    if (linkResponse.ok) ingestLinkStats(await linkResponse.json());
    if (!websocketConnected) setTransportState("rest", "REST polling");
    return n;
  }

  // Single always-on push socket -- no connection-creation POST, no HELLO handshake, no
  // bind_datareader frame (that was all WIS's own application-level protocol; the bridge
  // just pushes {"data": {...}} directly, same envelope as the REST seed).
  function connectWebSocket() {
    websocketConnected = false;
    const ws = new WebSocket(WS_URL);

    ws.onopen = () => {
      websocketConnected = true;
      setTransportState("websocket", "WebSocket live");
    };

    ws.onmessage = (evt) => {
      let msg;
      try {
        msg = JSON.parse(evt.data);
      } catch (_err) {
        return;
      }
      window.dispatchEvent(new CustomEvent("act-dashboard-message", { detail: msg }));

      if (msg.type === "delivery_stats") {
        ingestWireLoss(msg.data);
        return;
      }
      if (msg.type === "platform_status" || msg.type === "platform_restarts") return;

      if (msg.type === "traffic_node_stats") {
        if (msg.data.schema_version >= 2) updateNodeRates([...(msg.data.rate_backfill || []), msg.data]);
        return;
      }


      if (msg.type === "link_stats") {
        ingestLinkStats(msg.data);
        return;
      }

      const meshWrapped = (msg.type === "mesh_status") ? { data: msg.data } : msg;
      if (ingestSampleArray([meshWrapped])) {
        setStatus(`${topologyStatus} · ${new Date().toLocaleTimeString()} · ` +
            `${nodes.length} nodes / ${edges.length} edges`);
      }
    };

    ws.onclose = () => {
      websocketConnected = false;
      setTransportState("rest", "REST polling");
      setStatus("WebSocket closed — reconnecting…");
      setTimeout(connectWebSocket, RECONNECT_DELAY_MS);
    };
    ws.onerror = () => {
      setTransportState("rest", "REST polling");
      setStatus("WebSocket error — reconnecting…");
    };
  }

  // --- Team assignment (team-control-topic-plan.md §4) ----------------------------
  // Right-click a platform node → modal prompt → POST TeamAssignment to the bridge. The
  // partition change propagates through the mesh; the node's RouterHealth.team_partition
  // updates within ~1-2 heartbeat cycles and the existing ring rendering recolours
  // automatically — no new subscription needed.
  function publishTeamAssignment(platformNode, teamName) {
    const sample = { platform_node: platformNode, team_name: teamName };
    return fetch(ASSIGN_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sample),
    }).then((resp) => {
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      setStatus(`Assigned ${platformNode} → ${teamName || "(no team)"}`);
    }).catch((err) => {
      setStatus(`Team assignment failed: ${err}`);
    });
  }

  // Context menu (right-click on a node). Vis.js fires "oncontext" but doesn't expose
  // a built-in context menu, so we position a small custom one at the pointer and let
  // the user pick "Assign to team" or "Remove from team".
  const ctxMenu = document.createElement("div");
  ctxMenu.id = "ctx-menu";
  ctxMenu.style.cssText = "display:none;position:absolute;z-index:1000;" +
    "background:#1e2028;border:1px solid #3a3f4a;border-radius:4px;padding:2px 0;" +
    "font:13px/1.6 sans-serif;color:#e6e8eb;min-width:160px;box-shadow:0 4px 12px rgba(0,0,0,.4);";
  document.body.appendChild(ctxMenu);
  let ctxNodeId = null;

  function syncTopicViews(poll = false) {
    const activeTab = document.body.dataset.activeTab;
    const ids = new Set((!activeTab || activeTab === "mesh" ? [ctxNodeId, selectedId] : [])
      .filter(id => id && isPlatform(nodes.get(id))));
    for (const id of topicViews.keys()) if (!ids.has(id)) topicViews.delete(id);
    for (const id of ids) {
      const existing = topicViews.get(id);
      const view = existing || { revision: 0, message: "Loading requested topics…" };
      topicViews.set(id, view);
      if (poll && ctxNodeId === id) renderRequestedTopics(id); // Expire evidence even during a slow request.
      if ((!existing || poll) && !view.reading && !pendingWrites.has(id)) readTopics(id, view);
    }
  }

  async function topicResponse(id, response, started) {
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.error || `HTTP ${response.status}`);
    }
    const data = await response.json();
    if (data.platform_node !== id || !Array.isArray(data.topics) ||
        !data.topics.every(t => t && typeof t.name === "string" &&
          typeof t.selected === "boolean" && typeof t.editable === "boolean")) {
      throw new Error("Invalid platform topic response");
    }
    for (const t of data.topics) {
      t.evidenceUntil = Number.isFinite(t.verification_ttl_ms) ? started + t.verification_ttl_ms : 0;
    }
    return data;
  }

  function updateTopicUI(id) {
    if (ctxNodeId === id) renderRequestedTopics(id);
    if (selectedId === id) renderDetail(id);
    network.redraw();
  }

  async function readTopics(id, view) {
    const revision = ++view.revision;
    view.reading = true;
    try {
      const started = performance.now();
      const response = await fetch(`${PLATFORM_TOPICS_URL}?platform_node=${encodeURIComponent(id)}`,
        { cache: "no-store", signal: AbortSignal.timeout(10000) });
      const snapshot = await topicResponse(id, response, started);
      if (topicViews.get(id) !== view || view.revision !== revision) return;
      view.snapshot = snapshot;
      view.message = view.actionError || "";
    } catch (error) {
      if (topicViews.get(id) !== view || view.revision !== revision) return;
      view.snapshot = null;
      view.message = `Requested topics unavailable: ${error.message}`;
    } finally {
      if (topicViews.get(id) === view && view.revision === revision) {
        view.reading = false;
        updateTopicUI(id);
      }
    }
  }

  async function changeTopic(id, view, topic) {
    if (topicViews.get(id) !== view || !view.snapshot?.topics.includes(topic) ||
        !topic.editable || pendingWrites.has(id) || missionLabel(view.snapshot.mission_state) === "Unknown") return;
    const body = { platform_node: id, topic: topic.name, enabled: !topic.selected,
      mission_state: view.snapshot.mission_state };
    pendingWrites.add(id);
    ++view.revision; // A read started before this edit cannot acknowledge it.
    view.reading = false;
    view.actionError = "";
    view.message = `Waiting for ${topic.name} acknowledgement…`;
    updateTopicUI(id);
    try {
      const started = performance.now();
      const response = await fetch(PLATFORM_TOPICS_URL, { method: "POST",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const snapshot = await topicResponse(id, response, started);
      if (topicViews.get(id) !== view) return;
      view.snapshot = snapshot;
      view.message = "";
      if (!snapshot.topics.some(t => t.name === topic.name && t.selected === body.enabled)) {
        throw new Error("Selection was not acknowledged");
      }
    } catch (error) {
      if (topicViews.get(id) !== view) return;
      view.snapshot = null;
      view.message = view.actionError = `Change not confirmed: ${error.message}`;
    } finally {
      pendingWrites.delete(id);
      const current = topicViews.get(id);
      if (current) {
        updateTopicUI(id);
        if (current !== view || !current.snapshot) readTopics(id, current);
      }
    }
  }

  function renderRequestedTopics(id) {
    const view = topicViews.get(id);
    const list = ctxMenu.querySelector(".requested-topic-list");
    if (!view || !list) return;
    const mission = missionLabel(view.snapshot?.mission_state);
    const feedback = ctxMenu.querySelector(".topic-feedback");
    feedback.textContent = feedback.title = view.message || "";
    const topics = view.snapshot?.topics || [];
    const disabled = pendingWrites.has(id) || mission === "Unknown";
    // Samples change more often than permissions. Keep keyboard focus while polling.
    const signature = JSON.stringify([disabled, topics.map(t => [t.name, t.selected, t.editable, t.reason, writerEvidence(t)])]);
    if (list.dataset.signature === signature) return;
    list.dataset.signature = signature;
    list.replaceChildren();
    for (const t of topics) {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = t.selected;
      input.disabled = disabled || !t.editable;
      input.addEventListener("change", () => {
        const current = view.snapshot?.topics.find(topic => topic.name === t.name);
        input.checked = Boolean(current?.selected);
        if (current) changeTopic(id, view, current);
      });
      label.append(input, t.name);
      const evidence = document.createElement("small");
      evidence.className = "topic-evidence";
      evidence.textContent = evidence.title = writerEvidence(t);
      label.append(evidence);
      if (t.reason && !t.editable) {
        const reason = document.createElement("small");
        reason.textContent = t.reason;
        label.append(reason);
      }
      list.append(label);
    }
  }

  setInterval(() => syncTopicViews(true), 1500);
  window.addEventListener("act-workspace-change", ({detail}) => {
    if (detail.name !== "mesh") {
      hideCtxMenu();
      hideEdgeDetail();
    } else {
      syncTopicViews(true);
    }
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && ctxNodeId) hideCtxMenu();
  });

  function hideCtxMenu() {
    window.ACTPlatformRestart?.close();
    ctxMenu.style.display = "none";
    ctxNodeId = null;
    syncTopicViews();
  }
  document.addEventListener("click", (e) => {
    // Don't hide if clicking inside the team-input modal
    if (e.target.closest("#team-input-modal, #ctx-menu")) return;
    hideCtxMenu();
  });
  document.addEventListener("contextmenu", (e) => {
    // Let only the vis canvas handler show the menu; hide on any other right-click.
    if (!e.target.closest("#graph")) hideCtxMenu();
  });

  function ctxItem(label, fn) {
    const el = document.createElement("div");
    el.textContent = label;
    el.style.cssText = "padding:4px 14px;cursor:pointer;";
    el.addEventListener("mouseenter", () => { el.style.background = "#2a2d38"; });
    el.addEventListener("mouseleave", () => { el.style.background = ""; });
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      const savedNodeId = ctxNodeId;   // capture before hideCtxMenu nulls it
      hideCtxMenu();
      fn(savedNodeId);
    });
    return el;
  }

  // Inline team-selection modal — replaces window.prompt() which is not supported
  // in VS Code's Simple Browser (throws "prompt() is not supported").
  const teamInputModal = document.createElement("div");
  teamInputModal.id = "team-input-modal";
  teamInputModal.style.cssText = "display:none;position:fixed;top:0;left:0;right:0;bottom:0;" +
    "z-index:2000;background:rgba(0,0,0,.5);align-items:center;justify-content:center;";
  teamInputModal.innerHTML =
    `<div style="background:#1e2028;border:1px solid #3a3f4a;border-radius:6px;padding:16px 20px;` +
    `min-width:280px;box-shadow:0 8px 24px rgba(0,0,0,.6);font:13px/1.6 sans-serif;color:#e6e8eb;">` +
    `<div id="team-input-label" style="margin-bottom:8px;"></div>` +
    `<select id="team-input-field" style="width:100%;box-sizing:border-box;` +
    `padding:6px 10px;background:#14181f;border:1px solid #3a3f4a;border-radius:4px;` +
    `color:#e6e8eb;font:13px sans-serif;outline:none;"><option value="TEAM_A">Alpha</option>` +
    `<option value="TEAM_B">Bravo</option><option value="TEAM_C">Reserve</option>` +
    `<option value="">Unassigned</option></select>` +
    `<div style="margin-top:12px;display:flex;gap:8px;justify-content:flex-end;">` +
    `<button id="team-input-cancel" style="padding:4px 14px;background:#2a2d38;border:1px solid #3a3f4a;` +
    `border-radius:4px;color:#e6e8eb;cursor:pointer;font:13px sans-serif;">Cancel</button>` +
    `<button id="team-input-ok" style="padding:4px 14px;background:#3aa655;border:none;` +
    `border-radius:4px;color:#fff;cursor:pointer;font:13px sans-serif;">Assign</button>` +
    `</div></div>`;
  document.body.appendChild(teamInputModal);

  const teamInputLabel = teamInputModal.querySelector("#team-input-label");
  const teamInputField = teamInputModal.querySelector("#team-input-field");
  const teamInputOk = teamInputModal.querySelector("#team-input-ok");
  const teamInputCancel = teamInputModal.querySelector("#team-input-cancel");
  let teamInputResolve = null;

  function showTeamInput(nodeId) {
    teamInputLabel.textContent = `Team name for ${nodeId}:`;
    const currentTeam = (nodes.get(nodeId).teamNames || [])[0] || "";
    teamInputField.value = ["TEAM_A", "TEAM_B", "TEAM_C"].includes(currentTeam) ? currentTeam : "";
    teamInputModal.style.display = "flex";
    teamInputField.focus();
    return new Promise((resolve) => { teamInputResolve = resolve; });
  }

  function closeTeamInput(value) {
    teamInputModal.style.display = "none";
    if (teamInputResolve) { teamInputResolve(value); teamInputResolve = null; }
  }

  teamInputOk.addEventListener("click", () => closeTeamInput(teamInputField.value));
  teamInputCancel.addEventListener("click", () => closeTeamInput(null));
  teamInputField.addEventListener("keydown", (e) => {
    if (e.key === "Enter") closeTeamInput(teamInputField.value);
    if (e.key === "Escape") closeTeamInput(null);
  });

  function applyEdgeImpairment(source, destination, label, values) {
    setStatus(`Applying ${label} on ${source} ↔ ${destination}…`);
    return fetch(`${HTTP_ORIGIN}/api/emane_controller`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source,
        destination,
        direction: "bidirectional",
        kind: "commeffect",
        loss_percent: values.loss_percent ?? 0,
        latency_ms: values.latency_ms ?? 0,
        jitter_ms: values.jitter_ms ?? 0,
        unicast_bps: values.unicast_bps ?? 0,
        broadcast_bps: values.broadcast_bps ?? 0,
        duplicate_percent: 0,
      }),
    }).then(async (resp) => {
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
      setStatus(`${source} ↔ ${destination}: ${label} applied`);
    }).catch((err) => {
      setStatus(`EMANE impairment failed (${source} ↔ ${destination}): ${err.message}`);
    });
  }

  function openEdgeContextMenu(edge, pageX, pageY) {
    ctxNodeId = null;
    ctxMenu.innerHTML = "";
    const title = document.createElement("div");
    title.textContent = `${edge.from} ↔ ${edge.to}`;
    title.style.cssText = "padding:5px 14px;font-weight:700;font-size:12px;color:#7dd3fc;border-bottom:1px solid #2e3848;";
    ctxMenu.appendChild(title);

    const presets = [
      { label: "Degrade: 25% packet loss", color: "#fbbf24", values: { loss_percent: 25 } },
      { label: "Degrade: 50% packet loss", color: "#fb923c", values: { loss_percent: 50 } },
      { label: "Kill link: 100% loss", color: "#f87171", values: { loss_percent: 100 } },
      { label: "High latency: 250 ms (+50 ms jitter)", color: "#fbbf24", values: { latency_ms: 250, jitter_ms: 50 } },
      { label: "Constrained: 256 kbps + 10% loss", color: "#fb923c", values: { unicast_bps: 256000, broadcast_bps: 256000, loss_percent: 10 } },
    ];
    for (const p of presets) {
      const item = document.createElement("div");
      item.textContent = p.label;
      item.style.cssText = `padding:5px 14px;cursor:pointer;color:${p.color};`;
      item.addEventListener("mouseenter", () => { item.style.background = "#2a2d38"; });
      item.addEventListener("mouseleave", () => { item.style.background = ""; });
      item.addEventListener("click", () => {
        hideCtxMenu();
        applyEdgeImpairment(edge.from, edge.to, p.label, p.values);
      });
      ctxMenu.appendChild(item);
    }

    const restore = document.createElement("div");
    restore.textContent = "Restore link (0% loss / 0 ms)";
    restore.style.cssText = "padding:6px 14px;cursor:pointer;color:#4ade80;border-top:1px solid #2e3848;font-weight:600;";
    restore.addEventListener("mouseenter", () => { restore.style.background = "#2a2d38"; });
    restore.addEventListener("mouseleave", () => { restore.style.background = ""; });
    restore.addEventListener("click", () => {
      hideCtxMenu();
      applyEdgeImpairment(edge.from, edge.to, "Restored (nominal)", { loss_percent: 0, latency_ms: 0, jitter_ms: 0, unicast_bps: 0, broadcast_bps: 0 });
    });
    ctxMenu.appendChild(restore);

    const inspect = document.createElement("div");
    inspect.textContent = "Inspect link (Stats & Activity)";
    inspect.style.cssText = "padding:5px 14px;cursor:pointer;color:#cbd5e1;border-top:1px solid #2e3848;";
    inspect.addEventListener("mouseenter", () => { inspect.style.background = "#2a2d38"; });
    inspect.addEventListener("mouseleave", () => { inspect.style.background = ""; });
    inspect.addEventListener("click", () => {
      hideCtxMenu();
      hideDetail();
      renderEdgeDetail(edge.id);
    });
    ctxMenu.appendChild(inspect);

    document.querySelectorAll(".vis-tooltip").forEach(el => { el.style.visibility = "hidden"; });
    ctxMenu.style.left = `${Math.max(0, Math.min(pageX, window.innerWidth - 280))}px`;
    ctxMenu.style.top = `${Math.max(56, Math.min(pageY, window.innerHeight - 300))}px`;
    ctxMenu.style.display = "block";
  }

  network.on("oncontext", (params) => {
    params.event.preventDefault();
    document.querySelectorAll(".vis-tooltip").forEach(el => { el.style.visibility = "hidden"; });
    const nodeId = network.getNodeAt(params.pointer.DOM);
    if (!nodeId) {
      const edgeId = network.getEdgeAt(params.pointer.DOM);
      const edge = edgeId ? edges.get(edgeId) : null;
      if (edge) {
        window.ACTPlatformRestart?.close();
        openEdgeContextMenu(edge, params.event.pageX, params.event.pageY);
      } else {
        hideCtxMenu();
      }
      return;
    }
    const n = nodes.get(nodeId);
    if (!n || n.kind === "observer") { hideCtxMenu(); return; }
    window.ACTPlatformRestart?.close();
    ctxNodeId = nodeId;
    ctxMenu.innerHTML = "";
    ctxMenu.appendChild(ctxItem("Assign to team…", (nodeId) => {
      showTeamInput(nodeId).then((team) => {
        if (team != null) publishTeamAssignment(nodeId, team);
      });
    }));
    ctxMenu.appendChild(ctxItem("Remove from team", (nodeId) => {
      publishTeamAssignment(nodeId, "");
    }));
    if (isPlatform(n)) {
      ctxMenu.insertAdjacentHTML("beforeend", `<details class="requested-topics"><summary>Requested topics</summary>
        <small>Checked = requested by C2. WAN filter status is reported separately.</small>
        <div class="requested-topic-list"></div></details><div role="status" class="topic-feedback"></div>`);
      window.ACTPlatformRestart?.open(ctxMenu, nodeId);
    }
    syncTopicViews(true);
    renderRequestedTopics(nodeId);
    const clampCtxMenu = () => {
      const rect = ctxMenu.getBoundingClientRect();
      const maxTop = Math.max(56, window.innerHeight - rect.height - 36);
      const curTop = parseFloat(ctxMenu.style.top) || params.event.pageY;
      ctxMenu.style.top = `${Math.max(56, Math.min(curTop, maxTop))}px`;
    };
    ctxMenu.style.left = `${Math.max(8, Math.min(params.event.pageX, window.innerWidth - 320))}px`;
    ctxMenu.style.top = `${Math.max(56, Math.min(params.event.pageY, window.innerHeight - 280))}px`;
    ctxMenu.style.display = "block";
    clampCtxMenu();
    const reqDetails = ctxMenu.querySelector("details.requested-topics");
    if (reqDetails) reqDetails.addEventListener("toggle", () => requestAnimationFrame(clampCtxMenu));
  });

  fetch(`${HTTP_ORIGIN}/api/system_config`).then((resp) => resp.ok ? resp.json() : null)
    .then((cfg) => {
      const timeoutMs = parsePresenceTimeoutMs(cfg);
      if (timeoutMs && timeoutMs > 0) {
        edgeDecayWindowMs = timeoutMs;
        tickEdgeDecay();
      }
    }).catch(() => {});
  window.addEventListener("act-dashboard-message", ({ detail: msg }) => {
    if (msg && msg.type === "link_thresholds" && msg.data) {
      ingestLinkThresholds(msg.data);
    }
  });
  fetch(LINK_THRESHOLDS_URL, { cache: "no-store" })
    .then((resp) => resp.ok ? resp.json() : null)
    .then(ingestLinkThresholds).catch(() => {});
  fetch(LINK_STATS_URL).then((resp) => resp.ok ? resp.json() : null)
    .then(ingestLinkStats).catch(() => {});
  setInterval(() => {
    if (!websocketConnected) {
      refreshFromRest().catch(() => setTransportState("error", "REST unavailable"));
    }
  }, REST_REFRESH_MS);
  seedFromRest().then(connectWebSocket);
})();
