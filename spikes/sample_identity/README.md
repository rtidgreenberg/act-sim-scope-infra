# DDS correlation across binary forwarding

**Connext 7.7.0, 2026-12-18.** Use the originating virtual writer GUID and
sequence number for write correlation. Prefer testing explicit virtual
identity preservation next, rather than consuming the application's related
identity. Unregister needs a separate lifecycle policy.

## Reproduce

From the repository root, run `bash spikes/sample_identity/run.sh` with
the `connext:7.7.0` image and `CONNEXT_SHARED_DIR` pointing to a directory
containing `rti_license.dat`. The default is the repository's license-only
mount. The checkout is read-only. Build, logs and the bounded loopback
capture are temporary in an isolated container. No host DDS network is used.

The [C++ probe](probe.cxx) uses separate UDPv4 participants on domains
81 (source), 82 (WAN) and 83 (destination), the production
[codec](../../router/src/core/WanCodec.cxx) and schema-5 `WanFrame`, and
the [serialized spike's profiles](../serialized_wan_envelope/qos.xml).
A separate native [Routing Service auto route](native.xml) forwards the
same source directly to domain 84 with original info and timestamp enabled.
That route does not encapsulate data. Its XML flags are not evidence that
they intercept the gateway processor's direct DDS writes.

## Observations

| Check | Result |
|---|---|
| S1-S3: write, tunnel, restore | Source write ID equaled the first reader's original virtual ID. Two new writes had distinct IDs. Explicitly copying the source ID as related metadata across both preserved it at the final reader. |
| S4: time | Explicitly setting source time on each hop preserved the supplied timestamps, including lifecycle notifications. This is not a clock synchronization or latency test. |
| S5: uniqueness | Two participants and a recreated writer each started at sequence 1 with three different GUIDs. This is writer recreation, not a host restart or fixed virtual GUID test. |
| S6: lifecycle | Dispose and revival preserved the link. Explicit unregister delivered NO_WRITERS with sequence -1 and no related identity. A late transient-local reader recovered a retained frame's related ID and timestamp while the writer lived. |
| S7: overhead | See capture below. |
| S8: native | The native route retained the original virtual identity, application relationship and time for writes and dispose. Unregister retained time but did not preserve the original identity. |
| S9: occupied link | Keeping a request-like related ID left no room in that field for the reply's own identity. Setting `WriteParams::identity` **and** `related_sample_identity` on both binary writes preserved both at the sink. Tested metadata, not an actual RPC exchange. |

The negative unregister check intentionally produces two DDS error lines
(`related_sample_identity` and `params`): a GUID with sequence -1 is not a
valid related ID. Retrying with a valid prior write ID was accepted, but the
WAN reader still reported unknown related identity. Do not assign a prior
write's identity to an unregister. Track the instance and lifecycle state.

### Paired capture

The [runner](run.py) parses domain 82 DATA with the repository RTPS parser,
checks the serialized payload is identical for all 30 writes and matches
the physical writer handle and publication sequence to the capture. The
observed UDP payload sizes include RTPS, not IP, UDP headers or RF overhead.

| Metadata | Samples | UDP payload each | Median change |
|---|---:|---:|---:|
| Plain, same source timestamp | 10 | 388 B | baseline |
| Related ID only | 10 | 416 B | +28 B |
| Explicit original virtual ID only | 10 | 416 B | +28 B |

Final run: 173 packets captured, zero capture drops. The combined case
was functionally tested, not sized. No compression, production pacing,
loss, multi-channel ordering, duplicate suppression or net byte savings
from changing the envelope were tested.

Before adoption, qualify mixed writers and retries through the actual
six-channel processor, including out-of-order and replayed virtual IDs.
Keep `source_id` for robot routing and experiment IDs for run grouping.
Internal heartbeat/config validation still uses envelope audit fields.
No production audit fields were removed.

References: [RTI SampleInfo](https://community.rti.com/static/documentation/connext-dds/7.7.0/doc/api/connext_dds/api_cpp2/classdds_1_1sub_1_1SampleInfo.html)
and [WriteParams](https://community.rti.com/static/documentation/connext-dds/7.7.0/doc/api/connext_dds/api_cpp2/classrti_1_1pub_1_1WriteParams.html).
