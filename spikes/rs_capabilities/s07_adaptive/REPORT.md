# S07 — Adaptive scheduling

**Runtime changes worked with a cold-start penalty.** Connext 7.7.0, 2026-12-21.

The hub changed its route period from 50 ms to 5 ms on activity and back after 200 ms without valid samples. The initial activity clock also causes a short startup fast period. The driver warmed the path and then paused for 350 ms before a 100 Hz run.

| LAN input | Received / 100 | p95 ms | Max ms | CPU seconds |
|---|---:|---:|---:|---:|
| Inferred only | 98 | 5.35 | 5.41 | 0.02 |
| Explicit Event | 100 | 5.69 | 33.34 | 0.03 |
| Inferred plus production history | 100 | 5.79 | 38.45 | 0.04 |

The first two IDs were absent in the inferred-only run. Its lower maximum excludes missed samples. With retained history the first scan can still wait for the slow timer. Consider this only if a measured requirement justifies tuning.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
