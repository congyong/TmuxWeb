"""Click path-card actions in the console and verify the requested filesystem operation."""
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_tmux_web import TmuxWebTests


def main():
    fixture = TmuxWebTests()
    fixture.setUp()
    directory = "/workspace/example_project"
    dotted_directory = "/workspace/archive.md"
    document = "/workspace/notes.md"
    types = {directory: "dir", dotted_directory: "dir", document: "file"}
    try:
        with fixture.client as client, sync_playwright() as pw:
            fixture.login()
            browser = pw.chromium.launch()
            pane = dict(fixture.tmux.panes[0], number=4, provider="codex")
            for width in (1440, 1180, 1024, 900, 834, 768, 390):
                ctx = browser.new_context(viewport={"width":width,"height":844}, has_touch=width==390,
                                          service_workers="block")
                page = ctx.new_page()
                popups, downloads, reads, listings = [], [], [], []
                ctx.on("page", lambda popup: popups.append(popup))
                page.on("download", lambda item: downloads.append(item))
                def route(r):
                    url = urlsplit(r.request.url)
                    target = parse_qs(url.query).get("path", [""])[0]
                    if url.path == "/" or url.path.startswith("/assets/"):
                        res = client.get(url.path)
                        return r.fulfill(body=res.content, status=res.status_code, content_type=res.headers["content-type"])
                    if url.path == "/api/hosts":
                        return r.fulfill(json={"hosts":[{"id":"localhost","panes":[pane]}]})
                    if url.path.endswith("/transcript"):
                        return r.fulfill(json={"session_id":"example","provider":"codex","messages":[
                            {"id":"1","role":"assistant","text":"\n\n".join(types)}]})
                    if url.path.endswith("/files/stat"):
                        return r.fulfill(json={"exists":True,"kind":types[target],"path":target,"name":Path(target).name})
                    if url.path.endswith("/files"):
                        listings.append(target)
                        return r.fulfill(json={"path":target,"entries":[]})
                    if url.path.endswith(("/files/raw","/files/download")):
                        reads.append((url.path.rsplit("/",1)[-1],target))
                        return r.fulfill(body="# Notes",content_type="text/plain")
                    return r.fulfill(json={"items":[],"panes":[],"messages":[],"prefs":{}})
                ctx.route("**/*",route)
                ctx.route_web_socket("**/*",lambda ws:None)
                page.goto("http://tmuxweb.test/?pane=%254")
                card = page.locator(".plink-card")
                for path in (document, dotted_directory, directory):
                    link = page.locator(f'.plink[data-plink-path="{path}"]')
                    link.hover()
                    expect(card.locator(".plink-card-name")).to_have_text(Path(path).name)
                    if path == document:
                        expect(card.get_by_role("button",name="下载")).to_be_visible()
                        card.get_by_role("button",name="预览").click()
                        expect(page.locator("#md-body")).to_contain_text("Notes")
                        page.locator("#md-close").click()
                        continue
                    expect(card.get_by_role("button",name="下载")).to_have_count(0)
                    button = card.get_by_role("button",name="打开目录")
                    assert button.evaluate("b=>b.scrollWidth<=b.clientWidth+1")
                    button.click()
                    expect(page.locator("#file-path")).to_have_value(path)
                    expect(page.locator("#file-panel")).to_be_in_viewport()
                    if path == dotted_directory and width <= 768:
                        page.keyboard.press("Escape")
                        if page.locator("#sidebar").evaluate("s=>s.classList.contains('open')"):
                            page.mouse.click(width-3, 200)
                assert listings.count(directory)==listings.count(dotted_directory)==1, listings
                assert reads==[("raw",document)] and not downloads and not popups, (reads, downloads, popups)
                ctx.close()
                print(f"{width}px pass",flush=True)
            browser.close()
    finally:
        fixture.tearDown()


if __name__=="__main__":
    main()
