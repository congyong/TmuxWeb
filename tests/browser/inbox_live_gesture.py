"""A real press survives a sibling update but cannot activate a replaced request."""
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def request(pane, number):
    return {"id": number, "pane_id": pane, "pane_alive": True, "read_at": 1,
            "requests": [{"request_id": "request", "revision": "R1", "title": f"请求 {number}"}]}


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            assets = {}
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                touch = width == 390
                page = browser.new_page(viewport={"width": width, "height": 844},
                                        has_touch=touch, reduced_motion="reduce", service_workers="block")
                page.set_default_timeout(6000)
                errors, writes = [], []
                page.on("pageerror", lambda error: errors.append(str(error)))
                panes = [dict(fixture.tmux.panes[0], id=ident, title=ident, number=n)
                         for n, ident in enumerate(("%4", "%5", "%6"), start=1)]
                items = [request("%5", 5), request("%6", 6)]
                def route(r):
                    path = urlsplit(r.request.url).path
                    if path == "/" or path.startswith("/assets/"):
                        if path not in assets:
                            res = client.get(path)
                            assets[path] = dict(body=res.content, status=res.status_code, content_type=res.headers["content-type"])
                        return r.fulfill(**assets[path])
                    if path == "/api/needs-you/inbox":
                        return r.fulfill(json={"items": items})
                    if path == "/api/hosts":
                        return r.fulfill(json={"hosts": [{"id": "localhost", "name": "主机", "panes": panes}]})
                    if r.request.method != "GET" and path.endswith(("/send", "/keys", "/input", "/answer")):
                        writes.append(path)
                    return r.fulfill(json={"items": [], "panes": [], "messages": [], "prefs": {}})
                page.route("**/*", route)
                page.route_web_socket("**/*", lambda _: None)
                page.goto("http://tmuxweb.test/?pane=%254")
                page.evaluate("""() => {
                    window.observedRequests = [];
                    const form = TmuxNativeForm.focusRequest.bind(TmuxNativeForm);
                    TmuxNativeForm.focusRequest = (pane, rev) => { observedRequests.push([pane,rev]); return form(pane,rev); };
                }""")
                cdp = page.context.new_cdp_session(page) if touch else None
                panel = page.locator("#inbox-drawer")
                row = panel.locator('#inbox-list [data-pane="%5"]')
                other = panel.locator('#inbox-list [data-pane="%6"]')
                def press():
                    box = row.locator(".inbox-title").bounding_box()
                    pos = dict(x=box["x"] + 6, y=box["y"] + box["height"] / 2)
                    if touch:
                        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [pos]})
                    else:
                        page.mouse.move(**pos)
                        page.mouse.down()
                def release():
                    if touch:
                        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
                    else:
                        page.mouse.up()
                page.evaluate("TmuxNeedsYouInbox.open()")
                expect(row).to_be_visible()
                press()
                items[1]["requests"][0]["title"] = "同屏另一条更新"
                page.evaluate("TmuxNeedsYouInbox.noticeChanged()")
                expect(other).to_contain_text("同屏另一条更新")
                release()
                expect(panel).to_be_hidden()
                assert page.evaluate("observedRequests") == [["%5", "R1"]]
                page.evaluate("TmuxNeedsYouInbox.open()")
                expect(row).to_be_visible()
                row.focus()
                press()
                items[0]["requests"][0].update(revision="R2", title="新的待答")
                page.evaluate("TmuxNeedsYouInbox.noticeChanged()")
                expect(row).to_contain_text("新的待答")
                release()
                expect(panel).to_be_visible()
                expect(panel.locator('[data-inbox-tab="pending"]')).to_be_focused()
                assert page.evaluate("observedRequests") == [["%5", "R1"]]
                row.focus()
                row.press("Enter")
                expect(panel).to_be_hidden()
                assert page.evaluate("observedRequests") == [["%5", "R1"], ["%5", "R2"]]
                assert not errors and not writes and not fixture.tmux.keys, (errors, writes)
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
