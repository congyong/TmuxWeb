"""Chat remains visible on mobile launch/restore and its drawer survives rotation."""
import os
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
            browser = getattr(pw, os.getenv("TMUXWEB_TEST_BROWSER", "chromium")).launch()
            pane = dict(fixture.tmux.panes[0], id="%4", number=480, provider="hermes")

            def route(request):
                path = urlsplit(request.request.url).path
                if path == "/" or path.startswith("/assets/"):
                    response = client.get(path)
                    return request.fulfill(body=response.content, content_type=response.headers["content-type"])
                if path == "/api/hosts":
                    return request.fulfill(json={"hosts": [{"id": "localhost", "panes": [pane]}]})
                if path.endswith("/transcript"):
                    return request.fulfill(json={"messages": [{"id": "1", "role": "user", "text": "手機聊天測試"}],
                                                 "provider": "hermes", "signature": "test"})
                return request.fulfill(json={"items": [], "panes": [], "prefs": {}, "messages": []})

            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width": width, "height": 844}, is_mobile=True,
                                        has_touch=True, service_workers="block")
                page.route("**/*", route)
                page.route_web_socket("**/*", lambda ws: None)
                page.add_init_script("""
                    localStorage.setItem('tmux-sidebar-collapsed', '1');
                    window.testHeight = 170;
                    Object.defineProperty(visualViewport, 'height', {get: () => window.testHeight});
                """)
                page.goto("http://fixture.test/?pane=%254", wait_until="domcontentloaded")
                message = page.get_by_text("手機聊天測試", exact=True).first
                expect(message).to_be_in_viewport()
                composer = page.locator(".composer-card")
                assert composer.bounding_box()["y"] > 600, (width, composer.bounding_box())
                if width == 390:
                    page.evaluate("""() => {
                        window.testHeight = 0;
                        window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}));
                        visualViewport.dispatchEvent(new Event('resize'));
                    }""")
                    expect(message).to_be_in_viewport()
                    page.evaluate("window.testHeight = 480")
                    field = page.locator("#input")
                    field.focus()
                    expect(page.locator(".app")).to_have_css("height", "480px")
                    field.blur()
                    # iOS can retain the keyboard's last measurement through blur.
                    page.wait_for_function("""() => Math.abs(
                        document.querySelector('.app').getBoundingClientRect().height - 844) < 1""")
                    page.set_viewport_size({"width": 874, "height": 402})
                    close = page.get_by_role("button", name="折叠侧边栏", exact=True)
                    if page.locator(".app.sidebar-collapsed").count():
                        page.locator("#menu").click()
                    close.click()
                    page.set_viewport_size({"width": 390, "height": 844})
                    page.locator("#menu").tap()
                    page.wait_for_function("""() => {
                        const close = document.getElementById('sidebar-close');
                        const {x,y,width,height} = close.getBoundingClientRect();
                        return close.contains(document.elementFromPoint(x+width/2, y+height/2));
                    }""")
                    close.tap()
                    expect(page.locator("#drawer-backdrop")).to_be_hidden()
                    page.locator("#menu").tap()
                    expect(page.locator("#drawer-backdrop")).to_be_visible()
                    page.touchscreen.tap(382, 400)
                    expect(page.locator("#drawer-backdrop")).to_be_hidden()
                    expect(message).to_be_in_viewport()
                    assert page.locator("#menu").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
