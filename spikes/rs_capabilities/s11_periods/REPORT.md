# S11 — Fixed periods

**Retention determines whether the latency numbers are meaningful.** Connext 7.7.0, 2026-12-21.

Each unkeyed run submitted 100 IDs at 100 Hz. No local application subscriber was present. These are one-shot measurements on one WAN writer. CPU is service CPU seconds during approximately 1.7 s including drain. Percentiles cover received samples only.

| ms | Inferred received | Explicit Event received | Explicit p95 ms | Explicit CPU s |
|---:|---:|---:|---:|---:|
| 1 | 100 | 100 | 2.27 | 0.13 |
| 5 | 100 | 100 | 5.56 | 0.04 |
| 10 | 99 | 100 | 10.38 | 0.03 |
| 20 | 50 | 100 | 16.43 | 0.01 |
| 50 | 21 | 100 | 48.61 | 0.01 |
| 100 | 11 | 100 | 92.26 | 0.02 |

The last three records are separate 50 ms controls. Native reader QoS readback showed KEEP_LAST(1) for inference alone and KEEP_ALL for explicit Event and for automatic QoS with [the gateway history override](../history.xml). The three delivered 21, 100 and 100 IDs respectively. Keep the override. The small CPU differences are too coarsely sampled to rank neighboring periods.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
