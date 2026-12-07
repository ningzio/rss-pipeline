"""Source date corrections and the common ingestion-time upper bound."""

from datetime import UTC, datetime, timedelta

FUTURE_TOLERANCE = timedelta(minutes=5)
PUBLICATION_COLUMNS = {
    "fetched_at": "REAL",
    "original_published": "TEXT",
    "pubdate_offset_hours": "REAL NOT NULL DEFAULT 0",
}


def as_utc(value: datetime) -> datetime:
    # Feedparser supplies UTC. Treat legacy naive dates as UTC as well.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def shift_publication(value: datetime | None, hours: float) -> datetime | None:
    return as_utc(value) + timedelta(hours=hours) if value is not None else None


def clamp_publication(value: datetime | None, fetched_at: datetime) -> datetime | None:
    if value is None:
        return None
    value, fetched_at = as_utc(value), as_utc(fetched_at)
    return fetched_at if value > fetched_at + FUTURE_TOLERANCE else value
