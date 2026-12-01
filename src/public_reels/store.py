"""Saved files, the SQLite history and the session CSV."""

import csv
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

COLUMNS = (
    "platform",
    "post_id",
    "source_url",
    "account",
    "caption",
    "upload_date",
    "duration",
    "file_path",
    "downloaded_at",
)


class Store:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.database = root / "vault.db"

    def _connect(self) -> sqlite3.Connection:
        self.root.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database)
        connection.row_factory = sqlite3.Row
        connection.execute(
            f"CREATE TABLE IF NOT EXISTS downloads ({', '.join(COLUMNS)}, PRIMARY KEY (platform, post_id))"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS post_files "
            "(platform, post_id, sequence, file_path, PRIMARY KEY (platform, post_id, sequence))"
        )
        return connection

    @staticmethod
    def _record(connection: sqlite3.Connection, row: sqlite3.Row) -> dict:
        """Add "files". Only carousels have post_files rows; other records have the single file_path."""
        query = "SELECT file_path FROM post_files WHERE platform = ? AND post_id = ? ORDER BY sequence"
        listed = [found[0] for found in connection.execute(query, (row["platform"], row["post_id"]))]
        return {**dict(row), "files": listed or [row["file_path"]]}

    def get(self, platform: str, post_id: str) -> dict | None:
        with closing(self._connect()) as connection:
            query = "SELECT * FROM downloads WHERE platform = ? AND post_id = ?"
            row = connection.execute(query, (platform, post_id)).fetchone()
            return self._record(connection, row) if row else None

    def all(self) -> list[dict]:
        if not self.database.is_file():
            return []
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM downloads ORDER BY downloaded_at, rowid").fetchall()
            return [self._record(connection, row) for row in rows]

    def new_work_dir(self) -> Path:
        parent = self.root / ".work"
        parent.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(dir=parent))

    def save(self, outputs: list[tuple[Path, str]], record: dict, numbered: bool) -> dict:
        """Move a post's finished files, as (source, file name), into place and record them.

        All or nothing: on any failure the new files go back and any files they replaced are restored.
        """
        folder = self.root / record["platform"]
        folder.mkdir(parents=True, exist_ok=True)
        targets = [folder / name for _, name in outputs]
        record = {**record, "file_path": str(targets[0]), "files": [str(target) for target in targets]}
        backup = self.new_work_dir()
        moves: list[tuple[Path, Path]] = []  # (from, to), undone in reverse order
        try:
            for (source, _), target in zip(outputs, targets):
                if target.exists():
                    os.replace(target, backup / target.name)
                    moves.append((target, backup / target.name))
                os.replace(source, target)
                moves.append((source, target))
            self._write(record, numbered)
        except BaseException:
            for before, after in reversed(moves):
                os.replace(after, before)
            backup.rmdir()
            raise
        shutil.rmtree(backup, ignore_errors=True)
        return record

    def _write(self, record: dict, numbered: bool) -> None:
        key = (record["platform"], record["post_id"])
        with closing(self._connect()) as connection, connection:  # one transaction for both tables
            marks = ", ".join("?" for _ in COLUMNS)
            connection.execute(
                f"INSERT OR REPLACE INTO downloads ({', '.join(COLUMNS)}) VALUES ({marks})",
                [record[column] for column in COLUMNS],
            )
            connection.execute("DELETE FROM post_files WHERE platform = ? AND post_id = ?", key)
            if numbered:
                connection.executemany(
                    "INSERT INTO post_files (platform, post_id, sequence, file_path) VALUES (?, ?, ?, ?)",
                    [(*key, sequence, name) for sequence, name in enumerate(record["files"], start=1)],
                )


def csv_safe(text: str) -> str:
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


class SessionCsv:
    """One CSV per session, created when its first row is written."""

    def __init__(self, directory: Path) -> None:
        started = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%fZ")
        self.path = directory / f"session__{started}.csv"
        self.created = False
        self._seen: set[str] = set()

    def add(self, record: dict) -> None:
        """Write one row for each of the post's files not already listed in this session."""
        for name in (Path(file).name for file in record["files"]):
            if name not in self._seen:
                self._add_row(name, record["caption"])

    def _add_row(self, name: str, caption: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mode, encoding = ("a", "utf-8") if self.created else ("x", "utf-8-sig")
        with self.path.open(mode, newline="", encoding=encoding) as file:
            writer = csv.writer(file)
            if not self.created:
                writer.writerow(["file_name", "description"])
                self.created = True
            writer.writerow([name, csv_safe(caption)])
        self._seen.add(name)
