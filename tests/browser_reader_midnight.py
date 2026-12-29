"""Run under xvfb-run against browser_reader_today_filter.py --serve --midnight.

Use a fresh --state for the local fixture and pass --base and --artifacts here.
The resume case activates a second Chromium target to produce native visibility events.
"""

import argparse
import base64
import itertools
import json
import os
import select
import subprocess
import tempfile
import time
from pathlib import Path

from browser_reader_bulk_persistence import storage
from browser_reader_today_filter import ROOT, VIEWS, fixture_guid, pick_source, select_view
from playwright.sync_api import expect, sync_playwright

AFTER = "2026-12-28T16:00:01Z"


def identities(view):
    return {(f"{view}-{source}", fixture_guid(f"{view}-{source}", variant)):
            f"{source.upper()}-{variant}"
            for source, variant in (("a", "old"), ("a", "new"), ("b", "new"))}


def visible(page, view="notification"):
    rows = page.locator("#article-list > [data-entry]:visible")
    keys = rows.evaluate_all("rows => rows.map(row => JSON.parse(row.dataset.entry))")
    return sorted(identities(view)[tuple(key)] for key in keys)


def snapshot(page):
    data = storage(page)
    lookup = identities("notification")

    def ids(rows):
        return sorted(lookup[row["feed_id"], row["guid"]] for row in rows)

    return {
        "instant": page.evaluate("new Date().toISOString()"),
        "visible": visible(page),
        "pending": ids([row for batch in data["bulk_pending"] for row in batch["keys"]]),
        "read": ids(data["read_state"]),
    }


def open_reader(browser, base, width, theme, errors):
    context = browser.new_context(
        viewport={"width": width, "height": 844 if width == 390 else 900},
        color_scheme=theme, timezone_id="Asia/Shanghai", service_workers="block",
    )

    def local_only(route):
        url = route.request.url
        if url.startswith(base + "/") and "/api/ai/" not in url:
            route.continue_()
        else:
            errors.append(url)
            route.abort()

    context.route("**/*", local_only)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.clock.install(time="2026-12-28T15:59:00Z")
    page.clock.pause_at("2026-12-28T15:59:58Z")
    page.goto(base + "/reader")
    expect(page.locator(".entry")).to_have_count(3)
    expect(page.locator("#refresh")).to_be_enabled()
    page.clock.run_for(1000)  # Let the idle callback request publication dates.
    expect(page.locator("#unread-summary")).to_have_text("3 篇未读")
    return page


