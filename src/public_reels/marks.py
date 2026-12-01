"""The status file: what happened to each saved link. The marks are for you; vault.db is the download history."""

import csv
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from public_reels.store import csv_safe

HEADER = ["post_id", "link", "status", "reason", "checked_at"]
AVAILABLE, FAILED = "available", "failed"


class Marks:
    """One row per post ID, rewritten safely after every change."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.rows: dict[str, dict] = {}
        if not path.exists():
            return
        # An unexpected file is refused rather than overwritten.
        try:
            with path.open(newline="", encoding="utf-8-sig") as file:
                reader = csv.DictReader(file, strict=True)
                if reader.fieldnames != HEADER:
                    raise ValueError(f"expected the columns {', '.join(HEADER)}")
                for row in reader:
                    if None in row or None in row.values() or row["status"] not in (AVAILABLE, FAILED):
                        raise ValueError(f"line {reader.line_num} is not a valid row")
                    self.rows[row["post_id"]] = row
        except csv.Error as error:
            raise ValueError(str(error)) from error

    def get(self, post_id: str) -> dict | None:
        return self.rows.get(post_id)

    def mark(self, post_id: str, link: str, status: str, reason: str = "") -> None:
        self.rows[post_id] = {
            "post_id": post_id,
            "link": link,
            "status": status,
            "reason": csv_safe(" ".join(reason.split())),
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
        self._write()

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
