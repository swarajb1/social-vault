"""Command line entry point. Paths are relative to the folder the command runs in."""

import argparse
import os
import random
import shutil
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

from public_reels.core import parse_url, read_links, save_post, saved_record
from public_reels.marks import AVAILABLE, FAILED, Completed, Marks
from public_reels.store import SessionCsv, Store
from public_reels.video import ReelError

LINKS = Path("private_data/links.txt")
DOWNLOADS = Path("downloads")
SCOPE = "Public posts only (Facebook: reels only)"
ERRORS = (ValueError, ReelError, OSError, sqlite3.Error)
DOWNLOAD_PAUSE_SECONDS = 5

# For saved links, where the list can be long.
DEFAULT_LIMIT = 10
PAUSE_SECONDS = (DOWNLOAD_PAUSE_SECONDS, DOWNLOAD_PAUSE_SECONDS)
RATE_LIMIT_SIGNS = ("exceeded the rate-limit", "HTTP Error 429", "HTTPError 429")


def _printable(text: str | None) -> str:
    """Make platform text safe for the terminal: one line, no control characters."""
    return "".join(c if c.isprintable() else " " for c in text or "")


def tools_found() -> bool:
    missing = [tool for tool in ("ffmpeg", "ffprobe") if not shutil.which(tool)]
    if missing:
        print(f"Error: {' and '.join(missing)} not found. Install with: brew install ffmpeg", file=sys.stderr)
    return not missing


def load_links(path: Path, allow_empty: bool = False) -> list[tuple[int, str]] | None:
    """Check the tools and read the links. Print the problem and return None if either fails."""
    if not tools_found():
        return None
    try:
        links = read_links(path)
    except (OSError, UnicodeError) as error:
        print(f"Error: cannot read {path.resolve()}: {error}", file=sys.stderr)
        return None
    if not links and not allow_empty:
        print(f"Error: no links in {path.resolve()}", file=sys.stderr)
        return None
    return links


def _instagram_id(line: str) -> str | None:
    """The post ID of an Instagram link line. None for comments, blank lines and anything else."""
    try:
        platform, post_id, _ = parse_url(line.strip().lstrip("﻿"))
    except ValueError:
        return None
    return post_id if platform == "instagram" else None


def remove_link(path: Path, post_id: str) -> None:
    """Take every line of this post out of the links file. Other lines are kept byte for byte.

    ponytail: no file lock, so a link appended by insta-collect during the rewrite could be lost. Don't run both.
    """
    lines = path.read_bytes().decode("utf-8").split("\n")
    kept = [line for line in lines if _instagram_id(line) != post_id]
    if len(kept) == len(lines):
        return
    _replace_text(path, "\n".join(kept))


