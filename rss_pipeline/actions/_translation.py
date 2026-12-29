"""Translate bounded HTML fragments, preserving the source markup and code."""

import os
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import partial
from html import unescape
from html.parser import HTMLParser

from . import ActionContext

# A conservative character budget, independent of a provider's token counter.
# Oversized containers are opened locally and their children translated in order.
MAX_CHUNK_CHARS = 4000
SUPPORTED_CHUNK_CHARS = frozenset((2000, 3000, 4000))
TRANSLATION_CHUNK_CHARS_ENV = "RSS_PIPELINE_TRANSLATION_MAX_CHUNK_CHARS"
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
# These inline wrappers affect presentation only. Models sometimes merge or
# split them while translating a paragraph; their text and the surrounding
# block/link structure still have to be preserved.
_FLEXIBLE_INLINE = {
    "span", "b", "strong", "i", "em", "u", "small", "sub", "sup", "mark",
}
_FLEXIBLE_CONTENT = {
    "p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "dt", "dd",
    "td", "th", "figcaption", "a",
}
# Some OpenAI-compatible gateways append invisible format characters to a
# completed response. They carry no prose when they occur as document padding.
# Keep this allowlist narrow so format characters inside translated prose are
# not silently normalized.
_MODEL_PADDING_CHARS = frozenset("\u200b\u200c\u2063")
_INVISIBLE_FORMAT_CHARS = frozenset("\u200b\u200c\u200d\u2060\u2062\u2063\ufeff")


class TranslationValidationError(ValueError):
    """A content-free reason suitable for generation diagnostics."""

    def __init__(self, reason: str, details: dict | None = None):
        self.reason = reason
        self.details = details or {}
        super().__init__(f"translation validation failed ({reason})")


def _validate_chunk_chars(value: int) -> int:
    if type(value) is not int or value not in SUPPORTED_CHUNK_CHARS:
        raise ValueError(
            f"{TRANSLATION_CHUNK_CHARS_ENV} must be one of 2000, 3000, or 4000"
        )
    return value


def configured_max_chunk_chars() -> int:
    """Read the per-process fragment budget, retaining the 4,000-char default."""
    raw = os.getenv(TRANSLATION_CHUNK_CHARS_ENV, "").strip()
    if not raw:
        return MAX_CHUNK_CHARS
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{TRANSLATION_CHUNK_CHARS_ENV} must be an integer") from None
    return _validate_chunk_chars(value)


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


def _strip_model_padding(value: str) -> str:
    """Remove only whitespace-like padding around a complete model fragment.

    The workflow restores the source wrappers and whitespace after validation, so
    boundary padding has no presentation value. Invisible format characters are
    accepted only at the outer boundary. The same characters inside a text node
    remain part of the translated content and are never normalized here.
    """
    padding = _MODEL_PADDING_CHARS
    start = 0
    end = len(value)
    while start < end and (value[start].isspace() or value[start] in padding):
        start += 1
    while end > start and (value[end - 1].isspace() or value[end - 1] in padding):
        end -= 1
    return value[start:end]


def has_translation_text(text: str) -> bool:
    """Ignore whitespace and invisible provider padding when checking for empty output."""
    return any(not char.isspace() and char not in _INVISIBLE_FORMAT_CHARS for char in text)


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


def _attributes_match(expected: tuple, actual: tuple, *, tag: str | None = None) -> bool:
    """Allow omission of source attributes whose value is exactly empty.

    The source element is restored after validation, so omission cannot change
    the published markup. Attributes added by the model still have to match an
    existing source attribute. Image alt text is prose and models may translate
    its value; the source image is restored after validation, so that value is
    intentionally ignored while the attribute name remains required.
    """
    remaining = list(actual)
    for expected_attribute in expected:
        matches = [
            index for index, actual_attribute in enumerate(remaining)
            if actual_attribute == expected_attribute
            or (tag == "img" and expected_attribute[0] == "alt"
                and actual_attribute[0] == "alt")
        ]
        if matches:
            remaining.pop(matches[0])
        elif expected_attribute[1] != "":
            return False
    return not remaining


def _structure_matches(expected, actual) -> bool:
    if type(expected) is not type(actual):
        return False
    if isinstance(expected, str):
        return expected == actual
    if expected[0] != actual[0] or expected[2] != actual[2]:
        return False
    if not _attributes_match(expected[1], actual[1], tag=expected[0]):
        return False
    expected_children, actual_children = expected[3], actual[3]
    return len(expected_children) == len(actual_children) and all(
        _structure_matches(expected_child, actual_child)
        for expected_child, actual_child in zip(expected_children, actual_children)
    )


