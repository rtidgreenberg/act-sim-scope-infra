# S09 — Adapter-driven hub wakeup

**One-shot end-to-end proof, vendor support unresolved.** Connext 7.7.0, 2026-12-21.

A [custom adapter](Pulse.cxx) consumed a byte from a private FIFO, notified the parent route and supplied no application payload. The running hub had an adapter input and a DDS WAN output. There was no periodic action. Its callback took an ID from an enabled sibling LAN reader. The LAN route never started and no local subscriber was added.

The manual control delivered nothing in 300 ms and delivered ID 1 after the driver signalled. In the automatic variant a [ReadCondition worker](../s05_notifications/Watch.hpp) signalled the FIFO, and the hub delivered ID 1 within the first 300 ms. Logs show READY, PULSE, SIGNAL in that run. The worker never took LAN samples.

This replaces the normal hub input in a one-way probe. The adapter blocks on a FIFO with a 100 ms stop check. It does not poll LAN data. The worker exits after one wake. Re-arming, coalescing, concurrent shutdown, six DDS WAN pairs and native-handle support are unresolved. The FIFO is a test mechanism, not a deployment recommendation.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
