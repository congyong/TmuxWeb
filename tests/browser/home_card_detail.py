"""A user can open the full text of a board card using the served Home page."""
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
            body = "\n\n".join([f"对照结果第 {i} 行" for i in range(1, 25)] + ["末行已读取"])
            card = {"id":"sample", "title":"查看完整结果", "kind":"result",
                    "body":body, "created_at":1761000000}
            static = {}
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width":width,"height":844},
                                        has_touch=width==390, service_workers="block")
                writes = []
                def route(request):
                    path = urlsplit(request.request.url).path
                    if path == "/home" or path.startswith("/assets/"):
                        if path not in static:
                            response = client.get(path)
                            static[path] = dict(status=response.status_code, body=response.content,
                                                content_type=response.headers["content-type"])
                        return request.fulfill(**static[path])
                    if request.request.method != "GET":
                        writes.append((request.request.method, path))
                    if path == "/api/home":
                        return request.fulfill(json={"stats":{"panes":0}, "cards":[card]})
                    return request.fulfill(json={"hosts":[], "panes":[], "cards":[], "items":[], "prefs":{}})

                page.route("**/*",route)
                page.route_web_socket("**/*",lambda _:None)
                page.goto("http://tmuxweb.test/home")
                target = page.locator('#cards [data-card="sample"] .card-title')
                if width==390:
                    target.tap()
                else:
                    target.click()
                drawer = page.locator("#preview-drawer")
                expect(drawer).to_be_visible()
                expect(drawer).to_have_attribute("aria-label","卡片详情")
                expect(drawer.locator("#pd-text")).to_contain_text("末行已读取")
                expect(drawer.locator("#pd-frame")).to_be_hidden()
                expect(drawer.locator("#pd-open-pane")).to_be_hidden()
                assert drawer.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                close = page.get_by_role("button",name="关闭预览")
                if width==390:
                    close.tap()
                else:
                    page.keyboard.press("Escape")
                expect(drawer).to_be_hidden()
                expect(page.locator("#pd-backdrop")).to_be_hidden()
                assert not writes, writes
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
