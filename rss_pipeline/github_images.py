"""Keep public GitHub attachment images usable after signed CDN URLs expire."""

import re
from html import escape, unescape
from html.parser import HTMLParser

_IMAGE = re.compile(
    r"(?:https?:)?//private-user-images\.githubusercontent\.com/[0-9]+/[0-9]+-"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"\.(?:png|jpe?g|gif|webp|avif)", re.I,
)
_ATTRIBUTE = re.compile(r'''([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?''')


def github_image_url(value: str) -> str:
    path = value.split("?", 1)[0].split("#", 1)[0]
    if match := _IMAGE.fullmatch(path):
        return "https://github.com/user-attachments/assets/" + match[1].lower()
    return value


class _ImageLinks(HTMLParser):
    def __init__(self, markup: str) -> None:
        super().__init__(convert_charrefs=False)
        self.line_offsets = [0, *(match.end() for match in re.finditer("\n", markup))]
        self.edits: list[tuple[int, int, str]] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        attribute = {"a": "href", "img": "src"}.get(tag)
        if attribute is None:
            return
        line, column = self.getpos()
        start = self.line_offsets[line - 1] + column
        # Edit only the attribute's original character span. Preserve all other
        # markup, text, entities and code exactly, including escaped HTML examples.
        for match in _ATTRIBUTE.finditer(self.get_starttag_text()):
            if match[1].lower() != attribute:
                continue
            group = next((n for n in (2, 3, 4) if match[n] is not None), None)
            if group is None:
                continue
            value = unescape(match[group])
            if (stable := github_image_url(value)) != value:
                self.edits.append((start + match.start(group), start + match.end(group), escape(stable)))


def normalize_github_images(markup: str) -> str:
    if "private-user-images.githubusercontent.com" not in markup.lower():
        return markup
    parser = _ImageLinks(markup)
    parser.feed(markup)
    parser.close()
    for start, end, value in reversed(parser.edits):
        markup = markup[:start] + value + markup[end:]
    return markup