def _replace_text(path: Path, text: str) -> None:
    """Write a complete new file, then swap it in, so an interruption never leaves half a file."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=".links-", suffix=".tmp")
    temporary = Path(name)
    try:
        with open(handle, "w", encoding="utf-8", newline="") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def move_links(source: Path, links_path: Path, status_path: Path, count: int) -> int:
    """Move the last count Instagram links of source to the end of links_path, in source order.

    Links already in links_path or status_path are taken out of source but not added again. They are added
    before source is rewritten, so a crash in between leaves a link in both files, never in neither.
    ponytail: no lock on links_path, so don't run this while a saved links download or collect runs.
    """
    try:
        lines = source.read_bytes().decode("utf-8").split("\n")
        existing = links_path.read_bytes().decode("utf-8") if links_path.exists() else ""
        known = {_instagram_id(line) for line in existing.split("\n")} | set(Marks(status_path).rows)
    except (OSError, UnicodeError, ValueError) as error:
        print(f"Error: {error}. Nothing was moved.", file=sys.stderr)
        return 1
    taken: list[int] = []  # line indexes, found from the bottom
    for index in range(len(lines) - 1, -1, -1):
        if len(taken) == count:
            break
        if _instagram_id(lines[index]):
            taken.append(index)
    if not taken:
        print(f"No Instagram links in {source}. Nothing was moved.")
        return 0
    added: list[str] = []
    for index in reversed(taken):
        post_id = _instagram_id(lines[index])
        if post_id not in known:
            known.add(post_id)
            added.append(lines[index].strip().lstrip("\ufeff"))
    try:
        if added:
            with links_path.open("a", encoding="utf-8") as file:
                gap = "\n" if existing and not existing.endswith("\n") else ""
                file.write(gap + "\n".join(added) + "\n")
                file.flush()
                os.fsync(file.fileno())
        drop = set(taken)
        kept = [line for index, line in enumerate(lines) if index not in drop]
        _replace_text(source, "\n".join(kept))
    except OSError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    left = sum(1 for line in kept if _instagram_id(line))
    print(f"Moved {len(taken)} links ({len(added)} added to {links_path}, {len(taken) - len(added)} already tracked). "
          f"{left} Instagram links left in {source}.")
    return 0


def _where(number: int, link: str) -> str:
    """"Line 3 LINK". Line 0 is a link taken from the status file, not the links file."""
    return f"Line {number} {link}" if number else link


def _saved_text(record: dict) -> str:
    files = record["files"]
    return files[0] if len(files) == 1 else f"{len(files)} files in {Path(files[0]).parent}"


def download(links_path: Path = LINKS) -> int:
    links = load_links(links_path)
    if links is None:
        return 1

    store = Store(DOWNLOADS)
    session = SessionCsv(DOWNLOADS / "sessions")
    failures = 0
    pause = False  # an already saved post makes no request, so nothing to wait after
    for count, (number, link) in enumerate(links, 1):
        if pause:
            time.sleep(DOWNLOAD_PAUSE_SECONDS)
        pause = True
        where = f"[{count}/{len(links)}] {_where(number, link)}"
        try:
            record, downloaded = save_post(link, store)
            pause = downloaded
        except ERRORS as error:
            failures += 1
            print(f"{where} : failed: {error}", file=sys.stderr)
            continue
        print(f"{where} : {'downloaded' if downloaded else 'already saved'}: {_saved_text(record)}", flush=True)
        try:
            session.add(record)
        except OSError as error:
            failures += 1
            print(f"{where} : the post is saved, but the CSV write failed: {error}", file=sys.stderr)

    if session.created:
        print(f"Session CSV: {session.path}")
    if failures:
        print(f"{failures} of {len(links)} links had errors.", file=sys.stderr)
    return 1 if failures else 0


def download_saved(links_path: Path, status_path: Path, limit: int, retry_failed: bool) -> int:
    """Download saved Instagram links and mark each one. limit counts download attempts; 0 means all.

    A link moves from the links file to the status file once it is marked. Failed ones come back from there.
    """
    links = load_links(links_path, allow_empty=True)
    if links is None:
        return 1
    try:
        marks = Marks(status_path)
        completed = Completed(status_path.parent / "completed.csv")
    except (OSError, ValueError) as error:
        print(f"Error: cannot use {status_path.resolve()}: {error}. Nothing was changed.", file=sys.stderr)
        return 1
    failed = [(0, row["link"]) for row in marks.rows.values() if row["status"] == FAILED]
    try:
        return run_saved(
            links + failed, marks, Store(DOWNLOADS), limit, retry_failed, on_marked=partial(remove_link, links_path),
            completed=completed,
        )
    except (OSError, sqlite3.Error) as error:
        print(f"Error: the run stopped: {error}", file=sys.stderr)
        return 1


def last_failure(marks: Marks, post_id: str) -> str:
    """When the post last failed. Empty if it didn't, so untried links sort first."""
    mark = marks.get(post_id)
    return mark["checked_at"] if mark and mark["status"] == FAILED else ""


