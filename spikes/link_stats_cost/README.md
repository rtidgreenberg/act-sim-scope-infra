# Cost of publishing full link protocol statistics

Repeat with `python3 spikes/link_stats_cost/launch.py` from the checkout with Docker access,
the local `connext:7.7.0` image, its license directory and the cached yaml-cpp sources.
No live mesh or host-network access is needed. The launcher prints the retained report
directory; builds and generated type files are private and disposable. Pass
`--platforms 6` for the six-peer-per-gateway comparison (seven gateways total).

The control publishes only the older selected fields. The full variant **also** publishes a
typed snapshot on each matched endpoint row, not a peer-wide sum. The installed Modern
C++ header supplies the inventory: 25 reader and 30 writer getters. Both components
of each native event counter (total and change) are included. Sequence markers and
gauges are signed values; the unacknowledged subscription handle uses the same text
format as the existing handle key. The opposite endpoint's snapshot is absent. This
is a measurement of that additive encoding, not a lower bound for alternative encodings.

Three private IPv6 loopback gateways each see two peers, six WAN topics, and 24
matched endpoint rows. Each gateway publishes two LAN link-stat records per tick.
The offered stream is 100 small commands/s from Control_20 to Platform_30 with an
immediate application ACK in the reverse direction. Platform_31 remains matched
but does not issue application ACKs. Both variants use the same default CMake flags,
production WAN profiles, full monitoring, and one stats subscriber per LAN.

The four trials run selected/full/full/selected with fresh processes. Each checks
exact command and ACK contents, excludes the first 300 pairs from latency results,
and times the remaining 2,500. Forward and round-trip times use the same monotonic
clock, from just before publishing to the receiving test application taking the
sample (200 us polling sleep, not a network-only latency). Tick time includes
polling, building records, converting, writing, and normal collector logging.
CPU is the sum of the three gateway processes, not the driver. CDR bytes are
measured by reserializing received LAN stats records, not by counting network
packets. No RF loss or WAN telemetry-bandwidth experiment is implied.

## Measured result (2026-12-03)

| Trial | Mean tick (ms) | Tick p95 (ms) | Forward p99 (ms) | ACK RTT p50 / p95 / p99 / max (ms) | Gateway CPU (ms/s) |
|---|---:|---:|---:|---|---:|
| Selected 1 | 0.876 | 1.073 | 27.06 | 21.11 / 31.34 / 39.65 / 55.30 | 616.6 |
| Full 1 | 1.200 | 1.606 | 29.87 | 23.53 / 32.79 / 43.81 / 55.74 | 612.9 |
| Full 2 | 1.256 | 1.610 | 28.86 | 20.80 / 31.33 / 41.37 / 51.47 | 614.8 |
| Selected 2 | 0.847 | 1.091 | 30.09 | 23.16 / 32.66 / 43.31 / 56.22 | 616.0 |

All 11,200 command/ACK pairs matched the originals, including warm-up. Full LAN
records decoded with all 40 reader or 45 writer values per corresponding topic
row. Median record size was 6,892 versus 2,580 bytes, an extra 8,624 payload
bytes per gateway per nominal one-second interval at two peers. The additional
time in the collector was repeatable; the direction of the p99 RTT difference
reversed with trial order. Neither a latency guarantee nor a deployment decision
follows from these short runs. Per-run JSON and native logs were retained locally
under `debug/test_reports/link_cost_20261203T175148Z`.

### Six peers per gateway

The `--platforms 6` repeat used seven isolated gateways (72 endpoint rows and
six LAN records per gateway per tick), with the live mesh running separately.
The offered stream and validation were unchanged. All 11,200 pairs passed.

| Trial | Mean tick (ms) | Tick p95 (ms) | ACK RTT p50 / p95 / p99 / max (ms) | Seven gateways' CPU (ms/s) |
|---|---:|---:|---|---:|
| Selected 1 | 1.658 | 2.181 | 20.70 / 68.98 / 86.87 / 98.97 | 960.8 |
| Full 1 | 2.765 | 3.628 | 20.81 / 67.79 / 85.15 / 95.09 | 983.9 |
| Full 2 | 2.800 | 3.620 | 20.76 / 68.00 / 86.22 / 96.12 | 993.5 |
| Selected 2 | 1.673 | 2.183 | 20.22 / 84.58 / 129.55 / 157.33 | 966.4 |

Full publication added about 1.12 ms per gateway tick and 25,872 LAN payload
bytes per gateway per nominal second. No increase in p99 command/ACK RTT was
resolved; the variation in the selected runs precludes a small-effect claim.
Reports: `debug/test_reports/link_cost_20261203T180155Z`. An earlier matrix
overlapped the Release rebuild/restart and is not included in these numbers.
The private A/B did not inject loss. Separately, the restarted six-platform EMANE
mesh reported all 72 Control endpoint rows for eight consecutive ticks with the
20% bidirectional Platform_32 impairment active.
