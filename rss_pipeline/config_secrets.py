import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import quote, quote_plus, unquote_plus

REDACTED = "[REDACTED]"
_URL_REDACTED = quote(REDACTED, safe="")
_MARKER = re.compile(r"\[REDACTED\]|%5BREDACTED%5D", re.IGNORECASE)
_REFERENCE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s<>\x22\x27`]+", re.IGNORECASE)
_MISSING = object()
_WRITE_LOCK = Lock()


class SecretStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> dict[str, str]:
        try:
            with self.path.open(encoding="utf-8") as handle:
                values = json.load(handle)
        except FileNotFoundError:
            return {}
        except (UnicodeError, json.JSONDecodeError):
            raise ValueError("密钥文件格式无效") from None
        if not isinstance(values, dict) or any(
            not _REFERENCE.fullmatch(key) or not isinstance(value, str)
            for key, value in values.items()
        ):
            raise ValueError("密钥文件格式无效")
        return values

    def write(self, name: str, value: str) -> None:
        if not _REFERENCE.fullmatch(name):
            raise ValueError("密钥引用名无效")
        if not value.strip() or not value.isprintable() or _MARKER.search(value):
            raise ValueError("请输入单行非空密钥")

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _WRITE_LOCK:
            values = self.read()
            values[name] = value
            with tempfile.NamedTemporaryFile(
                dir=self.path.parent, mode="w", encoding="utf-8", delete=False
            ) as handle:
                temporary = Path(handle.name)
                try:
                    temporary.chmod(0o600)
                    json.dump(values, handle, ensure_ascii=False)
                    handle.flush()
                    os.fsync(handle.fileno())
                    handle.close()
                    os.replace(temporary, self.path)
                finally:
                    temporary.unlink(missing_ok=True)


def resolve_secret(name: str, stored: Mapping[str, str]) -> str | None:
    return stored[name] if name in stored else os.getenv(name)


def _sensitive(field: Any) -> bool:
    return isinstance(field, str) and any(
        term in field.lower() for term in ("key", "token", "secret", "password")
    )


def _query_sensitive(name: str) -> bool:
    lower = unquote_plus(name).casefold()
    return _sensitive(lower) or lower in {"auth", "authorization", "signature", "sig"}


def _reference_value(value: Any) -> bool:
    return isinstance(value, str) and _REFERENCE.fullmatch(value) is not None


def _nonsecret_value(field: Any, value: Any) -> bool:
    if field == "admin_token_web_login" and isinstance(value, bool):
        return True
    if value is None or _reference_value(value) or (field == "token_env" and value == ""):
        return True
    # Token budgets in plugin parameters describe a count and hold no credentials.
    return (
        isinstance(field, str)
        and type(value) is int
        and field.lower() in {"max_tokens", "max_input_tokens", "max_output_tokens", "token_count"}
    )


def check_plaintext(data: Any) -> None:
    """Reject inline credential fields before model validation can echo their values."""

    def visit(value: Any, path: tuple[str, ...], ancestors: set[int]) -> None:
        if isinstance(value, (dict, list)):
            if id(value) in ancestors:
                raise ValueError("配置中的 YAML 引用形成循环")
            ancestors.add(id(value))
            try:
                if isinstance(value, dict):
                    for key, child in value.items():
                        coordinate = (*path, str(key))
                        if _sensitive(key) and not _nonsecret_value(key, child):
                            raise ValueError(f"{'.'.join(coordinate)} · 密钥只能引用环境变量名")
                        visit(child, coordinate, ancestors)
                else:
                    for index, child in enumerate(value):
                        visit(child, (*path, str(index)), ancestors)
            finally:
                ancestors.remove(id(value))
        elif isinstance(value, str) and _MARKER.search(value):
            raise ValueError(f"{'.'.join(path)} · 无法保存未还原的密钥占位符")

    visit(data, (), set())


def _known_pattern(values: Iterable[str]) -> re.Pattern | None:
    terms = {
        variant
        for value in values
        if value and len(value) >= 8
        for variant in (value, quote(value, safe=""), quote_plus(value, safe=""))
    }
    if not terms:
        return None
    return re.compile(
        _MARKER.pattern + "|" + "|".join(map(re.escape, sorted(terms, key=len, reverse=True)))
    )


def _url_parts(url: str) -> tuple[str, str, str, str]:
    head, hashmark, fragment = url.partition("#")
    base, question, query = head.partition("?")
    return base, question, query, hashmark + fragment


def _url_authority(base: str) -> tuple[str, str, str]:
    scheme, authority = base.split("://", 1)
    host, separator, path = authority.partition("/")
    return scheme, host, separator + path


def _mask_url(url: str) -> str:
    base, question, query, fragment = _url_parts(url)
    scheme, authority, path = _url_authority(base)
    userinfo, separator, host = authority.rpartition("@")
    if separator and userinfo:
        base = f"{scheme}://{_URL_REDACTED}@{host}{path}"
    segments = []
    for part in query.split("&"):
        name, equals, value = part.partition("=")
        segments.append(
            name + equals + (_URL_REDACTED if value and _query_sensitive(name) else value)
        )
    return base + question + "&".join(segments) + fragment


def _mask_known(text: str, exact: frozenset[str], pattern: re.Pattern | None) -> str:
    if text in exact:
        return REDACTED
    if pattern:
        return pattern.sub(
            lambda match: match[0] if _MARKER.fullmatch(match[0]) else REDACTED,
            text,
        )
    return text


def _mask_text(text: str, exact: frozenset[str], pattern: re.Pattern | None) -> str:
    return _mask_known(_URL.sub(lambda match: _mask_url(match[0]), text), exact, pattern)


def redact_config(data: Any, known_values: Iterable[str] = ()) -> Any:
    """Mask credential values on a detached copy of the configuration tree."""
    exact = frozenset(value for value in known_values if value)
    pattern = _known_pattern(exact)
    ancestors: set[int] = set()

    def redact(value: Any, field: Any = None) -> Any:
        if _sensitive(field) and not _nonsecret_value(field, value):
            return REDACTED
        if isinstance(value, str):
            return _mask_text(value, exact, pattern)
        if not isinstance(value, (dict, list)):
            return value
        if id(value) in ancestors:
            raise ValueError("配置中的 YAML 引用形成循环")
        ancestors.add(id(value))
        try:
            if isinstance(value, dict):
                return {
                    _mask_known(key, exact, pattern) if isinstance(key, str) else key: redact(
                        child, key
                    )
                    for key, child in value.items()
                }
            return [redact(child) for child in value]
        finally:
            ancestors.remove(id(value))

    return redact(data)


def _list_original(original: Any, current: Any, index: int) -> Any:
    if not isinstance(original, list):
        return _MISSING
    if isinstance(current, dict) and isinstance(current.get("id"), str):
        same_id = [
            candidate
            for candidate in original
            if isinstance(candidate, dict) and candidate.get("id") == current["id"]
        ]
        return same_id[0] if len(same_id) == 1 else _MISSING
    return original[index] if index < len(original) else _MISSING


def _restore_url(url: str, original: str) -> str:
    base, question, query, fragment = _url_parts(url)
    old_base, _, old_query, _ = _url_parts(original)
    scheme, authority, path = _url_authority(base)
    old_scheme, old_authority, old_path = _url_authority(old_base)
    credentials, _, host = authority.rpartition("@")
    old_credentials, _, old_host = old_authority.rpartition("@")
    if (scheme.casefold(), host.casefold(), path) != (
        old_scheme.casefold(),
        old_host.casefold(),
        old_path,
    ):
        raise ValueError("URL 已变化，无法还原该位置的密钥占位符")
    if _MARKER.fullmatch(credentials):
        if not old_credentials:
            raise ValueError("URL 中没有可还原的密钥占位符")
        base = f"{scheme}://{old_credentials}@{host}{path}"

    previous: dict[str, list[str]] = {}
    for part in old_query.split("&"):
        name, equals, value = part.partition("=")
        if equals and _query_sensitive(name):
            previous.setdefault(unquote_plus(name).casefold(), []).append(value)

    seen: dict[str, int] = {}
    segments = []
    for part in query.split("&"):
        name, equals, value = part.partition("=")
        if equals and _query_sensitive(name):
            decoded = unquote_plus(name).casefold()
            index = seen.get(decoded, 0)
            seen[decoded] = index + 1
            if _MARKER.fullmatch(value):
                values = previous.get(decoded, [])
                if index >= len(values) or not values[index]:
                    raise ValueError("URL 中没有可还原的密钥占位符")
                value = values[index]
        segments.append(name + equals + value)
    return base + question + "&".join(segments) + fragment


def _restore_text(text: str, original: str, known: re.Pattern | None, exact: frozenset[str]) -> str:
    if text == _mask_text(original, exact, known) and not _MARKER.search(original):
        return original

    old_urls = [match[0] for match in _URL.finditer(original)]
    index = 0

    def restore_url(match: re.Match) -> str:
        nonlocal index
        position = index
        index += 1
        if not _MARKER.search(match[0]):
            return match[0]
        if position >= len(old_urls):
            raise ValueError("URL 中没有可还原的密钥占位符")
        return _restore_url(match[0], old_urls[position])

    text = _URL.sub(restore_url, text)
    if known and _MARKER.search(text):
        old_masked_urls = _URL.sub(lambda match: _mask_url(match[0]), original)
        overwritten = [
            match[0] for match in known.finditer(old_masked_urls) if not _MARKER.fullmatch(match[0])
        ]
        if len(overwritten) == len(_MARKER.findall(text)):
            values = iter(overwritten)
            text = _MARKER.sub(lambda _: next(values), text)
    if _MARKER.search(text):
        raise ValueError("配置中含无法还原的密钥占位符")
    return text


def restore_config(data: Any, original: Any, known_values: Iterable[str] = ()) -> Any:
    """Resolve placeholders only against the matching fields in the saved revision."""
    exact = frozenset(value for value in known_values if value)
    pattern = _known_pattern(exact)

    def restore(value: Any, saved: Any, field: Any = None) -> Any:
        if isinstance(value, str) and _MARKER.search(value):
            if isinstance(saved, str):
                if (
                    _MARKER.fullmatch(value)
                    and _sensitive(field)
                    and not _nonsecret_value(field, saved)
                    and not _MARKER.search(saved)
                ):
                    return saved
                return _restore_text(value, saved, pattern, exact)
            raise ValueError("配置中含无法还原的密钥占位符")
        if isinstance(value, list):
            return [
                restore(child, _list_original(saved, child, index))
                for index, child in enumerate(value)
            ]
        if isinstance(value, dict):
            previous = saved if isinstance(saved, dict) else {}
            result = {}
            for key, child in value.items():
                if isinstance(key, str) and _MARKER.search(key):
                    matches = [
                        candidate
                        for candidate in previous
                        if isinstance(candidate, str)
                        and not _MARKER.search(candidate)
                        and _mask_known(candidate, exact, pattern) == key
                    ]
                    if len(matches) != 1:
                        raise ValueError("配置字段名含无法还原的密钥占位符")
                    key = matches[0]
                result[key] = restore(child, previous.get(key, _MISSING), key)
            return result
        return value

    try:
        return restore(data, original)
    except RecursionError:
        raise ValueError("配置中的 YAML 引用形成循环或嵌套过深") from None
