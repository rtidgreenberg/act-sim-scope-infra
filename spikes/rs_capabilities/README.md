# Routing Service capability probes

[Plan](PLAN.md) · [Decision and reports](SUMMARY.md) · [Original investigation](../../adoc/investigation/gateway-event-driven-routing.adoc)

## Repeat

From this directory use the local licensed Connext 7.7.0 image. Check host
processes, container ownership and shared memory before and after. The host
entry point stages only probe sources, the [base XML](../rs_event_wakeup/base.xml)
and case scripts under a fresh /tmp directory. It uses private container
network and IPC namespaces, UDPv4, domains 150 and 152, and a read-only
license file. No host service or repository build is used. Docker access is
required. The retained evidence is never overwritten.

```sh
python3 check.py
bash run.sh s01 s02 s03
bash run.sh
```

The first command checks all retained records without DDS. The second runs
selected cases. The last runs all cases in sequence. The individual case
scripts are container commands. Use the printed run directory to inspect
sNN.jsonl, generated XML and raw service logs under logs/. Each invocation
builds the processor and the S09 adapter. S09 requires a fresh workspace
for its FIFO. The runner checks record counts, process exits, matches where
required and sequence accounting. Fresh timing observations need comparison
with each report. It would be incorrect to require a future version to
reproduce a suspected defect. Some launcher builds log hostname lookup
errors in an isolated namespace. Inspect native errors separately.

## How to read the evidence

* [common.py](common.py) constructs service XML, participants and lifecycle
  boundaries. [AutoProcessor.cxx](AutoProcessor.cxx) logs CAP events with
  steady-clock microseconds, port handles, START and data activity.
  [discovery.py](discovery.py) varies discovery and session layout.
  [explicit.py](explicit.py) controls route membership. [state.py](state.py)
  runs direct DDS only. [bench.py](bench.py) drives the polled and adapter tests.
* Each report links its results.jsonl. Records retain the first 90 non-SCAN
  probe events. event_count includes scans. Some early traces interleave
  service text with probe output. The final logger assembles each line
  before emitting it. The discovery offsets are counts into the trace.
  The two trailing discovery flags mean early reader and distinct types
  respectively. In S06 the two digits index input and output in the order
  D, T, OR, AND, M. The final flag indicates reader-first.
* Benchmark names encode requested period in milliseconds, topic count,
  active count and iteration. The driver uses a single int32 ID as the
  envelope payload. This excludes the production codec, compression,
  filtering, pacing and six-channel resource contention. The benchmark
  source is reliable KEEP_ALL. The native reader uses automatic QoS by
  default. The keep suffix selects explicit Event QoS. The overlay suffix
  retains automatic QoS and adds the reader history from gateway.xml.
  All fixed QoS comes from XML. S11 ends with three extra history checks.
* The benchmark waits for matches and, except in S05/S09, sends a negative
  readiness ID before the workload. Latency is driver time from before
  write through application take, including Python scheduling. The receiver
  usually polls at 1 ms. p95 uses index floor(0.95 × (N−1)) over received
  samples. S13 times only markers. S15 deliberately delays consumption.
  CPU is user plus system time for the most threaded process in the service
  process group, measured in OS ticks. RSS is a point sample. Lifecycle
  arrays contain match success, WAN IDs, echo IDs and cumulative CPU
  seconds, RSS KiB and thread count. Absolute timestamps are process-local
  observations. Compare differences within a case.
* These are short, local trials. Some independent runs overlapped in
  separate containers on the same host. Performance results are descriptive,
  without repeated randomized trials or confidence intervals. The retained
  runs were collected incrementally. During development we corrected
  launcher CPU attribution, bounded writer QoS, multi-output cleanup and
  log formatting. The initial S08 teardown failure is retained separately.
  No sustained traffic, service-owned worker guarantee or fleet acceptance
  is implied.
