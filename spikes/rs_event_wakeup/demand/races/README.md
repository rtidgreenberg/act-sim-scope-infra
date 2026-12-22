# Failure controls for the demand probe

Run `python3 check.py` to summarize the retained application and service
traces. The checker confirms the injected ordering. It does not require
specific discovery timing. Each cycle line gives requested pause in ms,
elapsed ms from close through replacement match observation, then counts
of observed zero transitions, requests and Done during that cycle.
The elapsed time includes driver polling. Neither number measures the
actual DDS discovery gap. Reads include invalid notifications as strings.

For reproduction, prepare the parent README workspace. From here apply
`(cd "$work" && patch -p0) < delay.patch` before building. Replace its
case loop with the following inside the same isolated container.

```sh
timeout 65 env ORDER=race python3 -Bu run.py >race.log
sed -i 's/{i}",.25/{i}",1.2/' run.py
timeout 65 env ORDER=long python3 -Bu run.py >long.log
```

Compare each log with the corresponding app.txt and evidence/<case>/A.txt
and B.txt with the retained probe lines. The fault injection holds the
first snapshot at A. The retry completes normally. A then sends a live
update followed by the held version and its Done. This deliberately tests
the absence of request generations. DDS did not reorder these writes.
The same processes then exercise live disposal and successive reader
replacements, so stale history can carry across cases.
