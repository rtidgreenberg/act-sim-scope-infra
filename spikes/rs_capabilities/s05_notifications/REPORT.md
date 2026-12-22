# S05 — Pre-START notification

**ReadCondition observed, other mechanisms inconclusive on service reader.** Connext 7.7.0, 2026-12-21.

The source published ID 7 before a local application subscriber existed. A one-shot worker waited on a ReadCondition, the existing StatusCondition and a stop guard. The read condition fired before the output enabled or the LAN route started. A separate periodic observation confirmed readable data. Neither observer took the sample.

The DATA_AVAILABLE status bit was clear at observation and no positive status wake was logged. A transient status could have been consumed elsewhere. The Modern C++ listener getter returned empty. We did not change the service listener or status mask. A [separate application-owned reader](listener.py) did receive a listener callback and ID 7. That control does not qualify replacing a service listener. See [S09](../s09_adapter/REPORT.md) for the one-shot bridge.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