class SavedRun:
    """One saved links run, one post at a time: the download, its mark, CSV rows, stop rules and summary.

    The defaults are public mode's; saved posts mode passes its logged-in ones.
    on_marked(post_id) runs once the post has a row in the status file.
    Each post this run downloads and marks available is added to completed, with method, or method(post_id).
    """

    def __init__(
        self,
        marks: Marks,
        store: Store,
        fetch: Callable | None = None,
        stop_signs: tuple[str, ...] = RATE_LIMIT_SIGNS,
        max_failures: int = 0,  # failures in a row that stop the run; 0 never stops
        reason_prefix: str = "",
        on_available: Callable[[str], None] | None = None,
        on_marked: Callable[[str], None] = lambda _post_id: None,
        completed: Completed | None = None,
        method: str | Callable[[str], str] = "public",
    ) -> None:
        self.marks, self.store, self.fetch = marks, store, fetch or save_post
        self.stop_signs, self.max_failures, self.reason_prefix = stop_signs, max_failures, reason_prefix
        self.on_available, self.on_marked, self.completed, self.method = on_available, on_marked, completed, method
        self.session = SessionCsv(DOWNLOADS / "sessions")
        self.failures = self.downloaded = self.already = self.in_a_row = 0
        self.stopped = ""  # why the run must stop; empty while it may go on

    def finish(self, post_id: str, link: str, record: dict, fresh: bool = False) -> bool:
        """A post is available only once its description CSV row is also written. fresh: this run downloaded it."""
        try:
            self.session.add(record)
        except OSError as error:
            self.marks.mark(post_id, link, FAILED, f"The post is saved, but the CSV write failed: {error}")
            print(f"{link} : the post is saved, but the CSV write failed: {error}", file=sys.stderr)
            self.on_marked(post_id)
            return False
        mark = self.marks.get(post_id)
        if not mark or (mark["status"], mark["link"]) != (AVAILABLE, link):
            self.marks.mark(post_id, link, AVAILABLE)
        self.on_marked(post_id)
        if self.completed and fresh:  # before the unsave, which can stop the run
            used = self.method if isinstance(self.method, str) else self.method(post_id)
            self.completed.add(post_id, link, used, record["downloaded_at"])
        if self.on_available:
            self.on_available(post_id)
        return True

    def keep(self, where: str, post_id: str, link: str, record: dict) -> None:
        """A post that is already saved: no network."""
        print(f"{where} : already saved: {_saved_text(record)}", flush=True)
        if self.finish(post_id, link, record):
            self.already += 1
        else:
            self.failures += 1

    def attempt(self, where: str, post_id: str, link: str) -> None:
        """Download one post. Sets stopped when the run must not go on."""
        try:
            record, fresh = self.fetch(link, self.store, redo_empty=True)
        except ERRORS as error:
            print(f"{where} : failed: {error}", file=sys.stderr, flush=True)
            if any(sign in str(error) for sign in self.stop_signs):
                if any(sign in str(error) for sign in RATE_LIMIT_SIGNS):
                    self.stopped = ("Instagram is limiting requests. That link was not marked. "
                                    "Wait before running again.")
                else:  # one post refused: mark it so it doesn't lead every later run
                    self.failures += 1
                    self.marks.mark(post_id, link, FAILED, f"{self.reason_prefix}{error}")
                    self.on_marked(post_id)
                    self.stopped = ("Instagram refused access. That link was marked failed. "
                                    "Check the login, then run again.")
                return
            self.failures += 1
            self.in_a_row += 1
            self.marks.mark(post_id, link, FAILED, f"{self.reason_prefix}{error}")
            self.on_marked(post_id)
        else:
            print(f"{where} : downloaded: {_saved_text(record)}", flush=True)
            if self.finish(post_id, link, record, fresh):
                self.downloaded += 1
                self.in_a_row = 0
            else:
                self.failures += 1
                self.in_a_row += 1
        if self.max_failures and self.in_a_row >= self.max_failures:
            self.stopped = (f"{self.in_a_row} links failed in a row. "
                            f"Check your connection and the reasons in {self.marks.path}.")

    def summary(self, invalid: int = 0, skipped: int = 0, waiting: int = 0) -> int:
        """Print the run's totals. Return the exit code."""
        if self.session.created:
            print(f"Session CSV: {self.session.path}")
        print(f"Status file: {self.marks.path}")
        print(f"Downloaded {self.downloaded}, already saved {self.already}, failed {self.failures}, "
              f"invalid lines {invalid}.")
        if skipped:
            print(f"Skipped {skipped} marked failed earlier. Use RETRY=1 to try them again.")
        if waiting:
            print(f"{waiting} not tried yet or still to retry. Run again to continue.")
        if self.stopped:
            print(f"Stopped: {self.stopped}", file=sys.stderr)
        return 1 if self.failures or invalid or self.stopped else 0


