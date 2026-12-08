# Binary WAN Envelope (`MASK_NONE`) + Automatic Reversible Key Derivation Spike

Closes `WAN-03` and `WAN-04` spike proofs together in one isolated Connext 7.7.0 rig.

## Objective
1. **`WAN-03`:** Prove disabling both `SERVICE_REQUEST_CHANNEL` and `TYPE_LOOKUP_SERVICE_CHANNEL`
   (`enabled_builtin_channels = MASK_NONE`) on WAN participants removes their builtin endpoints
   and wire traffic while preserving sender-side CFTs, `TRANSIENT_LOCAL` `KEEP_LAST(1)` state
   replacement/replay, ZLIB compression, and explicit `dispose`/`unregister`/revival on a fixed
   binary `BinaryWanFrame` envelope.
2. **`WAN-04`:** Prove a generic, schema-agnostic `AutoKeyCodec` that introspects any discovered
   LAN `DynamicType` for `@key` members (string, compound, numeric, enum, nested struct, unkeyed,
   delimiter-bearing strings) encodes them deterministically into `BinaryWanFrame.instance_id`
   and reconstructs exact key-only `DynamicData` on the destination LAN for valid writes,
   `dispose`, `unregister`, and revival without per-topic mappings.

## Isolation
- Runs inside `connext:7.7.0` with `--network none` and `--ipc private` (zero interaction with
  the live EMANE mesh).
- UDPv4 loopback transport only; domains 101 (LAN A), 102 (WAN), 103 (LAN B).
- Captures `lo` with bounded `dumpcap` and decodes with `tshark`.
