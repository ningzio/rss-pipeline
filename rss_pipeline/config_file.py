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


class InvalidConfig(ValueError):
    def __init__(self, issues: list[str]) -> None:
        self.issues = issues
        super().__init__("\n".join(issues))


class StaleConfig(ValueError):
    pass


def parse_config(text: str) -> Config:
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        location = f"第 {mark.line + 1} 行，第 {mark.column + 1} 列" if mark else "YAML"
        raise InvalidConfig(
            [f"{location} · {getattr(exc, 'problem', None) or '格式有误'}"]
        ) from None
    except (ValueError, OverflowError) as exc:
        raise InvalidConfig([f"YAML 包含无效值 · {exc}"]) from None
    except RecursionError:
        raise InvalidConfig(["YAML 嵌套过深"]) from None

    try:
        return Config.model_validate(raw)
    except ValidationError as exc:
        issues = []
        for error in exc.errors(include_url=False, include_input=False, include_context=False):
            location = ".".join(map(str, error["loc"])) or "配置"
            issues.append(f"{location} · {error['msg']}")
        raise InvalidConfig(issues) from None
    except RecursionError:
        raise InvalidConfig(["YAML 嵌套过深"]) from None


@dataclass(frozen=True)
class ConfigDocument:
    text: str

    @property
    def etag(self) -> str:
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

    def save(self, document: ConfigDocument, expected_etag: str) -> Config:
        settings = parse_config(document.text)
        with self._lock:
            if self.read().etag != expected_etag:
                raise StaleConfig()
            self._replace(document.text.encode())
        return settings

    def _replace(self, data: bytes) -> None:
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.destination.parent, delete=False) as temporary:
            path = Path(temporary.name)
            try:
                temporary.write(data)
                temporary.flush()
                try:
                    path.chmod(stat.S_IMODE(self.destination.stat().st_mode))
                except FileNotFoundError:
                    pass
                os.fsync(temporary.fileno())
                temporary.close()
                os.replace(path, self.destination)
            finally:
                path.unlink(missing_ok=True)
