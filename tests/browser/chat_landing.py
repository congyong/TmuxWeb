"""Chat's real landing page, with held or failing directory requests and a simulated host."""
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0,str(Path.cwd()))
from tests.test_tmux_web import TmuxWebTests

WIDTHS = (1440,1180,1024,900,834,768,390)


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            assets = {}
            for width in WIDTHS:
                page = browser.new_page(viewport={"width":width,"height":844}, has_touch=width==390,service_workers="block")
                page.set_default_timeout(6500)
                held, writes, errors = [], [], []
                page.on("pageerror",lambda e: errors.append(str(e)))
                host = {"id":"localhost","name":"测试主机","status":"online","listing_state":"fresh","panes":[]}
                def route(r):
                    path = urlsplit(r.request.url).path
                    if path == "/" or path.startswith("/assets/"):
                        if path not in assets:
                            res = client.get(path)
                            assets[path] = res.status_code,res.headers["content-type"],res.content
                        status,mime,data = assets[path]
                        return r.fulfill(status=status,content_type=mime,body=data)
                    if path == "/api/home/recent" and r.request.method=="GET":
                        return r.fulfill(json={"recent":[{"pane":"%"+str(i),"visited_at":i,"title":"最近的 "+str(i)} for i in (4,5,6,7,99)]})
                    if path == "/api/hosts":
                        return held.append(r)
                    if r.request.method != "GET" and path.endswith(("/sessions","/keys","/send","/input")):
                        writes.append(path)
                    if path.endswith("/transcript"):
                        return r.fulfill(json={"provider":"codex","session_id":"demo","messages":[{"role":"user","id":"a","text":"测试消息"}]})
                    return r.fulfill(json={"hosts":[],"panes":[],"items":[],"prefs":{},"agents":[],"nodes":[]})
                # Drive the scheduled directory poll while the initial read is still in flight.
                page.add_init_script("""(() => {
                  const interval=window.setInterval, original=window.fetch;
                  window.hostReads=0;
                  window.fetch=function(url,...args){
                    if (String(url).split('?')[0]==='/api/hosts') window.hostReads++;
                    return original.call(this,url,...args);
                  };
                  window.setInterval=function(callback,ms,...args){
                    if (ms===20000 && String(callback).includes('loadPanes()')) window.directoryTick=callback;
                    return interval.call(this,callback,ms,...args);
                  };
                })()""")
                page.route("**/*",route)
                page.route_web_socket("**/*",lambda _:None)
                def pending():
                    for _ in range(50):
                        if held: return held.pop(0)
                        page.wait_for_timeout(60)
                    raise AssertionError("expected a directory request")
                page.goto("http://tmuxweb.test/",wait_until="domcontentloaded")
                title = page.locator("#landing-title")
                expect(title).to_have_text("正在读取会话")
                expect(page.locator(".composer")).to_be_hidden()
                expect(page.locator(".topbar .status")).to_be_hidden()
                expect(page.locator("#landing-create")).to_be_hidden()
                initial = pending()
                page.wait_for_function("typeof window.directoryTick==='function'")
                before=page.evaluate("window.hostReads")
                page.evaluate("()=>{window.directoryTick();window.directoryTick()}")
                assert page.evaluate("window.hostReads")==before
                initial.fulfill(status=503,json={"detail":"测试目录读取失败"})
                expect(title).to_have_text("暂时无法取得完整目录")
                page.locator("#landing-retry").click()
                expect(page.locator("#landing-retry")).to_be_disabled()
                pending().fulfill(json={"hosts":[{**host,"stale":True,"listing_state":"cached","status":"offline"}]})
                expect(page.locator("#landing-create")).to_be_hidden()
                page.locator("#landing-retry").click()
                pending().fulfill(json={"hosts":[host]})
                expect(title).to_have_text("还没有会话")
                create=page.locator("#landing-create")
                expect(create).to_be_visible()
                create.click()
                expect(page.locator("#session-dialog")).to_be_visible()
                expect(page.locator("#session-host-label")).to_contain_text("测试主机")
                page.keyboard.press("Escape")
                expect(page.locator("#session-dialog")).to_be_hidden()
                assert not writes,writes
                if width==390:
                    page.set_viewport_size({"width":844,"height":390})
                    expect(create).to_be_in_viewport()
                    assert page.locator(".chat-landing").evaluate("el=>getComputedStyle(el,'::before').display")=="none"
                    page.set_viewport_size({"width":390,"height":844})
                page.evaluate("window.directoryTick()")
                sample=fixture.tmux.panes[0]
                recent_panes=[dict(sample,id=f"%{i}",number=i,custom_name="目录里很长的名称"*12+str(i)) for i in (4,5,6,7)]
                pending().fulfill(json={"hosts":[{**host,"panes":recent_panes}]})
                links=page.locator("#landing-recent a")
                expect(links).to_have_count(3)
                assert links.evaluate_all("xs=>xs.map(a=>a.dataset.landingPane)")==["%7","%6","%5"]
                assert page.locator("#empty button:visible").evaluate_all("xs=>xs.every(x=>x.scrollWidth<=x.clientWidth+1)")
                links.first.click()
                expect(page.locator("#workspace-tabs [aria-current]")).to_have_attribute("data-open","%7")
                page.goto("http://tmuxweb.test/?pane=studio~%258",wait_until="domcontentloaded")
                pane=dict(fixture.tmux.panes[0],id="%4",number=4,custom_name="已有的窗口")
                pending().fulfill(json={"hosts":[{**host,"panes":[pane]}]})
                expect(title).to_have_text("等待窗口 studio~%8")
                expect(page.locator("#landing-create")).to_be_hidden()
                expect(page.locator("#workspace-empty-jump")).to_be_visible()
                page.locator("#landing-retry").click()
                pending().fulfill(json={"hosts":[{"id":"studio","name":"节点","panes":[dict(pane,id="studio~%8",number=8)]}]})
                expect(page.locator("#workspace-tabs [aria-current]")).to_have_attribute("data-open","studio~%8")
                expect(page.locator("#empty")).to_be_hidden()
                expect(page.locator(".composer")).to_be_visible()
                assert not page.locator("#main").evaluate("el=>el.hasAttribute('data-chat-empty')")
                if width==1440: expect(page.locator(".topbar .status")).to_be_visible()
                article=page.locator("#transcript-messages article").first
                expect(article).to_be_visible()
                node=article.element_handle()
                composer=page.locator("#input")
                composer.fill("核对未发送的草稿")
                if width==390:
                    article.tap()
                    page.locator("#menu").tap()
                page.locator("#pane-search").fill("已有的窗口")
                page.locator('#pane-list [data-pane="studio~%8"]').click()
                expect(composer).to_have_value("核对未发送的草稿")
                assert article.evaluate("(a,b)=>a===b",node)
                if width==390: expect(page.locator("#sidebar")).not_to_have_class(re.compile(r"\bopen\b"))
                assert not writes and not errors,(writes,errors)
                page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
