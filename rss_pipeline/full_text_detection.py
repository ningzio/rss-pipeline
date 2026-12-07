"""Source-level sampling, independent of article replacement acceptance."""

import hashlib
import statistics
from datetime import UTC, datetime

from .actions.full_text import comparison_text, extract_article
from .config import FullTextMode, SourceConfig
from .items import Item, plain_text
from .network import Fetcher

FEED_FULL_TEXT_RATIO = 0.85
SAMPLE_LIMIT = 3
RECHECK_SECONDS = 7 * 24 * 60 * 60
RETRY_SECONDS = 60 * 60


def source_fingerprint(source: SourceConfig) -> str:
    return hashlib.sha256(str(source.url).encode()).hexdigest()


def current_status(source: SourceConfig, saved: dict | None) -> dict:
    if source.full_text != FullTextMode.AUTO:
        enabled = source.full_text == FullTextMode.ON
        return {
            "enabled": enabled,
            "reason": "人工开启" if enabled else "人工关闭",
            "sample_count": 0, "ratios": [], "samples": [], "checked_at": None,
            "attempted_count": 0,
        }
    if saved and saved.get("source_fingerprint") == source_fingerprint(source):
        return saved
    return {
        "enabled": False, "reason": "自动待判定：采样暂不可用",
        "sample_count": 0, "ratios": [], "samples": [], "checked_at": None,
        "attempted_count": 0,
    }


def needs_check(source: SourceConfig, status: dict, now: float) -> bool:
    return source.full_text == FullTextMode.AUTO and now >= status.get("next_check_at", 0)


async def sample_source(
    source: SourceConfig, items: list[Item], fetcher: Fetcher,
    previous: dict | None = None, *, now: float | None = None,
) -> dict:
    """Use median coverage so one unusually short/long article cannot set a source's mode."""
    status = current_status(source, previous)
    if source.full_text != FullTextMode.AUTO:
        return status
    checked_at = now if now is not None else datetime.now(UTC).timestamp()
    # Feed order breaks missing/equal date ties; do not sample the oldest entries
    # of feeds that happen to return items in chronological order.
    recent = sorted(items, key=lambda item: item.published.timestamp() if item.published else 0,
                    reverse=True)[:SAMPLE_LIMIT]
    samples = []
    failures = []
    for item in recent:
        if not item.link:
            failures.append("missing_link")
            continue
        try:
            article = await extract_article(fetcher, item.link)
            extracted_length = len(comparison_text(article or "", item.title))
            if extracted_length < 100:
                failures.append("extraction_too_short")
                continue
            feed_length = len(comparison_text(item.content, item.title))
            samples.append({
                "feed_length": feed_length, "extracted_length": extracted_length,
                "ratio": round(feed_length / extracted_length, 6),
                "raw_feed_length": len(plain_text(item.content)),
                "raw_extracted_length": len(plain_text(article or "")),
            })
        except Exception as exc:
            # A failed probe must not block ingestion or persist sensitive URLs.
            failures.append(type(exc).__name__)
    attempt = {
        "attempted_at": checked_at, "attempted_count": len(recent),
        "failures": failures, "successful_count": len(samples),
    }
    if not samples:
        return {
            **status, "source_fingerprint": source_fingerprint(source),
            "last_attempt": attempt, "next_check_at": checked_at + RETRY_SECONDS,
        }
    ratios = [sample["ratio"] for sample in samples]
    ratio = statistics.median(ratios)
    enabled = ratio < FEED_FULL_TEXT_RATIO
    return {
        "enabled": enabled,
        "reason": "自动开启：该源只提供摘要" if enabled else "自动关闭：该源已提供全文",
        "sample_count": len(samples), "attempted_count": len(recent),
        "ratios": ratios, "median_ratio": ratio, "samples": samples,
        "threshold": FEED_FULL_TEXT_RATIO, "checked_at": checked_at,
        "next_check_at": checked_at + RECHECK_SECONDS,
        "source_fingerprint": source_fingerprint(source), "last_attempt": attempt,
    }