def measure(browser, base, output, mode, width, errors):
    page = open_reader(browser, base, width, "light", errors)
    select_view(page, "notification")
    expect(page.locator(".entry")).to_have_count(3)
    page.locator("#today-filter").click()
    page.locator('[data-read-filter="unread"]').click()
    pick_source(page, "notification 来源 A")
    expect(page.locator(".entry")).to_contain_text("A-old")
    expect(page.locator("#unread-summary")).to_have_text("1 条通知 · 1 条未读")
    expect(page.locator("#article-list")).to_have_attribute("aria-busy", "false")
    page.evaluate("""() => {
      window.transitions = [];
      document.addEventListener('visibilitychange', e =>
        transitions.push([document.visibilityState, e.isTrusted]));
    }""")
    label = f"{width}-{mode}"

    def capture(step):
        data = snapshot(page)
        page.screenshot(path=output / f"{label}-{step}.png")
        return data

    result = {"before": capture("before")}
    if mode == "visible":
        page.clock.fast_forward(2000)
    elif mode == "resume":
        page.clock.set_system_time(AFTER)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    elif mode == "stale":
        page.clock.set_system_time(AFTER)
        assert visible(page) == ["A-old"]
        page.locator("#mark-workflow-read").click()
        expect(page.locator(".entry")).to_contain_text("A-new")
        expect(page.locator("#read-undo-toast")).to_be_hidden()
        result["guard"] = snapshot(page)
        assert not result["guard"]["pending"] and not result["guard"]["read"]
    elif mode == "render-split":
        page.evaluate("""() => {
          const NativeDate = Date;
          let armed = false;
          let reads = 0;
          const oldDay = NativeDate.parse('2026-12-28T15:59:59.999Z');
          const newDay = NativeDate.parse('2026-12-28T16:00:00.000Z');
          window.Date = new Proxy(NativeDate, {
            construct(target, args, newTarget) {
              if (args.length || !armed) return Reflect.construct(target, args, newTarget);
              return Reflect.construct(target, [++reads === 1 ? oldDay : newDay], newTarget);
            },
            get(target, property, receiver) {
              if (property === 'now') return () => armed && reads ? newDay : NativeDate.now();
              return Reflect.get(target, property, receiver);
            },
          });
          window.armDateSplit = () => { armed = true; reads = 0; };
          window.dateSplitReads = () => reads;
        }""")
        page.evaluate("armDateSplit()")
        page.locator('[data-read-filter="all"]').click()
        expect(page.locator(".entry")).to_contain_text("A-old")
        result["straddledRender"] = {
            "visible": visible(page),
            "dateReadsBeforeNow": page.evaluate("dateSplitReads()"),
            "now": page.evaluate("new Date().toISOString()"),
        }
        assert result["straddledRender"]["visible"] == ["A-old"]
        assert result["straddledRender"]["now"] == "2026-12-28T16:00:00.000Z"
        page.locator("#mark-workflow-read").click()
        expect(page.locator(".entry")).to_contain_text("A-new")
        expect(page.locator("#read-undo-toast")).to_be_hidden()
        result["guard"] = snapshot(page)
        assert result["guard"]["visible"] == ["A-new"]
        assert not result["guard"]["pending"] and not result["guard"]["read"]
        page.locator('[data-read-filter="unread"]').click()
        expect(page.locator(".entry")).to_contain_text("A-new")
    elif mode == "same-day":
        page.locator("#today-filter").click()
        expect(page.locator(".entry")).to_have_count(2)

    result["events"] = page.evaluate("transitions")
    result["click"] = capture("click")
    page.locator("#mark-workflow-read").click()
    expect(page.locator("#undo-read")).to_be_visible()
    expect(page.locator("#undo-read")).to_be_enabled()
    expect(page.locator(".entry")).to_have_count(0)
    result["bulk"] = capture("bulk")
    page.locator("#undo-read").click()
    expect(page.locator("#read-undo-toast")).to_be_hidden()
    expect(page.locator(".entry").first).to_be_visible()
    result["undo"] = capture("undo")
    page.context.close()
    return result


def verify(result, mode):
    expected = ["A-new", "A-old"] if mode == "same-day" else ["A-new"]
    events = [["visible", False]] if mode == "resume" else []
    assert result["events"] == events, result
    assert result["before"]["visible"] == ["A-old"], result
    assert result["click"]["visible"] == result["bulk"]["pending"] == expected, result
    assert result["bulk"]["visible"] == [], result
    assert result["undo"] == result["click"], result
    for key in ("before", "click", "bulk", "undo"):
        assert not result[key]["read"], result
        if key != "bulk":
            assert not result[key]["pending"], result


def matrix(browser, base, errors):
    results = {}
    for width in (390, 1440):
        for theme in ("light", "dark"):
            page = open_reader(browser, base, width, theme, errors)
            for view in VIEWS:
                select_view(page, view)
                cards = page.locator("#article-list > [data-entry]")
                expect(cards).to_have_count(3)
                before = visible(page, view)
                page.locator("#today-filter").click()
                expect(cards).to_have_count(1)
                today = visible(page, view)
                page.locator("#today-filter").click()
                expect(cards).to_have_count(3)
                restored = visible(page, view)
                assert before == restored == ["A-new", "A-old", "B-new"]
                assert today == ["A-old"]
                results[f"{width}-{theme}-{view}"] = [before, today, restored]
            page.context.close()
    return results


