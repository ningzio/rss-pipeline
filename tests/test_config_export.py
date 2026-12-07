import subprocess
import sys
from contextlib import closing

import pytest
from config_db_fixture import six_workflow_config

from rss_pipeline.config_db import ConfigDB
from rss_pipeline.config_file import ConfigFile, dump_yaml, parse_config
from rss_pipeline.export_config import export_config
from rss_pipeline.store import Database


def test_cli_exports_semantic_backup_privately_without_migrating(tmp_path):
    raw = six_workflow_config()
    raw["workflows"][0]["sources"][0]["url"] += "?access_key=fixture-source-token"
    seed = tmp_path / "seed.yaml"
    seed.write_text(dump_yaml(raw))
    database = Database(tmp_path / "_pipeline.sqlite3")
    repository = ConfigDB(database)
    original, settings = repository.initialize(ConfigFile(seed, seed))
    output = tmp_path / "export.yaml"
    output.write_text("Previous export")
    output.chmod(0o644)
    seed.unlink()
    with closing(database.connect()) as db:
        schema_before = list(db.execute("SELECT sql FROM sqlite_master ORDER BY name"))
    result = subprocess.run(
        [sys.executable, "-m", "rss_pipeline.export_config", "--database", str(database.path),
         "--output", str(output)],
        capture_output=True, text=True, check=True,
    )
    assert not result.stdout
    assert "fixture-source-token" not in result.stderr
    assert output.stat().st_mode & 0o777 == 0o600
    assert parse_config(output.read_text()) == settings
    assert "access_key=fixture-source-token" in output.read_text()
    assert repository.read() == original
    with closing(database.connect()) as db:
        assert list(db.execute("SELECT sql FROM sqlite_master ORDER BY name")) == schema_before


def test_export_rejects_overwriting_the_database(tmp_path):
    path = tmp_path / "database.sqlite3"
    Database(path)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="differ"):
        export_config(path, path)
    assert path.read_bytes() == before
