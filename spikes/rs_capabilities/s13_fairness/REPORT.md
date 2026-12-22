# S13 — Burst and marker fairness

**No marker starvation observed with KEEP_ALL.** Connext 7.7.0, 2026-12-21.

Probe000 submitted 30 writes per round. Probe001 submitted a marker after each burst, 100 rounds at a target 10 ms spacing. Both used the same WAN writer and a 20 ms hub. Latencies are for markers only.

| LAN input | All received / 3100 | Markers / 100 | p95 ms | Max ms |
|---|---:|---:|---:|---:|
| Inferred only | 100 | 50 | 10.54 | 11.26 |
| Explicit Event | 3100 | 100 | 21.46 | 22.68 |
| Inferred plus production history | 3100 | 100 | 21.10 | 21.86 |

The inferred-only timing omits half the markers and all but 50 burst IDs. S11 found depth one in that configuration. Loss alone does not prove starvation. This finite burst workload does not simulate a permanently backlogged reader or separate priority channels.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
