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
                         dict(first,id=f"render~%{n}",number=n,prefix="render",title=f"图形验证 {n}",session=f"graphics-{(n-1)//48}",window=str((n-1)%48),window_name=f"窗口 {(n-1)%48}")
                         for n in range(1,1901)]}]
            hosts.append({"id":"large","name":"归档服务器","panes":[
                dict(first,id=f"large~%{n}",number=n,session=f"archive-{n:02}",title=f"归档 {n}")
                for n in range(1,54)]})
            groups=[f"图形项目 {i:02}" for i in range(40)]
            memberships={pane["id"]:[groups[(i//48)%40]] for i,pane in enumerate(hosts[1]["panes"])}
            dense=[{"id":str(i),"role":"assistant" if i%2 else "user","timestamp":1700000000+i,
                    "text":"阅读位置与状态校验。\n\n- 第一项\n- 第二项\n- 第三项\n\n`layout` 和 `cache`"} for i in range(500)]
            browser = pw.chromium.launch()
            for width in (1440,1180,1024,900,834,768,390):
                page = browser.new_page(viewport={"width":width, "height":844}, has_touch=width==390,
                                        reduced_motion="reduce", service_workers="block")
                writes = []
                searches = []
                pending_projects=[]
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
                    if path=="/api/pane-projects":
                        if width==768:
                            pending_projects.append(r)
                            return
                        return r.fulfill(json={"names":groups,"memberships":memberships})
                    if path.endswith("/transcript"):
                        return r.fulfill(json={"messages":dense,"session_id":"dense","provider":"codex","signature":"fake"})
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
                expect(page.locator('#transcript-messages > article')).to_have_count(500)
                page.locator('#tree-expand').click()
                expect(host.locator('button[data-pane]').first).to_be_visible()
                def check(phase):
                    nodes=page.locator('*').count()
                    print(width,phase,nodes,flush=True)
                    assert nodes<=12000,(width,phase,nodes)
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                check('expanded directory and 500 messages')
                expect(host.locator(':scope > .tree-children > .tree-page')).to_have_count(0)
                expect(host.locator('.tree-session')).to_have_count(40)
                last=host.locator('details[data-tree="render/graphics-39"] > summary')
                last.scroll_into_view_if_needed()
                expect(last).to_be_in_viewport()
                archive=page.locator('.tree-host[data-tree="large"]')
                end=archive.get_by_role('button',name='archive-49 … archive-53')
                end.press('Enter')
                expect(end).to_be_focused()
                expect(archive.locator('.tree-session')).to_have_count(5)
                expect(archive.locator('details[data-tree="large/archive-53"]')).to_be_visible()
                query=page.locator('#pane-search')
                query.fill("图形验证")
                expect(host).to_contain_text("图形验证")
                check('broad search')
                query.fill("图形验证 1888")
                expect(host.locator('[data-pane="render~%1888"]')).to_be_visible()
                query.fill("")
                page.locator("#project-view").click()
                if width==768:
                    expect(page.locator('#pane-list')).to_contain_text("正在读取项目")
                else:
                    expect(page.locator('#pane-list details[data-tree="project:图形项目 00"]')).to_be_visible()
                page.locator('#tree-expand').click()
                if width==768:
                    assert pending_projects
                    for request in pending_projects:
                        request.fulfill(json={"names":groups,"memberships":memberships})
                expect(page.locator('#pane-list .project-pane').first).to_be_visible()
                check('expanded projects')
                query.fill("图形验证 1888")
                expect(page.locator('#pane-list .project-pane [data-pane="render~%1888"]')).to_be_visible()
                assert not writes
                page.close()
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
