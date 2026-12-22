# S02 — One factory per name

**Working bounded workaround.** Connext 7.7.0, 2026-12-21.

Repeat S01 with four independently named output-only factories, each matching a single exact name. The driver still discovers types at runtime and retains automatic QoS.

**Four outputs and four writer matches per run**, across both startup sequences and both type naming variants. Each case logged four output disables. The S01 wildcard control enabled only one. The difference follows factory configuration in this reproducer. A fixed catalog is a practical compromise for known topics. It cannot admit an arbitrary fifth name without another factory.

[Case runner](run.sh) · [Recorded evidence](results.jsonl) · [Method and limits](../README.md)