def run_saved(
    links: list,
    marks: Marks,
    store: Store,
    limit: int,
    retry_failed: bool,
    fetch: Callable | None = None,
    pause_seconds: tuple[int, int] = PAUSE_SECONDS,
    stop_signs: tuple[str, ...] = RATE_LIMIT_SIGNS,
    max_failures: int = 0,  # failures in a row that stop the run; 0 never stops
    reason_prefix: str = "",
    on_available: Callable[[str], None] | None = None,
    on_marked: Callable[[str], None] = lambda _post_id: None,
    completed: Completed | None = None,
    method: str | Callable[[str], str] = "public",
) -> int:
    """The saved links loop over a list. See SavedRun for the options. A link numbered 0 came from the status file."""
    run = SavedRun(marks, store, fetch, stop_signs, max_failures, reason_prefix, on_available, on_marked,
                   completed, method)
    invalid = skipped = 0
    seen: set[str] = set()
    saved: list[tuple[int, str, str, dict]] = []
    pending: list[tuple[int, str, str]] = []
    for number, link in links:
        try:
            platform, post_id, _ = parse_url(link)
            if platform != "instagram":
                raise ValueError("Unsupported URL: this file is for Instagram links only")
        except ValueError as error:
            invalid += 1
            print(f"{_where(number, link)} : failed: {error}", file=sys.stderr)
            continue
        if post_id in seen:
            continue
        seen.add(post_id)
        record = saved_record(link, store, redo_empty=True)
        if record:
            saved.append((number, post_id, link, record))
        elif (marks.get(post_id) or {}).get("status") == FAILED and not retry_failed:
            skipped += 1
            on_marked(post_id)
        else:
            pending.append((number, post_id, link))

    # New links go first, then failed ones tried longest ago, so retries can't get stuck on the same few.
    pending.sort(key=lambda entry: last_failure(marks, entry[1]))
    batch = pending[:limit] if limit else pending
    total = len(saved) + len(batch)

    for count, (number, post_id, link, record) in enumerate(saved, 1):  # no network, so no pause and no limit
        run.keep(f"[{count}/{total}] {_where(number, link)}", post_id, link, record)

    attempted = 0
    for count, (number, post_id, link) in enumerate(batch, len(saved) + 1):
        if attempted:
            time.sleep(random.uniform(*pause_seconds))
        attempted += 1
        run.attempt(f"[{count}/{total}] {_where(number, link)}", post_id, link)
        if run.stopped:
            break

    # A rate limited link was not marked, so it is still waiting.
    waiting = len(pending) - attempted + (1 if run.stopped.startswith("Instagram is limiting") else 0)
    return run.summary(invalid, skipped, waiting)


def _limit(text: str) -> int:
    if text == "all":
        return 0
    if text.isascii() and text.isdigit() and int(text) > 0:
        return int(text)
    raise argparse.ArgumentTypeError("use a number above zero, or all")


def _count(text: str) -> int:
    if text.isascii() and text.isdigit() and int(text) > 0:
        return int(text)
    raise argparse.ArgumentTypeError("use a number above zero")


def show_list() -> int:
    records = Store(DOWNLOADS).all()
    if not records:
        print("No saved posts.")
        return 0
    for record in records:
        files = record["files"]
        if len(files) > 1:
            kind = f"{len(files)} files"
        elif files[0].endswith((".jpg", ".webp")):
            kind = "picture"
        else:
            kind = "duration unknown" if record["duration"] is None else f"{record['duration']:.1f}s"
        caption = _printable(record["caption"])
        print(f"{record['platform']} | {_printable(record['account'])} | posted {record['upload_date']} | {kind}")
        more = f" (+{len(files) - 1} more)" if len(files) > 1 else ""
        print(f"  {files[0]}{more}")
        print(f"  {caption[:80]}{'...' if len(caption) > 80 else ''}")
    return 0


def main() -> None:
    description = f"Instagram and Facebook downloader. {SCOPE}."
    parser = argparse.ArgumentParser(prog="public-reels", description=description)
    commands = parser.add_subparsers(dest="command", required=True)
    downloading = commands.add_parser(
        "download",
        help=f"download every link in {LINKS}",
        description=f"Download every link in {LINKS}, or in another file. {SCOPE}.",
    )
    downloading.add_argument("--links", type=Path, help=f"links file to read instead of {LINKS}")
    downloading.add_argument("--status", type=Path, help="mark each Instagram link in this file (saved links)")
    downloading.add_argument("--limit", type=_limit, help=f"with --status: links to try, or all ({DEFAULT_LIMIT})")
    downloading.add_argument("--retry-failed", action="store_true", help="with --status: try failed links again")
    commands.add_parser("list", help="list saved posts", description=f"List saved posts. {SCOPE}.")
    text = "move the last Instagram links of one file to the end of a links file"
    moving = commands.add_parser("move-links", help=text, description=f"{text[0].upper()}{text[1:]}.")
    moving.add_argument("--from", dest="source", type=Path, required=True, help="file to take the links from")
    moving.add_argument("--links", type=Path, required=True, help="links file to add them to")
    moving.add_argument("--status", type=Path, required=True, help="status file of links already tried")
    moving.add_argument("--count", type=_count, default=100, help="how many links to move (100)")
    arguments = parser.parse_args()
    if arguments.command == "list":
        sys.exit(show_list())
    if arguments.command == "move-links":
        sys.exit(move_links(arguments.source, arguments.links, arguments.status, arguments.count))
    if arguments.status is None:
        if arguments.limit is not None or arguments.retry_failed:
            parser.error("--limit and --retry-failed need --status")
        sys.exit(download(arguments.links or LINKS))
    if arguments.links is None:
        parser.error("--status needs --links")
    limit = DEFAULT_LIMIT if arguments.limit is None else arguments.limit
    sys.exit(download_saved(arguments.links, arguments.status, limit, arguments.retry_failed))


if __name__ == "__main__":
    main()
