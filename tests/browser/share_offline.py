"""A share page on a poor connection: scripts come from the saved copy, and the page still opens offline."""
from pathlib import Path
import sys

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.browser.bot_share import WIDTHS, serve
from tests.test_share_console import ShareConsoleTests


def visit(browser, fixture, origin, width):
    slug = "slow-%d" % width
    url = origin + fixture.share(slug, allow_input=True)
    context = browser.new_context(viewport={"width": width, "height": 800})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    asked = []
    context.on("request", lambda request: asked.append(request))

    page.goto(url)
    expect(page.locator("#transcript-messages")).to_contain_text("第一条回答")
    # The pane list came with the page and the owner-only reads were answered in place.
    paths = [request.url.split(origin, 1)[-1].split("?")[0] for request in asked]
    assert not any(path.endswith(("/c/api/prefs", "/c/api/plugins", "/c/api/workspace/tabs", "/c/api/home")) for path in paths), paths
    assert paths.count("/share/%s/c/api/hosts" % slug) == 0, paths
    page.wait_for_function("navigator.serviceWorker.controller !== null")
    page.wait_for_function("""async () => {
        const cache = await caches.open('tmux-chat-shell-v3');
        const keys = (await cache.keys()).map(request => new URL(request.url));
        return keys.some(url => url.pathname === '/assets/console-app.js') && keys.some(url => url.pathname === location.pathname);
    }""")

    # A second visit takes its scripts and styles from the saved copy: none of them reaches the network.
    asked.clear()
    page.reload()
    expect(page.locator("#transcript-messages")).to_contain_text("第一条回答")
    assets = [request for request in asked if "/assets/" in request.url and "v=" in request.url]
    assert assets, "the page should still ask for its scripts"
    served = page.evaluate("""() => performance.getEntriesByType('resource')
        .filter(entry => entry.name.includes('/assets/') && entry.name.includes('v='))
        .map(entry => [entry.name, entry.transferSize])""")
    assert served and all(size == 0 for _name, size in served), served

    # With the connection gone the page still opens, shows what it saved, and says so.
    context.set_offline(True)
    page.reload()
    expect(page.locator("#transcript-messages")).to_contain_text("第一条回答")
    expect(page.locator("#share-link-state")).to_contain_text("已离线")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    context.set_offline(False)
    expect(page.locator("#share-link-state")).to_be_hidden()

    # Once the owner ends the share, the saved page goes too.
    share_id = next(item["id"] for item in fixture.owner.get("/api/shares").json()["shares"] if item["slug"] == slug)
    fixture.owner.post(f"/api/shares/{share_id}/stop").raise_for_status()
    page.goto(url)
    expect(page.get_by_role("heading", name="这个分享已经结束")).to_be_visible()
    context.set_offline(True)
    try:
        page.reload()
    except Exception:
        pass                                    # no saved page is left to open
    assert page.locator("#transcript-messages").count() == 0
    assert not errors, errors
    context.close()


def main():
    fixture = ShareConsoleTests()
    fixture.setUp()
    messages = [{"id": "u1", "role": "user", "text": "问题"}, {"id": "a1", "role": "assistant", "text": "第一条回答"}]
    fixture.backend.transcript = lambda pane_id, limit=300, refresh=False, pane=None: {
        "session_id": "session-1", "provider": "codex", "mtime": 1, "messages": messages[-limit:]}
    server, origin = serve(fixture.owner.app)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width in WIDTHS:
                visit(browser, fixture, origin, width)
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        server.should_exit = True
        fixture.doCleanups()


if __name__ == "__main__":
    main()
