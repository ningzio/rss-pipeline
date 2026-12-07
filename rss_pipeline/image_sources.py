"""Keep a small allowlist of safe high-resolution image hints through publishing."""

import re
from math import isfinite
from urllib.parse import urljoin, urlsplit

from .github_images import github_image_url

IMAGE_URL_ATTRIBUTES = {
    "data-orig-file", "data-original", "data-full-url", "data-full-src", "data-full",
    "data-zoom-image", "data-large-file", "data-large-src", "data-large", "data-src", "data-lazy-src",
}
IMAGE_SRCSET_ATTRIBUTES = {"srcset", "data-srcset", "data-lazy-srcset"}
IMAGE_HINT_ATTRIBUTES = IMAGE_URL_ATTRIBUTES | IMAGE_SRCSET_ATTRIBUTES


def safe_image_url(value: str, base: str) -> str | None:
    value = value.strip()
    if not value or re.search(r"[\x00-\x20\x7f]", value):
        return None
    try:
        url = urljoin(base, value)
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return None
        return github_image_url(url)
    except ValueError:
        return None


def clean_image_srcset(value: str, base: str) -> str | None:
    candidates = []
    remaining = value
    while remaining:
        remaining = remaining.lstrip(" \t\n\r\f,")
        token = re.match(r"(\S+)([\s\S]*)", remaining)
        if not token:
            break
        url, remaining = token.groups()
        descriptor = ""
        if url.endswith(","):
            url = url.rstrip(",")
        else:
            descriptor, _, remaining = remaining.partition(",")
            descriptor = descriptor.strip()
        if descriptor:
            if not re.fullmatch(r"(?:[0-9]+w|(?:[0-9]*\.)?[0-9]+x)", descriptor):
                continue
            size = float(descriptor[:-1])
            if not isfinite(size) or size <= 0:
                continue
        if safe := safe_image_url(url, base):
            candidates.append(safe + (" " + descriptor if descriptor else ""))
    return ", ".join(candidates) or None
