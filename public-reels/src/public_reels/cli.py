"""Command line entry point. Paths are relative to the folder the command runs in."""

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

from public_reels.core import read_links, save_reel
from public_reels.store import SessionCsv, Store
from public_reels.video import ReelError

LINKS = Path("../private_data/links.txt")
DOWNLOADS = Path("downloads")


def _printable(text: str | None) -> str:
    """Make platform text safe for the terminal: one line, no control characters."""
    return "".join(c if c.isprintable() else " " for c in text or "")


def download() -> int:
    missing = [tool for tool in ("ffmpeg", "ffprobe") if not shutil.which(tool)]
    if missing:
        print(f"Error: {' and '.join(missing)} not found. Install with: brew install ffmpeg", file=sys.stderr)
        return 1
    try:
        links = read_links(LINKS)
    except (OSError, UnicodeError) as error:
        print(f"Error: cannot read {LINKS.resolve()}: {error}", file=sys.stderr)
        return 1
    if not links:
        print(f"Error: no links in {LINKS.resolve()}", file=sys.stderr)
        return 1

    store = Store(DOWNLOADS)
    session = SessionCsv(DOWNLOADS / "sessions")
    failures = 0
    for number, link in links:
        try:
            record, downloaded = save_reel(link, store)
        except (ValueError, ReelError, OSError, sqlite3.Error) as error:
            failures += 1
            print(f"Line {number}: failed: {error}", file=sys.stderr)
            continue
        print(f"Line {number}: {'downloaded' if downloaded else 'already saved'}: {record['file_path']}", flush=True)
        try:
            session.add(record)
        except OSError as error:
            failures += 1
            print(f"Line {number}: the video is saved, but the CSV write failed: {error}", file=sys.stderr)

    if session.created:
        print(f"Session CSV: {session.path}")
    if failures:
        print(f"{failures} of {len(links)} links had errors.", file=sys.stderr)
    return 1 if failures else 0


def show_list() -> int:
    records = Store(DOWNLOADS).all()
    if not records:
        print("No saved reels.")
        return 0
    for record in records:
        duration = "unknown" if record["duration"] is None else f"{record['duration']:.1f}s"
        caption = _printable(record["caption"])
        print(f"{record['platform']} | {_printable(record['account'])} | posted {record['upload_date']} | {duration}")
        print(f"  {record['file_path']}")
        print(f"  {caption[:80]}{'...' if len(caption) > 80 else ''}")
    return 0


def main() -> None:
    description = "Instagram and Facebook downloader. Public reels only."
    parser = argparse.ArgumentParser(prog="public-reels", description=description)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "download",
        help=f"download every link in {LINKS} (public reels only)",
        description=f"Download every link in {LINKS}. Public reels only.",
    )
    commands.add_parser("list", help="list saved reels", description="List saved reels. Public reels only.")
    arguments = parser.parse_args()
    sys.exit(download() if arguments.command == "download" else show_list())


if __name__ == "__main__":
    main()
