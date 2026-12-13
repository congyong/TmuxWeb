"""A collapsed fleet leaves its panes out of the DOM, with full-directory search and accessible paging."""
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
            hosts = [{"id":"localhost","name":"开发服务器","panes":[first,second]},
                     {"id":"render","name":"渲染节点","panes":[
                         dict(first,id=f"render~%{n}",number=n,prefix="render",title=f"图形验证 {n}",session="graphics")
                         for n in range(1,1901)]}]
            browser = pw.chromium.launch()
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                page = browser.new_page(viewport={"width":width, "height":844}, has_touch=width==390,
                                        reduced_motion="reduce", service_workers="block")
                writes = []
                searches = []
                def route(r):
                    path = urlsplit(r.request.url).path
                    if path == "/" or path.startswith("/assets/"):
                        res = client.get(path)
                        return r.fulfill(body=res.content, status=res.status_code, content_type=res.headers["content-type"])
                    if r.request.method == "DELETE" or path.endswith(("/input","/keys","/send")):
                        writes.append(path)
                    if path == "/api/hosts":
                        return r.fulfill(json={"hosts":hosts})
                    if "search" in path or "ssh" in path:
                        searches.append(path)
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
                expect(page.locator("#workspace-tabs [aria-current]")).to_have_attribute("data-open","%4")
                if width==390:
                    page.locator("#menu").tap()
                host=page.locator('.tree-host[data-tree="render"]')
                host.locator(':scope > summary').focus()
                assert host.locator('.pane').count()==0
                assert page.locator('*').count()<12000
                host.locator(':scope > summary').press("Enter")
                session=host.locator('.tree-session')
                expect(session).to_have_count(1)
                expect(host.locator(':scope > summary')).to_be_focused()
                expect(session.locator('.tree-window')).to_have_count(0)
                session.locator(':scope > summary').press("Enter")
                window=session.locator('.tree-window')
                expect(window).to_have_count(1)
                expect(window.locator('.pane')).to_have_count(0)
                window.locator(':scope > summary').press("Enter")
                expect(window.locator('.pane')).to_have_count(40)
                pages=window.locator('.tree-page')
                expect(pages).to_contain_text("1–40 / 1900")
                pages.get_by_role('button',name='下一页').click()
                expect(pages).to_contain_text("41–80 / 1900")
                expect(window.locator('.pane').first).to_have_attribute('data-pane','render~%41')
                assert page.locator('*').count()<12000
                page.locator('#tree-collapse').click()
                expect(host.locator('.pane')).to_have_count(0)
                query=page.locator('#pane-search')
                query.fill('图形验证 1870')
                match=page.locator('#pane-list button[data-pane="render~%1870"]')
                expect(match).to_be_visible()
                query.fill('')
                expect(host.locator('.tree-session')).to_have_count(0)
                assert host.get_attribute('open') is None
                page.locator('#tree-expand').click()
                expect(host.locator('.tree-window .pane')).to_have_count(40)
                assert page.locator('*').count()<12000
                assert not writes
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
