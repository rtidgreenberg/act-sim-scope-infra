"""Shared controls for the opt-in live dashboard browser checks."""

import argparse
import subprocess
import time
import uuid
from contextlib import contextmanager, nullcontext
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


def get(page, path):
    response = page.request.get(path)
    assert response.ok, f"{path}: {response.status} {response.text()}"
    return response.json()


def wait_for(page, predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        page.wait_for_timeout(250)
    raise AssertionError(f"Live DDS condition timed out after {timeout}s: {predicate.__qualname__}")


def click_node(page, node, button="left"):
    position = page.evaluate("""id => {
        const net = window.__network;
        const p = net.canvasToDOM(net.getPositions([id])[id]);
        const box = document.querySelector("#graph canvas").getBoundingClientRect();
        return [box.x + p.x, box.y + p.y];
    }""", node)
    page.mouse.click(*position, button=button)


def command(page, body):
    response = page.request.post("/api/mission_commands", data=body)
    assert response.ok, response.text()
    result = response.json()
    assert not result.get("errors"), result
    ids = {entry["command_id"] for entry in result["commands"]}
    assert ids and len(ids) == len(result["commands"]), result

    def accepted():
        entries = [entry for entry in get(page, "/api/mission_commands")["commands"]
                   if entry["command_id"] in ids]
        return len(entries) == len(ids) and all(
            entry["state"] in ("accepted", "accepted_late") for entry in entries)

    wait_for(page, accepted)
    return result


def section(page, node, key):
    panel = page.locator(f'#detail [data-section-key="{node}:{key}"]')
    toggle = panel.locator(".detail-section-toggle")
    toggle.wait_for()
    if toggle.get_attribute("aria-expanded") == "false":
        toggle.click()
    return panel


@contextmanager
def legacy_mesh(platforms, port):
    # The harness uses fixed Compose projects and shares per-node artifact roots
    # between both variants. Even stopped project containers are not ours.
    project = "act-emane-container-baseline"

    def owners(name):
        return subprocess.check_output([
            "docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={name}",
            "--format", '{{.Label "com.docker.compose.project.working_dir"}}',
        ], text=True).splitlines()

    if owners(project) or owners("act-container-baseline"):
        raise RuntimeError("Existing mesh project; refusing self-launch. Use an owned mesh with --skip-mesh.")
    test_id = f"standalone-legacy-{uuid.uuid4().hex}"
    workdir = ROOT / "debug/mesh_runs" / test_id
    script = str(ROOT / "harness_v2/scripts/run_mesh.sh")
    flags = ["--emane", "--workdir", str(workdir), "--test-id", test_id,
             "--router-backend", "custom", "--wan-contract", "legacy"]
    try:
        subprocess.run([script, "up", *flags, "--platforms", str(platforms),
                        "--with-dashboard", "--dashboard-port", str(port)], check=True)
        yield
    finally:
        current = set(owners(project))
        if current == {str(workdir)}:
            subprocess.run([script, "down", *flags], check=True)
        elif current:
            raise RuntimeError(f"Compose owner changed; refusing teardown from {workdir}")


def run(scenario, description):
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--platforms", type=int, default=2)
    parser.add_argument("--dashboard-port", type=int, default=8080)
    parser.add_argument("--skip-mesh", action="store_true", help="Use an already running, owned mesh")
    parser.add_argument("--screenshot-dir", type=Path)
    args = parser.parse_args()
    with nullcontext() if args.skip_mesh else legacy_mesh(args.platforms, args.dashboard_port):
        with sync_playwright() as driver:
            browser = driver.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(base_url=f"http://127.0.0.1:{args.dashboard_port}",
                                    viewport={"width": 1440, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto("/", wait_until="load")
            page.locator('[data-tab="mesh"]').click()
            node = "Platform_30"
            page.wait_for_function("id => window.__network?.body.data.nodes.get(id)?.kind === 'peer'",
                                   arg=node)
            page.evaluate("window.__network.fit({animation: false})")
            scenario(page, node)
            if args.screenshot_dir:
                args.screenshot_dir.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(args.screenshot_dir / (scenario.__name__ + ".png")))
            assert not errors, errors
            browser.close()
    print(f"PASS: {description}")
