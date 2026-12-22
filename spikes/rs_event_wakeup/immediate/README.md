# Immediate LAN output control

Run `python3 check.py` here to check the retained observations. The expected
first-reader miss is a design failure. A and B traces contain only probe
lines. The retained B.xml also represents A with LAN domain 150 replacing 151.

To reproduce from this directory, use the licensed private Docker invocation
in [the parent README](../README.md) with this workspace preparation.

```sh
work=$(mktemp -d)
cp ../AutoProcessor.cxx ../base.xml ../CMakeLists.txt profiles.xml immediate.py "$work/"
patch "$work/AutoProcessor.cxx" < trace.patch
```

Use this container command body in place of the parent build and run body.

```sh
cmake -S . -B build && cmake --build build -j2
SETTLED=1 timeout 60 python3 -Bu immediate.py >warm.log
timeout 60 python3 -Bu immediate.py >cold.log
```

Compare warm.log and cold.log with evidence/warm.txt and evidence/cold.txt.
The service logs and generated XML are in evidence/settled and evidence/initial
respectively inside the disposable workspace. Discovery probe counts vary.
The first confirmed remote Event receipt gates the measured burst. Both runs
use reliable KEEP_ALL on the shared envelope to isolate LAN behavior.
