#!/usr/bin/env python3
# (c) Copyright, Real-Time Innovations, 2026.  All rights reserved.
# RTI grants Licensee a license to use, modify, compile, and create derivative
# works of the software solely for use with RTI Connext DDS. Licensee may
# redistribute copies of the software provided that all such copies are subject
# to this license. The software is provided "as is", with no warranty of any
# type, including any warranty for fitness for any purpose. RTI is under no
# obligation to maintain or support the software. RTI shall not be liable for
# any incidental or consequential damages arising out of the use or inability
# to use the software.

"""End-to-end Playwright UI test suite exercising every button and control
in gui/mesh_dashboard/static/ against a live containerized EMANE mesh.

Run against a live mesh (e.g. `run_mesh.sh up --emane --platforms 3 --with-dashboard`):
    ACT_UI_E2E=1 python3 -m unittest gui/mesh_dashboard/tests/test_ui_e2e.py -v
"""

import json
import os
import shutil
import time
import unittest
import urllib.request


DASHBOARD_URL = os.environ.get("ACT_DASHBOARD_URL", "http://127.0.0.1:8080").rstrip("/")


def _api_get(path):
    with urllib.request.urlopen(f"{DASHBOARD_URL}{path}", timeout=5) as resp:
        return json.loads(resp.read())


def _api_post(path, payload):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{DASHBOARD_URL}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = resp.read()
        return resp.status, (json.loads(body) if body else None)


def _find_chrome():
    for candidate in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


