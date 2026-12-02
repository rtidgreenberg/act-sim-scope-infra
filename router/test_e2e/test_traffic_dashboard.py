"""Headless chart contracts using real dashboard HTML and JavaScript."""

import json
import re
import time
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ModuleNotFoundError as error:
    if error.name not in ("playwright", "playwright.sync_api"):
        raise
    sync_playwright = None


STATIC = Path(__file__).resolve().parents[2] / "gui/mesh_dashboard/static"


@unittest.skipIf(sync_playwright is None, "Playwright is required for browser verification")
class TrafficDashboardTests(unittest.TestCase):
    def test_platform_requested_topics_acknowledgement_samples_and_stale_reads(self):
        document = (STATIC / "index.html").read_text()
        html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", document)
        mesh = {"observer_node": "Control_20", "observer_router": "Control_20/router",
                "peers": [{"health": {"router": f"{node}/router", "role": "platform",
                                      "routes": [], "peers_seen": [], "team_partition": []},
                           "presence": "PRESENCE_ALIVE"} for node in ("BoatA", "BoatB")]}
        snapshot = {"platform_node": "BoatA", "mission_state": "Idle", "topics": [
            {"name": "RouterHealth", "editable": False, "reason": "No original LAN reader",
             "selected": True, "sample_available": False, "sample": None},
            {"name": "Contacts", "editable": False, "reason": "not for C2", "selected": False, "sample": None},
            {"name": "Power", "editable": True, "reason": "", "selected": False, "sample": None}]}
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=html))
            page.goto("http://topics.test/")
            page.evaluate("""mesh => {
                window.WebSocket = class {};
                window.requests = [];
                const timer = window.setInterval;
                window.setInterval = (fn, delay) => {
                    if (delay === 1500) { window.pollTopics = fn; return 0; }
                    return timer(fn, delay);
                };
                window.fetch = async (url, opts = {}) => {
                    if (url.includes('/api/platform_topics')) return new Promise(resolve => {
                        requests.push({url, body: opts.body && JSON.parse(opts.body), resolve});
                    });
                    return Response.json(url.includes('mesh_status') ? [{data: mesh}] : {rows: []});
                };
            }""", mesh)
            for script in ("vendor/vis-network.min.js", "traffic_rates.js", "mesh_graph.js"):
                page.add_script_tag(path=str(STATIC / script))
            page.wait_for_function("window.__network.body.data.nodes.get('BoatB')")

            def click_node(boat, button):
                xy = page.evaluate("""id => {
                    const n = window.__network;
                    n.fit({animation: false});
                    const p = n.canvasToDOM(n.getPositions([id])[id]);
                    const box = document.querySelector('#graph').getBoundingClientRect();
                    return [box.x + p.x, box.y + p.y];
                }""", boat)
                page.mouse.click(*xy, button=button)

            def open_menu(boat):
                click_node(boat, "right")
                page.locator("#ctx-menu summary").click()

            def reply(index, data, status=200):
                page.wait_for_function("i => requests.length > i", arg=index)
                page.evaluate("([i, data, status]) => requests[i].resolve(Response.json(data, {status}))",
                              [index, data, status])

            open_menu("BoatA")
            reply(0, snapshot)
            self.assertTrue(page.evaluate("requests[0].url.endsWith('?platform_node=BoatA')"))
            page.locator("#ctx-menu input").last.wait_for()
            self.assertNotIn("Mission state:", page.locator("#ctx-menu").inner_text())
            checks = page.locator("#ctx-menu input")
            self.assertEqual(checks.count(), 3)
            self.assertTrue(checks.nth(0).is_checked() and checks.nth(0).is_disabled())
            self.assertTrue(not checks.nth(1).is_checked() and checks.nth(1).is_disabled())
            self.assertIn("not for C2", page.locator("#ctx-menu").inner_text())
            page.evaluate("pollTopics()")  # GET 1 still in flight when the edit is sent.
            checks.nth(2).click()
            self.assertFalse(checks.nth(2).is_checked())
            self.assertTrue(checks.nth(2).is_disabled())
            self.assertEqual(page.evaluate("requests[2].body"),
                             dict(platform_node="BoatA", topic="Power", enabled=True, mission_state="Idle"))
            snapshot["topics"][2]["selected"] = True
            snapshot["topics"][2].update(verification="unknown", observed=None,
                                         verification_reason="Awaiting platform writer")
            reply(2, snapshot)
            page.wait_for_function("document.querySelector('#ctx-menu label:last-child input')?.checked")
            reply(1, dict(snapshot, mission_state="Mission", topics=[]))
            self.assertTrue(checks.nth(2).is_checked())
            self.assertIn("WAN filter unknown: Awaiting platform writer", page.locator("#ctx-menu").inner_text())
            self.assertFalse(checks.nth(2).is_disabled())
            self.assertFalse(page.locator("#detail").is_visible())
            page.keyboard.press("Escape")
            click_node("BoatA", "left")
            reply(3, snapshot)
            section = page.locator('#detail [data-section-key="BoatA:platform-data"]')
            self.assertEqual(section.locator("button").get_attribute("aria-expanded"), "false")
            section.locator("button").click()
            self.assertIn("Waiting for fresh data", section.inner_text())
            self.assertIn("None verified", section.inner_text())
            self.assertIn("No original LAN reader", section.inner_text())
            self.assertEqual(section.inner_text().count("Waiting for fresh data"), 1)
            self.assertEqual(section.locator("pre").count(), 0)
            page.evaluate("pollTopics()")
            sample = {"msg": {"payload": [2, 4, 6, 8, 10, 12]}, "original": "<b>not HTML</b>",
                      "sent_at_ns": 1796248875972964197}
            snapshot["topics"][2].update(verification="verified", observed=True, verification_ttl_ms=8000,
                                         sample_json=json.dumps(sample, indent=2))
            snapshot["topics"][1].update(verification="mismatch", observed=True, verification_ttl_ms=8000)
            snapshot["topics"][2]["sample"] = sample
            reply(4, snapshot)
            self.assertEqual(json.loads(section.locator("pre").inner_text()), sample)
            self.assertIn("WAN filter verified on", section.inner_text())
            self.assertIn("Mismatch: WAN filter on, requested off", section.inner_text())
            self.assertFalse(section.locator("pre b").count())
            page.evaluate("""() => {
                const now = performance.now.bind(performance);
                performance.now = () => now() + 9000;
                pollTopics();
            }""")
            section.get_by_text("WAN filter unknown: observation expired", exact=True).first.wait_for()
            self.assertIn("None verified", section.inner_text())
            page.locator("#detail .detail-close").click()
            open_menu("BoatB")
            reply(6, dict(snapshot, platform_node="BoatB", mission_state=None))
            page.locator("#ctx-menu input").last.wait_for()
            reply(5, snapshot)
            self.assertTrue(checks.nth(2).is_disabled())
            page.evaluate("pollTopics()")
            reply(7, dict(snapshot, platform_node="BoatB", mission_state="Mission"))
            checks.nth(2).click()
            self.assertEqual(page.evaluate("requests[8].body"),
                             dict(platform_node="BoatB", topic="Power", enabled=False, mission_state="Mission"))
            reply(8, {"error": "mission changed"}, 409)
            reply(9, dict(snapshot, platform_node="BoatB"))
            page.locator("#ctx-menu input").last.wait_for()
            self.assertTrue(checks.nth(2).is_checked())
            self.assertIn("Change not confirmed: mission changed", page.locator("#ctx-menu").inner_text())
            page.keyboard.press("Escape")
            self.assertFalse(page.locator("#detail").is_visible())
            page.evaluate("pollTopics()")
            self.assertEqual(page.evaluate("requests.length"), 10)
            self.assertEqual(errors, [])
            browser.close()

    def test_heartbeat_rtt_interval_validity_age_and_open_inspector_expiry(self):
        document = (STATIC / "index.html").read_text()
        html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", document)
        graph_src = re.search(r'<script src="(mesh_graph\.js[^"]+)"', document).group(1)
        now = int(time.time() * 1000)
        mesh = {"observer_node": "Control_20", "observer_router": "Control_20/router",
                "peers": [{"health": {
                    "router": "Platform_30/router", "role": "platform",
                    "overall_state": "ROUTER_OK", "session_id": 123,
                    "heartbeat_seq": 42, "routes": [], "peers_seen": [],
                }, "presence": "PRESENCE_ALIVE", "last_seen_delta_ms": 0}]}
        row = {"observer_router": "Control_20/router", "peer_router": "Platform_30/router",
               "network": "wan", "capture_timestamp": now * 1_000_000,
               "telemetry_sample_id": "sample-0", "telemetry_age_ms": 0,
               "rtt_valid": True, "rtt_count": 1, "rtt_min_us": 45_000,
               "rtt_mean_us": 45_000, "rtt_max_us": 45_000,
               "rtt_last_sample_age_ms": 250, "rtt_last_ack_age_us": 680_000,
               "samples_received": 1, "pushed_samples": 1,
               "topic_stats": [{"topic_name": f"Status_{index}", "direction": "writer",
                                "pushed_samples": 1} for index in range(24)]}
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def serve(route):
                url = route.request.url
                payload = ([{"data": mesh}] if "mesh_status" in url
                           else {"rows": [row]} if "link_stats" in url else {"rows": []})
                if "/mesh_graph.js" in url:
                    route.fulfill(content_type="text/javascript", path=str(STATIC / "mesh_graph.js"))
                elif "/api/" in url:
                    route.fulfill(content_type="application/json", body=json.dumps(payload))
                else:
                    route.fulfill(content_type="text/html", body=html)

            page.route("**/*", serve)
            page.goto("http://telemetry.test/")
            page.evaluate("""now => {
                window.clockNow = now;
                Date.now = () => window.clockNow;
                window.monotonicNow = 1000;
                performance.now = () => window.monotonicNow;
                window.WebSocket = class { constructor() { window.meshSocket = this; } };
            }""", now)
            page.add_script_tag(path=str(STATIC / "vendor/vis-network.min.js"))
            page.add_script_tag(path=str(STATIC / "traffic_rates.js"))
            page.add_script_tag(url=f"http://telemetry.test/{graph_src}")
            self.assertIn("?v=20261202-writer-verified-v1", graph_src)
            self.assertTrue(page.locator(f'script[src="http://telemetry.test/{graph_src}"]').count())
            page.wait_for_function("window.__network.body.data.edges.length > 0 && window.meshSocket")
            page.evaluate("""() => {
                const edge = window.__network.body.data.edges.get()[0];
                window.__network.emit('selectEdge', {edges: [edge.id]});
            }""")
            inspector = page.locator("#edge-detail")
            page.wait_for_function("document.querySelector('#edge-detail').textContent.includes('45.0 ms')")

            def value(label):
                return inspector.locator(".edge-detail-row").filter(
                    has=page.locator(".k", has_text=re.compile(f"^{re.escape(label)}$"))
                ).locator(".v").inner_text()

            def send(**changes):
                row.update(changes)
                row["telemetry_sample_id"] += "-next"
                page.evaluate("""row => window.meshSocket.onmessage({
                    data: JSON.stringify({type: 'link_stats', data: {rows: [row]}})
                })""", row)

            self.assertEqual(value("Heartbeat RTT"), "available")
            self.assertEqual(value("Heartbeat RTT mean"), "45.0 ms")
            self.assertEqual(value("Heartbeat RTT min/max"), "45.0 ms / 45.0 ms")
            self.assertEqual(value("RTT last sample age"), "250 ms")
            self.assertEqual(value("Last heartbeat ack age"), "680.0 ms")
            self.assertIn("minus the remote peer's wait", inspector.inner_text())

            def layout():
                return inspector.evaluate("""el => {
                    const rect = element => {
                        const r = element.getBoundingClientRect();
                        return [r.x, r.y + el.scrollTop, r.width, r.height];
                    };
                    return {
                        panel: rect(el.parentElement),
                        sections: Array.from(el.querySelectorAll('.edge-detail-section')).map(rect),
                        rows: Array.from(el.querySelectorAll('.edge-detail-row')).map(rect),
                        columns: Array.from(el.querySelectorAll('tbody tr:first-child td')).map(rect),
                        scrollTop: el.scrollTop,
                        tableScrollLeft: el.querySelector('.edge-detail-table-scroll').scrollLeft,
                        tableFocused: el.querySelector('.edge-detail-table-scroll') === document.activeElement,
                        overflow: el.scrollWidth > el.clientWidth,
                    };
                }""")

            inspector.evaluate("el => el.scrollTop = 120")
            self.assertEqual(page.locator("#edge-detail-panel").bounding_box()["width"], 340)
            inspector.locator(".edge-detail-table-scroll").evaluate("el => el.scrollLeft = 150")
            inspector.locator(".edge-detail-table-scroll").evaluate("el => el.focus({preventScroll: true})")
            before = layout()
            self.assertGreater(before["scrollTop"], 0)
            self.assertEqual(before["tableScrollLeft"], 150)
            self.assertTrue(before["tableFocused"])
            self.assertFalse(before["overflow"])
            for count in (9, 999_999_999, 0):
                row["topic_stats"][0]["pushed_samples"] = count
                send(pushed_samples=count, samples_received=count, nacks_received=count,
                     rtt_mean_us=12_345_678, rtt_min_us=999, rtt_max_us=98_765_432)
                self.assertEqual(layout(), before)
            send(pushed_samples=1, samples_received=1, nacks_received=0,
                 rtt_mean_us=45_000, rtt_min_us=45_000, rtt_max_us=45_000)
            for viewport in ({"width": 320, "height": 720}, {"width": 1280, "height": 720}):
                page.set_viewport_size(viewport)
                self.assertLessEqual(page.locator("#edge-detail-panel").bounding_box()["width"],
                                     viewport["width"] - 24)
                self.assertFalse(layout()["overflow"])
                self.assertEqual(inspector.locator(".edge-detail-row .k").filter(
                    has_text=re.compile("^Heartbeat RTT min/max$")
                ).get_attribute("title"), "Heartbeat RTT min/max")
            inspector.evaluate("el => el.scrollTop = 0")

            send(rtt_count=0)
            self.assertEqual(value("Heartbeat RTT"), "-")
            self.assertEqual(value("Heartbeat RTT mean"), "-")
            self.assertEqual(value("Heartbeat RTT min/max"), "-")
            self.assertEqual(value("Heartbeat RTT samples"), "0")
            send(rtt_last_sample_age_ms=6000)
            self.assertEqual(value("Heartbeat RTT"), "-")
            self.assertEqual(value("RTT last sample age"), "6000 ms")
            self.assertEqual(value("Last heartbeat ack age"), "680.0 ms")
            send(rtt_count=1, rtt_min_us=0, rtt_mean_us=0, rtt_max_us=0,
                 rtt_last_ack_age_us=0)
            self.assertEqual(value("Heartbeat RTT mean"), "0 us")
            self.assertEqual(value("Last heartbeat ack age"), "0 us")
            send(rtt_valid=False)
            self.assertEqual(value("Heartbeat RTT"), "-")
            self.assertEqual(value("RTT last sample age"), "-")
            self.assertEqual(value("Last heartbeat ack age"), "-")
            send(rtt_valid=True, rtt_last_sample_age_ms=None)
            self.assertEqual(value("Heartbeat RTT"), "unavailable (freshness unknown)")
            send(rtt_last_sample_age_ms=32000)
            self.assertEqual(value("Heartbeat RTT"), "available")
            send(rtt_last_sample_age_ms=32001)
            self.assertEqual(value("Heartbeat RTT"), "unavailable (stale)")
            send(rtt_last_sample_age_ms=250, rtt_last_ack_age_us=680_000)
            for wall_jump in (86_400_000, -172_800_000):
                page.evaluate("jump => window.clockNow += jump", wall_jump)
                send()
                self.assertEqual(value("Heartbeat RTT"), "available")
                self.assertEqual(value("RTT last sample age"), "250 ms")
            page.evaluate("window.monotonicNow += 6000")
            page.evaluate("""row => window.meshSocket.onmessage({
                data: JSON.stringify({type: 'link_stats', data: {rows: [row]}})
            })""", row)
            page.wait_for_function("document.querySelector('#edge-detail').textContent.includes('unavailable (stale)')")
            self.assertEqual(value("RTT last sample age"), "6250 ms")
            self.assertEqual(value("Heartbeat RTT min/max"), "-")
            self.assertEqual(value("Last heartbeat ack age"), "680.0 ms")
            send(telemetry_age_ms=6000)
            self.assertEqual(value("Heartbeat RTT"), "unavailable (stale)")
            send(telemetry_age_ms=0)
            self.assertEqual(value("Heartbeat RTT"), "available")
            send(telemetry_age_ms=5000)
            self.assertEqual(value("Heartbeat RTT"), "available")
            send(telemetry_age_ms=5001)
            self.assertEqual(value("Heartbeat RTT"), "unavailable (stale)")
            send(telemetry_age_ms=None)
            self.assertEqual(value("Heartbeat RTT"), "unavailable (freshness unknown)")
            send(telemetry_age_ms=0)
            page.evaluate("window.monotonicNow += 6000")
            page.wait_for_function("document.querySelector('#edge-detail').textContent.includes('unavailable (stale)')")
            self.assertEqual(value("RTT last sample age"), "6250 ms")
            self.assertEqual(errors, [])
            browser.close()

    def test_default_view_toggle_history_scale_and_layout(self):
        document = (STATIC / "index.html").read_text()
        html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", document)
        chart_src = re.search(r'<script src="(traffic_chart\.js[^"]+)"', document).group(1)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def serve(route):
                if "/api/" in route.request.url:
                    route.fulfill(content_type="application/json", body="[]"
                                  if "traffic_stats" in route.request.url else "null")
                elif "/traffic_chart.js" in route.request.url:
                    route.fulfill(content_type="text/javascript", path=str(STATIC / "traffic_chart.js"))
                else:
                    route.fulfill(content_type="text/html", body=html)

            page.route("**/*", serve)
            page.goto("http://telemetry.test/")
            page.evaluate("""() => {
                window.WebSocket = class {
                    constructor() { window.trafficSocket = this; }
                };
                window.drawn = [];
                const original = CanvasRenderingContext2D.prototype.fillText;
                CanvasRenderingContext2D.prototype.fillText = function(text, ...args) {
                    window.drawn.push(text);
                    return original.call(this, text, ...args);
                };
                const context = CanvasRenderingContext2D.prototype;
                const clear = context.clearRect, begin = context.beginPath, stroke = context.stroke;
                context.clearRect = function(...args) {
                    window.applicationPaths = [];
                    return clear.apply(this, args);
                };
                context.beginPath = function(...args) {
                    this.trafficPath = [];
                    return begin.apply(this, args);
                };
                for (const method of ['moveTo', 'lineTo']) {
                    const originalMethod = context[method];
                    context[method] = function(x, y) {
                        this.trafficPath.push([x, y]);
                        return originalMethod.call(this, x, y);
                    };
                }
                context.stroke = function(...args) {
                    if (this.strokeStyle === '#e0ce64' && this.lineWidth === 1.5) {
                        window.applicationPaths.push(this.trafficPath);
                    }
                    return stroke.apply(this, args);
                };
            }""")
            page.add_script_tag(path=str(STATIC / "traffic_rates.js"))
            page.add_script_tag(url=f"http://telemetry.test/{chart_src}")
            self.assertEqual(page.locator('nav[aria-label="Operator workspace"] button').all_text_contents(),
                             ["Graph", "Mission", "Delivery", "EMANE", "Config"])
            self.assertIn("?v=", chart_src)
            self.assertTrue(page.locator(f'script[src="http://telemetry.test/{chart_src}"]').count())
            toggle = page.locator("#toggle-infrastructure-stats")
            self.assertFalse(toggle.is_checked())
            panel = page.locator("#traffic-panel")
            self.assertFalse(panel.is_visible())

            def assert_panel_hidden():
                self.assertFalse(panel.is_visible())
                metrics = page.evaluate("""() => ({
                    graphBottom: document.querySelector('#graph').getBoundingClientRect().bottom,
                    statusTop: document.querySelector('#statusbar').getBoundingClientRect().top
                })""")
                self.assertLessEqual(abs(metrics["graphBottom"] - metrics["statusTop"]), 1)

            assert_panel_hidden()
            sample = {
                "scope": "network", "domain_id": 200, "schema_version": 4,
                "capture_timestamp": int(time.time() * 1000) - 3000,
                "reported_at_ms": int(time.time() * 1000),
                "timestamp_basis": "capture", "capture_timing_valid": True, "windows_aligned": True,
                "capture_restarts": 0,
                "interval_ms": 1000, "contributors": ["C2", "platform"], "complete": True,
                "capture_complete": True, "classification_complete": True,
                "application_tx_bytes_per_second": 100,
                "infrastructure_tx_bytes_per_second": 100000,
                "data_tx_bytes_per_second": 100100,
                "discovery_tx_bytes_per_second": 10, "reliability_tx_bytes_per_second": 20,
                "mixed_tx_bytes_per_second": 0, "unknown_tx_bytes_per_second": 0,
                "tx_bytes_per_second": 100100, "application_payload_tx_bytes_per_second": 100,
                "overhead_tx_bytes_per_second": 100000,
                "discovery_payload_tx_bytes_per_second": 10, "unclassified_tx_bytes_per_second": 0,
            }

            def send(payload, kind="traffic_stats"):
                if kind == "traffic_stats":
                    payload["capture_window_start_ms"] = payload["capture_timestamp"] - payload["interval_ms"]
                    payload["reported_at_ms"] = max(payload["reported_at_ms"], payload["capture_timestamp"] + 2000)
                    payload["fresh_until_ms"] = payload["reported_at_ms"] + 6000
                page.evaluate("(data) => window.trafficSocket.onmessage({data: JSON.stringify(data)})",
                              {"type": kind, "data": payload})

            def assert_stacked_stats(count):
                metrics = page.locator(".tp-subplot-label > [data-series]:visible").evaluate_all("""els =>
                    els.map(el => {
                        const title = document.createRange();
                        title.selectNodeContents(el.firstChild);
                        const titleRect = title.getBoundingClientRect();
                        const valueRect = el.querySelector('.tp-subplot-average').getBoundingClientRect();
                        return {titleBottom: titleRect.bottom, valueTop: valueRect.top,
                                titleLeft: titleRect.left, valueLeft: valueRect.left};
                    })""")
                self.assertEqual(len(metrics), count)
                for metric in metrics:
                    self.assertGreaterEqual(metric["valueTop"], metric["titleBottom"])
                    self.assertLessEqual(abs(metric["valueLeft"] - metric["titleLeft"]), 1)

            send(sample)
            sample["capture_timestamp"] += 1000
            send(sample)
            sample["capture_timestamp"] += 1000
            send(sample)
            assert_panel_hidden()
            self.assertFalse(page.locator('[data-series="tx"]').is_visible())
            self.assertEqual(page.locator('[data-series="infrastructure_tx"]').count(), 0)
            assert_stacked_stats(0)
            self.assertEqual(page.locator("#rf-summary").count(), 0)
            self.assertEqual(page.locator('[data-series="mac"]').count(), 0)
            self.assertIn("shared scale 1600.0 kb/s", page.evaluate("window.drawn"))
            page.evaluate("window.drawn = []")
            toggle.check()
            self.assertTrue(panel.is_visible())
            self.assertTrue(page.locator('[data-series="tx"]').is_visible())
            self.assertIn("3s avg 800.8 kb/s", page.locator('[data-series="tx"]').inner_text())
            self.assertIn("router health", panel.inner_text())
            self.assertIn("shared packet headers", panel.inner_text())
            assert_stacked_stats(4)
            page.set_viewport_size({"width": 1280, "height": 600})
            page.wait_for_timeout(100)
            self.assertLessEqual(abs(page.locator("#graph").bounding_box()["height"] +
                                     page.locator("#graph").bounding_box()["y"] -
                                     panel.bounding_box()["y"]), 1)
            self.assertGreater(page.locator("#graph").bounding_box()["height"], 0)
            page.set_viewport_size({"width": 640, "height": 900})
            page.wait_for_timeout(100)
            assert_stacked_stats(4)
            self.assertLessEqual(abs(page.locator("#graph").bounding_box()["height"] +
                                     page.locator("#graph").bounding_box()["y"] -
                                     page.locator("#traffic-panel").bounding_box()["y"]), 1)
            page.set_viewport_size({"width": 1280, "height": 900})
            page.wait_for_timeout(100)
            self.assertIn("shared scale 1600.0 kb/s", page.evaluate("window.drawn"))
            self.assertTrue(any("Total DDS/RTPS TX peak" in text for text in page.evaluate("window.drawn")))
            self.assertFalse(any("heartbeat TX" in text for text in page.evaluate("window.drawn")))
            page.evaluate("window.drawn = []")
            toggle.uncheck()
            assert_panel_hidden()
            self.assertIn("shared scale 1600.0 kb/s", page.evaluate("window.drawn"))
            self.assertFalse(any("heartbeat TX peak" in text for text in page.evaluate("window.drawn")))
            self.assertTrue(page.locator("#toggle-direct-links").is_checked())
            self.assertTrue(page.locator("#toggle-relayed-links").is_checked())
            sample["aggregated_at_ms"] = sample["capture_timestamp"] + 1
            sample["application_tx_bytes_per_second"] = 10000
            sample["tx_bytes_per_second"] = 110000
            page.evaluate("window.drawn = []")
            send(sample)
            data_label = page.locator('[data-series="tx"] .tp-subplot-average')
            self.assertEqual(data_label.inner_text(), "3s avg 827.2 kb/s")
            assert_panel_hidden()
            self.assertIn("shared scale 1600.0 kb/s", page.evaluate("window.drawn"))
            send(dict(sample, aggregated_at_ms=sample["aggregated_at_ms"] - 1,
                      tx_bytes_per_second=1))
            self.assertEqual(data_label.inner_text(), "3s avg 827.2 kb/s")
            for _ in range(10):
                sample["aggregated_at_ms"] += 1
                send(sample)
            self.assertEqual(data_label.inner_text(), "3s avg 827.2 kb/s")
            sample["capture_timestamp"] += 1000
            sample["aggregated_at_ms"] = sample["capture_timestamp"] + 1
            send(sample)
            self.assertEqual(data_label.inner_text(), "3s avg 853.6 kb/s")
            mac = dict(sample, mac_tx_bytes_per_second=1000, mac_rx_bytes_per_second=0,
                       mac_tx_packets_per_second=10, mac_tx_drops_per_second=0,
                       mac_rx_drops_per_second=0)
            send(mac, "emane_stats")
            self.assertEqual(page.locator("#rf-summary").count(), 0)
            send(dict(mac, aggregated_at_ms=mac["aggregated_at_ms"] - 1,
                      mac_tx_bytes_per_second=10000), "emane_stats")
            self.assertEqual(data_label.inner_text(), "3s avg 853.6 kb/s")
            sample["capture_timestamp"] += 2000
            sample["aggregated_at_ms"] += 1
            send(sample)
            self.assertEqual(data_label.inner_text(), "unavailable")
            self.assertEqual(page.evaluate("window.applicationPaths.map(path => path.length)"), [4, 1])
            sample["aggregated_at_ms"] += 1
            send(sample)
            self.assertEqual(page.evaluate("window.applicationPaths.map(path => path.length)"), [4, 1])
            for length in (2, 3):
                sample["capture_timestamp"] += 1000
                sample["aggregated_at_ms"] += 1
                send(sample)
                self.assertEqual(page.evaluate("window.applicationPaths.map(path => path.length)"),
                                 [4, length])
            self.assertEqual(data_label.inner_text(), "3s avg 880.0 kb/s")
            paths = page.evaluate("window.applicationPaths")
            step = paths[0][1][0] - paths[0][0][0]
            self.assertAlmostEqual(paths[1][0][0] - paths[0][-1][0], 2 * step)
            toggle.check()
            page.evaluate("""() => {
                const detail = document.querySelector('#detail');
                detail.style.display = 'block';
                detail.innerHTML = '<pre>' + 'diagnostics\\n'.repeat(300) + '</pre>';
            }""")
            metrics = page.evaluate("""() => ({
                graphBottom: document.querySelector('#graph').getBoundingClientRect().bottom,
                panelTop: document.querySelector('#traffic-panel').getBoundingClientRect().top,
                detailBottom: document.querySelector('#detail').getBoundingClientRect().bottom,
                detailScroll: document.querySelector('#detail').scrollHeight,
                detailHeight: document.querySelector('#detail').clientHeight
            })""")
            self.assertLessEqual(abs(metrics["graphBottom"] - metrics["panelTop"]), 1)
            self.assertLess(metrics["detailBottom"], metrics["panelTop"])
            self.assertGreater(metrics["detailScroll"], metrics["detailHeight"])
            sample["aggregated_at_ms"] += 1
            sample["stale"] = True
            send(sample)
            self.assertIn("unavailable", page.locator('[data-series="tx"]').inner_text())
            sample.pop("tx_bytes_per_second")
            sample["stale"] = False
            sample["aggregated_at_ms"] += 1
            send(sample)
            self.assertIn("DDS counters unavailable", panel.inner_text())
            self.assertEqual(data_label.inner_text(), "unavailable")
            sample.update(tx_bytes_per_second=10000,
                          infrastructure_tx_bytes_per_second=0)
            for _ in range(3):
                sample["capture_timestamp"] += 1000
                sample["aggregated_at_ms"] = sample["capture_timestamp"] + 1
                send(sample)
            self.assertEqual(data_label.inner_text(), "3s avg 80.0 kb/s")
            self.assertEqual(page.locator('[data-series="unknown_tx"]').count(), 0)
            sample.update(classification_complete=False, unclassified_tx_bytes_per_second=125)
            sample["aggregated_at_ms"] += 1
            send(sample)
            self.assertIn("Unclassified TX: 1.0 kb/s", panel.inner_text())
            sample.update(schema_version=3, classification_complete=True)
            sample["aggregated_at_ms"] += 1
            send(sample)
            self.assertIn("Updated traffic monitor required", panel.inner_text())
            self.assertEqual(errors, [])
            browser.close()

    def test_capture_time_rates_require_contiguous_coverage_and_weight_duration(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page()
            page.add_script_tag(path=str(STATIC / "traffic_rates.js"))
            result = page.evaluate("""() => {
                const history = new ACTTrafficRates.History();
                const base = Date.now() - 10000;
                function sample(end, interval = 1000, changes = {}) {
                    return {schema_version: 3, timestamp_basis: 'capture',
                        capture_timestamp: base + end, capture_window_start_ms: base + end - interval,
                        reported_at_ms: base + end + 2000, interval_ms: interval,
                        capture_timing_valid: true, capture_status: 'live', capture_restarts: 0,
                        capture_invalid_rows_interval: 0, late_capture_packets_interval: 0,
                        orphan_fragment_packets_interval: 0, incomplete_fragment_packets: 0,
                        ...changes};
                }
                // Keep the synthetic capture clock current throughout the replay.
                const originalNow = Date.now;
                Date.now = () => base + 3000;
                history.add(sample(2000, 2000), {tx: 100});
                const warming = history.rate('tx');
                history.add(sample(3000), {tx: 400});
                const weighted = history.rate('tx');
                history.add(sample(3000), {tx: 700});
                const corrected = history.rate('tx');
                const size = history.entries.length;
                history.add(sample(4000, 1000, {capture_gap: true}), {tx: 1e9});
                const gap = history.rate('tx');
                for (const end of [5000, 6000, 7000]) history.add(sample(end), {tx: 200});
                const recovered = history.rate('tx');
                history.add(sample(8000, 1000, {capture_restarts: 1}), {tx: 200});
                const restart = history.rate('tx');
                history.add(sample(9000, 1000, {capture_timing_valid: false}), {tx: 1e9});
                const late = history.rate('tx');
                const reason = history.problem;
                Date.now = originalNow;
                return {warming, weighted, corrected, size, gap, recovered, restart, late, reason};
            }""")
            self.assertEqual(result, dict(warming=None, weighted=200, corrected=300, size=2,
                                          gap=None, recovered=200, restart=None, late=None,
                                          reason="Late capture rows"))
            browser.close()

    def test_diagnostics_polling_respects_closed_detail_and_expires_failed_or_pending_refresh(self):
        document = (STATIC / "index.html").read_text()
        html = re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", document)
        graph_src = re.search(r'<script src="(mesh_graph\.js[^"]+)"', document).group(1)
        now = int(time.time() * 1000)
        router = "Platform_30/router"
        health = {
            "router": router, "role": "platform", "config_hash": "current",
            "state_revision": 5, "overall_state": "ROUTER_OK", "n_routes": 1,
            "routes": [{"route_name": "platform_debug_status", "state": "ROUTE_ENABLED",
                        "discovery_state": "DISCOVERY_READY", "samples_forwarded": 1}],
            "peers_seen": [], "team_partition": [],
        }
        mesh = {"observer_node": "Control_20", "observer_router": "control",
                "peers": [{"health": health, "presence": "PRESENCE_ALIVE", "last_seen_delta_ms": 0}]}
        diagnostics = {"rows": [{
            "router": router, "state": "live", "received_at": now,
            "data": dict(health, send_timestamp=now * 1000000, snapshot_seq=1),
        }]}
        fail_diagnostics = False
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def serve(route):
                url = route.request.url
                if "/mesh_graph.js" in url:
                    route.fulfill(content_type="text/javascript", path=str(STATIC / "mesh_graph.js"))
                elif "/api/" not in url:
                    route.fulfill(content_type="text/html", body=html)
                elif "router_diagnostics" in url and fail_diagnostics:
                    route.fulfill(status=503, body="unavailable")
                else:
                    payload = ([{"data": mesh}] if "mesh_status" in url else diagnostics
                               if "router_diagnostics" in url else {"rows": []}
                               if "link_stats" in url else {})
                    route.fulfill(content_type="application/json", body=json.dumps(payload))

            page.route("**/*", serve)
            page.goto("http://telemetry.test/")
            page.evaluate("""(now) => {
                window.clockNow = now;
                Date.now = () => window.clockNow;
                window.WebSocket = class { constructor() { window.meshSocket = this; } };
                window.nodeDrawn = [];
                const fillText = CanvasRenderingContext2D.prototype.fillText;
                CanvasRenderingContext2D.prototype.fillText = function(text, ...args) {
                    window.nodeDrawn.push(text);
                    return fillText.call(this, text, ...args);
                };
                const original = window.setInterval;
                window.setInterval = (fn, delay) => {
                    if (delay === 2000) { window.refreshDiagnostics = fn; return 0; }
                    return original(fn, delay);
                };
            }""", now)
            page.add_script_tag(path=str(STATIC / "vendor/vis-network.min.js"))
            page.add_script_tag(path=str(STATIC / "traffic_rates.js"))
            with page.expect_response("**/api/router_diagnostics"):
                page.add_script_tag(url=f"http://telemetry.test/{graph_src}")
            self.assertTrue(page.locator(f'script[src="http://telemetry.test/{graph_src}"]').count())
            page.wait_for_function("window.__network.body.data.nodes.get('Platform_30')")
            self.assertFalse(page.locator("#toggle-infrastructure-stats").is_checked())
            sample = dict(observer="Platform_30", domain_id=200, schema_version=3,
                          timestamp_basis="capture", interval_ms=1000, reported_at_ms=now,
                          capture_status="live", capture_timing_valid=True, capture_restarts=0,
                          capture_invalid_rows_interval=0, late_capture_packets_interval=0,
                          orphan_fragment_packets_interval=0, incomplete_fragment_packets=0,
                          tx_bytes=1000, rx_bytes=500)
            for index in range(3):
                sample.update(capture_timestamp=now - 4000 + index * 1000,
                              capture_window_start_ms=now - 5000 + index * 1000)
                page.evaluate("(sample) => window.meshSocket.onmessage({data: JSON.stringify({type: 'traffic_node_stats', data: sample})})",
                              sample)
            page.evaluate("window.__network.redraw()")
            page.wait_for_timeout(100)
            self.assertNotIn("DDS TX/RX", page.evaluate("window.nodeDrawn"))
            self.assertNotIn("8/4 kbps (3s)", page.evaluate("window.nodeDrawn"))
            page.locator("#toggle-infrastructure-stats").check()
            page.wait_for_function("window.nodeDrawn.includes('8/4 kbps (3s)')")
            self.assertFalse(page.evaluate("window.nodeDrawn.some(text => text.includes('MAC TX/RX'))"))
            page.evaluate("window.nodeDrawn = []")
            sample.update(capture_timestamp=now - 1000, capture_window_start_ms=now - 2000, capture_gap=True)
            page.evaluate("(sample) => window.meshSocket.onmessage({data: JSON.stringify({type: 'traffic_node_stats', data: sample})})",
                          sample)
            page.wait_for_function("window.nodeDrawn.includes('DDS capture incomplete')")
            self.assertNotIn("8/4 kbps (3s)", page.evaluate("window.nodeDrawn"))
            page.locator("#toggle-infrastructure-stats").uncheck()
            page.evaluate("window.nodeDrawn = []; window.__network.redraw()")
            page.wait_for_timeout(100)
            self.assertNotIn("DDS TX/RX", page.evaluate("window.nodeDrawn"))
            self.assertNotIn("DDS capture incomplete", page.evaluate("window.nodeDrawn"))

            def open_platform():
                page.evaluate("""() => {
                    window.__network.selectNodes(['Platform_30']);
                    window.__network.emit('selectNode', {nodes: ['Platform_30']});
                }""")

            section = page.locator('#detail [data-section-key$=":router-diagnostics"]')
            open_platform()
            page.wait_for_function(
                "document.querySelector('#detail').textContent.includes('Full router diagnostics')")
            self.assertEqual(section.count(), 1)
            page.locator("#detail .detail-close").click()
            self.assertFalse(page.locator("#detail").is_visible())
            with page.expect_response("**/api/router_diagnostics"):
                page.evaluate("window.refreshDiagnostics()")
            page.wait_for_timeout(100)
            self.assertFalse(page.locator("#detail").is_visible())
            self.assertEqual(page.evaluate("window.__network.getSelectedNodes()"), ["Platform_30"])

            open_platform()
            fail_diagnostics = True
            page.evaluate("window.refreshDiagnostics()")
            page.wait_for_function(
                "document.querySelector('#detail').textContent.includes('unavailable')")
            self.assertEqual(section.count(), 0)
            fail_diagnostics = False
            page.evaluate("window.refreshDiagnostics()")
            page.wait_for_function(
                "document.querySelector('#detail').textContent.includes('Full router diagnostics')")
            page.evaluate("""() => {
                const original = window.fetch;
                window.pendingDiagnostics = [];
                window.fetch = (...args) => String(args[0]).includes('/api/router_diagnostics')
                    ? new Promise(resolve => window.pendingDiagnostics.push(resolve))
                    : original(...args);
                window.clockNow += 6001;
                window.refreshDiagnostics();
            }""")
            self.assertIn("stale", page.locator("#detail").text_content())
            self.assertEqual(section.count(), 0)
            page.evaluate("""() => {
                window.refreshDiagnostics();
                window.pendingDiagnostics[1](new Response('unavailable', {status: 503}));
            }""")
            page.wait_for_function(
                "document.querySelector('#detail').textContent.includes('unavailable')")
            page.evaluate("""(snapshot) => {
                snapshot.rows[0].received_at = window.clockNow;
                snapshot.rows[0].data.send_timestamp = window.clockNow * 1000000;
                window.pendingDiagnostics[0](new Response(JSON.stringify(snapshot), {
                    headers: {'Content-Type': 'application/json'}
                }));
            }""", diagnostics)
            page.wait_for_timeout(100)
            self.assertIn("unavailable", page.locator("#detail").text_content())
            self.assertEqual(section.count(), 0)
            self.assertEqual(errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
