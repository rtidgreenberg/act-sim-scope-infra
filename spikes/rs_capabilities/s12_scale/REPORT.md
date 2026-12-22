# S12 — Scanning up to 256 topics

**All tested writers matched.** Connext 7.7.0, 2026-12-21.

A 20 ms hub scanned every enabled reader. Each of five rounds wrote one sample per active topic then observed for 100 ms. All 1, 16, 64 and 256 source writers matched in their respective runs. The sparse case held the other writers idle.

| Topics | Active | Received / sent | CPU s | RSS KiB | p95 ms |
|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 5/5 | 0.00 | 57892 | 11.33 |
| 16 | 1 | 5/5 | 0.02 | 61656 | 5.58 |
| 16 | 16 | 80/80 | 0.03 | 61040 | 7.20 |
| 64 | 1 | 5/5 | 0.04 | 71200 | 10.98 |
| 64 | 64 | 320/320 | 0.05 | 71908 | 19.89 |
| 256 | 1 | 5/5 | 0.08 | 112236 | 20.62 |
| 256 | 256 | 1280/1280 | 0.07 | 114708 | 19.17 |

All process samples showed 33 threads. CPU is a coarse delta over about 1.2 s. Five sparse samples cannot establish a tail bound. These small, single-type payloads do not establish a production ceiling.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
