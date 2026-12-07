"""Export SQLite configuration to a private YAML file without starting the worker."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from .config_db import ConfigDB
from .config_file import ConfigFile, InvalidConfig, dump_yaml, validate_config


def export_config(database: Path, output: Path) -> None:
    database = database.resolve(strict=True)
    output = output.resolve()
    if output == database:
        raise ValueError("Export output must differ from the database")
    # Do not construct Database: exports must never run schema/content migrations.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if not db.execute("SELECT revision FROM config_state WHERE id=1").fetchone():
            raise InvalidConfig(["数据库配置尚未初始化"])
        data = ConfigDB._data(db)
        validate_config(data)
        text = dump_yaml(data)
    ConfigFile._write(output, text.encode("utf-8"), preserve_mode=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    export_config(args.database, args.output)


if __name__ == "__main__":
    main()
