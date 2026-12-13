"""Home and Grid must keep their closed directory cheap and reachable by keyboard."""
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests

def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            panes = [dict(fixture.tmux.panes[0], id=f"render~%{i}", number=i, session="graphics",
                          window=0, window_name="绘制", title=f"图形校验 {i}", prefix="render") for i in range(1, 1901)]
            host = {"id":"render", "name":"渲染服务器", "panes":panes}
            assets = {}
            browser = pw.chromium.launch()
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                for path in ("/home", "/grid"):
                    page = browser.new_page(viewport={"width":width, "height":844}, has_touch=width==390,
                                            reduced_motion="reduce", service_workers="block")
                    errors = []
                    writes = []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    def route(r):
                        url = urlsplit(r.request.url).path
                        if url in ("/", "/home", "/grid") or url.startswith("/assets/"):
                            if url not in assets:
                                res = client.get(url)
                                assets[url] = res.content, res.headers["content-type"], res.status_code
                            data, mime, status = assets[url]
                            return r.fulfill(body=data, content_type=mime, status=status)
                        if url == "/api/hosts":
                            return r.fulfill(json={"hosts":[host]})
                        if url == "/api/pane-projects":
                            return r.fulfill(json={"names":["图形项目"],"memberships":{p["id"]:["图形项目"] for p in panes}})
                        if url.endswith(("/input","/keys","/send")): writes.append(url)
                        return r.fulfill(json={"items":[], "panes":[], "cards":[], "favorites":[], "groups":[], "prefs":{}})
                    page.route("**/*", route)
                    page.route_web_socket("**/*", lambda ws:None)
                    page.goto("http://tmuxweb.test"+path, wait_until="domcontentloaded")
                    if width<=860: page.locator("#side-open").click()
                    tree=page.locator("#tree")
                    target=tree.locator('details[data-tree="render"]')
                    expect(target.locator(":scope > summary")).to_be_visible()
                    print(path,width,"collapsed DOM",tree.locator("*").count(),page.locator("*").count(),flush=True)
                    assert tree.locator("*").count()<30
                    assert page.locator("*").count()<12000
                    expect(target.locator(".tpane")).to_have_count(0)
                    for key in ("render","render/graphics","render/graphics/0:绘制"):
                        summary=tree.locator(f'details[data-tree="{key}"] > summary')
                        summary.press("Enter")
                        expect(summary).to_be_focused()
                    expect(target.locator(".tpane")).to_have_count(40)
                    pager=tree.locator(".tree-page")
                    pager.get_by_role("button",name="下一页").click()
                    expect(pager).to_contain_text("41–80 / 1900")
                    expect(pager.get_by_role("button",name="下一页")).to_be_focused()
                    if path=="/grid":
                        page.evaluate("TmuxShell.markActive(['render~%1870'])")
                    page.locator("#tree-collapse").click()
                    query=page.locator("#pane-search")
                    query.fill("图形校验 1870")
                    row=tree.locator('button[data-pane="render~%1870"]')
                    expect(row).to_be_visible()
                    if path=="/grid": expect(row).to_have_class(re.compile("in-grid"))
                    query.fill("")
                    expect(target.locator("details")).to_have_count(0)
                    page.locator("#project-view").click()
                    project=tree.locator('details[data-tree="project:图形项目"]')
                    expect(project.locator(".tpane")).to_have_count(0)
                    project.locator("summary").press("Enter")
                    expect(project.locator(".tpane")).to_have_count(40)
                    expect(project.locator("summary")).to_be_focused()
                    project.get_by_role("button",name="下一页").press("Enter")
                    expect(project.locator(".tpane").first).to_have_attribute("data-pane","render~%41")
                    assert page.locator("*").count()<12000
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    assert pager.locator("button").evaluate_all("els => els.every(e=>e.scrollWidth<=e.clientWidth+1)")
                    # Exercise the page's existing destination: Home opens the conversation;
                    # Grid selects or focuses one tile, including a pane in a closed branch.
                    page.locator("#workspace-open-jump").click()
                    field=page.get_by_role("combobox",name="搜索会话")
                    expect(field).to_be_focused()
                    field.fill("render#1870")
                    result=page.get_by_role("option")
                    expect(result).to_have_count(1)
                    expect(result).to_contain_text("图形校验 1870")
                    field.press("Escape")
                    expect(page.locator("#workspace-jump")).to_be_hidden()
                    page.locator("#workspace-open-jump").focus()
                    page.keyboard.press("Control+k")
                    expect(field).to_be_focused()
                    field.fill("render#1870")
                    expect(result).to_have_count(1)
                    field.press("Enter")
                    if path=="/grid":
                        tile=page.locator('.cell[data-pane="render~%1870"]')
                        expect(tile).to_have_count(1)
                        page.keyboard.press("Control+k")
                        expect(field).to_be_focused()
                        field.fill("render#1870")
                        expect(result).to_have_count(1)
                        field.press("Enter")
                        expect(tile).to_have_count(1)
                    else:
                        page.wait_for_url(lambda url:'pane=' in url)
                        assert 'render~%1870' in unquote(page.url)
                    assert not writes and not errors, (writes, errors)
                    page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()

if __name__=="__main__":
    main()
