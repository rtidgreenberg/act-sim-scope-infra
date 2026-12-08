# Binary WAN Envelope (`MASK_NONE`) + Automatic Reversible Key Derivation Spike

Isolated Connext 7.7.0 proof for **`WAN-03`** (disabling `SERVICE_REQUEST_CHANNEL` and
`TYPE_LOOKUP_SERVICE_CHANNEL` on WAN) and **`WAN-04`** (generic automatic reversible
envelope key derivation across 5 key shapes + key-only `dispose`/`unregister`/revival).

## Run

```bash
bash spikes/binary_wan_auto_keys/run.sh
```

Runs inside `connext:7.7.0` with `--network none` and `--ipc private` (UDPv4 loopback,
domains 102–107), leaving the live EMANE mesh untouched. Report saved to
`debug/test_reports/binary_wan_auto_keys_20261208.json`.

## Verified Results (2026-12-08)

### Part A — `WAN-03`: `enabled_builtin_channels = MASK_NONE` vs. `DEFAULT` (2-node WAN startup)

| Profile | RTPS Packets | RTPS Bytes | ServiceRequest / TypeLookup Hits |
|---|---:|---:|---|
| `wan_participant_default` | 98 | 37,528 | `0x00020082`: 14, `0x00020087`: 14 |
| `wan_participant_mask_none` | **74** (-24.5%) | **31,248** (-16.7%) | **0 (`{}`)** |

Verified under `MASK_NONE`:
- Sender-side CFT suppression (`pushed_sample_count` delta = `0` for excluded audience)
- `TRANSIENT_LOCAL` `KEEP_LAST(1)` late-joiner replay (only latest `v2` replayed)
- ZLIB compression on binary CDR `BinaryWanFrame.payload`
- Explicit `dispose_instance()`, revival, and `unregister_instance()` propagation

### Part B — `WAN-04`: `AutoKeyCodec` End-to-End Across `LAN A → Binary WAN → LAN B`

Length-prefixed canonical key encoding (`v1|<tag>:<byte_len>:<value>|...`, or `__unkeyed__`):

| Topic / Key Shape | Encoded `instance_id` | Write / Update | Key-Only Dispose | Revival | Key-Only Unregister |
|---|---|---:|---:|---:|---:|
| `SimpleStringKey` (delimiters `C:1\|a/b=2`) | `v1\|s:9:C:1\|a/b=2` | PASS | PASS | PASS | PASS |
| `CompoundMixedKey` (`string` + `int32` + `enum`) | `v1\|s:7:Boat:30\|i:3:-42\|e:1:2` | PASS | PASS | PASS | PASS |
| `NumericKey` (`int64` + `uint16`) | `v1\|i:16:9007199254740991\|i:5:65000` | PASS | PASS | PASS | PASS |
| `NestedStructKey` (`AssetId { domain, unit }`) | `v1\|s:13:MARITIME\|WEST\|i:2:77` | PASS | PASS | PASS | PASS |
| `UnkeyedTelemetry` | `__unkeyed__` | PASS | — | — | — |

Also verified delimiter collision resistance and explicit rejection of keys exceeding 512 bytes.
