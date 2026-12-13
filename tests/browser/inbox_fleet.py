"""Independent staged terminal requests and bounded results during large fleet updates."""
import sys
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
from playwright.sync_api import expect,sync_playwright

sys.path.insert(0,str(Path.cwd()))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture=TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client,sync_playwright() as pw:
            fixture.login()
            browser=pw.chromium.launch()
            assets={}
            req={"request_id":"A","revision":"rev-1","title":"需要确认"}
            def item(pane,ident):
                return {"id":ident,"pane_id":pane,"pane_alive":True,"created_at":1761000137,"title":"测量","requests":[req]}
            entries=[item("alpha~%1",5),item("beta~%1",4),item("alpha~%1",3)]
            states=[{"id":f"fleet~%{i}","provider":"codex","status":"idle","status_source":"session","title":f"运行记录 {i}",
                     "completion_id":f"demo-{i}","finished_at":1761000000+i} for i in range(1,1501)]
            for width in (1440,1180,1024,900,834,768,390):
                page=browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,service_workers="block")
                page.set_default_timeout(7500)
                errors,writes=[],[]
                page.on('pageerror',lambda e:errors.append(str(e)))
                def route(r):
                    url=urlsplit(r.request.url);path=url.path
                    if path=="/" or path.startswith("/assets/"):
                        if path not in assets:
                            res=client.get(path)
                            assets[path]=res.status_code,res.headers["content-type"],res.content
                        status,mime,data=assets[path]
                        return r.fulfill(status=status,content_type=mime,body=data)
                    if path=="/api/needs-you/inbox":
                        if parse_qs(url.query).get('before'):
                            return r.fulfill(json={"items":[item("alpha~%1",2),item("gamma~%1",1)]})
                        return r.fulfill(json={"items":entries,"next_cursor":3})
                    if r.request.method!="GET" and path.endswith(("/keys","/send","/input","/sessions")):writes.append(path)
                    return r.fulfill(json={"hosts":[],"items":[],"panes":[],"prefs":{},"nodes":[]})
                page.route("**/*",route);page.route_web_socket("**/*",lambda _:None)
                page.goto("http://tmuxweb.test/",wait_until="domcontentloaded")
                page.evaluate("TmuxNeedsYouInbox.open()")
                rows=page.locator("#inbox-list button[data-pane]")
                expect(rows).to_have_count(2)
                assert rows.evaluate_all("xs=>xs.map(x=>x.dataset.pane)")==["alpha~%1","beta~%1"]
                page.locator("#inbox-more").click()
                expect(rows).to_have_count(3)
                assert rows.evaluate_all("xs=>xs.map(x=>x.dataset.pane)")==["alpha~%1","beta~%1","gamma~%1"]
                expect(rows.first.locator("time")).to_have_attribute("datetime","2025-10-20T22:42:17.000Z")
                page.evaluate("s=>TmuxNeedsYouInbox.setStates(s)",states)
                page.locator('[data-inbox-tab="results"]').click()
                activity=page.locator("#inbox-activity")
                recent=activity.locator(".inbox-item")
                expect(recent).to_have_count(20)
                expect(recent.first).to_contain_text("运行记录 1500")
                advance=activity.get_by_role("button",name="完成未读 · 下一页")
                advance.click()
                expect(advance).to_be_focused()
                expect(recent.first).to_contain_text("运行记录 1480")
                recent.first.focus()
                row=recent.first.element_handle()
                # An older completion changes off-screen and a live refresh arrives.
                other=[dict(states[0],title="更新备注"),*states[1:]]
                page.evaluate("s=>TmuxNeedsYouInbox.setStates(s)",other)
                expect(recent.first).to_be_focused()
                assert recent.first.evaluate("(a,b)=>a===b",row)
                assert activity.locator("*").count()<180
                assert page.locator("button:visible").evaluate_all("xs=>xs.filter(x=>x.closest('#inbox-drawer')).every(x=>x.scrollWidth<=x.clientWidth+1)")
                assert not writes and not errors,(writes,errors)
                page.close();print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
