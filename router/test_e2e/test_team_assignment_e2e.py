#!/usr/bin/env python3
"""Standalone Playwright gate: assign and remove a team using the mesh context menu."""

if __package__:
    from .util.live_dashboard import click_node, get, run, wait_for
else:
    from util.live_dashboard import click_node, get, run, wait_for


def team_assignment(page, node):
    from playwright.sync_api import expect

    def team():
        return next((b for b in get(page, "/api/mission_inventory")["platforms"]
                     if b["platform"] == node and b["team_confirmed"]), None)

    original = wait_for(page, team)["squad"]
    target = "TEAM_B" if original == "TEAM_A" else "TEAM_A"
    labels = {"TEAM_A": "Alpha", "TEAM_B": "Bravo", "TEAM_C": "Reserve"}

    def change(value):
        page.keyboard.press("Escape")
        click_node(page, node, "right")
        menu = page.locator("#ctx-menu")
        if value:
            menu.get_by_text("Assign to team…", exact=True).click()
            page.locator("#team-input-field").select_option(label=labels[value])
            assert page.locator("#team-input-field").input_value() == value
            submit = page.locator("#team-input-ok")
        else:
            submit = menu.get_by_text("Remove from team", exact=True)
        with page.expect_response(lambda r: r.url.endswith("/api/team_assignment")
                                  and r.request.method == "POST") as posted:
            submit.click()
        assert posted.value.ok, posted.value.text()
        assert posted.value.request.post_data_json == {"platform_node": node, "team_name": value}
        wait_for(page, lambda: (team() or {}).get("squad") == value)
        page.wait_for_function("""([id, team]) => {
            const n = window.__network.body.data.nodes.get(id);
            return n.teamNames.length === Number(Boolean(team)) &&
                (!team || n.teamNames[0] === team) && n.color.background ===
                (team ? ActMissionStyle.teamColor(team) : ActMissionStyle.unassignedColor);
        }""", arg=[node, value])
        detail = page.locator("#detail")
        # Keep the inspector open across changes. Its close button hides the
        # DOM but leaves the vis node selected; clicking that same node again
        # need not emit a new selectNode event.
        if not detail.is_visible():
            click_node(page, node)
        expect(detail).to_be_visible()
        expect(detail.locator(".detail-title")).to_have_text(node)
        field = detail.locator('.detail-row > .k:text-is("team") + .v')
        expect(field).to_be_visible()
        expect(field).to_have_text(value or "(no team)", timeout=30000)

    try:
        change(target)
        change("")
    finally:
        if (team() or {}).get("squad") != original:
            change(original)


def main():
    run(team_assignment, "Team assignment and removal through the dashboard")


if __name__ == "__main__":
    main()
