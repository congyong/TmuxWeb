"""Bot detail keeps large directories bounded and retries first-chat creation with the same id."""
import sys
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0,str(Path.cwd()))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            assets = {}
            sample = fixture.tmux.panes[0]
            bot, empty = 'a'*24, 'b'*24
            host = 'synthetic'
            panes = [dict(sample,id=f'synthetic~%{i}',number=i,bot_chat=bot+'/'+str(i),
                          custom_name='待核对的测试对话 '+str(i)) for i in range(1,641)]
            statuses = [{"id":p["id"],"status":"busy" if i%3 else "idle","needs_input":i%6==0,
                         "prompt":{"title":"请确认下一步"} if i%6==0 else None} for i,p in enumerate(panes)]
            for width in (1440,1180,1024,900,834,768,390):
                page = browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,service_workers="block")
                page.set_default_timeout(7000)
                writes,requests,errors,art = [],[],[],[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                def route(r):
                    path=urlsplit(r.request.url).path
                    if path.endswith('/bot-workshop-492.webp'):
                        art.append(path)
                    if path=="/" or path.startswith("/assets/"):
                        if path not in assets:
                            res=client.get(path)
                            assets[path]=res.status_code,res.headers["content-type"],res.content
                        status,mime,data=assets[path]
                        return r.fulfill(status=status,content_type=mime,body=data)
                    if path=="/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":host,"name":"模拟主机","panes":panes}]})
                    if path=="/api/fed/nodes":
                        return r.fulfill(json={"nodes":[{"id":host,"label":"模拟主机","enabled":True}]})
                    if path.endswith("/agents"):
                        bots=[{"id":bot,"name":"目录助理","agent":"kimi"},{"id":empty,"name":"新助理","agent":"hermes"}] if path.split('/')[3]==host else []
                        return r.fulfill(json={"bots":bots,"agents":[]})
                    if path=="/api/panes/status":
                        return r.fulfill(json={"panes":statuses})
                    if path=="/api/sessions" and r.request.method=='POST':
                        requests.append(r.request.post_data_json)
                        return r.fulfill(status=503,json={"detail":"模拟连接中断"})
                    if r.request.method!='GET' and path.endswith(('/send','/input','/keys')):writes.append(path)
                    return r.fulfill(json={"hosts":[],"panes":[],"items":[],"nodes":[],"prefs":{}})
                page.route("**/*",route)
                page.route_web_socket("**/*",lambda _:None)
                page.goto("http://tmuxweb.test/",wait_until="domcontentloaded")
                if width==390: page.locator("#menu").tap()
                page.locator("#bot-view").click()
                group = page.locator(f'.bot-group[data-id="{bot}"]')
                group.locator('.bot-activity-count').click()
                page.evaluate('s=>TmuxBotSidebar.setStates(s)',statuses)
                detail=page.locator('#bot-activity-rows')
                expect(detail.locator('section')).to_have_count(3)
                expect(detail.locator('a')).to_have_count(48)
                phase=detail.locator('[data-phase="needs"]')
                first=phase.locator('a').first
                original=first.get_attribute('href')
                first.focus()
                instance=first.element_handle()
                page.evaluate('s=>TmuxBotSidebar.setStates(s)',statuses)
                assert first.evaluate('(a,b)=>a===b',instance)
                expect(first).to_be_focused()
                advance=phase.get_by_role('button',name='等你回答 · 下一页')
                advance.click()
                expect(advance).to_be_focused()
                assert first.get_attribute('href')!=original
                phase.get_by_role('button',name='等你回答 · 上一页').click()
                assert first.get_attribute('href')==original
                assert detail.locator('*').count()<190
                assert page.locator('*').count()<12000
                page.locator('#bot-back').click()
                page.locator(f'.bot-group[data-id="{empty}"] .bot-activity-count').click()
                start=detail.get_by_role('button',name='新建第一个 Chat')
                expect(start).to_be_visible()
                assert not writes and not requests
                page.wait_for_function("getComputedStyle(document.querySelector('.bot-first-chat'),'::before').backgroundImage.includes('bot-workshop-492.webp')")
                page.wait_for_function("performance.getEntriesByType('resource').some(r=>r.name.includes('/art/bot-workshop-492.webp') && r.responseEnd>0)")
                assert art and len(assets[art[0]][2])<12000
                if width==390:
                    page.set_viewport_size({"width":844,"height":390})
                    assert page.locator('.bot-first-chat').evaluate("el=>getComputedStyle(el,'::before').content")=='none'
                    page.set_viewport_size({"width":390,"height":844})
                    if not page.locator('#sidebar').evaluate("el=>el.classList.contains('open')"):
                        page.locator('#menu').tap()
                start.click()
                expect(page.locator('#bot-status')).to_have_text('模拟连接中断')
                expect(start).to_be_enabled()
                page.locator('#bot-back').click()
                plus=page.locator(f'.bot-group[data-id="{empty}"] .bot-plus')
                plus.click()
                expect(plus).to_be_enabled()
                assert len(requests)==2 and requests[0]==requests[1] and requests[0]['host']==host and requests[0]['bot_id']==empty
                assert not errors and not writes,(errors,writes)
                assert page.locator('#bot-panel button:visible').evaluate_all('xs=>xs.every(x=>x.scrollWidth<=x.clientWidth+1)')
                page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
