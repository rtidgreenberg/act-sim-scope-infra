# S01 — Output-only discovery

**Observed limitation, support unclear.** Connext 7.7.0, 2026-12-21.

A single output-only AutoTopicRoute filtered on Probe* ran with four local subscriptions and no WAN or application writers. We varied subscription creation before or after service launch and shared versus distinct type names. All structures contained one int32 member. The post-launch variant allowed 700 ms for startup. Each case waited up to two seconds for all matches and another 350 ms for callbacks.

Each run enabled **one of four** outputs. Probe0 matched for distinct type names and Probe3 for a shared type name. The [service trace](discovery.txt) shows discovery and filter matches for all four distinct streams, followed by a single output registration. No production registry or codec participated.

Ask RTI whether an omitted input supports multiple generated routes. The XML table allows omission, while the resource model describes a pair. These data do not identify an internal cause or a permanent limit.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
