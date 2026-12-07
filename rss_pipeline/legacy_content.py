"""Recover the exact inline envelope written before action artifacts existed."""

import re
from html import unescape

from .items import Artifact, Item

_SUMMARY = re.compile(r"<p><strong>AI 摘要</strong></p><p>([^<]*)</p><hr>")


def recover_inline_artifacts(item: Item, summary_index: int, translation_index: int) -> Item | None:
    # The caller also requires completed, adjacent summary -> bilingual actions.
    # Ordinary source HTML, single summaries and modern artifacts stay untouched.
    if item.artifacts or not (first := _SUMMARY.match(item.content)):
        return None
    matches = list(_SUMMARY.finditer(item.content))
    if len(matches) != 2:
        return None
    second = matches[1]
    if not item.content[:second.start()].endswith("<hr>"):
        return None
    original = item.content[first.end():second.start() - len("<hr>")]
    translated = item.content[second.end():]
    if not original.strip() or not translated.strip():
        return None
    return item.model_copy(update={
        "content": original,
        "summary": original,
        "artifacts": [
            Artifact(kind="summary", position="lead", format="text",
                     body=unescape(first[1]), action="ai_summary", action_index=summary_index),
            Artifact(kind="translation", position="lead", format="html",
                     body=translated, action="ai_translate", action_index=translation_index),
        ],
    })