def native_resume(executable, base, output, width):
    """Use Chromium target activation to produce native trusted visibility events."""
    profile = tempfile.TemporaryDirectory(prefix="t776-chromium-", dir=output)
    log_path = output / f"native-{width}-chromium.log"
    read_fd, write_fd = os.pipe()
    out_fd, in_fd = os.pipe()
    command = [
        "bash", "-c", f"exec 3<&{read_fd} 4>&{in_fd}; exec \"$@\"",
        "bash", executable, "--user-data-dir=" + profile.name,
        "--remote-debugging-pipe", "--disable-background-networking", "--disable-sync",
        "--no-default-browser-check", "--no-first-run", "--disable-component-update",
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        "--disable-dev-shm-usage", "--no-sandbox", "about:blank",
    ]
    with log_path.open("w") as log:
        process = subprocess.Popen(
            command, pass_fds=(read_fd, in_fd), stdout=subprocess.DEVNULL, stderr=log,
        )
    os.close(read_fd)
    os.close(in_fd)
    buffer = b""
    identifiers = itertools.count(1)
    session_id = None
    errors = []

    def rpc(method, params=None, target_session=None):
        nonlocal buffer
        request_id = next(identifiers)
        message = {"id": request_id, "method": method, "params": params or {}}
        if target_session:
            message["sessionId"] = target_session
        os.write(write_fd, json.dumps(message).encode() + b"\0")
        while True:
            while b"\0" not in buffer:
                readable, _, _ = select.select([out_fd], [], [], 15)
                if not readable:
                    raise TimeoutError(f"Chromium DevTools timed out during {method}")
                chunk = os.read(out_fd, 65536)
                if not chunk:
                    raise RuntimeError("Chromium closed its DevTools pipe")
                buffer += chunk
            raw, buffer = buffer.split(b"\0", 1)
            response = json.loads(raw)
            if response.get("id") == request_id:
                if "error" in response:
                    raise RuntimeError(response["error"])
                return response.get("result", {})
            event = response.get("method")
            params = response.get("params", {})
            if event == "Runtime.exceptionThrown":
                errors.append(params["exceptionDetails"]["text"])
            elif event == "Runtime.consoleAPICalled" and params.get("type") == "error":
                errors.append("console " + str(params.get("args", []))[:300])
            elif event == "Network.requestWillBeSent":
                url = params.get("request", {}).get("url", "")
                if not url.startswith((base + "/", "data:", "about:")):
                    errors.append("external request " + url)
            elif event == "Network.responseReceived" and params.get("response", {}).get("status", 200) >= 400:
                errors.append("HTTP " + str(params["response"]["status"]) + " " + params["response"]["url"])

    def evaluate(expression):
        result = rpc("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "awaitPromise": True,
        }, session_id)
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"].get("text", "Runtime.evaluate failed"))
        return result.get("result", {}).get("value")

    def wait(expression):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if evaluate(expression):
                return
            time.sleep(0.025)
        raise AssertionError(f"Chromium condition timed out: {expression}")

    def click(selector, contains=""):
        target = evaluate(f"""(() => {{
          const selector = {json.dumps(selector)}, contains = {json.dumps(contains)};
          const element = [...document.querySelectorAll(selector)].find(node =>
            node.getClientRects().length && !node.disabled
            && (!contains || node.innerText.includes(contains)));
          if (!element) return null;
          const rect = element.getBoundingClientRect();
          const x = rect.x + rect.width / 2, y = rect.y + rect.height / 2;
          return {{x, y, hit: element.contains(document.elementFromPoint(x, y))}};
        }})()""")
        assert target and target["hit"], (selector, target)
        for event_type in ("mousePressed", "mouseReleased"):
            rpc("Input.dispatchMouseEvent", {
                "type": event_type, "x": target["x"], "y": target["y"],
                "button": "left", "clickCount": 1,
            }, session_id)
        time.sleep(0.12)

    def snapshot():
        data = evaluate("""(async () => {
          const request = indexedDB.open('rss-reader:read:v2', 1);
          const db = await new Promise((resolve, reject) => {
            request.onsuccess = () => resolve(request.result);
            request.onerror = () => reject(request.error);
          });
          const getAll = name => new Promise((resolve, reject) => {
            const query = db.transaction(name, 'readonly').objectStore(name).getAll();
            query.onsuccess = () => resolve(query.result);
            query.onerror = () => reject(query.error);
          });
          const [pending, read] = await Promise.all([getAll('bulk_pending'), getAll('read_state')]);
          return {
            instant: new Date().toISOString(),
            hidden: document.hidden,
            events: window.nativeVisibilityEvents,
            visible: [...document.querySelectorAll('#article-list .entry')]
              .map(node => JSON.parse(node.dataset.entry)),
            pending: pending.flatMap(batch => batch.keys.map(key => [key.feed_id, key.guid])),
            read: read.map(key => [key.feed_id, key.guid]),
          };
        })()""")
        lookup = identities("notification")

        def labels(keys):
            return sorted(lookup[tuple(key)] for key in keys)

        data["visible"] = labels(data["visible"])
        data["pending"] = labels(data["pending"])
        data["read"] = labels(data["read"])
        return data

    def capture(name):
        data = rpc("Page.captureScreenshot", {"format": "png"}, session_id)
        (output / f"native-{width}-{name}.png").write_bytes(base64.b64decode(data["data"]))

    result = {"width": width, "events": [], "errors": errors}
    try:
        version = rpc("Browser.getVersion").get("product")
        result["chromium"] = version
        target_id = rpc("Target.createTarget", {"url": "about:blank"})["targetId"]
        session_id = rpc("Target.attachToTarget", {
            "targetId": target_id, "flatten": True,
        })["sessionId"]
        rpc("Runtime.enable", target_session=session_id)
        rpc("Page.enable", target_session=session_id)
        rpc("Network.enable", target_session=session_id)
        rpc("Network.setBypassServiceWorker", {"bypass": True}, session_id)
        rpc("Emulation.setTimezoneOverride", {"timezoneId": "Asia/Shanghai"}, session_id)
        rpc("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": 844 if width == 390 else 900,
            "deviceScaleFactor": 1, "mobile": False,
        }, session_id)
        script = """(() => {
          const NativeDate = Date;
          let fixed = NativeDate.parse('2026-12-28T15:59:59Z');
          window.Date = class FixtureDate extends NativeDate {
            constructor(...args) { super(...(args.length ? args : [fixed])); }
            static now() { return fixed; }
          };
          window.advanceFixtureClock = () => { fixed += 2000; };
          window.nativeVisibilityEvents = [];
          document.addEventListener('visibilitychange', event =>
            nativeVisibilityEvents.push([
              event.isTrusted, document.visibilityState, document.hidden, new Date().toISOString()
            ]));
        })()"""
        rpc("Page.addScriptToEvaluateOnNewDocument", {"source": script}, session_id)
        rpc("Page.navigate", {"url": base + "/reader"}, session_id)
        wait('document.querySelectorAll("#article-list .entry").length === 3'
             ' && document.querySelector("#article-list").getAttribute("aria-busy") === "false"')
        if width >= 768:
            click('#view-rail [data-view="notification"]')
        else:
            click("#mobile-more-trigger")
            click('#mobile-more-views [data-view="notification"]')
        click("#today-filter")
        click("#toggle-workflows")
        click(".continuity-source-row", "notification 来源 A")
        click('[data-read-filter="unread"]')
        wait('document.querySelectorAll("#article-list .entry").length === 1')
        result["start"] = snapshot()
        assert result["start"]["visible"] == ["A-old"], result["start"]
        capture("start")

        background_id = rpc("Target.createTarget", {
            "url": "about:blank", "newWindow": False, "background": False,
        })["targetId"]
        rpc("Target.activateTarget", {"targetId": background_id})
        wait("document.hidden")
        evaluate("window.advanceFixtureClock()")
        rpc("Target.activateTarget", {"targetId": target_id})
        wait("!document.hidden")
        wait('document.querySelectorAll("#article-list .entry").length === 1')
        result["beforeClick"] = snapshot()
        capture("before-click")
        assert result["beforeClick"]["visible"] == ["A-new"], result["beforeClick"]
        assert [event[:3] for event in result["beforeClick"]["events"]] == [
            [True, "hidden", True], [True, "visible", False],
        ], result["beforeClick"]

        click("#mark-workflow-read")
        wait('document.querySelector("#undo-read").offsetWidth > 0'
             ' && !document.querySelector("#undo-read").disabled'
             ' && document.querySelector("#read-undo-toast").getAttribute("aria-busy") !== "true"')
        result["batch"] = snapshot()
        capture("batch")
        assert result["batch"]["pending"] == ["A-new"], result["batch"]
        assert result["beforeClick"]["visible"] == result["batch"]["pending"], result
        assert not {"A-old", "B-new"}.intersection(
            result["batch"]["pending"] + result["batch"]["read"]
        ), result["batch"]
        assert not result["batch"]["read"], result["batch"]
        click("#undo-read")
        wait('document.querySelector("#read-undo-toast").hidden')
        result["undo"] = snapshot()
        capture("undo")
        assert result["undo"]["visible"] == ["A-new"], result["undo"]
        assert result["batch"]["pending"] == result["undo"]["visible"], result
        assert not result["undo"]["pending"] and not result["undo"]["read"], result["undo"]
        result["events"] = result["undo"]["events"]
        click("#today-filter")
        click("#toggle-workflows")
        click(".continuity-source-row", "全部")
        click('[data-read-filter="all"]')
        wait('document.querySelectorAll("#article-list .entry").length === 3')
        result["unfilteredAfterUndo"] = evaluate("""[...document.querySelectorAll('#article-list .entry')]
          .map(node => ({
            id: JSON.parse(node.dataset.entry)[1],
            unread: node.classList.contains('unread'),
            read: node.classList.contains('read'),
          }))""")
        result["unfilteredAfterUndo"] = sorted(
            ({**row, "id": {
                fixture_guid("notification-a", "old"): "A-old",
                fixture_guid("notification-a", "new"): "A-new",
                fixture_guid("notification-b", "new"): "B-new",
            }[row["id"]]} for row in result["unfilteredAfterUndo"]),
            key=lambda row: row["id"],
        )
        assert [row["id"] for row in result["unfilteredAfterUndo"]] == [
            "A-new", "A-old", "B-new",
        ], result["unfilteredAfterUndo"]
        assert all(row["unread"] and not row["read"] for row in result["unfilteredAfterUndo"]), (
            result["unfilteredAfterUndo"]
        )
        capture("all-after-undo")
        rpc("Target.closeTarget", {"targetId": background_id})
        assert not errors, errors
        return result
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        os.close(write_fd)
        os.close(out_fd)
        profile.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    output = args.artifacts.resolve()
    assert not output.is_relative_to(ROOT)
    output.mkdir(parents=True, exist_ok=True)
    errors = []
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=False)
        report = {"chromium": browser.version, "timezone": "Asia/Shanghai", "errors": errors}
        for width in (1440, 390):
            for mode in ("visible", "render-split", "stale", "same-day"):
                result = measure(browser, args.base, output, mode, width, errors)
                print(width, mode, result, flush=True)
                verify(result, mode)
                report[f"{width}-{mode}"] = result
        report["matrix"] = matrix(browser, args.base, errors)
        browser.close()
        report["native_resume"] = {}
        for width in (1440, 390):
            result = native_resume(driver.chromium.executable_path, args.base, output, width)
            print("native", width, result, flush=True)
            report["native_resume"][str(width)] = result
    assert not errors, errors
    print("Today on/off:", len(report["matrix"]), "cases passed")
    (output / "results.json").write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