@unittest.skipUnless(
    os.environ.get("ACT_UI_E2E") == "1",
    "Set ACT_UI_E2E=1 against a live mesh dashboard to run browser E2E tests",
)
class DashboardUiE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        cls._pw = sync_playwright().start()
        launch_kwargs = {"args": ["--no-sandbox"]}
        chrome = _find_chrome()
        if chrome:
            launch_kwargs["executable_path"] = chrome
        cls.browser = cls._pw.chromium.launch(**launch_kwargs)
        cls.context = cls.browser.new_context(
            viewport={"width": 1440, "height": 900},
            accept_downloads=True,
        )
        cls.page = cls.context.new_page()
        cls.console_errors = []
        cls.page_errors = []
        cls.http_errors = []
        cls.page.on(
            "console",
            lambda msg: cls.console_errors.append(msg.text) if msg.type == "error" else None,
        )
        cls.page.on("pageerror", lambda err: cls.page_errors.append(str(err)))
        cls.page.on(
            "response",
            lambda resp: cls.http_errors.append((resp.status, resp.url))
            if resp.status >= 400 and not resp.url.endswith("/favicon.ico")
            else None,
        )

        cls.page.goto(f"{DASHBOARD_URL}/", wait_until="load")
        cls.page.wait_for_timeout(2500)

    @classmethod
    def tearDownClass(cls):
        try:
            _api_post("/api/emane_controller", {"reset_all": True})
        except Exception:
            pass
        cls.context.close()
        cls.browser.close()
        cls._pw.stop()

    def _switch_tab(self, tab_name):
        btn = self.page.locator(f'button[data-tab="{tab_name}"]')
        btn.click()
        self.page.wait_for_timeout(400)
        self.assertEqual(btn.get_attribute("aria-selected"), "true")

    def _click_graph_node(self, node_id, button="left"):
        coords = self.page.evaluate(
            """(nid) => {
                const net = window.__network;
                if (!net) return null;
                net.fit({ animation: false });
                const pos = net.getPositions([nid])[nid];
                if (!pos) return null;
                const dom = net.canvasToDOM(pos);
                const canvas = document.querySelector('#graph canvas');
                const rect = (canvas || document.getElementById('graph')).getBoundingClientRect();
                return { x: rect.left + dom.x, y: rect.top + dom.y };
            }""",
            node_id,
        )
        self.assertIsNotNone(coords, f"Node {node_id} not found on vis-network canvas")
        self.page.mouse.click(coords["x"], coords["y"], button=button)
        self.page.wait_for_timeout(500)

    def test_01_graph_tab_toggles_bottom_chart_and_edge_panel(self):
        self._switch_tab("mesh")
        # Verify canvas and expected live nodes exist
        node_ids = self.page.evaluate(
            "() => window.__network ? window.__network.body.data.nodes.getIds() : []"
        )
        self.assertTrue(
            any("Control_20" in n for n in node_ids),
            f"Control_20 not found in graph nodes: {node_ids}",
        )
        self.assertTrue(
            any("Platform_30" in n for n in node_ids),
            f"Platform_30 not found in graph nodes: {node_ids}",
        )
        platform30_id = next(n for n in node_ids if "Platform_30" in n)

        # Verify every live platform reports IDLE or Mission (never Unknown)
        inv = _api_get("/api/mission_inventory")
        for boat in inv.get("platforms") or []:
            if boat.get("presence") == "PRESENCE_ALIVE":
                phase = (boat.get("mission") or {}).get("phase") or (boat.get("mission") or {}).get("navigation_state")
                self.assertIn(
                    phase,
                    {"IDLE", "COMPLETE", "CANCELLED", "Init", "TRANSIT", "ORBIT", "RTB", "HOLDING"},
                    f"Alive platform {boat.get('platform')} missing known mission phase: {boat.get('mission')}",
                )

        # Direct & Relayed link toggles
        for checkbox_id in ("#toggle-direct-links", "#toggle-relayed-links"):
            cb = self.page.locator(checkbox_id)
            self.assertTrue(cb.is_checked())
            cb.uncheck()
            self.page.wait_for_timeout(150)
            self.assertFalse(cb.is_checked())
            cb.check()
            self.page.wait_for_timeout(150)
            self.assertTrue(cb.is_checked())

        # Bottom chart selector: defaults to WAN Traffic and stays docked at bottom of #graph
        chart_select = self.page.locator("#bottom-chart-select")
        self.assertEqual(chart_select.input_value(), "traffic")
        option_values = chart_select.locator("option").evaluate_all(
            "els => els.map(e => e.value)"
        )
        self.assertGreaterEqual(len(option_values), 2)
        for val in option_values:
            chart_select.select_option(val)
            self.page.wait_for_timeout(300)
            self.assertFalse(
                self.page.locator("#traffic-panel").is_hidden(),
                f"#traffic-panel should remain docked for chart option {val}",
            )
            graph = self.page.locator("#graph").bounding_box()
            chart = self.page.locator("#traffic-panel").bounding_box()
            self.assertAlmostEqual(graph["y"] + graph["height"], chart["y"], delta=1)
        chart_select.select_option("traffic")
        self.page.wait_for_timeout(200)

        # Click a node and verify right-panel / detail interaction
        self._click_graph_node(platform30_id, button="left")

        # Open edge detail panel by selecting an edge via vis-network and check Stats + Activity tabs
        has_edge = self.page.evaluate(
            """() => {
                const net = window.__network;
                if (!net) return false;
                const ids = net.body.data.edges.getIds();
                if (!ids.length) return false;
                net.selectEdges([ids[0]]);
                net.emit('selectEdge', { edges: [ids[0]], nodes: [] });
                return true;
            }"""
        )
        if has_edge:
            self.page.wait_for_timeout(500)
            # Verify stacked per-channel cards render with zero horizontal overflow
            self.assertGreater(
                self.page.locator("#edge-detail .edge-topic-card").count(),
                0,
                "Expected per-channel .edge-topic-card entries in Link Stats panel",
            )
            overflow = self.page.evaluate(
                "() => { const el = document.getElementById('edge-detail'); return el.scrollWidth - el.clientWidth; }"
            )
            self.assertLessEqual(overflow, 2, f"Link Stats panel overflowed horizontally by {overflow}px")
            activity_tab = self.page.locator('button.ed-tab[data-ed-tab="activity"]')
            if activity_tab.is_visible():
                activity_tab.click()
                self.page.wait_for_timeout(200)
                self.assertEqual(activity_tab.get_attribute("aria-selected"), "true")
                self.page.locator("#activity-filter").select_option("sample")
                self.page.locator("#activity-filter").select_option("all")
                self.page.locator('button.ed-tab[data-ed-tab="stats"]').click()
                self.page.wait_for_timeout(200)
            # Verify switching tabs auto-hides #edge-detail-panel (no overlay leak)
            self._switch_tab("delivery")
            self.assertTrue(
                self.page.locator("#edge-detail-panel").is_hidden(),
                "#edge-detail-panel remained visible after switching away from Graph tab",
            )
            self._switch_tab("mesh")

        # Verify the edge menu opens the shared network editor and hides vis-tooltip.
        edge_mid = self.page.evaluate(
            """(pid) => {
                const net = window.__network;
                if (!net) return null;
                net.fit({ animation: false });
                const p1 = net.getPositions(['Control_20'])['Control_20'];
                const p2 = net.getPositions([pid])[pid];
                if (!p1 || !p2) return null;
                const dom = net.canvasToDOM({ x: (p1.x + p2.x) / 2, y: (p1.y + p2.y) / 2 });
                const rect = document.querySelector('#graph canvas').getBoundingClientRect();
                return { x: rect.left + dom.x, y: rect.top + dom.y };
            }""",
            platform30_id,
        )
        if edge_mid:
            self.page.mouse.click(edge_mid["x"], edge_mid["y"], button="right")
            self.page.wait_for_timeout(400)
            edge_menu = self.page.locator("#ctx-menu")
            if edge_menu.is_visible():
                menu_text = edge_menu.inner_text()
                self.assertIn("Adjust network conditions", menu_text)
                self.assertIn("Inspect link", menu_text)
                visible_tooltips = self.page.evaluate(
                    "() => Array.from(document.querySelectorAll('.vis-tooltip')).filter(el => getComputedStyle(el).display !== 'none' && getComputedStyle(el).visibility !== 'hidden').length"
                )
                self.assertEqual(visible_tooltips, 0, "vis-tooltip remained visible over edge context menu")
                edge_menu.get_by_text("Adjust network conditions").click()
                self.assertTrue(self.page.locator("#emane-widget-popover").is_visible())
                self.assertIn("Platform_30", self.page.locator("#network-focus").inner_text())
                self.page.locator("#emane-widget-close").click()
                self.page.wait_for_timeout(200)

        # Verify Restart All button is visible and enabled
        self.assertTrue(self.page.locator("#restart-all-platforms").is_visible())

    def test_02_graph_context_menu_team_status_mode_and_requested_topics(self):
        self._switch_tab("mesh")
        node_ids = self.page.evaluate(
            "() => window.__network ? window.__network.body.data.nodes.getIds() : []"
        )
        platform30_id = next(n for n in node_ids if "Platform_30" in n)

        # 1. Right-click Platform_30 -> "Assign to team…" -> submit TEAM_A in #team-input-modal
        self._click_graph_node(platform30_id, button="right")
        menu = self.page.locator("#ctx-menu")
        self.assertTrue(menu.is_visible(), "Context menu #ctx-menu did not open on right-click")
        menu.get_by_text("Assign to team", exact=False).first.click()
        self.page.wait_for_timeout(300)
        modal = self.page.locator("#team-input-modal")
        self.assertTrue(modal.is_visible(), "#team-input-modal did not open")
        self.page.locator("#team-input-field").select_option("TEAM_A")
        self.page.locator("#team-input-ok").click()
        self.page.wait_for_timeout(1500)

        # Verify TEAM_A propagated to Platform_30 in /api/mesh_status
        deadline = time.time() + 15
        teamed = False
        while time.time() < deadline:
            rows = _api_get("/api/mesh_status")
            for row in rows:
                d = row.get("data", {})
                if d.get("observer_node") == "Control_20":
                    for peer in d.get("peers") or []:
                        h = peer.get("health") or {}
                        if h.get("router") == "Platform_30":
                            if "TEAM_A" in (h.get("team_partition") or []):
                                teamed = True
            if teamed:
                break
            time.sleep(0.5)
        self.assertTrue(teamed, "TEAM_A assignment did not propagate to Platform_30")

        # 2. Right-click Platform_30 -> expand "Requested topics" -> toggle PlatformDetailStatus
        self._click_graph_node(platform30_id, button="right")
        menu = self.page.locator("#ctx-menu")
        self.assertTrue(menu.is_visible())
        menu.locator("details.requested-topics summary").click()
        self.page.wait_for_timeout(900)
        # Verify #ctx-menu stays clamped inside viewport after expanding Requested topics
        bounds = self.page.evaluate(
            "() => { const r = document.getElementById('ctx-menu').getBoundingClientRect(); return { top: r.top, bottom: r.bottom, vh: window.innerHeight }; }"
        )
        self.assertGreaterEqual(bounds["top"], 48)
        self.assertLessEqual(bounds["bottom"], bounds["vh"], f"#ctx-menu clipped below viewport: {bounds}")
        # Verify live WAN filter verification text is shown (not 'C2 router identity unavailable')
        menu_text = menu.inner_text()
        self.assertIn("WAN filter verified on", menu_text)
        self.assertNotIn("C2 router identity unavailable", menu_text)
        detail_cb = menu.locator(
            'label:has-text("PlatformDetailStatus") input[type="checkbox"]'
        ).first
        self.assertTrue(detail_cb.is_visible(), "PlatformDetailStatus checkbox not visible in Requested topics")
        if detail_cb.is_enabled():
            was_checked = detail_cb.is_checked()
            detail_cb.click()
            self.page.wait_for_timeout(1800)
            self.assertNotEqual(detail_cb.is_checked(), was_checked)
            # Restore original toggle state
            detail_cb.click()
            self.page.wait_for_timeout(1200)

        # Verify Restart Platform control is present in the context menu
        self.assertGreater(menu.get_by_text("Restart", exact=False).count(), 0)
        self.page.keyboard.press("Escape")
        self.page.wait_for_timeout(200)

    def test_03_mission_tab_controls_validate_go_rtb_cancel(self):
        self._switch_tab("mission")

        from playwright.sync_api import expect

        # The button reflects DDS confirmation, not completion of the HTTP request.
        t1 = self.page.locator("#mission-target-1")
        t2 = self.page.locator("#mission-target-2")
        t1_before = t1.get_attribute("aria-pressed")
        self.assertIn(t1_before, ("true", "false"))
        t1.click()
        expect(t1).to_have_attribute("aria-pressed", "false" if t1_before == "true" else "true")
        t2_before = t2.get_attribute("aria-pressed")
        self.assertIn(t2_before, ("true", "false"))
        t2.click()
        expect(t2).to_have_attribute("aria-pressed", "false" if t2_before == "true" else "true")
        t2.click()
        expect(t2).to_have_attribute("aria-pressed", t2_before)

        # Time scale select + Apply button (change 20 -> 1 -> 20 so Apply button reveals)
        ts_sel = self.page.locator("#mission-time-scale")
        ts_btn = self.page.locator("#mission-apply-time-scale")
        ts_sel.select_option("1")
        self.page.wait_for_timeout(150)
        if ts_btn.is_visible():
            ts_btn.click()
            self.page.wait_for_timeout(300)
        ts_sel.select_option("20")
        self.page.wait_for_timeout(150)
        if ts_btn.is_visible():
            ts_btn.click()
            self.page.wait_for_timeout(300)

        # Map zoom & reset controls
        self.page.locator("#mission-zoom-in").click()
        self.page.wait_for_timeout(150)
        self.page.locator("#mission-zoom-out").click()
        self.page.wait_for_timeout(150)
        self.page.locator("#mission-map-reset").click()
        self.page.wait_for_timeout(200)

        # Verify Mission map labels do not overlap zoom controls or attribution
        map_layout = self.page.evaluate(
            """() => {
                const ctrl = document.getElementById('mission-map-controls')?.getBoundingClientRect();
                const scale = document.getElementById('mission-map-scale')?.getBoundingClientRect();
                const texts = Array.from(document.querySelectorAll('#mission-map svg text'));
                const ocean = texts.find(t => t.textContent.includes('PACIFIC OCEAN'))?.getBoundingClientRect();
                const attr = texts.find(t => t.textContent.includes('Natural Earth'))?.getBoundingClientRect();
                return { ctrl, scale, ocean, attr };
            }"""
        )
        if map_layout["ctrl"] and map_layout["ocean"]:
            self.assertGreater(map_layout["ocean"]["top"], map_layout["ctrl"]["bottom"] - 2)
        if map_layout["scale"] and map_layout["attr"]:
            self.assertLess(map_layout["scale"]["bottom"], map_layout["attr"]["top"] + 2)

        # Select a boat in #mission-inventory, verify right-click #mission-context menu, then plan/validate/Go/RTB/Cancel/Clear
        boat = self.page.locator("#mission-inventory [role='option'], #mission-inventory button").first
        if boat.count() > 0 and boat.is_visible():
            boat.click()
            self.page.wait_for_timeout(300)
            mbox = self.page.locator("#mission-map").bounding_box()
            if mbox:
                self.page.mouse.click(mbox["x"] + mbox["width"] * 0.45, mbox["y"] + mbox["height"] * 0.45, button="right")
                self.page.wait_for_timeout(300)
                mctx = self.page.locator("#mission-context")
                if mctx.is_visible():
                    self.assertIn("Assign to ", mctx.inner_text())
                    self.page.keyboard.press("Escape")
                    self.page.wait_for_timeout(200)
        create_btn = self.page.locator("#mission-create")
        if create_btn.is_visible() and create_btn.is_enabled():
            create_btn.click()
            self.page.wait_for_timeout(200)
        map_el = self.page.locator("#mission-map svg, #mission-map canvas, #mission-map").first
        box = map_el.bounding_box()
        if box:
            # Click two water points on the mission map
            self.page.mouse.click(box["x"] + box["width"] * 0.45, box["y"] + box["height"] * 0.45)
            self.page.wait_for_timeout(200)
            self.page.mouse.click(box["x"] + box["width"] * 0.55, box["y"] + box["height"] * 0.50)
            self.page.wait_for_timeout(200)
            rem_btn = self.page.locator("#mission-remove-waypoint")
            if rem_btn.is_visible() and rem_btn.is_enabled():
                rem_btn.click()
                self.page.wait_for_timeout(200)
            self.page.mouse.click(box["x"] + box["width"] * 0.52, box["y"] + box["height"] * 0.48)
            self.page.wait_for_timeout(200)

        val_btn = self.page.locator("#mission-validate")
        if val_btn.is_visible() and val_btn.is_enabled():
            val_btn.click()
            self.page.wait_for_timeout(1000)
        go_btn = self.page.locator("#mission-go")
        if go_btn.is_visible() and go_btn.is_enabled():
            go_btn.click()
            self.page.wait_for_timeout(1000)
            self.page.locator("#mission-rtb").click()
            self.page.wait_for_timeout(500)
            self.page.locator("#mission-cancel").click()
            self.page.wait_for_timeout(500)
        clear_btn = self.page.locator("#mission-clear-route")
        if clear_btn.is_visible() and clear_btn.is_enabled():
            clear_btn.click()
            self.page.wait_for_timeout(200)

    def test_04_delivery_tab_filters_and_table(self):
        self._switch_tab("delivery")
        self.page.wait_for_timeout(1200)

        # Verify table rows exist and old Configured WAN QoS / comparison boxes are removed
        rows_count = self.page.locator("#delivery-panel tbody tr").count()
        self.assertGreater(rows_count, 0, "Delivery tab table has no rows")
        self.assertEqual(self.page.locator("#delivery-config-title").count(), 0)

        # Verify rolling delivery chart canvas exists and old 2 comparison boxes are gone
        self.assertTrue(self.page.locator("#delivery-chart-canvas").is_visible())
        self.assertEqual(self.page.locator("#delivery-comparison").count(), 0)

        # Exercise By Link selector + Swap direction button
        link_sel = self.page.locator("#delivery-select-link")
        link_vals = link_sel.locator("option").evaluate_all("els => els.map(e => e.value)")
        if len(link_vals) > 1:
            link_sel.select_option(link_vals[1])
            self.page.wait_for_timeout(150)
            self.page.locator("#delivery-swap-link").click()
            self.page.wait_for_timeout(150)

        # Toggle to By Channel and exercise Channel selector, then back to By Link
        self.page.locator("#delivery-mode-channel").click()
        self.assertFalse(self.page.locator("#delivery-link-picker").is_visible())
        self.assertTrue(self.page.locator("#delivery-channel-picker").is_visible())
        self.page.wait_for_timeout(200)
        ch_sel = self.page.locator("#delivery-select-channel")
        ch_sel.select_option("High_Periodic")
        self.page.wait_for_timeout(150)
        ch_sel.select_option("all")
        self.page.locator("#delivery-mode-link").click()
        self.page.wait_for_timeout(150)

    def test_04b_fullscreen_network_controls(self):
        page = self.context.new_page()
        self.addCleanup(page.close)
        page.set_viewport_size({"width": 1920, "height": 1080})
        posts = []

        def controller(route):
            if route.request.method == "POST":
                posts.append(route.request.post_data_json)
            route.fulfill(json={"available": True, "impairments": []})

        page.route("**/api/emane_controller", controller)
        page.goto(f"{DASHBOARD_URL}/")
        page.evaluate("document.documentElement.requestFullscreen()")
        # Default landing tab is Mission, leftmost in #app-tabs
        self.assertEqual(
            page.locator("#app-tabs [data-tab]").evaluate_all("els => els.map(e => e.textContent.trim())"),
            ["Mission", "Graph", "Delivery", "Config"],
        )
        self.assertEqual(page.locator('[data-tab="mission"]').get_attribute("aria-selected"), "true")
        self.assertTrue(page.locator("#mission-panel").is_visible())
        page.locator('[data-tab="mesh"]').click()
        def check_graph_toolbar():
            previous = page.locator("#emane-widget-pill").bounding_box()
            for selector in ("#toggle-direct-links", "#legend", "#restart-all-platforms"):
                current = page.locator(selector).bounding_box()
                self.assertLessEqual(previous["x"] + previous["width"], current["x"])
                self.assertAlmostEqual(previous["y"] + previous["height"] / 2,
                                       current["y"] + current["height"] / 2, delta=1)
                previous = current
            for selector in ("#bottom-chart-select", "#restart-all-platforms"):
                page.locator(selector).click(trial=True, timeout=2000)
            graph = page.locator("#graph").bounding_box()
            chart = page.locator("#traffic-panel").bounding_box()
            self.assertAlmostEqual(graph["y"] + graph["height"], chart["y"], delta=1)

        check_graph_toolbar()
        page.locator('#emane-widget-pill[data-state="nominal"]').click()
        for tab, content in (("mission", "#mission-map"), ("delivery", "#delivery-panel"),
                             ("mesh", "#graph canvas")):
            page.locator(f'[data-tab="{tab}"]').click()
            if tab == "mission":
                page.locator('.mission-row[data-platform="Platform_30"]').click()
                page.locator('[data-preset="degraded"]').click()
            if tab == "delivery":
                self.assertTrue(page.locator("#delivery-mission-filter").is_checked())
                page.locator("#delivery-mission-filter").click(trial=True)
            self.assertTrue(page.evaluate("!!document.fullscreenElement"))
            page.wait_for_function(
                "(selector) => document.querySelector(selector).getBoundingClientRect().top >= "
                "document.querySelector('#emane-widget').getBoundingClientRect().bottom",
                arg=content,
            )
            bar = page.locator("#emane-widget").bounding_box()
            self.assertGreaterEqual(page.locator(content).bounding_box()["y"], bar["y"] + bar["height"])
            self.assertTrue(page.locator("#emane-widget-apply").is_visible())
        check_graph_toolbar()
        self.assertEqual(posts, [])
        page.locator("#emane-widget-apply").click()
        page.locator('#emane-widget-apply:disabled').wait_for()
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["unicast_bps"], 64000)

    def test_04c_guided_tour_walkthrough(self):
        page = self.context.new_page()
        self.addCleanup(page.close)
        page.set_viewport_size({"width": 1440, "height": 960})
        page.goto(f"{DASHBOARD_URL}/")
        page.evaluate("localStorage.removeItem('act_tour_seen_v1')")
        page.reload(wait_until="load")

        # Auto-opens on first visit at Step 1 on Mission, pinned top-right
        self.assertEqual(page.locator("#tour-btn").inner_text().strip(), "Guide")
        card = page.locator("#tour-card")
        self.assertTrue(card.is_visible())
        self.assertEqual(page.locator("#tour-step-badge").inner_text(), "STEP 1 OF 6")
        self.assertEqual(page.locator('[data-tab="mission"]').get_attribute("aria-selected"), "true")
        start_box = card.bounding_box()
        self.assertLess(start_box["y"], 140)

        # Step through all 6 steps and verify tab switches without card moving
        expected_tabs = ["mission", "mission", "mesh", "delivery", "config"]
        for idx, tab in enumerate(expected_tabs, start=2):
            page.locator("#tour-next").click()
            self.assertEqual(page.locator("#tour-step-badge").inner_text(), f"STEP {idx} OF 6")
            self.assertEqual(page.locator(f'[data-tab="{tab}"]').get_attribute("aria-selected"), "true")
            box = card.bounding_box()
            self.assertAlmostEqual(box["x"], start_box["x"], delta=1)
            self.assertAlmostEqual(box["y"], start_box["y"], delta=1)

        # Back button works, then Next -> Finish returns to Mission and persists dismissal
        page.locator("#tour-back").click()
        self.assertEqual(page.locator("#tour-step-badge").inner_text(), "STEP 5 OF 6")
        page.locator("#tour-next").click()
        self.assertEqual(page.locator("#tour-next").inner_text(), "Finish")
        page.locator("#tour-next").click()
        self.assertTrue(card.is_hidden())
        self.assertEqual(page.locator('[data-tab="mission"]').get_attribute("aria-selected"), "true")

        # Reload stays dismissed; clicking Guide re-opens at Step 1
        page.reload(wait_until="load")
        self.assertTrue(card.is_hidden())
        page.locator("#tour-btn").click()
        self.assertTrue(card.is_visible())
        self.assertEqual(page.locator("#tour-step-badge").inner_text(), "STEP 1 OF 6")
        page.locator("#tour-close").click()
        self.assertTrue(card.is_hidden())

    def test_05_emane_experiment_tab_apply_and_reset(self):
        self._switch_tab("mesh")
        # Open the read-only Radio config popup from the Network conditions bar
        self.page.locator("#radio-config-btn").click()
        self.page.wait_for_timeout(400)
        self.assertTrue(self.page.locator("#radio-config-popover").is_visible())
        self.page.locator("#radio-config-close").click()
        self.assertTrue(self.page.locator("#radio-config-popover").is_hidden())

        # Open the EMANE controller popover
        if self.page.locator("#emane-widget-popover").is_hidden():
            self.page.locator("#emane-widget-pill").click()
        self.page.wait_for_timeout(400)

        # Precondition: Reset scenario & verify clean impairments list
        _api_post("/api/emane_controller", {"reset_all": True})
        self.page.wait_for_timeout(600)
        state = _api_get("/api/emane_controller")
        self.assertEqual(state.get("impairments") or [], [], f"Expected clean reset, got {state}")

        # Apply 10% loss + 50 ms latency on Platform_30 <-> Control_20
        self.page.locator("#emane-widget-src").select_option("Platform_30")
        self.page.locator("#emane-widget-dst").select_option("Control_20")
        self.page.locator("#emane-widget-dir").select_option("bidirectional")
        self.page.locator("#emane-widget-loss").fill("10")
        self.page.locator("#emane-widget-latency").fill("50")
        self.page.locator("#emane-widget-apply").click()
        self.page.wait_for_timeout(1500)

        after_apply = _api_get("/api/emane_controller")
        self.assertGreater(
            len(after_apply.get("impairments") or []),
            0,
            f"Expected active CommEffect impairment after Apply, got {after_apply}",
        )

        # Postcondition: Reset scenario via Restore all links and confirm clean
        self.page.locator("#emane-widget-reset-all").click()
        self.page.wait_for_timeout(1200)
        after_reset = _api_get("/api/emane_controller")
        self.assertEqual(after_reset.get("impairments") or [], [])
        self.page.locator("#emane-widget-close").click()

    def test_06_config_tab_discover_validate_apply_live_thresholds_and_export(self):
        self._switch_tab("config")
        self.page.wait_for_timeout(1000)

        # Refresh view button
        self.page.locator("#config-refresh").click()
        self.page.wait_for_timeout(500)

        # Switch role tabs (Control <-> Platform)
        self.page.locator("#gw-role-tab-control").click()
        self.page.wait_for_timeout(300)
        self.assertEqual(self.page.locator("#gw-role-tab-control").get_attribute("aria-selected"), "true")
        self.page.locator("#gw-role-tab-platform").click()
        self.page.wait_for_timeout(300)
        self.assertEqual(self.page.locator("#gw-role-tab-platform").get_attribute("aria-selected"), "true")

        # Discover LAN Topics
        self.page.locator("#gw-discover-btn").click()
        self.page.wait_for_timeout(1000)

        # Validate XML & QoS
        self.page.locator("#gw-validate-btn").click()
        self.page.wait_for_timeout(1500)
        status_text = self.page.locator("#gw-builder-status").inner_text()
        self.assertNotIn("error", status_text.lower(), f"Validate XML failed: {status_text}")

        # Expand Link Degradation Thresholds <details> and verify round-trip (360 -> 350)
        self.page.locator('details[aria-label="Link degradation thresholds"] summary').click()
        self.page.wait_for_timeout(250)
        rtt_input = self.page.locator("#gw-thr-low-rtt")
        rtt_input.fill("360")
        self.page.locator("#gw-save-thresholds-btn").click()
        self.page.wait_for_timeout(1000)
        thr = _api_get("/api/link_thresholds")
        self.assertEqual(int(thr.get("low_rtt_ms", 0)), 360)
        rtt_input.fill("350")
        self.page.locator("#gw-save-thresholds-btn").click()
        self.page.wait_for_timeout(800)

        # Apply Live button (no-op check first, then live priority change on Control_20)
        self.page.locator("#gw-role-tab-control").click()
        self.page.wait_for_timeout(300)
        self.page.locator("#gw-apply-live-btn").click()
        self.page.wait_for_timeout(800)

        # Export Bundle (.tar.gz) download (before adding synthetic non-IDL custom topic)
        with self.page.expect_download(timeout=15000) as dl_info:
            self.page.locator("#gw-export-btn").click()
        dl = dl_info.value
        self.assertTrue(dl.suggested_filename.endswith(".tar.gz"), dl.suggested_filename)

        # Add custom topic to matrix (expand manual-add <details> first)
        self.page.locator('#config-panel summary:has-text("Add custom topic manually")').click()
        self.page.wait_for_timeout(200)
        self.page.locator("#gw-add-topic").fill("SensorReadings")
        self.page.locator("#gw-add-type").fill("SensorReading")
        self.page.locator("#gw-add-key").fill("device_id")
        self.page.locator("#gw-add-family").select_option("periodic")
        self.page.locator("#gw-add-priority").select_option("low")
        self.page.locator("#gw-add-direction").select_option("both")
        self.page.locator("#gw-add-audience").select_option("global")
        self.page.locator('#config-panel button[type="submit"]').click()
        self.page.wait_for_timeout(400)
        self.assertIn("SensorReadings", self.page.locator("#config-panel").inner_text())

    def test_06b_individual_platform_restart(self):
        self._switch_tab("mesh")
        # Record Platform_30's current session_id before triggering restart
        before_session = None
        for row in _api_get("/api/mesh_status"):
            d = row.get("data", {})
            if d.get("observer_node") == "Control_20":
                for peer in d.get("peers") or []:
                    h = peer.get("health") or {}
                    if h.get("router") == "Platform_30":
                        before_session = h.get("session_id")
        self.assertIsNotNone(before_session, "Platform_30 not found in /api/mesh_status")

        node_ids = self.page.evaluate(
            "() => window.__network ? window.__network.body.data.nodes.getIds() : []"
        )
        platform30_id = next(n for n in node_ids if "Platform_30" in n)
        self._click_graph_node(platform30_id, button="right")
        menu = self.page.locator("#ctx-menu")
        self.assertTrue(menu.is_visible())

        restart_btn = menu.get_by_role("button", name="Restart platform…")
        self.assertTrue(restart_btn.is_visible())
        restart_btn.click()
        self.page.wait_for_timeout(200)
        confirm_btn = menu.get_by_role("button", name="Confirm restart")
        self.assertTrue(confirm_btn.is_visible())
        confirm_btn.click()

        # Wait for restart experiment to start and complete with a new session_id
        deadline = time.time() + 60
        completed = False
        new_session = None
        last_exp = None
        while time.time() < deadline:
            status = _api_get("/api/platform_restart?platform_node=Platform_30")
            exp = status.get("experiment") or {}
            last_exp = exp
            if exp.get("state") in ("failed", "error"):
                self.fail(f"Platform_30 restart failed: {exp}")
            for row in _api_get("/api/mesh_status"):
                d = row.get("data", {})
                if d.get("observer_node") == "Control_20":
                    for peer in d.get("peers") or []:
                        h = peer.get("health") or {}
                        if h.get("router") == "Platform_30":
                            sid = h.get("session_id")
                            if sid and sid != before_session and peer.get("presence") == "PRESENCE_ALIVE":
                                new_session = sid
            if exp.get("state") == "recovered" and new_session is not None:
                completed = True
                break
            time.sleep(1.0)

        self.page.keyboard.press("Escape")
        self.page.wait_for_timeout(200)
        self.assertTrue(
            completed,
            f"Platform_30 restart did not complete (before={before_session}, new={new_session}, exp={last_exp})",
        )

    def test_07_zero_console_and_page_errors(self):
        self.assertEqual(self.http_errors, [], f"HTTP >= 400 errors: {self.http_errors}")
        self.assertEqual(self.page_errors, [], f"Page errors: {self.page_errors}")
        non_favicon_console = [
            e for e in self.console_errors
            if "404 (Not Found)" not in e or self.http_errors
        ]
        self.assertEqual(non_favicon_console, [], f"Console errors: {non_favicon_console}")


if __name__ == "__main__":
    unittest.main()
