# S04 — Sibling native DDS handles

**Works under a bounded single-session test, support unclear.** Connext 7.7.0, 2026-12-21.

The fixed hub scanned an enabled sibling reader every 50 ms and wrote the ID to its WAN writer and the sibling LAN writer. A second LAN participant ignored the application source writer so that only the gateway echo counted. Eight endpoint generations each sent two IDs and closed the LAN reader and source before recreation.

**16/16 WAN and 16/16 LAN echo IDs** in order. All eight generations matched and the service exited zero. The final process sample showed 33 threads and 58,540 KiB RSS. No conclusion about worker lifetime follows. Ask RTI about sibling use of native handles within enabled lifetimes. Route objects themselves stayed in their callbacks.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
