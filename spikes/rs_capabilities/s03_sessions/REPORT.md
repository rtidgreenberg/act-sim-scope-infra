# S03 — Split sessions and named RX

**Session isolation alone did not help.** Connext 7.7.0, 2026-12-21.

We combined a fixed hub, wildcard input-only TX and output-only RX. One application writer and one reader participated per topic. The driver varied which application side appeared first. A second variant used a session each for hub, TX and RX. A third kept one session with four exact RX factories.

All six cases delivered a TX data callback for each of four names before teardown. One wildcard RX factory enabled one output in both session layouts. Four named RX factories enabled all four in both orders. Each application reader then saw two writers, its local source and the gateway. Each source saw two readers, the application and gateway.

This isolates registration and dispatch. No payload was forwarded on the WAN here. It does not establish end-to-end split-route correctness or concurrency safety.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
