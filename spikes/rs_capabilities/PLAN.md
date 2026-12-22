# Routing Service 7.7 operational boundaries

Executed 2026-12-21. All 15 case reports and the [summary](SUMMARY.md) are recorded. Keep production unchanged. First isolate discovery
from forwarding, then test notification and scheduling alternatives,
then measure a small polled path. Record evidence even for negative
results. Each S directory owns its case specification, results and report.
Shared native sources and runners live here. See SUMMARY.md for disposition.

| ID | Comparison | Decision criterion |
|---|---|---|
| S01 | Output-only wildcard, four topics, both orders | Four output callbacks and four matched writers |
| S02 | One wildcard vs four exact factories | Does isolation change coverage? |
| S03 | Split TX/RX and hub together vs separate sessions | Count both port types and data callbacks |
| S04 | Hub uses enabled sibling native handles across churn | Delivery and clean release after each generation |
| S05 | ReadCondition, status and listener paths | Observe pre-START data without replacing service listeners |
| S06 | Five input by five output creation modes | Separate startup, enable, START and removal |
| S07 | Runtime period changes | Compare active and idle timing |
| S08 | Explicit routes with missing type in shared vs isolated sessions/domain routes | Can Alpha run independently? |
| S09 | Custom adapter notification | Wake the hub with no application payload or LAN polling |
| S10 | Durable history, filter widening and TopicQuery | Observe old data without rewriting |
| S11 | 1/5/10/20/50/100 ms | Compare delivery, p95 and process CPU |
| S12 | 1 to 256 topics, sparse vs active | Count matches and scan costs |
| S13 | Flood plus sparse marker | Check latency and starvation |
| S14 | Restart endpoints and service under churn | Track disposal, revival, exit and resource counts |
| S15 | Slow reader, resource limits and disconnect | Bound stalls and observe independent traffic |

Use disposable Connext 7.7.0 containers, private network and IPC, UDPv4,
XML QoS, fresh logs, bounded waits and owned teardown. No fleet or live
router interaction. Distinguish observed results, support questions,
unavailable controls and limitations. A successful sample does not
qualify the production codec or remove the hub pump. Update
../../docs/product-gaps.md only for product constraints or questions.
