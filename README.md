# act-sim-scope-infra

Private sim/test infrastructure and the **Scope** live-monitoring tool for the
[RTI ACT](https://github.com/rticommunity/rticonnextdds-usecases-act) (Autonomous
Collaborative Teaming) reference architecture.

## Quickstart — launch the EMANE mesh

Run a local simulation with one control station and six boats. You can watch
all seven on a live dashboard in your browser.

**First time on this computer?** Follow the [one-time Linux setup guide](docs/fresh-instance.md)
to set up Docker and your RTI license. Then come back here.

### 1. Start the simulation

Open a terminal in the project folder (the one containing this README).
Make sure no other mesh is running. Copy and paste this whole block.

```bash
export CONNEXT_SHARED_DIR="$HOME/.local/share/act-connext-license"
bash example/scripts/run_mesh.sh up --emane --platforms 6 --dashboard-port 127.0.0.1:8080 &&
  bash example/scripts/run_mesh.sh smoke --emane --platforms 6
```

The first start can take a few minutes. Wait for **`PASS (7 nodes running)`**.
Keep this terminal open for step 3.

### 2. Open the dashboard

Open [http://127.0.0.1:8080](http://127.0.0.1:8080/) in your browser.
Look for `Control_20` and the six boats, `Platform_30` through `Platform_35`.

### 3. Stop the simulation

In the terminal from step 1, run this to stop all seven nodes and the dashboard.

```bash
bash example/scripts/run_mesh.sh down --emane
```

<details>
<summary>Didn't see the PASS message?</summary>

- **Missing license** — In step 1, change the path in quotes to the folder
  containing `rti_license.dat`. Leave the filename out of the path.
- **Script not found** — Open the terminal in the `act-sim-scope-infra`
  folder. You should see `example` and `router` when you run `ls`.
- **Already running** — If you started the previous simulation, stop it
  with step 3 before trying again. On a shared computer, check with the
  person who started it.

</details>

## What this is

Containerize the ACT node stack, run it over an **EMANE**-emulated mesh-radio network,
drive scripted + manual scenarios, and **validate the architecture's thesis** (resilient
DDS + Routing Service C2 over DDIL networks) — with live visualization and metrics.

## Two products, one repo (one-way dependency)

| Package | Product | Nature |
|---|---|---|
| **`scope/`** | **Scope** — passive, **read-only** live monitoring & visualization (node graph, message flow, endpoint inspector, dashboards) fed by the RTPS Analyzer "sniffer" | Deployable standalone — even against a customer's live DDS network |
| **`example/`** | **Test/Sim Harness** — container orchestration, EMANE, scenario runner, fault injection, manual RF/DDS control, and the control console | Internal test tooling only |

**Rule:** `scope/` imports nothing from `example/`. The harness may import the shared
aggregation library from `scope/` (one-way), and both subscribe independently to the
sniffer's event bus. This keeps the Scope liftable into its own product later.

## Layout

```
docs/EMANE_SIMULATION_PLAN.md        # architecture and roadmap
docker/connext-7.7/                  # Ubuntu 22.04 Connext/EMANE node image
example/                          # active harness, data model, QoS, simulators, scripts
  scripts/run_mesh.sh                # canonical topology-driven mesh lifecycle
  topologies/                        # explicit EMANE mesh topology definitions
gui/mesh_dashboard/                  # Scope dashboard implementation
router/                              # C++ DynamicData router and tests
```

## Fresh VM setup

For a reproducible Ubuntu 22.04 or 24.04 host, Docker data-root sizing, license handling, image
verification, and router tests, follow [docs/fresh-instance.md](docs/fresh-instance.md).
The bootstrap entry point is `scripts/setup_instance.sh`.

After changing gateway source, stop the mesh and [rebuild the gateway](docs/fresh-instance.md#build-and-verify)
before starting again. The launcher reuses an existing build.
