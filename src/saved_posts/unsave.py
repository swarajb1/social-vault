"""Which posts qualify for unsaving, the unsave log, and copying its results into the status file.

A post qualifies if it was downloaded and none of its files is empty. A download saves every file or none, so a
recorded file that is absent was removed on purpose and doesn't block unsaving. An empty one is a broken download. Unsaving only reads the download database,
which public mode's code writes. A change to its downloads or post_files tables must keep this working.
"""

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from public_reels.marks import AVAILABLE, Marks
from saved_posts.instagram.saved import post_id as id_from_link

DONE = ("unsaved", "not_saved", "skipped")  # a post with one of these in the log isn't opened again


class UnsaveLog:
    """One JSON object per line, only ever appended."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def done(self) -> set[str]:
        """Posts that need nothing more."""
        return set(self.finished())

    def finished(self) -> dict[str, tuple[str, str]]:
        """{post ID: (result, time)}. A line that can't be read stops the run rather than being ignored."""
        if not self.path.is_file():
            return {}
        finished = {}
        for number, line in enumerate(self.path.read_text(encoding="utf-8").split("\n"), 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                post_id, result = entry["post_id"], entry["result"]
            except (ValueError, KeyError, TypeError):
                raise ValueError(f"{self.path} line {number} isn't a log entry") from None
            if result in DONE:
                finished[post_id] = (result, str(entry.get("time", "")))
        return finished

    def write(self, post_id: str, result: str) -> None:
        """The line is on disk when this returns."""
        entry = {
            "time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "post_id": post_id,
            "link": f"https://www.instagram.com/p/{post_id}/",
            "result": result,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+b") as file:
            if file.tell():
                file.seek(-1, os.SEEK_END)
                if file.read(1) != b"\n":
                    file.write(b"\n")
            file.write(json.dumps(entry).encode() + b"\n")
            file.flush()
            os.fsync(file.fileno())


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
    """Return the post's files. Empty if it was never downloaded."""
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


def empty_files(files: list[str]) -> list[str]:
    """Files that are there but have zero bytes: a broken download. An absent file was removed on purpose."""
    return [name for name in files if Path(name).is_file() and Path(name).stat().st_size == 0]


def update_status(marks: Marks, history: sqlite3.Connection, log: UnsaveLog) -> int:
    """Copy finished unsaves into the status file. A post that was never downloaded gets no row."""
    return marks.set_unsaves([
        (post_id, result, when)
        for post_id, (result, when) in log.finished().items()
        if recorded_files(history, post_id) or (marks.get(post_id) or {}).get("status") == AVAILABLE
    ])


def pick_links(
    history: sqlite3.Connection, lines: list[str], done: set[str]
) -> tuple[list[str], list[str], list[tuple[str, str]]]:
    """Return (post IDs to open, in the order given; notes about downloads with empty files; (post ID, reason) of
    those downloads, to mark failed so they are downloaded again)."""
    chosen: list[str] = []
    notes: list[str] = []
    retry: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line in lines:
        link = line.strip()
        if link.startswith("#") or urlsplit(link).netloc not in ("instagram.com", "www.instagram.com"):
            continue
        post_id = id_from_link(link)
        if not post_id or post_id in seen or post_id in done:
            continue
        seen.add(post_id)
        qualifies, reason = verdict(history, post_id)
        if qualifies:
            chosen.append(post_id)
        elif recorded_files(history, post_id):
            notes.append(f"https://www.instagram.com/p/{post_id}/ : {reason}")
            retry.append((post_id, reason))
    return chosen, notes, retry


def verdict(history: sqlite3.Connection, post_id: str) -> tuple[bool, str]:
    """Return (qualifies, reason)."""
    files = recorded_files(history, post_id)
    if not files:
        return False, "stays saved: no download record"
    empty = empty_files(files)
    if empty:
        return False, f"stays saved, marked failed to download again: empty {', '.join(empty)}"
    return True, "qualifies"
