import hashlib
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

import yaml
from pydantic import ValidationError

from .config import Config
from .migration import (
    migrate_ai_configs,
    migrate_full_text,
    migrate_reader_subscriptions,
    migrate_v1,
)


class InvalidConfig(ValueError):
    def __init__(self, issues: list[str]) -> None:
        self.issues = issues
        super().__init__("\n".join(issues))


class StaleConfig(ValueError):
    pass


def read_yaml(text: str):
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        location = f"第 {mark.line + 1} 行，第 {mark.column + 1} 列" if mark else "YAML"
        # A parser error may quote a source URL or another sensitive value.
        raise InvalidConfig([f"{location} · YAML 格式有误"]) from None
    except (ValueError, OverflowError, RecursionError):
        raise InvalidConfig(["YAML 包含无效值或嵌套过深"]) from None


def validate_config(data) -> Config:
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        issues = []
        for error in exc.errors(include_url=False, include_input=False, include_context=False):
            location = ".".join(map(str, error["loc"])) or "配置"
            message = error["msg"]
            if not error["loc"] and message.startswith("Value error, "):
                issues.extend(message.removeprefix("Value error, ").splitlines())
            else:
                issues.append(f"{location} · {message}")
        raise InvalidConfig(issues) from None
    except RecursionError:
        raise InvalidConfig(["YAML 嵌套过深"]) from None


def parse_config(text: str) -> Config:
    return validate_config(read_yaml(text))


def dump_yaml(data) -> str:
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


@dataclass(frozen=True)
class ConfigDocument:
    text: str
    revision: int | None = None

    @property
    def etag(self) -> str:
        if self.revision is not None:
            return f'"config-{self.revision}"'
        return '"' + hashlib.sha256(self.text.encode()).hexdigest() + '"'


class ConfigFile:
    def __init__(self, seed: Path, destination: Path) -> None:
        self.seed = seed
        self.destination = destination
        self._lock = Lock()

    @classmethod
    def from_env(cls) -> "ConfigFile":
        seed = Path(os.environ.get("RSS_PIPELINE_CONFIG", "config.yaml")).resolve()
        destination = os.environ.get("RSS_PIPELINE_EDITABLE_CONFIG")
        return cls(seed, Path(destination).resolve() if destination else seed)

    def read(self) -> ConfigDocument:
        try:
            contents = self.destination.read_bytes()
        except FileNotFoundError:
            if self.destination == self.seed:
                raise
            contents = self.seed.read_bytes()
        return ConfigDocument(contents.decode("utf-8"))

    def load(self) -> tuple[ConfigDocument, Config]:
        with self._lock:
            original = self.read()
            raw = read_yaml(original.text)
            v1 = migrate_v1(raw, os.getenv("CPA_BASE_URL"))
            ai = None if v1 is not None else migrate_ai_configs(raw, os.getenv("CPA_BASE_URL"))
            migrated = v1 if v1 is not None else ai
            full_text = migrate_full_text(migrated if migrated is not None else raw)
            if full_text is not None:
                migrated = full_text
            reader = migrate_reader_subscriptions(migrated if migrated is not None else raw)
            if reader is not None:
                migrated = reader
            if migrated is None:
                return original, validate_config(raw)
            settings = validate_config(migrated)
            document = ConfigDocument(dump_yaml(migrated))
            if reader is not None and v1 is None and ai is None:
                migration_kind = "reader"
            elif v1 is not None:
                migration_kind = "v1"
            elif full_text is not None:
                migration_kind = "full-text"
            elif reader is not None:
                migration_kind = "reader"
            else:
                migration_kind = "ai-configs"
            backup = self.destination.with_name(
                f"{self.destination.name}.{original.etag[1:13]}.{migration_kind}.bak"
            )
            if not backup.exists():
                self._write(backup, original.text.encode(), preserve_mode=False)
            self._write(self.destination, document.text.encode())
            return document, settings

    def save(self, document: ConfigDocument, expected_etag: str) -> Config:
        settings = parse_config(document.text)
        with self._lock:
            current = self.read()
            if current.etag != expected_etag:
                raise StaleConfig()
            if "auth" in read_yaml(current.text) and "auth" not in read_yaml(document.text):
                raise InvalidConfig(["auth_config_missing · 请重新读取配置后保存"])
            self._write(self.destination, document.text.encode())
        return settings

    @staticmethod
    def _write(destination: Path, data: bytes, *, preserve_mode: bool = True) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
            path = Path(temporary.name)
            try:
                temporary.write(data)
                temporary.flush()
                if preserve_mode and destination.exists():
                    path.chmod(stat.S_IMODE(destination.stat().st_mode))
                os.fsync(temporary.fileno())
                temporary.close()
                os.replace(path, destination)
            finally:
                path.unlink(missing_ok=True)