def _is_flexible_inline(node: _Element) -> bool:
    """Whether a wrapper can be merged without changing semantic structure."""
    return node.tag in _FLEXIBLE_INLINE and all(
        name == "class" and not (value or "").strip()
        for name, value in node.attrs
    )


def _structural_children(node: _Element) -> list[str | _Element]:
    """Flatten presentation wrappers and text only inside prose containers."""
    children = []
    flexible_content = node.tag in _FLEXIBLE_CONTENT

    def visit(child):
        if isinstance(child, str):
            if not flexible_content and unescape(child).strip():
                children.append(child)
            return
        if flexible_content and _is_flexible_inline(child):
            for nested in child.children:
                visit(nested)
        else:
            children.append(child)

    for child in node.children:
        visit(child)
    return children


def _structure_matches_flexible(expected: _Element, actual: _Element) -> bool:
    """Allow inline wrapper changes while keeping all structural nodes strict."""
    if expected.tag in _PROTECTED or expected.tag == "!comment":
        return expected.render() == actual.render()
    if _invisible_format_counts(actual) - _invisible_format_counts(expected):
        return False
    if (expected.tag != actual.tag or bool(expected.end) != bool(actual.end)
            or not _attributes_match(expected.attrs, actual.attrs, tag=expected.tag)
            or _has_prose(expected) != _has_prose(actual)):
        return False
    expected_children = _structural_children(expected)
    actual_children = _structural_children(actual)
    return len(expected_children) == len(actual_children) and all(
        (isinstance(expected_child, str) and isinstance(actual_child, str))
        or (
            isinstance(expected_child, _Element)
            and isinstance(actual_child, _Element)
            and _structure_matches_flexible(expected_child, actual_child)
        )
        for expected_child, actual_child in zip(expected_children, actual_children)
    )


def _invisible_format_counts(node: _Element) -> Counter:
    def text_nodes(current):
        for child in current.children:
            if isinstance(child, str):
                yield child
            else:
                yield from text_nodes(child)

    return Counter(
        char
        for child in text_nodes(node)
        for char in child
        if char in _INVISIBLE_FORMAT_CHARS
    )


def _structure_description(value):
    """Return a safe, content-free description for a structure diagnostic."""
    if isinstance(value, str):
        return {"kind": "text" if value == "text" else "protected"}
    tag, attrs, has_end, children = value
    return {
        "kind": "element",
        "tag": tag,
        "attribute_names": [name for name, _ in attrs],
        "has_end": has_end,
        "child_count": len(children),
    }


def _structure_difference(expected, actual, path="root"):
    """Find the first structural mismatch without retaining model text."""
    if type(expected) is not type(actual):
        return {
            "path": path,
            "kind": "node_kind_changed",
            "expected": _structure_description(expected),
            "actual": _structure_description(actual),
        }
    if isinstance(expected, str):
        if expected == actual:
            return None
        return {
            "path": path,
            "kind": "protected_content_changed",
            "expected": _structure_description(expected),
            "actual": _structure_description(actual),
        }
    if expected[0] != actual[0]:
        return {
            "path": path,
            "kind": "tag_changed",
            "expected": _structure_description(expected),
            "actual": _structure_description(actual),
        }
    if not _attributes_match(expected[1], actual[1], tag=expected[0]):
        return {
            "path": path,
            "kind": "attributes_changed",
            "expected": _structure_description(expected),
            "actual": _structure_description(actual),
        }
    if expected[2] != actual[2]:
        return {
            "path": path,
            "kind": "closing_tag_changed",
            "expected": _structure_description(expected),
            "actual": _structure_description(actual),
        }
    expected_children, actual_children = expected[3], actual[3]
    if len(expected_children) != len(actual_children):
        return {
            "path": path,
            "kind": "child_count_changed",
            "expected": _structure_description(expected),
            "actual": _structure_description(actual),
        }
    for index, (expected_child, actual_child) in enumerate(zip(expected_children, actual_children)):
        difference = _structure_difference(expected_child, actual_child, f"{path}.children[{index}]")
        if difference is not None:
            return difference
    return None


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


