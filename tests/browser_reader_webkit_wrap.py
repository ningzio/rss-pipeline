"""Compare the mobile article column and paragraph wrapping in Chromium and WebKit.

Run against the isolated synthetic reader fixture with browser-venv:
  python tests/browser_reader_webkit_wrap.py --base-url http://127.0.0.1:8826
Optional --baseline-css compares the unmodified main stylesheet with the fix.
Save --artifacts outside the repository for screenshots and measurement JSON.
"""

import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

# Synthetic mixed-script sample; no production article or configuration is read.
ARTICLE_HTML = """
<p>Google 正式发布 Nano Banana 3，带来更自然的图像生成效果和更稳定的文字渲染能力。产品可理解复杂指令，并在连续编辑时保留人物、构图与画面风格。</p>
<p>The model follows detailed prompts with improved consistency across multiple edits. Google says the update is rolling out to users today, with additional availability planned for developers.</p>
<p>在真实使用中，生成的图片可以继续修改细节。用户可以改变光线、背景和镜头角度，同时保留原有主体，不必从头重新生成整张图片。</p>
"""
SCREENSHOT_CSP_ERROR = (
    "Refused to apply a stylesheet because its hash, its nonce, or 'unsafe-inline' "
    "does not appear in the style-src directive of the Content Security Policy."
)


def read_article(page, base_url):
    page.goto(base_url + "/reader", wait_until="networkidle")
    expect(page.locator("#refresh")).to_be_enabled()
    page.locator(".entry").first.click()
    expect(page.locator("#reader-layer")).to_have_class(re.compile("continuity-reader"))
    expect(page.locator("#reader-loading")).to_be_hidden()
    page.evaluate("""async html => {
      document.querySelector('#article-title').textContent = 'Google 发布 Nano Banana 3';
      document.querySelector('#article-content').innerHTML = html;
      await document.fonts.ready;
      document.activeElement?.blur();
      document.querySelector('#article-view').scrollTop = 0;
      await new Promise(requestAnimationFrame);
    }""", ARTICLE_HTML)
    return measure_article(page)


def measure_article(page):
    return page.evaluate("""() => {
      const dialog = document.querySelector('#reader-layer');
      const scroller = document.querySelector('#article-view');
      const article = document.querySelector('.reader-article');
      const paragraph = document.querySelector('#article-content p');
      const rect = e => {
        const r = e.getBoundingClientRect();
        return {left:r.left, right:r.right, width:r.width};
      };
      const paragraphs = [...document.querySelectorAll('#article-content p')].map(p => {
        const range = document.createRange();
        range.selectNodeContents(p);
        return {textWrap:getComputedStyle(p).textWrap,
          lines:[...range.getClientRects()].map(line => ({
            left:line.left, right:line.right, width:line.width
          }))};
      });
      const dialogStyle = getComputedStyle(dialog);
      return {
        viewport:{width:innerWidth,height:innerHeight,documentWidth:document.documentElement.scrollWidth},
        dialog:rect(dialog), scroller:rect(scroller),
        scrollerClientWidth:scroller.clientWidth, scrollerScrollWidth:scroller.scrollWidth,
        scrollbarGutter:getComputedStyle(scroller).scrollbarGutter,
        dialogStyle:{maxWidth:dialogStyle.maxWidth, marginLeft:dialogStyle.marginLeft,
          marginRight:dialogStyle.marginRight, paddingLeft:dialogStyle.paddingLeft,
          paddingRight:dialogStyle.paddingRight},
        article:rect(article),
        paragraphTextWrap:getComputedStyle(paragraph).textWrap,
        firstParagraphLineRights:paragraphs[0].lines.map(line => line.right),
        paragraphs
      };
    }""")


def check_geometry(metrics, width):
    article = metrics["article"]
    assert article["left"] == width - article["right"], metrics
    assert metrics["dialog"] == {"left": 0, "right": width, "width": width}, metrics
    assert metrics["scrollerScrollWidth"] <= metrics["scrollerClientWidth"], metrics
    assert metrics["viewport"]["documentWidth"] == width, metrics
    if width == 402:
        assert article == {"left": 20, "right": 382, "width": 362}, metrics
        assert metrics["scrollbarGutter"] == "auto", metrics
    else:
        assert article["width"] == 720, metrics


