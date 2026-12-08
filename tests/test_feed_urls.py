import pytest

from rss_pipeline.config import SourceConfig
from rss_pipeline.items import AudioEnclosure, parse_feed, parse_source_feed


@pytest.mark.parametrize("atom", [False, True])
@pytest.mark.parametrize("string_url", [False, True])
def test_feed_url_resolves_relative_xml_bases_and_audio(atom, string_url):
    if atom:
        xml = """<feed xmlns="http://www.w3.org/2005/Atom" xml:base="episodes/">
          <title>Podcast</title>
          <entry xml:base="season-1/">
            <id>episode-1</id><title>Episode 1</title><link href="1"/>
            <summary type="html">&lt;p&gt;&lt;a href="notes"&gt;Notes&lt;/a&gt;&lt;/p&gt;</summary>
            <link rel="enclosure" href="/episode.mp3" type="audio/mpeg" length="64000"/>
          </entry>
        </feed>"""
    else:
        xml = """<rss version="2.0" xml:base="episodes/">
          <channel><title>Podcast</title>
            <item xml:base="season-1/">
              <guid isPermaLink="false">episode-1</guid><title>Episode 1</title><link>1</link>
              <description><![CDATA[<p><a href="notes">Notes</a></p>]]></description>
              <enclosure url="/episode.mp3" type="audio/mpeg" length="64000"/>
            </item>
          </channel>
        </rss>"""
    source = SourceConfig(url="https://feeds.example/shows/rss.xml")
    url = str(source.url) if string_url else source.url
    parsed = parse_source_feed(xml.encode(), source, url)
    assert parsed.title == "Podcast"
    assert len(parsed.items) == 1
    item = parsed.items[0]
    base = "https://feeds.example/shows/episodes/season-1/"
    assert item.link == base + "1"
    assert item.source == "Podcast"
    assert f'href="{base}notes"' in item.content
    assert item.summary == item.content
    assert item.audio == [AudioEnclosure(
        url="https://feeds.example/episode.mp3", mime_type="audio/mpeg", byte_length=64000,
    )]
    assert item.podcast.show_title == "Podcast"
    assert parse_feed(xml.encode(), source, url) == parsed.items


def test_http_url_is_used_for_source_and_linkless_content_fallbacks():
    source = SourceConfig(url="https://feeds.example/shows/rss.xml")
    body = b"""<rss version="2.0"><channel><item><title>Episode</title>
      <description><![CDATA[<p><img src="cover.jpg"></p>]]></description>
      <enclosure url="episode.mp3" type="audio/mpeg"/>
    </item></channel></rss>"""
    item, = parse_feed(body, source, source.url)
    assert item.source == "feeds.example"
    assert item.link == ""
    assert 'src="https://feeds.example/shows/cover.jpg"' in item.content
    assert item.audio[0].url == "https://feeds.example/shows/episode.mp3"
    assert parse_feed(body, source, str(source.url)) == [item]
