"""Browse committed user turns in the loaded transcript without walking the entire history or opening another page."""
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture=TmuxWebTests()
    fixture.setUp()
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            pane=dict(fixture.tmux.panes[0],number=4,title="长对话",provider="hermes")
            received={"id":"relay","role":"user","text":"来自另一个会话的通知",
                      "relay_receipt":{"id":"test-relay","parent":"%8","child":pane["id"],"question":"转交记录"}}
            messages=[{"id":f"m-{i}","role":"user" if i%2==0 else "assistant","timestamp":1699790400+i,
                       "text":f"检查色彩输出 {i} "+("完整性 "*35 if i%2==0 else "数据已经比对。")} for i in range(280)]
            browser=pw.chromium.launch()
            for width in (1440,1180,1024,900,834,768,390):
                page=browser.new_page(viewport={"width":width,"height":844},has_touch=width==390,service_workers="block")
                errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                network=[]
                def route(r):
                    path=urlsplit(r.request.url).path
                    if path=="/" or path.startswith("/assets/"):
                        res=client.get(path)
                        return r.fulfill(body=res.content,status=res.status_code,content_type=res.headers["content-type"])
                    network.append(path)
                    if path=="/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","name":"测试","panes":[pane]}]})
                    if path.endswith("/transcript"):
                        return r.fulfill(json={"provider":"hermes","session_id":"local","signature":"fixed","messages":messages+[received]})
                    return r.fulfill(json={"items":[],"prefs":{},"panes":[],"messages":[]})
                page.route("**/*",route)
                page.route_web_socket("**/*",lambda ws:None)
                page.goto("http://tmuxweb.test/?pane=%254")
                expect(page.locator("#transcript-messages .chat-message")).to_have_count(281)
                page.locator("#chat-search-button").click()
                toggle=page.locator("#cs-turns")
                turns=page.locator("#cs-turn-list button")
                expect(turns).to_have_count(0)
                (toggle.tap if width==390 else toggle.click)()
                expect(turns).to_have_count(16)
                expect(turns.first).to_contain_text("检查色彩输出 278")
                expect(page.locator("#cs-turn-count")).to_have_text("1–16 / 140")
                assert turns.first.evaluate("el=>el.textContent.length<=160")
                at_rest=page.locator("#scroll").bounding_box()
                assert at_rest["height"]>90
                page.locator("#cs-older").click()
                expect(turns.first).to_be_focused()
                expect(page.locator("#cs-turn-count")).to_have_text("17–32 / 140")
                expect(turns.first).to_contain_text("检查色彩输出 246")
                turns.first.press("Escape")
                expect(toggle).to_be_focused()
                expect(turns).to_have_count(0)
                toggle.click()
                page.locator("#cs-older").click()
                entry=turns.nth(3)
                mid=entry.get_attribute("data-message")
                entry.click()
                row=page.locator(f'#transcript-messages [data-id="{mid}"]')
                expect(row).to_be_focused()
                expect(page.locator("#chat-search")).to_be_hidden()
                delta=row.bounding_box()["y"]-page.locator("#scroll").bounding_box()["y"]
                assert abs(delta-12)<3,(width,delta)
                expect(page.locator("#jump")).to_be_visible()
                page.locator("#chat-search-button").click()
                field=page.locator("#cs-input")
                field.fill("色彩")
                expect(toggle).to_be_hidden()
                expect(page.locator("#cs-next")).to_be_visible()
                expect(page.locator("#cs-count")).to_contain_text("/ 280")
                field.fill("")
                expect(toggle).to_be_visible()
                expect(page.locator("#cs-next")).to_be_hidden()
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                assert page.locator("*").count()<=12000
                assert not any(p.endswith(("/keys","/send","/input")) or "/outline" in p for p in network)
                assert not errors,errors
                page.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
