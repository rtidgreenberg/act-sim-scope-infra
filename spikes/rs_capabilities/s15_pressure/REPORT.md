# S15 — Slow reader and disconnect

**A shared bounded writer exposed both topics to pressure.** Connext 7.7.0, 2026-12-21.

The reliable WAN writer and reader each had a four-sample limit. Writer blocking was bounded at 20 ms per write. The driver sent 40 IDs on the first topic and marker 60 on the second, waited 500 ms without taking, took once and closed the reader. It sent IDs 40–49 while disconnected, recreated the volatile reader and sent marker 50.

With inferred LAN history only IDs 39 and 60 appeared on the first take. No write timeout was observed. With explicit KEEP_ALL the first take returned IDs 0–3. The service logged 28 write timeouts. Marker 60 was absent from the observations. The test closes the reader without fully draining it, so this does not identify the marker’s exact fate.

Both cases recovered marker 50 after reconnect. No disconnected IDs were seen. The deliberate delay makes the reported first-take latency unsuitable for performance comparisons. Both topics share one writer. Isolation across separate physical WAN channels remains untested.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