def _restore_flexible(source: _Element, translated: _Element) -> str:
    """Restore trusted structural tags around text with flexible inline markup."""
    if source.tag in _PROTECTED or source.tag == "!comment":
        return source.render()

    source_children = iter(_structural_children(source))
    flexible_content = source.tag in _FLEXIBLE_CONTENT

    def render_translated(node):
        if isinstance(node, str):
            if not flexible_content and not unescape(node).strip():
                return node
            if not flexible_content:
                next(source_children)
            return node
        if flexible_content and _is_flexible_inline(node):
            return node.start + "".join(render_translated(child) for child in node.children) + node.end
        return _restore_flexible(next(source_children), node)

    content = "".join(render_translated(child) for child in translated.children)
    return source.start + content + source.end


def _has_prose(node: str | _Element) -> bool:
    if isinstance(node, str):
        return bool(unescape(node).strip())
    return node.tag not in _PROTECTED | {"!comment"} and any(map(_has_prose, node.children))


async def _fragment(
    source: str, language: str, context: ActionContext, translate_fn=None, on_delta=None,
    *, restore_structure: bool = True,
) -> str:
    original = _HTML(source).root
    if not _has_prose(original):
        return source
    if translate_fn is not None:
        translate = translate_fn
    elif on_delta is not None:
        translate = getattr(context.ai, "translate_stream", context.ai.translate)
    else:
        translate = context.ai.translate
    if on_delta is None:
        response = await translate(context.ai_config, source, language)
    else:
        response = await translate(
            context.ai_config, source, language, on_delta=on_delta,
        )
    if not restore_structure:
        if not has_translation_text(response):
            raise ValueError("empty translation response")
        # Reader sanitizes the assembled document, including locally kept wrappers.
        # Preserve whitespace between consecutive plain-text model responses.
        return response
    translated = _strip_model_padding(response)
    try:
        result = _HTML(translated).root
    except ValueError:
        raise TranslationValidationError("invalid_html") from None
    expected_structure = _structure(original)
    actual_structure = _structure(result)
    if not _structure_matches(expected_structure, actual_structure):
        if _structure_matches_flexible(original, result):
            return _restore_flexible(original, result)
        raise TranslationValidationError(
            "structure_changed",
            _structure_difference(expected_structure, actual_structure),
        )
    return _restore(original, result)


def _split_text(text: str, max_chunk_chars: int = MAX_CHUNK_CHARS):
    while len(text) > max_chunk_chars:
        cut = max_chunk_chars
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


async def _node(node: str | _Element, max_chunk_chars: int, translate_fragment):
    source = _render(node)
    if not _has_prose(node):
        yield source
        return
    if len(source) <= max_chunk_chars:
        yield await translate_fragment(source)
        return
    if isinstance(node, str):
        for chunk in _split_text(node, max_chunk_chars):
            yield await translate_fragment(chunk)
        return

    # Prefer complete block siblings; recurse into an oversized block instead of
    # dropping its tail. Parent wrappers remain outside the model's input.
    if node.start:
        yield node.start
    pending = ""
    for child in node.children:
        rendered = _render(child)
        if pending and len(pending) + len(rendered) > max_chunk_chars:
            yield await translate_fragment(pending)
            pending = ""
        if len(rendered) > max_chunk_chars:
            async for part in _node(child, max_chunk_chars, translate_fragment):
                yield part
        else:
            pending += rendered
    if pending:
        yield await translate_fragment(pending)
    if node.end:
        yield node.end


async def iter_translate_html(
    source: str, language: str, context: ActionContext, *,
    max_chunk_chars: int | None = None, translate_fn=None, on_delta=None,
    restore_structure: bool = True,
):
    """Yield bounded translations. Without restoration the caller must sanitize the result."""
    chunk_chars = configured_max_chunk_chars() if max_chunk_chars is None else (
        _validate_chunk_chars(max_chunk_chars)
    )
    translate_fragment = partial(
        _fragment, language=language, context=context, translate_fn=translate_fn,
        on_delta=on_delta, restore_structure=restore_structure,
    )
    async for part in _node(_HTML(source).root, chunk_chars, translate_fragment):
        yield part


async def translate_html(
    source: str, language: str, context: ActionContext, *,
    max_chunk_chars: int | None = None,
) -> str:
    return "".join([
        part async for part in iter_translate_html(
            source, language, context, max_chunk_chars=max_chunk_chars,
        )
    ])
