# Native sample correlation experiment

Determine whether a gateway can identify writes without reading application
audit fields. Keep production sources, deployed processes and IDL unchanged.

1. Compare source `WriteParams` with the first reader's virtual sample ID.
2. Repack through the production `WanCodec`, then restore through a second
   DDS write. Check received data rather than a locally constructed frame.
3. Check the source ID as related metadata at both readers.
4. Compare source timestamps at all three readers.
5. Compare two producing participants and a recreated writer on the first.
6. Exercise dispose, revival, explicit unregister and late-reader replay.
   Record missing metadata separately from missing lifecycle delivery.
7. Match loopback UDP samples by physical writer GUID and sequence number.
   Compare ten identical payloads per mode: plain, related, explicit identity.
8. Compare with a real native auto-topic route using original info and time.
9. Seed a request-like relationship; test whether the reply's own ID and
   request link can coexist after two binary forwarding writes.

Use bounded waits, private network/IPC and UDPv4. Treat loss of provenance
as a product limitation even when its characterization test passes.
