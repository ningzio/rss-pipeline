import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET

import pytest
from test_artifacts import article, rendered_item
from test_pipeline import TECH, config

from rss_pipeline.actions.ai_summary import Params, run
from rss_pipeline.app import CONTENT_NS, _render_feed
from rss_pipeline.config import WorkflowConfig
from rss_pipeline.github_images import normalize_github_images
from rss_pipeline.items import Artifact, clean_html, parse_feed
from rss_pipeline.store import Database, FeedEntry, Store


def test_image_enclosures_reach_the_body_without_flattening_existing_html():
    source = config(TECH).workflows[0].sources[0]
    body = b'''<rss version="2.0"><channel><title>Photos</title><item>
      <guid>crew</guid><title>Crew photograph</title><link>https://example.org/photos/crew</link>
      <description><![CDATA[<p>A &amp; B</p><pre>one\n  two</pre>
        <figure><img src="/existing.jpg"><figcaption>Caption</figcaption></figure>]]></description>
      <enclosure url="/crew.jpg?size=large&amp;v=2" type="image/jpeg"/>
      <enclosure url="https://example.org/crew.jpg?size=large&amp;v=2" type="image/jpeg"/>
      <enclosure url="/existing.jpg" type="image/png"/>
      <enclosure url="javascript:alert(1)" type="image/jpeg"/>
      <enclosure url="data:image/png,bad" type="image/png"/>
      <enclosure url="/movie.mp4" type="video/mp4"/>
      <enclosure type="image/jpeg"/>
    </item></channel></rss>'''
    (item,) = parse_feed(body, source, TECH)
    assert item.content.count("<img ") == 2
    assert 'src="https://example.org/crew.jpg?size=large&amp;v=2"' in item.content
    assert "<pre>one\n  two</pre>" in item.content
    assert "<figcaption>Caption</figcaption>" in item.content
    assert "<p>A &amp; B</p>" in item.content
    assert "javascript:" not in item.content and "data:" not in item.content
    assert "movie.mp4" not in item.content
    assert rendered_item(item).findtext(f"{{{CONTENT_NS}}}encoded") == item.content


def test_atom_image_enclosure_can_supply_an_entire_image_only_entry():
    source = config(TECH).workflows[0].sources[0]
    body = b'''<feed xmlns="http://www.w3.org/2005/Atom"><title>Images</title><entry>
      <id>image-only</id><title>A photograph</title>
      <link rel="alternate" href="https://example.org/photos/one"/>
      <link rel="enclosure" type="image/jpeg" href="//cdn.example.org/one.jpg"/>
    </entry></feed>'''
    (item,) = parse_feed(body, source, TECH)
    assert item.content == '<p><img src="https://cdn.example.org/one.jpg" alt=""></p>'
    assert item.summary == "" and item.artifacts == []


def test_video_survives_sanitizing_with_poster_sources_and_manual_playback():
    markup = ('<p>Winter theme</p><video src="/clip.mp4" poster="/poster.jpg" '
              'width="1918" height="1080" autoplay loop muted onplay="bad()">'
              '<source src="//cdn.example.org/clip.webm" type="video/webm">'
              '</video><video src="javascript:bad()" poster="javascript:bad()" width="-1">'
              '</video>')
    cleaned = clean_html(markup, "https://example.org/post")
    assert 'src="https://example.org/clip.mp4"' in cleaned
    assert 'poster="https://example.org/poster.jpg"' in cleaned
    assert '<source src="https://cdn.example.org/clip.webm" type="video/webm">' in cleaned
    assert 'width="1918" height="1080"' in cleaned
    assert cleaned.count('controls=""') == cleaned.count('preload="none"') == 2
    assert all(part not in cleaned for part in ('autoplay', 'loop', 'muted', 'onplay', 'javascript:'))
    assert 'width="-1"' not in cleaned
    source = config(TECH).workflows[0].sources[0]
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "Videos"
    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "title").text = "Winter theme"
    ET.SubElement(item, "link").text = "https://example.org/post"
    ET.SubElement(item, "description").text = markup
    (parsed,) = parse_feed(ET.tostring(rss), source, TECH)
    assert '<video ' in parsed.content and '<source ' in parsed.content


