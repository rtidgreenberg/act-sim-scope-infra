# Spike Results: `disable_positive_acks` (NACK-Only Reliability)

Date: 2026-12-08  
Runtime: RTI Connext DDS 7.7.0 (`connext:7.7.0`, isolated `--network none`, UDPv4 loopback)

## How to Run
```bash
docker run --rm --network none \
  -v "$PWD":/workspace:ro \
  -v /home/dgreenberg/rti_connext_dds-7.7.0:/shared:ro \
  -w /workspace \
  -e NDDSHOME=/opt/rti.com/rti_connext_dds-7.7.0 \
  -e RTI_LICENSE_FILE=/shared/rti_license.dat \
  -e PYTHONPYCACHEPREFIX=/tmp/pycache \
  connext:7.7.0 python3 spikes/disable_positive_acks/run_spike.py
```

## Measured Results

### 1. Steady-State 6-Reader Fan-Out (160 samples @ 20 Hz = 960 deliveries over 8.0 s)

| Profile | Delivered | DATA bytes | Heartbeats (cnt / bytes) | Reader ACKs (cnt / bytes) | Peak Unacked (writer cache) | End Unacked |
|---|---:|---:|---:|---:|---:|---:|
| **`baseline_pos_ack`** | 960 / 960 | 334,080 B | 101 / 3,232 B | **95 / 2,660 B** | **18** | **8** |
| **`nack_only_2s`** (`keep=2 s`) | 960 / 960 | 334,080 B | 102 / 3,264 B | **0 / 0 B** | **41** | **40** |
| **`nack_only_15s`** (`keep=15 s`) | 960 / 960 | 334,080 B | 102 / 3,264 B | **0 / 0 B** | **160** (100%) | **160** |

### 2. Writer-Side ContentFilteredTopic (CFT) Compatibility

| Profile | Written (total / matching) | Writer Pushed | Reader Received | Writer-Side CFT Active? |
|---|---:|---:|---:|:---:|
| **`baseline_pos_ack`** | 30 / 10 | 10 | 10 | **Yes** |
| **`nack_only_2s`** | 30 / 10 | 10 | 10 | **Yes** |

## Conclusions & Recommendation for Connext MESH

1. **Modest wire savings at 6 platforms:** Eliminating positive ACKs saved **95 packets / 2,660 B over 8 s** (**~11.9 pps / 2.66 kbps** across 6 readers, or **0.8%** of DATA bytes). Heartbeats (**102 pkts / 3,264 B**) still cross the link unchanged so readers can detect missing sequences and NACK.
2. **Do NOT enable on `High_Event` / `Low_Event`:**
   - `disable_positive_acks` replaces strict delivery confirmation with a fixed `keep_duration` timer.
   - To survive our `300 s` DDIL blackout window, `keep_duration` would need to be `300 s`, pinning **100% of every written event in writer RAM for 5 minutes** (seen above: `160/160` samples pinned at `keep=15 s` vs. only `18` peak unacked in baseline) while losing true per-peer ACK confirmation in `GwLinkStats`.
3. **Writer-side CFTs remain intact:** Empirically confirmed in Connext 7.7.0 that `disable_positive_acks=true` does **not** disable writer-side CFT suppression (unlike finite writer liveliness).
4. **When it *would* be beneficial:** Only if the fleet scales to **20–50+ platforms** on a **`KEEP_LAST(1)` `State` channel** (`Low_State` / `ContactReport`), where positive-ACK PPS scales linearly with reader count while `KEEP_LAST(1)` naturally bounds writer cache memory per key. For our current 6-platform mesh, **keep standard positive ACKs enabled** (`disable_positive_acks=false`).
