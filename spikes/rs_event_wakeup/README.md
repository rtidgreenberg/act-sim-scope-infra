# Routing Service 7.7 LAN wakeup experiment

**Keep the existing WAN hub for the next prototype.** A blocking DDS
ReadCondition on each auto-created LAN reader delivered all 160 writes in
both hub runs with one shared WAN pair per gateway. Moving WAN creation into
the plugin did not make the combined LAN route start sooner.

## Reproduction for RTI

With a single combined auto_topic_route, use ON_DOMAIN_MATCH and automatic
QoS for both ports on the same LAN participant. Leave data notifications at
their [default enabled setting](https://community.rti.com/static/documentation/connext-dds/7.7.0/doc/manuals/connext_dds_professional/services/routing_service/configuration.html).
Start a publisher without a subscriber on that LAN. Put the subscriber on
the other LAN. In the [callback control](evidence/initial/hub-callback-A.txt)
the input enables at line 166. Only after adding a local subscriber do the
output, route START and first callback appear at lines 192–195. In the
[WaitSet trace](evidence/initial/hub-wait-A.txt), input enable and wake
appear at 162–163. START appears at 430. The native reader already has data
while the processor is waiting for its other port.

**Question for RTI** — Can a processor opt into DATA_ON_INPUTS for an
enabled input before every ON_DOMAIN_MATCH output exists? Is attaching a
ReadCondition and consuming the native reader on a worker between enable
and disable supported, including concurrent shutdown? The observed lifecycle
is a capability gap for this configuration. These runs do not establish a
violation of the documented API.

## Results

[Checked counts](evidence/summary.txt) cover six independent two-process
cases. Each sent 100 Alpha and 60 Beta IDs. The first four phases sent 120
IDs without a subscriber on LAN A. The last phase added a local Alpha reader
and sent 20 more per topic. Only LAN B deliveries count.

| WAN ownership | LAN trigger | Initial delivery | Longer startup |
|---|---|---:|---:|
| Service | Route callback | 61/160 | untested |
| Plugin | Route callback | 97/160 | untested |
| Service | ReadCondition | 160/160 | 160/160 |
| Plugin | ReadCondition | 143/160 | 160/160 |

Both controls delivered 0/120 before the local reader. Each later transmitted
all 100 Alpha IDs and zero Beta IDs. The destination recorded 41 and 77
earlier Alpha IDs respectively plus the final 20. The missing Alpha IDs
were absent at the WAN receive log. The cause of those burst losses is
unresolved. The control totals do not measure comparative throughput.

In the initial plugin WaitSet case, [TX IDs 100–116](evidence/initial/owned-wait-A.txt)
had zero matched WAN readers and exactly those IDs were missing. The repeat
increased the service startup delay from 1.5 to 6 seconds. This is a
diagnostic, not a readiness guarantee. A deployment needs an explicit
policy for pre-match data. No duplicate IDs appeared in any run.

[Initial](evidence/initial/) and [settled](evidence/settled/) contain
per-phase JSON with sent/seen IDs and matched handles, raw A/B logs,
and process exits. Alpha kept its LAN handles. Beta was created subscriber
first, removed, then recreated publisher first with new handles. A had
one gateway reader per topic plus the intentional local Alpha reader in
the last phase. B had one gateway writer per topic. Each process bound
one WAN pair. TX sampled at most one peer. No reverse TX was observed.
All twelve services exited zero. The private container launcher emitted
hostname lookup and first-run workspace warnings. Service and plugin log
lines occasionally interleave.

## Run

From this directory, run the checker with Python 3 and no SDK.

```sh
python3 check.py
```

For a fresh experiment, copy the probe into a temporary workspace so the
captured evidence stays intact. Use the repository's local licensed image.

```sh
work=$(mktemp -d)
cp AutoProcessor.cxx CMakeLists.txt base.xml run.py check.py "$work/"
mkdir -p "$work/evidence/initial" "$work/evidence/settled"
docker run --rm --network none --ipc private --user "$(id -u):$(id -g)" \
  -v "$work:/workspace" -w /workspace \
  -v /home/dgreenberg/rti_connext_dds-7.7.0:/shared:ro \
  -e RTI_LICENSE_FILE=/shared/rti_license.dat -e HOME=/tmp connext:7.7.0 \
  bash -ec 'cmake -S . -B build && cmake --build build -j2
    timeout 110 python3 -Bu run.py >evidence/initial/run.txt
    SETTLED=1 timeout 110 python3 -Bu run.py >evidence/settled/run.txt
    python3 check.py'
```

The driver transforms the original auto-route spike template into one
combined route per service on domains 150 and 151. Domain 152 carries
one envelope topic. The service variant receives through the hub callback.
The plugin variant removes the XML WAN route and participant, creates a
DDS participant and pair in the plugin, and uses a WAN WaitSet. Only the
LAN trigger varies within each ownership model. In WaitSet mode the LAN
callback logs a notice without taking data. Waiters block indefinitely
until data or a shutdown guard wakes them. No LAN polling timer runs.

This is a one-way feasibility probe. It pauses writes between phases,
uses one thread per reader, waits fixed intervals for discovery and uses
default WAN QoS. It does not measure latency, CPU, continuous churn,
simultaneous two-way traffic, retained State, or six-channel operation.
Test bounded worker dispatch and lifecycle races before integration.
