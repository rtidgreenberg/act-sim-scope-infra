# RTI Connext ACT — Autonomous Collaborative Teaming Reference Architecture

A runnable reference implementation of **RTI Connext DDS 7.7** + **RTI Routing Service**
operating a multi-platform autonomous fleet over constrained, lossy **EMANE** RF mesh links.

## What Is Included

| Directory | Purpose |
| --- | --- |
| [`router/`](router/) | Zero-schema C++11 RTI Routing Service processor plugin (`libact_gateway_processor.so`), single static [`gateway.xml`](router/config/gateway.xml), and tests |
| [`example/`](example/) | Reference ACT datamodel (`ActTypes.idl`), externalized QoS (`act_qos_profiles.xml`), platform/C2 simulators, local gateway orchestrators, EMANE mesh launcher, and tests |
| [`gui/mesh_dashboard/`](gui/mesh_dashboard/) | Live 4-tab operator dashboard (**Mission · Graph · Delivery · Config**) with persistent EMANE link controls and passive RTPS wire delivery accounting |
| [`docker/connext-7.7/`](docker/connext-7.7/) | Ubuntu 22.04 container image with RTI Connext DDS 7.7.0, `rti.connext==7.7.0`, and EMANE |
| [`docs/slides/`](docs/slides/) | Connext ACT overview presentation (`connext-act-overview.{md,pdf,pptx}`) |

## Architecture Highlights

- **Zero-schema WAN gateway:** Routing Service `<auto_topic_route>` discovers local LAN DDS topics automatically and multiplexes them onto 6 shared ZLIB-compressed IPv6 WAN channels (`High`/`Low` × `Event`/`State`/`Periodic`).
- **Dynamic LAN control:** Local C2 and platform orchestrators adjust team partitions, topic priorities, and per-source subscriptions at runtime via the LAN-only `GatewayControl` Request-Reply RPC service.
- **Native Routing Service CLI logging:** Controlled directly via `rtiroutingservice -verbosity <service>[:<dds>]`, `-logFormat`, and `-logFile` (`ROUTER_VERBOSITY`, default `WARN:ERROR`).
- **Live degraded-link experimentation:** Apply directional CommEffect packet loss, latency, and bandwidth caps through EMANE and observe Connext Reliable recovery vs. Best Effort behavior across all 4 dashboard tabs.

---

## Quickstart: Launch a 6-Platform EMANE Mesh + Dashboard

### Prerequisites
- Linux host with **Docker** (`docker compose`)
- An **RTI Connext DDS 7.7.0 license file** (`rti_license.dat`) in any local directory

No host Connext SDK, CMake, C++ compiler, or Python packages are required — everything builds and runs inside containers.

### Launch (builds automatically on first run)
```bash
# 1. Point to the directory containing your rti_license.dat
export CONNEXT_SHARED_DIR=/path/to/dir/containing/rti_license.dat

# 2. Launch 6 platforms over EMANE + the live dashboard
bash example/scripts/run_mesh.sh up --emane --platforms 6 --with-dashboard
```

On first run, `run_mesh.sh` automatically builds the `connext:7.7.0` Docker image and compiles `router/build/libact_gateway_processor.so` inside the container, then starts `Control_20` + `Platform_30`–`Platform_35`.

Open **`http://localhost:8080/`** in your browser:
- **Mission** (default tab) — assign boats (`Platform_30`–`Platform_35`) to teams, reveal targets, validate water routes, launch/RTB/cancel missions, and compare router reachability vs. position freshness.
- **Graph** — inspect live mesh topology, link degradation health, per-node requested topics, and the bottom-docked **WAN Traffic / Delivery / Recovery** chart.
- **Delivery** — compare **By Link** and **By Channel** passive RTPS delivery rates and Reliable recovery times across the 6 WAN channels.
- **Config** — inspect/edit topic-to-channel mappings, validate XML & QoS, publish link degradation thresholds, and export runnable gateway bundles.
- **Network conditions bar** (persistent on Mission, Graph, Delivery) — inject directional EMANE CommEffect loss/latency/bandwidth limits on any link and inspect read-only runtime radio parameters via **Radio config**.

### Tear down
```bash
bash example/scripts/run_mesh.sh down --emane
```

*(Optional: to rebuild the container image or C++ gateway plugin manually later, run `docker compose -f docker/connext-7.7/compose.yaml build` or `rm -rf router/build` before launching.)*

---

## Running the Test Suite

The public test suite covers only the current production gateway, example
applications, and dashboard. The public export does not include archived
router implementations or their tests.

### C++ gateway unit tests + Python backend & Routing Service E2E tests

Build the Connext test image first:

```bash
docker compose -f docker/connext-7.7/compose.yaml build
```

```bash
docker run --rm --network host \
  -v "$PWD":/workspace \
  -v "$CONNEXT_SHARED_DIR":/shared:ro \
  -w /workspace \
  -e NDDSHOME=/opt/rti.com/rti_connext_dds-7.7.0 \
  -e RTI_LICENSE_FILE=/shared/rti_license.dat \
  -e PYTHONPYCACHEPREFIX=/tmp/pycache \
  -e TMPDIR=/tmp \
  -e ACT_E2E_LOG_DIR=/tmp/router-e2e \
  connext:7.7.0 sh -lc '
    cmake -S router -B router/build -DCONNEXTDDS_ARCH=x64Linux4gcc8.5.0 &&
    cmake --build router/build -j2 &&
    bash router/run_tests.sh &&
    python3 -m pytest -q -p no:cacheprovider
  '
```

`router/tests/test_gateway_e2e.py` runs the production Routing Service gateway.
The live browser tests below also target the production mesh.

### Live browser UI & Mission E2E tests (against a running six-platform mesh)

These tests require pytest, Playwright, and Chromium in the Python environment
running them. Start an owned production mesh with the dashboard before running
the commands.

```bash
ACT_UI_E2E=1 ACT_DASHBOARD_URL=http://127.0.0.1:8080 \
  python3 -m unittest -v gui.mesh_dashboard.tests.test_ui_e2e
MISSION_DASHBOARD_URL=http://127.0.0.1:8080 MISSION_PLATFORM_COUNT=6 \
  python3 -m pytest -v -p no:cacheprovider gui/mesh_dashboard/tests/test_mission_workflow.py
```

## Standalone Gateway Usage

See [`router/README.md`](router/README.md) for running the zero-schema gateway standalone against your own LAN DDS topics without EMANE or the example simulators.

## License

Copyright (c) 2026 Real-Time Innovations, Inc. See [`LICENSE`](LICENSE) for license terms and third-party notices.