def compare_lines(actual, expected, count=None):
    for paragraph, reference in zip(actual["paragraphs"][:count], expected["paragraphs"][:count],
                                    strict=True):
        for line, other in zip(paragraph["lines"], reference["lines"], strict=True):
            assert abs(line["right"] - other["right"]) < 1, (line, other)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--baseline-css", type=Path)
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    baseline = args.baseline_css.read_text() if args.baseline_css else None
    if args.artifacts:
        args.artifacts.mkdir(parents=True, exist_ok=True)
    results = {}
    with sync_playwright() as playwright:
        for name, engine in (("chromium", playwright.chromium), ("webkit", playwright.webkit)):
            browser = engine.launch(headless=True)
            results[name] = {"version": browser.version, "cases": {}}
            for width, height in ((402, 874), (1440, 900)):
                for scheme in ("light", "dark"):
                    label = f"{width}-{scheme}"
                    phases = results[name]["cases"][label] = {}
                    for phase in (("before", "wrapControl", "after") if baseline else ("after",)):
                        context = browser.new_context(
                            viewport={"width": width, "height": height},
                            is_mobile=width == 402, has_touch=width == 402,
                            color_scheme=scheme, device_scale_factor=1,
                            service_workers="block", reduced_motion="reduce",
                        )
                        page = context.new_page()
                        errors = []
                        console_errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.on("console", lambda msg: console_errors.append(msg.text)
                                if msg.type == "error" else None)
                        if phase != "after":
                            css = baseline
                            if phase == "wrapControl":
                                css += "\n.continuity-reader .prose p { text-wrap:wrap; }\n"
                            page.route(re.compile(r"/reader/assets/continuity\.css(?:\?|$)"),
                                       lambda route: route.fulfill(content_type="text/css",
                                                                  body=css))
                        metrics = read_article(page, args.base_url.rstrip("/"))
                        check_geometry(metrics, width)
                        assert not errors and not console_errors, (errors, console_errors)
                        if args.artifacts and phase != "wrapControl":
                            page.screenshot(path=str(args.artifacts / f"{phase}-{name}-{label}.png"))
                            # Playwright's WebKit screenshot helper inserts `body {}` to
                            # sync animations. Keep CSP intact and record its rejection.
                            assert not console_errors or (name == "webkit" and
                                                          console_errors == [SCREENSHOT_CSP_ERROR])
                            metrics["screenshotConsoleErrors"] = console_errors.copy()
                            console_errors.clear()
                        expected_wrap = ("wrap" if phase == "wrapControl" or
                                         phase == "after" and name == "webkit" else "pretty")
                        assert all(p["textWrap"] == expected_wrap for p in metrics["paragraphs"])
                        if phase == "after" and width == 402:
                            assert min(metrics["firstParagraphLineRights"][:-1]) >= 347, metrics
                        phases[phase] = metrics
                        assert not errors and not console_errors, (name, label, phase, errors,
                                                                   console_errors)
                        metrics["errors"] = errors
                        metrics["consoleErrors"] = console_errors
                        context.close()
                    if baseline:
                        for element in ("article", "dialog", "scroller"):
                            assert (phases["before"][element] == phases["wrapControl"][element]
                                    == phases["after"][element])
                        reference = phases["wrapControl"] if name == "webkit" else phases["before"]
                        compare_lines(phases["after"], reference)
                        if name == "webkit" and width == 402:
                            # The baseline reproduces early line ends despite identical columns.
                            assert min(phases["before"]["firstParagraphLineRights"][:-1]) < 347
            browser.close()
    for label, phases in results["webkit"]["cases"].items():
        if label.startswith("402-"):
            compare_lines(phases["after"], results["chromium"]["cases"][label]["after"], count=1)
    report = json.dumps({"results": results}, indent=2)
    if args.artifacts:
        (args.artifacts / "measurements.json").write_text(report + "\n")
    print(report)


if __name__ == "__main__":
    main()
