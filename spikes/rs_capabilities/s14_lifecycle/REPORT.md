# S14 — Keyed lifecycle and shutdown

**Four clean service exits with a live source.** Connext 7.7.0, 2026-12-21.

Two services per input policy ran sequentially. Each created eight generations of LAN endpoints. A key field stayed constant as the ID changed. Each cycle wrote, disposed and wrote again, then closed both endpoints. After cycle eight a new source matched and wrote while the driver initiated service teardown.

All 32 cycles had both valid IDs at the WAN sink and isolated LAN echo. Each service recorded eight disposed input observations. Thread samples were 33. Final cycle RSS was 58,540–58,904 KiB. The additional shutdown write was not counted or required to arrive.

This checks input invalidation and revival only. The minimal hub logs invalid samples and emits valid IDs only. It does not relay disposal. This is bounded churn with a live source at stop, not leak qualification or a concurrent worker teardown test.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
