"""Visible Continuity controls and strict browser error accounting for probes."""

from urllib.parse import urlsplit

from playwright.sync_api import expect


def refresh(page):
    button = page.locator("#continuity-refresh")
    expect(button).to_be_visible()
    button.click()
    expect(button).to_be_enabled()
    expect(button).to_have_attribute("aria-busy", "false")


def close_reader(page):
    # Keyboard focus reveals auto-hiding chrome before the ordinary pointer click.
    back = page.locator("#back-to-list")
    back.focus()
    back.click()
    expect(page.locator("#reader-layer")).to_be_hidden()


def open_sources(page):
    expect(page.locator("#reader-layer")).to_be_hidden()
    panel = page.locator("#continuity-source-index")
    if not panel.is_visible():
        toggle = page.locator("#toggle-workflows")
        toggle.focus()
        toggle.click()
    expect(panel).to_be_visible()
    return panel


def choose_source(page, title):
    panel = open_sources(page)
    panel.get_by_role("button").filter(
        has=page.locator(".source-index-name", has_text=title),
    ).click()
    expect(panel).to_be_hidden()


class BrowserErrors:
    """Only named synthetic HTTP/network failures may produce console errors.

    Attach to the context so popups and cross-tab synchronization are covered too.
    Expected failures remain in the result instead of being silently discarded.
    """

    def __init__(self, context, *, http=(), network=()):
        self.http = set(http)
        self.network = set(network)
        self.page_errors = []
        self.console_errors = []
        self.expected_errors = []
        context.on("page", self.watch)
        for page in context.pages:
            self.watch(page)

    def watch(self, page):
        page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        page.on("console", self.console)

    def console(self, message):
        if message.type != "error":
            return
        path = urlsplit(message.location.get("url", "")).path
        record = {"url": message.location.get("url"), "text": message.text}
        if any(path == endpoint and str(status) in message.text for endpoint, status in self.http):
            self.expected_errors.append(record)
        elif path in self.network and any(code in message.text for code in (
            "net::ERR_INTERNET_DISCONNECTED", "net::ERR_FAILED", "net::ERR_ABORTED",
        )):
            self.expected_errors.append(record)
        else:
            self.console_errors.append(record)

    def result(self):
        assert not self.page_errors, self.page_errors
        assert not self.console_errors, self.console_errors
        return {"page_errors": self.page_errors, "console_errors": self.console_errors,
                "expected_console_errors": self.expected_errors}
