"""The status file: what happened to each saved link. The marks are for you; vault.db is the download history.

The unsave columns are filled by saved posts mode from its own log.
"""

import csv
import fcntl
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from public_reels.store import csv_safe

DOWNLOAD_COLUMNS = ["post_id", "link", "status", "reason", "checked_at"]  # all that older files have
UNSAVE_COLUMNS = ["unsave", "unsave_at"]
HEADER = DOWNLOAD_COLUMNS + UNSAVE_COLUMNS
AVAILABLE, FAILED = "available", "failed"
UNSAVE_VALUES = ("", "unsaved", "not_saved", "skipped")


class Completed:
    """Downloaded saved links: one row per post, only ever appended. A re-download keeps the first row."""

    HEADER = ["post_id", "link", "method", "downloaded_at"]

    def __init__(self, path: Path) -> None:
        self.path = path
        self.known: set[str] = set()
        if not path.exists():
            return
        with path.open(newline="", encoding="utf-8-sig") as file:
            reader = csv.DictReader(file)
            if reader.fieldnames != self.HEADER:  # an unexpected file is refused rather than appended to
                raise ValueError(f"{path} should have the columns {', '.join(self.HEADER)}")
            self.known = {row["post_id"] for row in reader}

    def add(self, post_id: str, link: str, method: str, when: str) -> None:
        """The row is on disk when this returns."""
        if post_id in self.known:
            return
        new = not self.path.exists()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", newline="", encoding="utf-8-sig" if new else "utf-8") as file:
            writer = csv.writer(file)
            if new:
                writer.writerow(self.HEADER)
            writer.writerow([post_id, csv_safe(link), method, when])
            file.flush()
            os.fsync(file.fileno())
        self.known.add(post_id)


class Marks:
    """One row per post ID, rewritten safely after every change.

    Each change locks the file, reads it again and writes it, so a download and an unsave run can share it.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.rows = self._read()

    def _read(self) -> dict[str, dict]:
        rows: dict[str, dict] = {}
        if not self.path.exists():
            return rows
        # An unexpected file is refused rather than overwritten.
        try:
            with self.path.open(newline="", encoding="utf-8-sig") as file:
                reader = csv.DictReader(file, strict=True)
                if reader.fieldnames not in (HEADER, DOWNLOAD_COLUMNS):
                    raise ValueError(f"expected the columns {', '.join(HEADER)}")
                for row in reader:
                    complete = None not in row and None not in row.values()
                    if not complete or row["status"] not in (AVAILABLE, FAILED):
                        raise ValueError(f"line {reader.line_num} is not a valid row")
                    row = {**dict.fromkeys(UNSAVE_COLUMNS, ""), **row}
                    if row["unsave"] not in UNSAVE_VALUES:
                        raise ValueError(f"line {reader.line_num} is not a valid row")
                    rows[row["post_id"]] = row
        except csv.Error as error:
            raise ValueError(str(error)) from error
        return rows

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Hold the file's lock and start from what is on disk now. The lock ends with the process at the latest."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.parent / f".{self.path.name}.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # waits while another command writes
            self.rows = self._read()
            yield

    def get(self, post_id: str) -> dict | None:
        return self.rows.get(post_id)

    def mark(self, post_id: str, link: str, status: str, reason: str = "") -> None:
        with self._locked():
            old = self.rows.get(post_id, {})
            self.rows[post_id] = {
                "post_id": post_id,
                "link": link,
                "status": status,
                "reason": csv_safe(" ".join(reason.split())),
                "checked_at": datetime.now(timezone.utc).isoformat(),
                **{column: old.get(column, "") for column in UNSAVE_COLUMNS},
            }
            self._write()

    def set_unsaves(self, results: list[tuple[str, str, str]]) -> int:
        """Record (post ID, "unsaved", "not_saved" or "skipped", time) for downloaded posts. Return how many rows changed."""
        changed = 0
        with self._locked():
            for post_id, result, when in results:
                row = self.rows.get(post_id)
                if row and (row["status"], row["unsave"], row["unsave_at"]) == (AVAILABLE, result, when):
                    continue
                if not row or row["status"] != AVAILABLE:  # downloaded, though this file didn't say so yet
                    link = row["link"] if row else f"https://www.instagram.com/p/{post_id}/"
                    row = {"post_id": post_id, "link": link, "status": AVAILABLE, "reason": "",
                           "checked_at": datetime.now(timezone.utc).isoformat()}
                    self.rows[post_id] = row
                row.update(unsave=result, unsave_at=csv_safe(when))
                changed += 1
            if changed:
                self._write()
        return changed

    def _write(self) -> None:
        """Write a complete new file, then swap it in, so an interruption never leaves half a file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(dir=self.path.parent, prefix=".status-", suffix=".tmp")
        temporary = Path(name)
        try:
            with open(handle, "w", newline="", encoding="utf-8-sig") as file:
                writer = csv.DictWriter(file, fieldnames=HEADER)
                writer.writeheader()
                writer.writerows(self.rows.values())
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
