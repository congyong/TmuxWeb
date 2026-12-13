"""Answer a Claude Code question dialog from Chat: one choice, several ticks, then the review."""
from pathlib import Path
import sys
from unittest.mock import patch

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.fixtures.terminal_browser import open_chat
from tests.test_federation import federation_app, memory_stores
from tests.test_chat_answers import AskBackend

QUESTIONS = [("Color", "Which color?", ["Red", "Green", "Blue"], False),
             ("Fruits", "Which fruits?", ["Apple", "Banana", "Cherry"], True)]


@patch("terminal_selection.runtime_identity.foreground_stamp", return_value="fixture/1")
def main(_stamp):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1440, 1180, 1024, 900, 834, 768, 390):
            backend = AskBackend(QUESTIONS)
            with TestClient(federation_app(backend, *memory_stores())) as client:
                client.post("/login", data={"password": "unit-test-admin-password"})
                page = open_chat(browser, client, "%4", width)
                card = page.locator("#cursor-chat")
                press = (lambda target: target.tap()) if width == 390 else (lambda target: target.click())

                def submit(name):
                    button = card.get_by_role("button", name=name)
                    expect(button).to_be_enabled()
                    with page.expect_response(lambda r: r.url.endswith("/position") and r.ok) as posted:
                        press(button)
                    assert posted.value.json()["confirmed"] is True

                # One choice: pick it and confirm, without touching the terminal.
                expect(card.get_by_role("heading")).to_have_text("Which color?")
                expect(card.locator("label:visible")).to_have_count(4)
                expect(card.locator("input").nth(3)).to_be_disabled()
                press(card.locator("input").nth(2))
                assert not backend.position_keys
                submit("确认提交")
                assert backend.position_keys == ["Down", "Down", "Enter"]

                # Several ticks: the row that confirms them is not offered as an answer.
                expect(card.get_by_role("heading")).to_have_text("Which fruits?", timeout=12000)
                expect(card.locator("label:visible")).to_have_count(4)
                expect(card.get_by_text("Next")).to_be_hidden()
                press(card.locator("input").nth(0))
                press(card.locator("input").nth(2))
                assert card.evaluate("""el=>[el,...el.querySelectorAll('label:not([hidden]),button:not([hidden]),small')].every(
                    x=>x.scrollWidth<=x.clientWidth+1 && x.getBoundingClientRect().right<=innerWidth+1)""")
                backend.position_keys.clear()
                submit("提交回答")
                assert backend.position_keys == ["Space", "Down", "Down", "Space", "Down", "Down", "Enter"]

                # The review lists what will be sent.
                expect(card.get_by_role("heading")).to_have_text("确认提交这些回答？", timeout=12000)
                expect(card.locator("pre")).to_contain_text("Color:")
                submit("确认提交")
                assert backend.dialog.result == ["Blue", ["Apple", "Cherry"]]
                assert not backend.sent and not backend.keys
                expect(card).to_be_hidden(timeout=12000)
                page.close()
            print(f"{width}px pass", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
