"""Saved files, the SQLite history and the session CSV."""

import csv
import os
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
        return connection

    def get(self, platform: str, post_id: str) -> dict | None:
        with closing(self._connect()) as connection:
            query = "SELECT * FROM downloads WHERE platform = ? AND post_id = ?"
            row = connection.execute(query, (platform, post_id)).fetchone()
        return dict(row) if row else None

    def all(self) -> list[dict]:
        if not self.database.is_file():
            return []
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM downloads ORDER BY downloaded_at, rowid").fetchall()
        return [dict(row) for row in rows]

    def new_work_dir(self) -> Path:
        parent = self.root / ".work"
        parent.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(dir=parent))

    def save(self, source: Path, stem: str, record: dict) -> dict:
        """Move a finished video into place and record it. Neither remains alone if recording fails."""
        target = self.root / record["platform"] / f"{stem}.mp4"
        target.parent.mkdir(parents=True, exist_ok=True)
        record = {**record, "file_path": str(target)}
        os.replace(source, target)
        try:
            with closing(self._connect()) as connection, connection:
                marks = ", ".join("?" for _ in COLUMNS)
                connection.execute(
                    f"INSERT OR REPLACE INTO downloads ({', '.join(COLUMNS)}) VALUES ({marks})",
                    [record[column] for column in COLUMNS],
                )
        except sqlite3.Error:
            os.replace(target, source)
            raise
        return record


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
        name = Path(record["file_path"]).name
        if name in self._seen:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mode, encoding = ("a", "utf-8") if self.created else ("x", "utf-8-sig")
        with self.path.open(mode, newline="", encoding=encoding) as file:
            writer = csv.writer(file)
            if not self.created:
                writer.writerow(["file_name", "description"])
                self.created = True
            writer.writerow([name, csv_safe(record["caption"])])
        self._seen.add(name)
