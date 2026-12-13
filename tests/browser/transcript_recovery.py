"""Keep readable conversation history during failures, pause background work, and retry."""
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            assets = {}
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width": width, "height": 844},
                                        has_touch=width == 390, reduced_motion="reduce", service_workers="block")
                writes, errors, reads = [], [], []
                page.on("pageerror", lambda e: errors.append(str(e)))
                mode = "ok"
                pane = dict(fixture.tmux.panes[0], provider="codex", number=4)
                rows = [{"id": str(i), "role": "assistant", "text": f"缓存记录 {i}"} for i in range(500)]
                def route(r):
                    path = urlsplit(r.request.url).path
                    if path == "/" or path.startswith("/assets/"):
                        if path not in assets:
                            res = client.get(path)
                            assets[path] = dict(body=res.content, status=res.status_code, content_type=res.headers["content-type"])
                        return r.fulfill(**assets[path])
                    if path == "/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"测试","panes":[pane,dict(pane,id="%5",number=5)]}]})
                    if path.endswith("/transcript"):
                        reads.append(mode)
                        if mode == "503":
                            return r.fulfill(status=503,json={"detail":"节点读取超时 15.0s"})
                        if mode == "unavailable":
                            return r.fulfill(json={"messages":[], "error":"节点尚未返回记录"})
                        return r.fulfill(json={"provider":"codex","session_id":"s","signature":"v1","messages":rows})
                    if r.request.method != "GET" and path.endswith(("/input", "/keys", "/send", "/answer")):
                        writes.append(path)
                    return r.fulfill(json={"panes":[],"items":[],"messages":[],"prefs":{}})
                page.route("**/*",route)
                page.route_web_socket("**/*",lambda _:None)
                page.goto("http://tmuxweb.test/?pane=%254")
                messages = page.locator("#transcript-messages .chat-message")
                expect(messages).to_have_count(500)
                composer = page.locator("#input")
                composer.fill("未发出的草稿")
                composer.evaluate("el=>el.blur()")  # phone toolbar returns when the soft keyboard closes
                expect(messages).to_have_count(500)
                page.wait_for_function("!document.querySelector('#load-card') || !document.querySelector('#load-card').offsetWidth")
                mode = "unavailable"
                with page.expect_response(lambda r:r.url.split('?')[0].endswith('/transcript')):
                    page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(messages).to_have_count(500)
                bar = page.locator("#chat-read-retry")
                expect(bar).to_be_visible()
                expect(bar).to_contain_text("节点尚未返回记录")
                expect(composer).to_have_value("未发出的草稿")
                mode = "503"
                button = bar.get_by_role("button", name="立即重试")
                (button.tap if width==390 else button.click)()
                expect(bar).to_contain_text("节点读取超时")
                failed = len(reads)
                for _ in range(4):
                    page.evaluate("window.dispatchEvent(new Event('focus'))")
                    page.wait_for_timeout(90)
                assert len(reads)==failed, ("focus bypassed recovery delay",reads[failed:])
                expect(messages).to_have_count(500)
                mode = "ok"
                button.focus()
                button.press("Enter")
                expect(bar).to_be_hidden()
                expect(page.locator("#scroll")).to_be_focused()
                expect(messages).to_have_count(500)
                expect(composer).to_have_value("未发出的草稿")
                assert page.locator('*').count()<=12000 and page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                # A different pane starts cold while its node is down.
                mode = "503"
                if width==390:
                    # Compact Chat keeps its navigation tucked away after editing; the corner menu brings it back.
                    page.locator('#chat-corner-menu').tap()
                    page.locator('#sidebar-close').tap()
                page.locator("#workspace-open-jump").click()
                page.locator("#workspace-query").fill("#5")
                page.locator("#workspace-query").press("Enter")
                expect(bar).to_be_visible()
                expect(page.locator("#transcript-notice-detail")).to_contain_text("节点读取超时")
                expect(messages).to_have_count(0)
                assert button.evaluate("b=>b.scrollWidth<=b.clientWidth+1 && b.getBoundingClientRect().right<=innerWidth+1")
                assert bar.evaluate("el=>el.getBoundingClientRect().bottom<=document.querySelector('#scroll').getBoundingClientRect().top+1")
                mode = "ok"
                (button.tap if width==390 else button.click)()
                expect(bar).to_be_hidden()
                expect(messages).to_have_count(500)
                assert not errors and not writes and not fixture.tmux.keys,(errors,writes)
                page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
