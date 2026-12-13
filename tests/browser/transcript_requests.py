"""Hold real Chat's fetch promises while focus, navigation and a late old reply race."""
import sys
from pathlib import Path
from urllib.parse import parse_qs,urlsplit,unquote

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
            for width in (1440,1180,1024,900,834,768,390):
                page=browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,service_workers="block")
                page.set_default_timeout(7000)
                errors,writes=[],[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                def route(r):
                    path=urlsplit(r.request.url).path
                    if path=="/" or path.startswith("/assets/"):
                        if path not in assets:
                            a=client.get(path)
                            assets[path]=a.status_code,a.headers["content-type"],a.content
                        status,mime,data=assets[path]
                        return r.fulfill(status=status,content_type=mime,body=data)
                    if path=="/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"模拟主机","panes":[
                            dict(fixture.tmux.panes[0],id="%"+str(i),number=i,title=f"会话 {i}",provider="codex") for i in (4,5,6)]}]})
                    if path.endswith('/transcript'):
                        pane=unquote(path.split('/')[3])
                        explicit = 'refresh' in parse_qs(urlsplit(r.request.url).query)
                        label='手动刷新 ' if explicit else '内容 '
                        return r.fulfill(json={"provider":"codex","signature":label+pane,"session_id":"session"+pane,"messages":[
                            {"id":"a"+pane,"role":"user","text":label+pane}]})
                    if r.request.method!="GET" and path.endswith(("/keys","/send","/input","/sessions")):writes.append(path)
                    return r.fulfill(json={"hosts":[],"items":[],"panes":[],"prefs":{},"nodes":[]})
                page.add_init_script("""(() => {
                  const original=window.fetch;
                  window.pollRecords=[];window.coldRecords=[];
                  window.fetch=function(input,options={}) {
                    const u=new URL(input,location.href);
                    const cold=window.holdCold && decodeURIComponent(u.pathname)==='/api/panes/%6/transcript';
                    if(!cold && (!window.holdPolls || !u.pathname.endsWith('/transcript') || !u.searchParams.has('wait'))) return original.call(this,input,options);
                    return new Promise(resolve=>{
                      const record={pane:decodeURIComponent(u.pathname.split('/')[3]),aborted:false};
                      options.signal?.addEventListener('abort',()=>{record.aborted=true},{once:true});
                      record.finish=(data)=>resolve(new Response(JSON.stringify(data),{headers:{'Content-Type':'application/json'}}));
                      (cold ? window.coldRecords : window.pollRecords).push(record);
                    });
                  };
                })()""")
                page.route("**/*",route);page.route_web_socket("**/*",lambda _:None)
                page.goto("http://tmuxweb.test/?pane=%254",wait_until="domcontentloaded")
                article=page.locator('#transcript-messages article').first
                expect(article).to_contain_text("内容 %4")
                page.evaluate("""() => {window.holdPolls=true;
                    for(let i=0;i<8;i++) window.dispatchEvent(new Event('focus'));
                    document.dispatchEvent(new Event('visibilitychange'));
                }""")
                page.wait_for_function("window.pollRecords.length>0")
                count=page.evaluate("window.pollRecords.length")
                print(width,"focus burst",count,flush=True)
                assert count==1,'one active read should serve focus, timer and visibility'
                if width == 390: page.locator('#menu').tap()
                page.locator('#refresh').click()
                expect(article).to_contain_text("手动刷新 %4")
                assert page.evaluate("window.pollRecords[0].aborted")
                page.evaluate("""() => window.pollRecords[0].finish({provider:'codex',signature:'late-same-pane',messages:[{id:'old',role:'user',text:'已过期的同窗格响应'}]})""")
                page.wait_for_timeout(150)
                expect(article).to_contain_text("手动刷新 %4")
                if width == 390 and page.locator('#sidebar').evaluate("el=>el.classList.contains('open')"):
                    page.locator('#sidebar-close').tap()
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                page.wait_for_function("window.pollRecords.length>=2")
                # Pick a different Chat using the ordinary switcher.
                page.locator('#workspace-open-jump').click()
                page.locator('#workspace-query').fill('#5')
                page.locator('#workspace-query').press('Enter')
                expect(article).to_contain_text("内容 %5")
                assert page.evaluate("window.pollRecords[1].aborted")
                page.evaluate("""() => window.pollRecords[1].finish({provider:'codex',signature:'stale',session_id:'old',messages:[{id:'wrong',role:'user',text:'旧响应'}]})""")
                expect(article).to_contain_text("内容 %5")
                page.evaluate("window.holdCold=true")
                for target in ('#6','#4'):
                    page.locator('#workspace-open-jump').click()
                    page.locator('#workspace-query').fill(target)
                    page.locator('#workspace-query').press('Enter')
                    if target=='#6': page.wait_for_function("window.coldRecords.length===1")
                expect(page.locator('#workspace-tabs [aria-current]')).to_have_attribute('data-open','%4')
                assert page.evaluate("window.coldRecords[0].aborted")
                page.evaluate("""() => window.coldRecords[0].finish({provider:'codex',signature:'old-cold',messages:[{id:'cold',role:'user',text:'切走后的冷启动数据'}]})""")
                expect(page.locator('#transcript-messages')).not_to_contain_text('切走后的冷启动数据')
                assert not errors and not writes,(errors,writes)
                page.close();print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
