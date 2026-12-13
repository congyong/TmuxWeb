"""Exercise the workspace using fake sessions and file listings at each supported width."""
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
            first = dict(fixture.tmux.panes[0], number=4, title="实现会话索引", provider="codex")
            second = dict(first, id="%5", number=5, title="跨节点同步 · " + "Long title " * 16)
            browser = pw.chromium.launch()
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width":width, "height":844}, has_touch=width==390,
                                        reduced_motion="reduce", service_workers="block")
                writes = []
                def route(r):
                    path = urlsplit(r.request.url).path
                    if path == "/" or path.startswith("/assets/"):
                        res = client.get(path)
                        return r.fulfill(body=res.content, status=res.status_code, content_type=res.headers["content-type"])
                    if r.request.method == "DELETE" or path.endswith(("/input","/keys","/send")):
                        writes.append(path)
                    if path == "/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"开发服务器","panes":[first,second]}]})
                    if path.endswith("/transcript"):
                        return r.fulfill(json={"session_id":"fixture", "mtime":1, "provider":"codex",
                            "messages":[{"id":"1","role":"user","text":"检查索引读取的性能。"},
                                        {"id":"2","role":"assistant","text":"已检查索引读取路径。\n\n- 缓存命中时直接返回\n- 新消息按时间追加"}]})
                    if path.endswith("/files"):
                        return r.fulfill(json={"path":"/workspace","entries":[{"name":"README.md","path":"/workspace/README.md","size":300,"type":"file"}]})
                    return r.fulfill(json={"items":[], "panes":[], "prefs":{}, "messages":[]})

                page.route("**/*", route)
                page.route_web_socket("**/*", lambda ws: None)
                page.goto("http://tmuxweb.test/?pane=%254")
                tabs = page.locator("#workspace-tabs")
                expect(tabs.locator("[aria-current]")).to_contain_text("#4")
                page.goto("http://tmuxweb.test/?pane=%255")
                expect(tabs.locator("[aria-current]")).to_contain_text("#5")
                tabs.locator('[data-open="%4"]').click()
                expect(page.locator("#selected-number")).to_have_text("#4")
                files = page.locator("#workspace-show-files")
                page.evaluate("TmuxTheme.set('github')")
                files.click()
                panel = page.locator("#file-panel")
                expect(panel).to_be_visible()
                expect(panel).to_contain_text("README.md")
                if width >= 1180:
                    expect(page.locator("#workspace-files > #file-panel")).to_be_visible()
                    expect(page.locator("#pane-list")).to_be_visible()
                    assert panel.bounding_box()["x"] >= page.locator("#main").bounding_box()["x"] + page.locator("#main").bounding_box()["width"] - 1
                else:
                    expect(page.locator("#sidebar > #file-panel")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                overflow = page.locator("#workspace-strip button, #file-panel button, #workspace-strip button span").evaluate_all("""els =>
                    els.filter(el=>el.clientWidth && el.scrollWidth>el.clientWidth+1 &&
                        getComputedStyle(el).textOverflow!=='ellipsis').map(el=>el.id || el.textContent)""")
                assert not overflow, (width, overflow)
                if width == 1440:
                    page.set_viewport_size({"width":390,"height":844})
                    expect(page.locator("#sidebar > #file-panel")).to_have_count(1)
                    files.click()
                    expect(panel).to_be_visible()
                    page.set_viewport_size({"width":width,"height":844})
                    expect(page.locator("#workspace-files > #file-panel")).to_be_visible()
                page.locator("#file-close").click()
                if page.locator("#sidebar.open").count():
                    page.locator("#drawer-backdrop").click(position={"x":width-8,"y":150})
                tabs.locator('[data-dismiss="%4"]').click()
                expect(tabs.locator("[aria-current]")).to_contain_text("#5")
                page.reload()
                expect(tabs.locator("[data-open]")).to_have_count(1)
                for theme in ("warm", "chatgpt", "claude", "github", "claude-code", "night", "orca"):
                    page.evaluate("theme => TmuxTheme.set(theme)", theme)
                    assert page.evaluate("TmuxTheme.get()") == theme
                    expect(tabs.locator('[data-open="%5"]')).to_be_visible()
                    expect(tabs.locator("[aria-current]")).to_contain_text("#5")
                    assert tabs.evaluate("""el => {
                        const bar = el.closest('.workspace-head').getBoundingClientRect();
                        const strip = el.getBoundingClientRect();
                        return strip.height > 0 && strip.top >= bar.top && strip.bottom <= bar.bottom+1
                            && document.documentElement.scrollWidth <= innerWidth+1;
                    }"""), (theme, width)
                expect(tabs.locator("[aria-current]")).to_contain_text("#5")
                tabs.locator('[data-dismiss="%5"]').click()
                empty = page.locator("#empty")
                expect(empty).to_be_visible()
                art = empty.locator(":scope > div").evaluate("""el => {
                    const style = getComputedStyle(el, '::before');
                    return {image:style.backgroundImage, width:parseFloat(style.width),
                            available:el.getBoundingClientRect().width};
                }""")
                assert "soundings" in art["image"] and 0 < art["width"] <= art["available"] + 1, art
                for name in ("tidal-720.webp", "soundings-360.webp", "soundings-720.webp"):
                    asset = client.get("/assets/art/" + name + "?v=1")
                    assert asset.status_code == 200 and asset.headers["content-type"] == "image/webp"
                    assert asset.content[8:12] == b"WEBP" and "immutable" in asset.headers["cache-control"]
                assert not writes, writes
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
