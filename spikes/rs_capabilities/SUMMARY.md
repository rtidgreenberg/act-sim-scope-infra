# Routing Service 7.7 capability review

**Keep the existing combined LAN routes, automatic QoS with explicit
KEEP_ALL history, and the fixed hub pump.** The strongest new alternative
is an adapter that wakes a running hub. It worked for a single sample.
It adds two workers in this proof and needs a supported lifetime contract
before it can compete with the existing timer.

On December 21, 2026 the 15 probes produced 109 retained records, including
107 final service runs with zero exit status and two direct DDS controls.
The [evidence checker](check.py) includes negative results. An earlier
multi-output harness failure is documented in S08. No deployment or fleet
qualification was performed. See [method and limitations](README.md).

## Decisions

1. **Escalate the wildcard reproducer to RTI for clarification.** One
   output-only factory matched four discovered subscriptions but enabled
   just one writer. Four exact factories enabled all four, including with
   wildcard TX active. This narrows the problem to a reproducible
   configuration. Separate sessions alone did not repair it. Exact names
   trade away open-ended discovery.
2. **Keep reader history explicit.** At 100 Hz with a 50 ms timer, the
   unkeyed test delivered 21/100 IDs with inferred history and 100/100
   with the existing gateway history override. At 20 ms the override
   delivered 3,100/3,100 including every marker. A faster timer cannot
   substitute for retaining bursts. The 5/50 ms adaptive trial improved
   the observed p95 but still had a 38.45 ms maximum with the override.
3. **Separate data availability from callback dispatch.** A native
   ReadCondition woke before LAN START. A one-shot worker signalled a
   custom adapter, then the running hub took the sample. This proves a
   possible wake path without a local LAN reader. Repeated re-arming,
   shutdown and coexistence with regular WAN inputs remain open.
4. **Keep State recovery separate.** TopicQuery with writer dispatch
   enabled recovered a filtered-out value in direct DDS. Filter widening
   alone did not. The test proves neither transparent Routing Service
   propagation nor recovery after writer restart. Avoid introducing a
   custom replay protocol based on these results.

## Case index

| Report | Disposition |
|---|---|
| [S01 Output-only discovery](s01_output_only/REPORT.md) | Observed limitation, support unclear |
| [S02 One factory per name](s02_factories/REPORT.md) | Working bounded workaround |
| [S03 Split sessions and named RX](s03_sessions/REPORT.md) | Session isolation alone did not help |
| [S04 Sibling native DDS handles](s04_handles/REPORT.md) | Works under a bounded single-session test, support unclear |
| [S05 Pre-START notification](s05_notifications/REPORT.md) | ReadCondition observed, other mechanisms inconclusive on service reader |
| [S06 Creation modes](s06_creation_modes/REPORT.md) | 50 paired cases with inference disabled |
| [S07 Adaptive scheduling](s07_adaptive/REPORT.md) | Runtime changes worked with a cold-start penalty |
| [S08 Missing explicit topic](s08_explicit/REPORT.md) | Blocking localized to the route in this fixture |
| [S09 Adapter-driven hub wakeup](s09_adapter/REPORT.md) | One-shot end-to-end proof, vendor support unresolved |
| [S10 State backfill](s10_state/REPORT.md) | Direct DDS recovery succeeded with TopicQuery enabled |
| [S11 Fixed periods](s11_periods/REPORT.md) | Retention determines whether the latency numbers are meaningful |
| [S12 Scanning up to 256 topics](s12_scale/REPORT.md) | All tested writers matched |
| [S13 Burst and marker fairness](s13_fairness/REPORT.md) | No marker starvation observed with KEEP_ALL |
| [S14 Keyed lifecycle and shutdown](s14_lifecycle/REPORT.md) | Four clean service exits with a live source |
| [S15 Slow reader and disconnect](s15_pressure/REPORT.md) | A shared bounded writer exposed both topics to pressure |

## Limits on product claims

The [7.7 configuration reference](https://community.rti.com/static/documentation/connext-dds/7.7.0/doc/manuals/connext_dds_professional/services/routing_service/configuration.html)
lists optional AutoTopicRoute ports. The [resource model](https://community.rti.com/static/documentation/connext-dds/7.7.0/doc/manuals/connext_dds_professional/services/routing_service/core_concepts.html)
describes a generated pair, route-scoped ports and RUNNING dispatch.
Neither settles the status of output-only wildcard fan-out or cross-route
native handle use. The missing explicit topic blocked a route requiring
that port, while independent explicit routes continued. This is consistent
with the start gate. See [product questions LP-9, LP-10 and LP-12](../../docs/product-gaps.md).
No RTI defect is claimed and no external issue has been filed.
