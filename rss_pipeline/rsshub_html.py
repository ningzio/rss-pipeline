"""Retain RSSHub's reading structure after sanitizing, before AI actions run."""

import re
from html import escape
from urllib.parse import urlsplit

from lxml.html import Element, fragment_fromstring, tostring

# Keep only audited structural classes, on the elements that use them. Never
# import arbitrary source styles or classes into the reader's application shell.
STRUCTURAL_CLASSES = {
    "div": {"rsshub-quote", "rsshub-reply-context", "quote", "quoted"},
    "blockquote": {"rsshub-quote"},
    "p": {"rsshub-quote-author", "image-caption"},
    "img": {"emoji", "wp-smiley"},
}
_INLINE_AUTHOR = {"a", "b", "strong", "span", "img"}


def _author_line(quote, separator):
    """Split RSSHub's author + colon/en-space prefix without guessing at prose."""
    if quote.find("p[@class='rsshub-quote-author']") is not None:
        return None
    prefix, found, body = (quote.text or "").partition(separator)
    children = []
    if not found:
        for child in quote:
            if child.tag not in _INLINE_AUTHOR:
                return None
            children.append(child)
            prefix, found, body = (child.tail or "").partition(separator)
            if found:
                break
    if not found:
        return None
    author = Element("p", {"class": "rsshub-quote-author"})
    author.text = quote.text if children else prefix
    quote.text = None
    for child in children:
        author.append(child)
    if children:
        children[-1].tail = prefix
    author.tail = body
    quote.insert(0, author)
    return author


def _permalink(quote):
    # Also identifies stored pre-fix X quotes whose class has already been lost.
    # Require RSSHub's exact footer shape and a status URL, not a general <small>.
    for small in quote.iter("small"):
        if len(small) != 1 or small[0].tag != "a":
            continue
        anchor = small[0]
        href = anchor.get("href", "")
        url = urlsplit(href)
        if (url.scheme in {"http", "https"}
                and url.hostname in {"x.com", "twitter.com", "www.x.com", "www.twitter.com"}
                and re.fullmatch(r"/[^/]+/status/[0-9]+/?", url.path)
                and (small.text or "").strip() in {"Link:", "链接:", "链接："}
                and anchor.text_content().strip() == href
                and not (anchor.tail or "").strip()):
            return small, href
    return None


def normalize_rsshub_quotes(value: str) -> str:
    """Normalize sanitized quotes, including narrowly identifiable legacy X HTML.

    Retain the RSSHub class on a semantic blockquote so external RSS readers
    also get quote semantics. A linked author line replaces the noisy URL footer.
    Non-quote HTML and already normalized HTML are returned byte-for-byte.
    """
    if not any(marker in value for marker in ("rsshub-quote", 'class="quote"', "<small>")):
        return value
    root = fragment_fromstring(value, create_parent="div")
    changed = False
    for quote in reversed(list(root.iter("div", "blockquote"))):
        if quote is root:
            continue
        classes = set(quote.get("class", "").split())
        marked = bool(classes & {"rsshub-quote", "quote"})
        footer = _permalink(quote)
        if not marked and (quote.tag != "div" or not footer):
            continue
        # RSSHub readable=1 and Telegram wrap an existing blockquote. Flatten
        # only that redundant wrapper, leaving real nested quotations intact.
        if marked and quote.tag == "div":
            inner = quote.find("blockquote")
            if inner is not None and not (quote.text or "").strip() and all(
                child is inner or (
                    child.tag in {"br", "div"} and not len(child)
                    and not (child.text or "").strip() and not (child.tail or "").strip()
                )
                for child in quote
            ):
                for child in list(quote):
                    if child is not inner:
                        child.drop_tree()
                inner.drop_tag()
                changed = True
        author = _author_line(quote, ":" if "quote" in classes else ":\u2002")
        if not marked and author is None:
            continue
        if quote.tag != "blockquote" or quote.get("class") != "rsshub-quote":
            quote.tag = "blockquote"
            quote.set("class", "rsshub-quote")
            changed = True
        if author is not None:
            changed = True
            if footer:
                small, href = footer
                links = list(author.iter("a"))
                if links:
                    for link in links:
                        link.set("href", href)
                else:
                    link = Element("a", href=href, rel="noopener noreferrer")
                    link.text, author.text = author.text, None
                    for child in list(author):
                        link.append(child)
                    author.append(link)
                previous = small.getprevious()
                if previous is not None and previous.tag == "br" and not (previous.tail or "").strip():
                    previous.drop_tree()
                small.drop_tree()
        previous = quote.getprevious()
        if previous is not None and previous.tag == "hr" and not (previous.tail or "").strip():
            previous.drop_tree()
            changed = True
    if not changed:
        return value
    return escape(root.text or "", quote=False) + "".join(
        tostring(child, encoding="unicode", method="html") for child in root
    )
