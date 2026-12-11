"""Translate bounded HTML fragments, preserving the source markup and code."""

import re
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser

from . import ActionContext

# A conservative character budget, independent of a provider's token counter.
# Oversized containers are opened locally and their children translated in order.
MAX_CHUNK_CHARS = 4000
_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
_PROTECTED = {"pre", "code", "script", "style"}


class TranslationValidationError(ValueError):
    """A content-free reason suitable for generation diagnostics."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"translation validation failed ({reason})")


@dataclass
class _Element:
    tag: str = ""
    start: str = ""
    end: str = ""
    attrs: tuple = ()
    children: list["str | _Element"] = field(default_factory=list)

    def render(self) -> str:
        return self.start + "".join(_render(child) for child in self.children) + self.end


def _render(node: str | _Element) -> str:
    return node if isinstance(node, str) else node.render()


class _HTML(HTMLParser):
    def __init__(self, source: str):
        super().__init__(convert_charrefs=False)
        self.root = _Element()
        self.stack = [self.root]
        self.source = source
        # HTMLParser counts only LF, rather than every Unicode line separator.
        self.offsets = [0] + [match.end() for match in re.finditer("\n", source)]
        self.feed(source)
        self.close()
        if len(self.stack) != 1:
            raise ValueError("unclosed translation HTML")

    def handle_starttag(self, tag, attrs):
        node = _Element(tag, self.get_starttag_text(), attrs=tuple(sorted(attrs)))
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(
            _Element(tag, self.get_starttag_text(), attrs=tuple(sorted(attrs)))
        )

    def handle_endtag(self, tag):
        if len(self.stack) == 1 or self.stack[-1].tag != tag:
            raise ValueError("unbalanced translation HTML")
        offset = self._offset()
        self.stack.pop().end = self.source[offset : self.source.index(">", offset) + 1]

    def _offset(self):
        line, column = self.getpos()
        return self.offsets[line - 1] + column

    def handle_data(self, data):
        children = self.stack[-1].children
        if children and isinstance(children[-1], str):
            children[-1] += data
        else:
            children.append(data)

    def handle_entityref(self, name):
        self._entity(name, "&")

    def handle_charref(self, name):
        self._entity(name, "&#")

    def _entity(self, name, prefix):
        offset = self._offset()
        end = offset + len(prefix) + len(name)
        if self.source[end : end + 1] == ";":
            end += 1
        self.handle_data(self.source[offset:end])

    def handle_comment(self, data):
        self.stack[-1].children.append(_Element("!comment", f"<!--{data}-->"))


def _significant(node: _Element) -> list[str | _Element]:
    return [
        child for child in node.children if not isinstance(child, str) or unescape(child).strip()
    ]


def _structure(node: str | _Element):
    if isinstance(node, str):
        return "text"
    if node.tag in _PROTECTED or node.tag == "!comment":
        return node.render()
    # Sanitized feeds can retain class="". A model may omit this inert
    # attribute, or serialize it as class/class=" ". Ignore it only when it
    # has no HTML class tokens; _restore still uses every original attribute.
    # Nonempty classes, links, image hints and all other attributes stay strict.
    attrs = tuple((name, value) for name, value in node.attrs
                  if name != "class" or (value or "").strip(" \t\n\f\r"))
    return node.tag, attrs, bool(node.end), tuple(map(_structure, _significant(node)))


def _whitespace(source: str, translated: str) -> str:
    start = len(source) - len(source.lstrip())
    end = len(source.rstrip())
    return source[:start] + translated.strip() + source[end:]


def _restore(source: _Element, translated: _Element) -> str:
    """Keep original tag spelling, attributes, code, and surrounding whitespace."""
    if source.tag in _PROTECTED or source.tag == "!comment":
        return source.render()
    replacements = iter(_significant(translated))
    content = []
    for child in source.children:
        if isinstance(child, str) and not unescape(child).strip():
            content.append(child)
        else:
            replacement = next(replacements)
            content.append(
                _whitespace(child, replacement)
                if isinstance(child, str)
                else _restore(child, replacement)
            )
    return source.start + "".join(content) + source.end


def _has_prose(node: str | _Element) -> bool:
    if isinstance(node, str):
        return bool(unescape(node).strip())
    return node.tag not in _PROTECTED | {"!comment"} and any(map(_has_prose, node.children))


async def _fragment(source: str, language: str, context: ActionContext) -> str:
    original = _HTML(source).root
    if not _has_prose(original):
        return source
    translated = await context.ai.translate(context.ai_config, source, language)
    try:
        result = _HTML(translated).root
    except ValueError:
        raise TranslationValidationError("invalid_html") from None
    if _structure(original) != _structure(result):
        raise TranslationValidationError("structure_changed")
    return _restore(original, result)


def _split_text(text: str):
    while len(text) > MAX_CHUNK_CHARS:
        cut = MAX_CHUNK_CHARS
        boundaries = list(re.finditer(r"\s+|(?<=[.!?。！？])", text[:cut]))
        if boundaries and boundaries[-1].end() >= cut // 2:
            cut = boundaries[-1].end()
        # Never split an HTML entity, even when a long word needs a hard split.
        entity_start = text.rfind("&", 0, cut)
        if entity_start >= 0:
            entity = re.match(r"&(?:#[xX][0-9a-fA-F]+|#\d+|[a-zA-Z][\w]*);", text[entity_start:])
            if entity and entity_start + entity.end() > cut:
                cut = entity_start
        if not cut:
            raise ValueError("HTML entity exceeds translation chunk budget")
        yield text[:cut]
        text = text[cut:]
    if text:
        yield text


async def _node(node: str | _Element, language: str, context: ActionContext):
    source = _render(node)
    if not _has_prose(node):
        yield source
        return
    if len(source) <= MAX_CHUNK_CHARS:
        yield await _fragment(source, language, context)
        return
    if isinstance(node, str):
        for chunk in _split_text(node):
            yield await _fragment(chunk, language, context)
        return

    # Prefer complete block siblings; recurse into an oversized block instead of
    # dropping its tail. Parent wrappers remain outside the model's input.
    if node.start:
        yield node.start
    pending = ""
    for child in node.children:
        rendered = _render(child)
        if pending and len(pending) + len(rendered) > MAX_CHUNK_CHARS:
            yield await _fragment(pending, language, context)
            pending = ""
        if len(rendered) > MAX_CHUNK_CHARS:
            async for part in _node(child, language, context):
                yield part
        else:
            pending += rendered
    if pending:
        yield await _fragment(pending, language, context)
    if node.end:
        yield node.end


async def iter_translate_html(source: str, language: str, context: ActionContext):
    """Yield only validated model fragments and original, trusted wrappers."""
    async for part in _node(_HTML(source).root, language, context):
        yield part


async def translate_html(source: str, language: str, context: ActionContext) -> str:
    return "".join([part async for part in iter_translate_html(source, language, context)])
