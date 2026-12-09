"""Compare the mobile article column and paragraph wrapping in Chromium and WebKit.

Run against the isolated synthetic reader fixture with browser-venv:
  python tests/browser_reader_webkit_wrap.py --base-url http://127.0.0.1:8826
"""

import json
import re

from playwright.sync_api import expect, sync_playwright

ARTICLE_HTML = """
<p>Google 正式发布 Nano Banana 3，带来更自然的图像生成效果和更稳定的文字渲染能力。产品可理解复杂指令，并在连续编辑时保留人物、构图与画面风格。</p>
<p>The model follows detailed prompts with improved consistency across multiple edits. Google says the update is rolling out to users today, with additional availability planned for developers.</p>
<p>在真实使用中，生成的图片可以继续修改细节。用户可以改变光线、背景和镜头角度，同时保留原有主体，不必从头重新生成整张图片。</p>
"""


def read_article(page, base_url):
    page.goto(base_url + "/reader", wait_until="networkidle")
    expect(page.locator("#refresh")).to_be_enabled()
    page.locator(".entry").first.click()
    expect(page.locator("#reader-layer")).to_have_class(re.compile("continuity-reader"))
    expect(page.locator("#reader-loading")).to_be_hidden()
    page.evaluate("""async html => {
      await document.fonts.ready;
      document.querySelector('#article-title').textContent = 'Google 发布 Nano Banana 3';
      document.querySelector('#article-content').innerHTML = html;
    }""", ARTICLE_HTML)
    return page.evaluate("""() => {
      const dialog = document.querySelector('#reader-layer');
      const scroller = document.querySelector('#article-view');
      const article = document.querySelector('.reader-article');
      const paragraph = document.querySelector('#article-content p');
      const rect = e => {
        const r = e.getBoundingClientRect();
        return {left:r.left, right:r.right, width:r.width};
      };
      const range = document.createRange();
      range.selectNodeContents(paragraph);
      return {
        viewport:{width:innerWidth,height:innerHeight,documentWidth:document.documentElement.scrollWidth},
        dialog:rect(dialog), scroller:rect(scroller),
        scrollerClientWidth:scroller.clientWidth, scrollerScrollWidth:scroller.scrollWidth,
        article:rect(article),
        paragraphTextWrap:getComputedStyle(paragraph).textWrap,
        firstParagraphLineRights:[...range.getClientRects()].map(line => line.right)
      };
    }""")


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    args = parser.parse_args()
    results = {}
    with sync_playwright() as playwright:
        for name, engine in (("chromium", playwright.chromium), ("webkit", playwright.webkit)):
            browser = engine.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 402, "height": 874}, is_mobile=True, has_touch=True,
                device_scale_factor=1, service_workers="block", reduced_motion="reduce",
            )
            page = context.new_page()
            metrics = read_article(page, args.base_url.rstrip("/"))
            assert metrics["article"]["left"] == 20, (name, metrics)
            assert metrics["article"]["right"] == 382, (name, metrics)
            assert metrics["article"]["width"] == 362, (name, metrics)
            assert metrics["scrollerScrollWidth"] <= metrics["scrollerClientWidth"], (name, metrics)
            assert metrics["viewport"]["documentWidth"] == 402, (name, metrics)
            if name == "webkit":
                assert metrics["paragraphTextWrap"] == "wrap", metrics
            else:
                assert metrics["paragraphTextWrap"] == "pretty", metrics
            assert min(metrics["firstParagraphLineRights"][:-1]) >= 347, (name, metrics)
            results[name] = {"version": browser.version, **metrics}
            context.close()
            browser.close()
    print(json.dumps({"viewport": {"width": 402, "height": 874}, "results": results}, indent=2))


if __name__ == "__main__":
    main()