def inline_summary(text):
    return f"<p><strong>AI 摘要</strong></p><p>{text}</p><hr>"


def seed_inline(path, *, outcome="completed", mode="bilingual", state="published",
                translation_index=2, audited=True, content=None, artifacts=None, extra_action=False):
    original = '<p>Original &amp; complete.</p><hr><blockquote>A quote</blockquote><pre>a\n b</pre>'
    translation = '<p>完整译文。</p><hr><blockquote>引用</blockquote><pre>a\n b</pre>'
    legacy = article(content if content is not None else (
        inline_summary("Brief &amp; useful.") + original + "<hr>"
        + inline_summary("简洁摘要。") + translation
    ))
    legacy = legacy.model_copy(update={"summary": legacy.content, "artifacts": artifacts or []})
    store = Store(Database(path), "tech")
    source = config(TECH).workflows[0].sources[0]
    store.ingest(source.key, [legacy], {"etag": "preserve-validator"}, [], feed_title="Photos")
    with closing(store.database.connect()) as db, db:
        row = db.execute("SELECT id FROM entries").fetchone()[0]
        db.execute("UPDATE entries SET state=? WHERE id=?", (state, row))
        if audited:
            for index, action, metadata in (
                (1, "ai_summary", {}), (translation_index, "ai_translate", {"mode": mode}),
            ):
                db.execute(
                    "INSERT INTO action_runs "
                    "(entry_id, action_index, action, outcome, metadata, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 1)",
                    (row, index, action, outcome, json.dumps(metadata)),
                )
        if extra_action:
            db.execute(
                "INSERT INTO action_runs "
                "(entry_id, action_index, action, outcome, metadata, created_at) "
                "VALUES (?, 3, 'full_text', 'completed', '{}', 1)", (row,),
            )
    return store, legacy, original, translation


def test_legacy_bilingual_recovery_backs_up_and_restores_independent_artifacts(tmp_path):
    path = tmp_path / "published.sqlite3"
    store, legacy, original, translation = seed_inline(path)
    store = Store(Database(path), "tech")
    (restored,) = store.latest(1)
    assert restored.content == restored.summary == original
    assert restored.guid == legacy.guid and restored.title == legacy.title
    assert [(a.kind, a.action_index, a.position, a.body) for a in restored.artifacts] == [
        ("summary", 1, "lead", "Brief & useful."),
        ("translation", 2, "lead", translation),
    ]
    output = rendered_item(restored)
    merged = output.findtext(f"{{{CONTENT_NS}}}encoded")
    assert merged == output.findtext("description")
    assert merged.count("AI 摘要") == merged.count("AI 翻译") == 1
    assert merged.index("完整译文") < merged.index("Original &amp; complete.")
    assert "<pre>a\n b</pre>" in merged
    backup = Path(str(path) + ".pre-inline-artifacts.bak")
    assert backup.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(backup)) as db:
        assert json.loads(db.execute("SELECT item FROM entries").fetchone()[0]) == legacy.model_dump(
            mode="json",
        )
        assert db.execute("SELECT artifacts FROM action_runs").fetchall() == [("[]",), ("[]",)]
    with closing(store.database.connect()) as db:
        audits = [json.loads(r[0]) for r in db.execute("SELECT artifacts FROM action_runs ORDER BY id")]
        assert audits == [[a.model_dump(mode="json")] for a in restored.artifacts]
    assert store.validators(config(TECH).workflows[0].sources[0].key) == {
        "If-None-Match": "preserve-validator",
    }
    before = backup.read_bytes()
    mtime = backup.stat().st_mtime_ns
    assert Store(Database(path), "tech").latest(1) == [restored]
    assert backup.read_bytes() == before and backup.stat().st_mtime_ns == mtime


