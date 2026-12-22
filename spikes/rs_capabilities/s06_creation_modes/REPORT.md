# S06 — Creation modes

**50 paired cases with inference disabled.** Connext 7.7.0, 2026-12-21.

Each of five input modes was paired with each of five output modes, first source alone and then subscriber alone in independent runs. Port filters selected one runtime-discovered topic. Both application endpoints eventually joined. ID 0 was attempted in the publisher-only interval and ID 1 after joining. The reader-first case uses only ID 1.

The table shows **publisher-only / subscriber-only** observations. I and O mean one enabled port, R means both enabled and START observed, and a dash means neither enabled. Rows select input and columns output. D = ON_DOMAIN_MATCH, T = ON_ROUTE_MATCH, OR and AND combine domain and route, M = IMMEDIATE.

| Input | D | T | OR | AND | M |
|---|---|---|---|---|---|
| D | I/O | R/– | R/O | I/– | R/O |
| T | –/R | R/R | R/R | –/R | R/R |
| OR | I/R | R/R | R/R | I/R | R/R |
| AND | –/O | R/– | R/O | –/– | R/O |
| M | I/R | R/R | R/R | I/R | R/R |

All 50 cases reached START and a data callback once both applications existed. All 15 publisher-only R cases logged a callback before the subscriber. None achieved that without creating a LAN writer. This is a dispatch observation, not confirmation of which ID was taken. Compare event offsets before_reader or before_writer, enabled and removed for lifecycle details. Removal was observed for 450 ms before shutdown. Automatic QoS applicability requires separate testing.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
