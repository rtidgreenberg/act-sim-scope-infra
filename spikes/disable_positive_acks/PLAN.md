# Spike Plan: `disable_positive_acks` (NACK-Only Reliability) on Connext MESH

## Question
Would enabling RTI Connext's `disable_positive_acks` (NACK-only reliability) on our
reliable WAN channels (`High_Event`, `Low_Event`, `High_State`, `Low_State`) meaningfully
reduce WAN radio overhead, and what is the exact DDIL blackout/memory tradeoff?

## Experiment Matrix (1 writer -> 6 readers, UDPv4 loopback, domain 188)
1. **Steady-state 6-reader fan-out (160 samples over 8 s = 960 reader deliveries):**
   - Compare `baseline_pos_ack` vs. `nack_only_2s` (`keep_duration = 2 s`) vs. `nack_only_15s` (`keep_duration = 15 s`).
   - Measure exact Connext `DataWriterProtocolStatus` / `DataReaderProtocolStatus` counters:
     `received_ack_count`, `received_ack_bytes`, `received_nack_count`, `sent_heartbeat_count`,
     `sent_heartbeat_bytes`, `pushed_sample_count`, `pulled_sample_count`, and writer
     `ReliableWriterCacheChangedStatus.unacknowledged_sample_count`.
2. **Writer-side CFT check under `disable_positive_acks=true`:**
   - Attach a reader with SQL CFT `id = 'MATCH'` and publish 20 non-matching + 10 matching samples.
   - Verify whether writer-side filtering stays active (`pushed_sample_count` == 10, not 30).
3. **Blackout / keep-duration tradeoff analysis:**
   - Quantify writer cache retention (`peak_unacked_samples` / `end_unacked_samples`) when
     `keep_duration` is extended toward our `300 s` DDIL blackout window.
