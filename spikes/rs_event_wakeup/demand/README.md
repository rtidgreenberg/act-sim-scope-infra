# Reader demand and State replay

Run `python3 check.py` to check the retained observations, including
the two negative controls. Each directory contains application observations
and A/B probe lines extracted from the service logs. The app prints valid
(key, version) samples in 1.2-second windows. Invalid notifications are
excluded. The filter text is read back from the actual WAN reader's
ContentFilteredTopic on every observed change in subscriber count.

## Reproduce

From this directory, prepare an empty disposable workspace.

```sh
work=$(mktemp -d)
cp ../base.xml ../CMakeLists.txt ../immediate/profiles.xml AutoProcessor.cxx run.py "$work/"
docker run --rm --network none --ipc private --user "$(id -u):$(id -g)" \
  -v "$work:/workspace" -w /workspace \
  -v /home/dgreenberg/rti_connext_dds-7.7.0/rti_license.dat:/shared/rti_license.dat:ro \
  -e RTI_LICENSE_FILE=/shared/rti_license.dat -e HOME=/tmp connext:7.7.0 \
  bash -ec 'cmake -S . -B build && cmake --build build -j2
    for order in publisher reader cold stale filter; do
      timeout 60 env ORDER=$order python3 -Bu run.py >evidence-app-$order.txt
      mv evidence-app-$order.txt evidence/$order/app.txt
    done'
cp check.py "$work/"
python3 "$work/check.py"
```

The driver generates the XML in each case directory. The 50 ms session
action samples reader counts and retries snapshot requests every ten
ticks until Done. Only data callbacks take LAN and WAN samples. Both
gateways ignore their own writers. The reverse request uses the same
reliable volatile envelope pair. The source caches up to eight distinct
keys and rejects overflow. Invalid notifications remove keys from the
source cache. The probe tests disposal during a gap only. It does not
forward live disposals.

The reader case waits for an empty snapshot before creating the source
publisher. The cold case starts the destination after the source caches
version 1. The other cases start both gateways before the publisher.
The stale control leaves the destination writer history intact. The
filter control disables snapshot requests. Negative control observations
may depend on timing, especially transient-local delivery before replay.

One session thread serializes callbacks. This diagnostic assumes a single
topic, one source and one destination. Requests have no generation or
destination ID. Done does not prove snapshot completeness under concurrent
changes. Never use the purge as evidence that the source disposed a key.
