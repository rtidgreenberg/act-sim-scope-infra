# Standalone gateway RX handle decision, December 21, 2026

Keep the per-output cache. [Results](results.jsonl) compare source reader
handles on LAN 150 with destination writer lookups on LAN 151 using native
Connext 7.7.0 Python DynamicData. This is a direct DDS control for
[processor Phase D](../../docs/gateway-processor-simplification-plan.md).
The control recreates the destination reader and writer once per type.
The gateway's native test separately covers receiving service restart.

| Type | Source and local handles equal | Lookup with a default sample matches | Local dispose and unregister |
|---|---|---|---|
| Integer key | Yes | No | DISPOSED then NO_WRITERS |
| Integer and string keys | Yes | No | DISPOSED then NO_WRITERS |
| Unkeyed | No | Yes | Neither observed within 5 seconds per operation |

Both generations gave the same comparisons. Two source writers used
the same instance in each case. Valid data was received after each
local lifecycle operation. Source handles were compared only. All
operations used local writer lookups. The before_nil field was false
even before writing. Do not use that lookup alone as proof of delivery.

Ask Connext's 7.7 Modern C++ answer distinguished value equality from
documented interchangeability. The installed TDataWriter.hpp and
InstanceHandle headers expose typed lookup and output formatting.
We found no documented round trip from the formatted WAN ID to a
writer-local handle. See the [DataWriter reference](https://community.rti.com/static/documentation/connext-dds/7.7.0/doc/api/connext_dds/api_cpp2/classdds_1_1pub_1_1DataWriter.html).
The codec test separately confirms the application request key is empty
after decoding a key-only frame. None of these tests establish an
unkeyed disposal guarantee.

Run from the repository root with the licensed local image.

```sh
docker run --rm --network none --ipc private --user "$(id -u):$(id -g)" \
  -v "$PWD:/workspace:ro" -w /workspace -e HOME=/tmp \
  -v /home/dgreenberg/rti_connext_dds-7.7.0/rti_license.dat:/shared/rti_license.dat:ro \
  -e RTI_LICENSE_FILE=/shared/rti_license.dat connext:7.7.0 \
  timeout 60 python3 -Bu spikes/rs_rx_handles/probe.py
```
