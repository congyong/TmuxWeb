"""Share visitors use the ordinary console. A fixture backend serves real sockets; no real pane is touched."""
from pathlib import Path
import socket
import sys
import threading
import time
from urllib.parse import quote

from playwright.sync_api import expect, sync_playwright
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.test_share_console import ShareConsoleTests
from tmuxweb import bot_home

WIDTHS = (1440, 1180, 1024, 900, 834, 768, 390)


def serve(app):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
    threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return server, "http://127.0.0.1:%d" % listener.getsockname()[1]


def until(check, what):
    deadline = time.monotonic() + 8
    while not check():
        assert time.monotonic() < deadline, what
        time.sleep(0.1)


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")


def open_page(browser, width, errors):
    page = browser.new_page(viewport={"width": width, "height": 800}, service_workers="block")
    page.on("pageerror", lambda error: errors.append(str(error)))
    return page


def pane_share(browser, fixture, origin, width, errors):
    backend = fixture.backend
    backend.sent.clear()
    backend.keys.clear()
    page = open_page(browser, width, errors)
    page.goto(origin + fixture.share("full-%d" % width, allow_terminal=True, password="guest"))
    page.get_by_label("分享密码").fill("guest")
    page.get_by_role("button", name="进入").click()
    # The same Chat as the owner's console, scoped to the one shared pane.
    expect(page.locator("#transcript-messages")).to_contain_text("欢迎")
    expect(page.locator("#share-bar")).to_contain_text("可输入")
    for owner_only in ("#share-button", "#files-toggle", "#settings-open", "#pane-close", "#attach", "#project-view"):
        expect(page.locator(owner_only)).to_be_hidden()
    # The same terminal view, fed by the share's own socket.
    page.locator("#terminal-mode-button").click()
    expect(page.locator("#terminal-host .xterm")).to_be_visible()
    expect(page.locator("#terminal-host .xterm-rows")).to_contain_text("Ask Codex")
    page.evaluate("window.dispatchEvent(new Event('resize'))")
    enter = page.locator("#terminal-keys button", has_text="Enter").first
    if enter.is_visible():
        enter.click()
    else:
        page.locator("#terminal-host .xterm").click()
        page.keyboard.press("Enter")
    until(lambda: ("%4", "Enter") in backend.keys, "terminal key was not delivered")
    # Back to Chat. A phone folds the top bar away after sending, so the message goes last.
    page.locator("#chat-mode").click()
    page.locator("#input").fill("hello share")
    page.locator("#send").click()
    until(lambda: ("%4", "hello share", True) in backend.sent, "chat message was not delivered")
    fits(page)
    page.close()

    page = open_page(browser, width, errors)
    page.goto(origin + fixture.share("view-%d" % width, allow_input=False))
    expect(page.locator("#transcript-messages")).to_contain_text("欢迎")
    expect(page.locator("#share-bar")).to_contain_text("只读")
    for absent in ("#input", "#terminal-mode-button", "#live-tail"):
        expect(page.locator(absent)).to_be_hidden()
    fits(page)
    page.close()


def bot_share(browser, fixture, origin, width, errors):
    backend = fixture.backend
    backend.sent.clear()
    url = fixture.owner.post(fixture.invite, json={}).json()["url"]
    page = open_page(browser, width, errors)
    page.goto(origin + url)
    if width <= 760:
        page.locator("#menu").click()
    expect(page.locator("#bot-list")).to_contain_text("Demo")
    page.locator("#bot-manage").click()
    actions = page.locator("#bot-manager-list button")
    expect(actions).to_have_text(["Soul", "User", "Memory"])
    for index, kind in enumerate(("soul", "user", "memory")):
        actions.nth(index).click()
        expect(page.locator("#bot-text")).to_be_enabled()
        page.locator("#bot-text").fill("%s shared %d" % (kind, width))
        page.locator("#bot-submit").click()
        expect(page.locator("#bot-dialog")).to_be_hidden()
        assert bot_home.document(fixture.bot["id"], kind)["content"] == "%s shared %d" % (kind, width)
    page.locator("#bot-manager-close").click()
    before = len(backend.panes)
    page.locator("#bot-list .bot-plus").click()
    page.wait_for_url("**/share/bot-*?pane=*")
    expect(page.locator("#transcript-messages")).to_contain_text("欢迎")
    assert len(backend.panes) == before + 1
    chat = backend.panes[-1]["id"]
    if width <= 760:
        page.locator("#menu").click()
    page.locator("#bot-list .bot-chat-row button").click()
    page.locator("#bot-name").fill("访客改名")
    page.locator("#bot-submit").click()
    expect(page.locator("#bot-list .bot-chat-row a")).to_have_text("访客改名")
    if width <= 760:
        page.locator("#sidebar-close").click()
    page.locator("#terminal-mode-button").click()
    expect(page.locator("#terminal-host .xterm-rows")).to_contain_text("Ask Codex")
    page.locator("#chat-mode").click()
    page.locator("#input").fill("hi bot")
    page.locator("#send").click()
    desktop = page.locator("#pane-close").is_visible()     # the phone top bar has no close button, for the owner too
    if desktop:
        page.locator("#pane-close").click()
        page.locator("#pane-close-cancel").click()
    assert len(backend.panes) == before + 1
    until(lambda: (chat, "hi bot", True) in backend.sent, "Bot chat message was not delivered")
    if desktop:
        page.locator("#pane-close").click()
        page.locator("#pane-close-confirm").click()
    else:
        assert page.request.delete(origin + url + "/c/api/panes/" + quote(chat, safe="")).ok
    until(lambda: len(backend.panes) == before, "the Chat was not closed")
    fits(page)
    page.close()

    page = open_page(browser, width, errors)
    page.goto(origin + fixture.owner.post(fixture.invite, json={"writable": False}).json()["url"])
    if width <= 760:
        page.locator("#menu").click()
    expect(page.locator("#bot-list")).to_contain_text("Demo")
    expect(page.locator("#bot-list .bot-plus")).to_be_hidden()
    page.locator("#bot-manage").click()
    page.locator("#bot-manager-list button").first.click()
    expect(page.locator("#bot-text")).to_have_value("soul shared %d" % width)
    expect(page.locator("#bot-submit")).to_be_hidden()
    fits(page)
    page.close()


def main():
    fixture = ShareConsoleTests()
    fixture.setUp()
    server, origin = serve(fixture.owner.app)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width in WIDTHS:
                errors = []
                pane_share(browser, fixture, origin, width, errors)
                bot_share(browser, fixture, origin, width, errors)
                assert not errors, errors
                print(f"{width}px pass", flush=True)
            browser.close()
    finally:
        server.should_exit = True
        fixture.doCleanups()


if __name__ == "__main__":
    main()