@pytest.mark.parametrize("options", [
    {"audited": False}, {"outcome": "failed"}, {"mode": "replace"},
    {"state": "pending"}, {"translation_index": 3}, {"extra_action": True},
    {"content": inline_summary("Only a summary.") + "<p>Original.</p>"},
    {"content": inline_summary("First.") + "<p>Body</p>" + inline_summary("Unseparated.") + "Tail"},
    {"content": inline_summary("First.") + "<hr>" + inline_summary("Second.")},
    {"artifacts": [Artifact(kind="note", position="lead", format="text", body="Modern",
                            action="note", action_index=0)]},
])
def test_recovery_requires_unambiguous_envelope_and_successful_action_evidence(tmp_path, options):
    path = tmp_path / "unchanged.sqlite3"
    _, legacy, _, _ = seed_inline(path, **options)
    database = Database(path)
    with closing(database.connect()) as db:
        assert json.loads(db.execute("SELECT item FROM entries").fetchone()[0]) == legacy.model_dump(
            mode="json",
        )
    assert not Path(str(path) + ".pre-inline-artifacts.bak").exists()


def test_no_image_enclosure_keeps_body_and_identity_unchanged():
    source = config(TECH).workflows[0].sources[0]
    root = ET.fromstring('<rss version="2.0"><channel><title>Notes</title><item>'
                         '<title>A note</title><description>Text only.</description>'
                         '</item></channel></rss>')
    (before,) = parse_feed(ET.tostring(root), source, TECH)
    ET.SubElement(root.find("channel/item"), "enclosure", url="/audio.mp3", type="audio/mpeg")
    (after,) = parse_feed(ET.tostring(root), source, TECH)
    assert before.model_dump(exclude={"enclosures", "audio", "podcast"}) == after.model_dump(
        exclude={"enclosures", "audio", "podcast"},
    )
    assert len(after.enclosures) == 1
    assert after.enclosures[0].url == "https://example.org/audio.mp3"
    assert after.enclosures[0].mime_type == "audio/mpeg"
    assert after.audio[0].mime_type == "audio/mpeg"


@pytest.mark.parametrize("response,reason", [
    ("NO_SUMMARY", "no_substantive_content"),
    ("  Read the guide.\n", "summary_repeats_body"),
])
def test_summary_does_not_publish_metadata_commentary_or_an_exact_copy(response, reason):
    item = article()
    context = SimpleNamespace(ai_config=object(), ai=SimpleNamespace(
        summarize=AsyncMock(return_value=response),
    ))
    result = asyncio.run(run(item, Params(), context))
    assert result.item == item and result.artifacts == []
    assert result.metadata == {"reason": reason}


GITHUB_UUID = "12345678-1234-5678-9abc-123456789abc"
SIGNED_IMAGE = f"https://private-user-images.githubusercontent.com/123/456-{GITHUB_UUID}.png?jwt=old"
STABLE_IMAGE = "https://github.com/user-attachments/assets/" + GITHUB_UUID


def test_github_images_use_permalinks_and_preserve_other_characters_and_code():
    content = (f'<p title="Keep &amp; preserve">Images:</p>\n'
               f'<a href="{SIGNED_IMAGE}"><img alt="figure" src=\'{SIGNED_IMAGE}\'></a>'
               f'<pre>src="{SIGNED_IMAGE}"\n&lt;img src="{SIGNED_IMAGE}"&gt;</pre>'
               f'<p>Literal URL: {SIGNED_IMAGE}</p>'
               f'<span title=" src=\'{SIGNED_IMAGE}\' ">example</span>')
    expected = content.replace(f'href="{SIGNED_IMAGE}"', f'href="{STABLE_IMAGE}"').replace(
        f"src='{SIGNED_IMAGE}'></a>", f"src='{STABLE_IMAGE}'></a>",
    )
    assert normalize_github_images(content) == expected
    assert normalize_github_images(expected) == expected
    cleaned = clean_html(f'<a href="{SIGNED_IMAGE}"><img src="{SIGNED_IMAGE}"></a>', TECH)
    assert cleaned.count(STABLE_IMAGE) == 2 and "?jwt=" not in cleaned
    for url in (
        SIGNED_IMAGE.replace("githubusercontent.com", "githubusercontent.com.evil.example"),
        SIGNED_IMAGE.replace("456-", "invalid-"),
        SIGNED_IMAGE.replace(".png", ".pdf"),
    ):
        markup = f'<img src="{url}">'
        assert normalize_github_images(markup) == markup


