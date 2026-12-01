"""Whether a saved post qualifies for unsaving: public mode downloaded it, and its files are still present.

public mode's database is read, never written. A change to its downloads or post_files tables must keep this working.
"""

import sqlite3
from pathlib import Path


def open_history(database: Path) -> sqlite3.Connection:
    """Open the download history read-only, and fail now if it is missing or has other tables."""
    if not database.is_file():
        raise sqlite3.OperationalError(f"no download history at {database.resolve()}")
    connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
    try:
        recorded_files(connection, "")
        connection.execute("SELECT file_path, sequence FROM post_files LIMIT 0")
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def recorded_files(history: sqlite3.Connection, post_id: str) -> list[str]:
    """Return the post's files. Empty if public mode never downloaded it."""
    key = (post_id,)
    record = history.execute(
        "SELECT file_path FROM downloads WHERE platform = 'instagram' AND post_id = ?", key
    ).fetchone()
    if record is None:
        return []
    carousel = history.execute(
        "SELECT file_path FROM post_files WHERE platform = 'instagram' AND post_id = ? ORDER BY sequence", key
    ).fetchall()
    return [row[0] for row in carousel] or [record[0]]


def missing_files(files: list[str]) -> list[str]:
    """A file that is absent or zero bytes counts as missing."""
    return [name for name in files if not (Path(name).is_file() and Path(name).stat().st_size > 0)]


def verdict(history: sqlite3.Connection, post_id: str) -> tuple[bool, str]:
    """Return (qualifies, reason)."""
    files = recorded_files(history, post_id)
    if not files:
        return False, "stays saved: no download record"
    missing = missing_files(files)
    if missing:
        return False, f"stays saved: missing {', '.join(missing)}"
    return True, "would be unsaved"
