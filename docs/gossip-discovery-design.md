# Adaptive decentralized peer discovery

**Status: proposed design for [Phase 9, S6](roadmap.md#s6-backlog-overlapping-unicast-seeds-and-gossip-based-peer-discovery).**
The individual API experiments below are complete. The distributed protocol
and its performance on an impaired WAN are not yet validated.

## Goal

Let platforms find one another using a few configured unicast addresses,
without multicast, a mandatory command-and-control (C2) directory, or a
complete fleet roster on every platform. After bootstrap, each reachable
pair should discover one another directly. Gossip exchanges introductions;
it does **not** relay application data or grant access to mission traffic.

Sparse bootstrap reduces the addresses a platform must know initially.
It does not bound the final mesh: six platforms can form 15 direct pairs,
or 30 directed discovery relationships. Measure total traffic rather than
assuming a bandwidth saving.

## Design precedent: Zenoh Gossip Scouting

With multicast disabled, a Zenoh peer first connects to one or more
configured peers or routers. On a new link, Zenoh sends its known nodes
over the session using internal `LinkStateList` messages, not an application
topic. Entries can carry a Zenoh ID (ZID), role, sequence number and network
locators. When a locator arrives, the receiver can initiate a direct session
if policy permits and no unicast session already exists.

| Zenoh mechanism | Proposed ACT behavior |
|---|---|
| Explicit entry points | Generate overlapping unicast windows and optional distant seeds. |
| Exchange on new links and locator changes | Buffer changes until the next local pulse. Use heartbeat digests and periodic snapshots for repair. |
| `target` selects gossip recipients; `autoconnect` selects whom to connect to. Routers do not automatically connect by default. | Separate who receives reports, who is eligible for direct discovery and who is confirmed locally. Initially seek all permitted fleet peers. |
| `multihop: false` by default; forwarding reports farther adds traffic | Advertise direct sightings by default. Evaluate bounded forwarding separately from application routing. |
| Optional `greater-zid` lets only the higher ID initiate | Test higher-ID-first initiation with a reciprocal fallback, not permanent suppression. |

Sources: [Zenoh deployment guide](https://zenoh.io/docs/getting-started/deployment/),
[gossip configuration](https://github.com/eclipse-zenoh/zenoh/blob/ad7fd91dfb795b149d9a58c90f3be6a361c001e9/DEFAULT_CONFIG.json5#L201-L233)
and [protocol implementation](https://github.com/eclipse-zenoh/zenoh/blob/ad7fd91dfb795b149d9a58c90f3be6a361c001e9/zenoh/src/net/protocol/gossip.rs).
The heartbeat digest and snapshot schedule are ACT proposals, not claims
about Zenoh's protocol.

## 1. Choose a small, persistent seed set

Generate bootstrap locators from the same stable platform index used for
optional pulse staggering. Configure a group size `N`, first platform ID,
first usable WAN address, discovery transport and port mapping, window
width `W` and required minimum overlap `O` between adjacent windows.
Group size includes self; window width counts remote seeds only.

For contiguous IDs and addresses, let `i = platform_id - first_id`.
For sparse deployments use a stable deployment-assigned slot and address
map instead. Never renumber slots based on who is currently online.

```text
start(i) = (1 + i * (W - O)) mod N
locator(j) = configured discovery transport and port for WAN address base + j
```

Walk forward from `start(i)` around the group, skipping self, until `W`
distinct remote locators are selected. Require `0 <= i < N` and
`0 <= O < W < N`. Validate the generated lists, not just the stride:
wraparound and self-exclusion can change the actual overlap. Reject a plan
that misses the required overlap, uses invalid or duplicate addresses, or
leaves the bootstrap graph disconnected under the configured acceptance
policy. Check connectivity after up to the deployment's target number of
offline platforms as well.

Example: IDs 30–35, address base `192.0.2.30`, `N=6`, `W=3`, `O=2`.
The last column illustrates the optional one-second reset schedule in §4.

| Platform ID | Seed address suffixes | Reset offset (ms, rounded) |
|---|---|---:|
| 30 | .31, .32, .33 | 0 |
| 31 | .32, .33, .34 | 167 |
| 32 | .33, .34, .35 | 333 |
| 33 | .34, .35, .30 | 500 |
| 34 | .35, .30, .31 | 667 |
| 35 | .30, .31, .32 | 833 |

With one-sided discovery, this small example already covers every pair.
To test gossip itself, also run `W=2`, `O=1`: opposite pairs such as 30
and 33 must learn about each other. For strict acceptance, include reverse
seed entries and recheck the resulting peer count and overlap.

Choose one or two stable distant seeds outside the window from permitted
addresses, preferably in different failure zones. Derive the choice from
the platform ID and deployment configuration so restarts are predictable.
Wrap within the configured range, skip self and duplicates, and reject
impossible configurations. Retain the original seeds during outages.

**Overlapping addresses are not enough.** At least one live, reachable
discovery path must connect the groups. Where both ends require explicit
peers, provision reciprocal seed pairs. A vacant shared address cannot
introduce anyone, and gossip cannot cross a fully disconnected partition.

## 2. Exchange introductions, not full lists on every pulse

Use an always-on infrastructure topic independent of team membership,
mission state and application subscriptions. By default each platform advertises only
peers it has observed directly. Never turn a secondhand report into a fresh
local sighting by repeating it.

For example, A and C each discover B. B advertises A and C. A learns C's
address and C learns A's. Both can now initiate direct discovery, even if
their policy requires reciprocal additions. B is not in the data path.
Once A confirms C directly, A can introduce C to another neighbor without
forwarding B's report. This is how one-hop introductions can grow a mesh.

An optional **transitive** mode would forward secondhand leads with the
original reporter, session, revision, remaining lifetime and a decreasing
hop limit. Suppress duplicates and never reset age on forwarding. Keep this
mode off unless tests show a benefit over direct sightings alone.

At each pulse send the compact heartbeat and **at most one** consolidated
membership update. A due snapshot replaces the delta for that pulse.
No match, discovery or report callback sends gossip or calls `add_peer`.

| Condition at pulse | What the publisher sends |
|---|---|
| Heartbeat | Reporter ID, session, membership revision and digest |
| Direct membership or locator changes since last publication | One delta containing the net changes; none if the changes cancel out |
| Startup, new infrastructure matches or periodic repair due | One current snapshot covering all pending changes and joins |

Each delta names its base and new revisions and lists additions, replacements
and withdrawals. Each entry identifies the logical platform, current participant GUID, approved
WAN discovery address (locator) and observation age. Compute the digest over
sorted identities, GUIDs and locators, excluding changing ages. Advance the
revision only when that membership changes. A withdrawal means **this
reporter** no longer sees a peer, not that the fleet should delete it.

Track each reporter separately. Ignore duplicate and older revisions. Apply
a delta only to its exact base. On a gap, digest mismatch or reporter restart,
wait for a complete snapshot before trusting that reporter's new view.
Bound snapshot size and expire old reports using local elapsed time.
A summary never refreshes direct liveness. Determine snapshot cadence and
size limits from the WAN measurements below.

## 3. Reconcile with the service-owned WAN participant

One coordinator per WAN participant owns seed configuration, successful
runtime additions, pending candidates and direct observations. Use a stable
WAN port, not a transient application route. Release port handles before
disable and reacquire them on enable. Rebuild runtime addition state when
the participant is replaced; do not close service-owned entities.

The local heartbeat pulse is the **only** reconciliation clock. Between
pulses, buffer reports in a bounded queue and mark changed state for review.
On overflow, flag the affected view for snapshot repair. On every pulse,
even when no event arrived:

1. Enumerate `discovered_participants()` and resolve each handle with
   `discovered_participant_data()`. Record complete matching identities and
   GUIDs. Count lookup races with departing participants; they are not
   successful confirmations.
2. Compare direct observations with the last advertised view and publish
   according to §2. Merge fresh introductions. Reject self, disallowed networks, transports
   or ports, malformed descriptors and identity conflicts. Deduplicate by
   normalized locator across reporters, configured seeds and pending work.
   Bound candidates and additions per interval; report rejected or deferred work.
3. Attempt at most `K` calls to `add_peer` per pulse across all reporters,
   including retries. Carry pending candidates forward, not unused budget.
   Skip already discovered or successfully configured locators. Record success locally.
   A successful call means **configured**, not reachable. Do not repeat it
   every pulse or use the initial seed list as a runtime addition ledger.
4. Confirm the expected participant directly, then check required endpoint
   matches separately. Use a sequence-matched request/acknowledgment in
   qualification to prove communication.

**Optional initiation policy:** for a newly introduced pair, the higher
stable platform ID tries first. The lower ID schedules its own addition
after a bounded number of pulses unless direct discovery is confirmed. If reciprocal
configuration is required, both sides are eligible on the next pulse. Never delay initial
seeds. The [C2 spike](../spikes/c2_peer_bootstrap/README.md) showed that
one-sided addition alone can leave a strict peer undiscovered.

| Local state | Evidence or next action |
|---|---|
| Reported | Fresh third-party lead; no direct evidence yet |
| Probing | Seed or successful runtime addition; awaiting direct confirmation |
| Backoff | Addition failed or confirmation overdue; defer work by whole pulses |
| Discovered | Complete direct participant data matches the expected identity |
| Connected | Required infrastructure endpoints match |
| Stale / dead | Local presence policy indicates loss; gossip cannot override it |

Allow direct seed discovery without a prior report. On restart, confirm the
new GUID rather than inheriting the old session's connection state. Names
and GUIDs alone do not authenticate peers. Enforce deployment trust policy
before accepting introductions; an address allowlist only limits scope.

## 4. Pace startup and recovery

Autonomous platforms normally start independently. Use a local monotonic
timer with period `T`; no clock coordination or per-pulse jitter is required.
For example, `T = 1 s` and `K = 2` admit at most two runtime attempts per
platform per pulse, even if one report contains 30 new addresses. These
are experimental values, not defaults.

- **Network outage or reset with timers intact:** keep the existing phase
  and original seeds. Resume on the next scheduled pulse, not on link-up.
  Skip missed ticks rather than running catch-up pulses.
- **Synchronized restart or reset that recreates timers:** optionally delay
  the first discovery pulse by `offset(i) = i * T / N` from timer creation,
  then repeat every `T`. Apply the offset once, not on every reconnect.
  This spreads simultaneous starts; without a common start time the slots
  are approximate, not reserved. Optional startup jitter is an alternative.
- **Failed additions:** retry with capped exponential backoff in whole
  pulses. Do not re-add successful locators simply because confirmation
  is overdue or another reporter withdrew them.

These controls govern coordinator work, not necessarily native DDS packet
rates. Measure both. Keep fixed discovery and topic QoS in external XML.
Qualify `remove_peer` and re-add behavior before using it to reclaim
runtime entries; do not assume removal disconnects an existing participant.

## 5. Evidence and qualification

- [C2 bootstrap runtime spike](../spikes/c2_peer_bootstrap/README.md):
  six isolated SPDP/SPDP2 runs demonstrated directory-driven additions,
  direct identity checks, late starts, reciprocal discovery and restart.
  The directory was centralized; the gossip loop was not tested.
- [Routing Service participant API probe](../spikes/routing_service_peer_api/README.md):
  the processor calls compiled and linked, but no service ran. First run
  the plugin with a real WAN connection, shared routes, port disable/enable,
  participant replacement and remove/re-add before fleet testing.

Compare static all-to-all unicast, C2 directory bootstrap, overlapping
windows alone and windows with distant seeds under identical EMANE conditions.
Start with six platforms and no C2 dependency in the gossip cases. Vary
overlap and distant seed count, then increase fleet size.

| Scenario | Required observation |
|---|---|
| Cold start and late join | All 30 directed identities confirmed in a reachable six-node fleet; matching endpoints and direct request/ack for every pair |
| Simultaneous introductions | Compare both-sides and higher-ID-first attempts; confirm fallback under asymmetric reachability and reciprocal addition under strict policy |
| One-hop versus transitive gossip | Measure convergence and extra bytes; verify hop limits, expiry and no secondhand confirmations |
| Duplicate, lost or reordered updates | No duplicate successful adds; a later snapshot repairs missed deltas |
| Missing seeds, bridge loss and network split | No false direct confirmations; isolated groups reconnect after a viable discovery path returns |
| Generated seed plans | Check the six example lists, wraparound, self-exclusion, overlap, reciprocal policy and offline-platform target |
| Burst of changes between pulses | No immediate sends or adds; at most one membership update and `K` attempts per pulse including retries |
| Simultaneous restart | Compare peak traffic with and without ID offsets; confirm new GUIDs and bounded work |
| Network reset with timers intact | Preserve phase; no link-up surge from catch-up pulses or accumulated admission credit |
| Invalid locators and conflicting reports | Rejections are visible; no out-of-policy peer additions |
| Team or mission change | Discovery continues without broadening application subscriptions |

Record time to first peer and full convergence, peak and total discovery
bytes, peer-exchange bytes, steady-state bytes per second and rejoin cost.
Count failed lookups, attempted and successful additions, deferred work and
false confirmations. Set bandwidth and recovery targets before adoption.
Bounded-neighbor application forwarding remains a separate design.
