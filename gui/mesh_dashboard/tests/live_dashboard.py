# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""Shared helpers for opt-in live dashboard Playwright E2E tests."""

import time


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
