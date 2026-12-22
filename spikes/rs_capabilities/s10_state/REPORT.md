# S10 — State backfill

**Direct DDS recovery succeeded with TopicQuery enabled.** Connext 7.7.0, 2026-12-21.

Two native DDS participants used reliable transient-local KEEP_LAST(1). A content filter excluded ID 1. The reader then widened its expression parameter from 5 to 0. Each observation used a one-second window.

No ID appeared on widening alone. With writer-side TopicQuery dispatch enabled in XML, select_all returned ID 1 with the matching query GUID. Recreating the reader also returned 1. Recreating the writer and reader returned nothing until the new writer published ID 2.

This is direct DDS with a single unkeyed instance. It does not establish Routing Service query propagation, authorization, recovery of disposed keys, first-ever LAN type discovery or persistence across writer restart. It is a candidate for a supported backfill design.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