def test_github_image_migration_restores_cached_body_and_artifact_audit_once(tmp_path):
    path = tmp_path / "images.sqlite3"
    store, legacy, _, _ = seed_inline(path, audited=False, content=f'<img src="{SIGNED_IMAGE}">')
    artifact = Artifact(kind="translation", position="lead", format="html",
                        body=f'<p>图片</p><img src="{SIGNED_IMAGE}">',
                        action="ai_translate", action_index=0)
    with closing(store.database.connect()) as db, db:
        payload = legacy.model_copy(update={"artifacts": [artifact]})
        db.execute("UPDATE entries SET item=?", (payload.model_dump_json(),))
        entry_id = db.execute("SELECT id FROM entries").fetchone()[0]
        db.execute(
            "INSERT INTO action_runs "
            "(entry_id, action_index, action, outcome, metadata, artifacts, created_at) "
            "VALUES (?, 0, 'ai_translate', 'completed', '{}', ?, 1)",
            (entry_id, json.dumps([artifact.model_dump()])),
        )
    restored = Store(Database(path), "tech").latest(1)[0]
    assert restored.content == restored.summary == f'<img src="{STABLE_IMAGE}">'
    assert restored.artifacts[0].body == f'<p>图片</p><img src="{STABLE_IMAGE}">'
    backup = Path(str(path) + ".pre-github-images.bak")
    assert backup.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(backup)) as db:
        assert SIGNED_IMAGE in db.execute("SELECT item FROM entries").fetchone()[0]
    with closing(sqlite3.connect(path)) as db:
        assert STABLE_IMAGE in db.execute("SELECT artifacts FROM action_runs").fetchone()[0]
    saved = backup.read_bytes()
    assert Store(Database(path), "tech").latest(1)[0] == restored
    assert backup.read_bytes() == saved


def test_old_release_entries_recover_labels_from_exact_configured_repository():
    workflow = WorkflowConfig(id="releases", interval="1d", source_title_prefix=True, sources=[
        {"id": "claude-code", "label": "Claude Code",
         "url": "https://github.com/anthropics/claude-code/releases.atom"},
    ])
    item = article().model_copy(update={
        "title": "v2.0.0", "link": "https://github.com/anthropics/claude-code/releases/tag/v2.0.0",
    })
    def render(candidate, settings=workflow):
        return ET.fromstring(_render_feed(settings, TECH, [FeedEntry(candidate, None, None)]))
    output = render(item).find("channel/item")
    assert output.findtext("title") == "[Claude Code] v2.0.0"
    assert output.findtext("source") == "Claude Code"
    assert item.title == "v2.0.0"
    for link in ("https://github.com/other/claude-code/releases/tag/v2.0.0",
                 "https://github.com.evil.example/anthropics/claude-code/releases/tag/v2.0.0",
                 "https://example.org/post"):
        assert render(item.model_copy(update={"link": link})).find("channel/item/source") is None
    duplicate = workflow.model_copy(update={"sources": workflow.sources * 2})
    # Different source IDs may point at the same repository; do not choose a label.
    duplicate.sources[1] = duplicate.sources[1].model_copy(update={"id": "other"})
    assert render(item, duplicate).find("channel/item/source") is None


def test_old_x_entries_recover_author_only_from_a_unique_configured_rsshub_user():
    workflow = WorkflowConfig(id="x", interval="1d", source_title_prefix=True, sources=[
        {"id": "writer", "label": "The Writer",
         "url": "https://feeds.example.org/twitter/user/writer"},
    ])
    item = article().model_copy(update={"link": "https://x.com/writer/status/123"})
    def render(candidate):
        return ET.fromstring(_render_feed(workflow, TECH, [FeedEntry(candidate, None, None)]))
    assert render(item).findtext("channel/item/source") == "The Writer"
    assert render(item).findtext("channel/item/title") == "[The Writer] " + item.title
    for link in ("https://x.com/other/status/123", "https://x.com.evil.example/writer/status/123"):
        assert render(item.model_copy(update={"link": link})).find("channel/item/source") is None
