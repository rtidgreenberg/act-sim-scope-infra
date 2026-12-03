#!/usr/bin/env python3
"""Standalone Playwright gate for current and legacy platform reporting."""

import json
import time

if __package__:
    from .util.live_dashboard import click_node, command, get, run, section, wait_for
else:
    from util.live_dashboard import click_node, command, get, run, section, wait_for


def requested_reports(page, node):
    topic = "PlatformDebugStatus"
    path = "/api/platform_topics?platform_node=" + node

    def row():
        snapshot = get(page, path)
        assert snapshot["mission_state"] == "Idle", "Use an idle test platform"
        return next(r for r in snapshot["topics"] if r["name"] == topic)

    original = row()["selected"]

    def select(enabled):
        click_node(page, node, "right")
        menu = page.locator("#ctx-menu .requested-topics")
        menu.locator("summary").click()
        label = menu.locator("label").filter(has_text=topic)
        box = label.get_by_role("checkbox")
        label.get_by_text(f"WAN filter verified {'off' if enabled else 'on'}", exact=True).wait_for(timeout=45000)
        assert box.is_enabled() and box.is_checked() != enabled
        with page.expect_response(lambda r: r.url.endswith("/api/platform_topics")
                                  and r.request.method == "POST") as posted:
            box.click()
        assert posted.value.ok, posted.value.text()
        label.get_by_text(f"WAN filter verified {'on' if enabled else 'off'}", exact=True).wait_for(timeout=45000)
        assert box.is_checked() == enabled
        page.keyboard.press("Escape")
        if not page.locator("#detail").is_visible():
            click_node(page, node)
        panel = section(page, node, "platform-data")
        heading = panel.get_by_text("Requested: " + topic, exact=True)
        if enabled:
            heading.wait_for()
            sample = heading.locator("xpath=following-sibling::*[2][self::pre]")
            sample.wait_for()
            observed = json.loads(sample.inner_text())
            assert observed["source_node"] == node and "cpu_usage_pct" in observed
        else:
            heading.wait_for(state="detached")
            state = row()
            assert not state["selected"] and state["sample"] is None

    try:
        select(not original)
        select(original)
    finally:
        if row()["selected"] != original:
            response = page.request.post("/api/platform_topics", data={
                "platform_node": node, "topic": topic, "mission_state": "Idle", "enabled": original,
            })
            assert response.ok, response.text()
            assert row()["selected"] == original


def legacy_reports(page, node):
    # Legacy modes have no menu. The simulator's mission drives automatic modes;
    # the supported management API applies/releases a sticky debug override.
    click_node(page, node)
    panel = section(page, node, "route-status")

    def route(name):
        return panel.locator(".detail-row").filter(
            has=page.get_by_text(name, exact=True)).locator(".v span")

    detail, debug = route("platform_detail_status"), route("platform_debug_status")

    def expect_mode(detail_on, debug_on):
        for locator, enabled in ((detail, detail_on), (debug, debug_on)):
            wait_for(page, lambda: locator.inner_text() == ("ENABLED" if enabled else "DISABLED"))

    def fresh(level, topic, since):
        def observed():
            sample = get(page, "/api/platform_status?platform=" + node)[level].get(topic)
            return sample and sample["source_node"] == node and sample["sent_at_ns"] > since
        wait_for(page, observed)

    def set_mode(mode):
        response = page.request.post("/api/status_resolution", data={"platform_node": node, "mode": mode})
        assert response.ok, response.text()

    expect_mode(False, False)
    fresh("init", "PlatformStatus", time.time_ns())
    try:
        since = time.time_ns()
        command(page, {"operation": "route", "targets": [node], "waypoints": [[32.74, -117.38]]})
        expect_mode(True, False)
        fresh("mission", "PlatformDetailStatus", since)
    finally:
        command(page, {"operation": "cancel", "targets": [node]})
        expect_mode(False, False)
    try:
        since = time.time_ns()
        set_mode("debug")
        expect_mode(True, True)
        fresh("debug", "PlatformDebugStatus", since)
    finally:
        set_mode("init")
        expect_mode(False, False)


def status_reporting(page, node):
    config = get(page, "/api/system_config")
    assert config["available"], config
    if config.get("format") == "routing_service_xml":
        requested_reports(page, node)
    else:
        legacy_reports(page, node)


def main():
    run(status_reporting, "Platform reporting policy, observed routes and samples")


if __name__ == "__main__":
    main()
