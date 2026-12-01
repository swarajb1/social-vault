"""Command line entry point. Paths are relative to the folder the command runs in."""

import argparse
import contextlib
import signal
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from selenium.common.exceptions import WebDriverException

from public_reels.marks import Marks
from saved_posts.instagram import login, post, saved
from saved_posts.instagram.browser import Browser, StopRun, chrome
from saved_posts.unsave import UnsaveLog, open_history, pick_links, update_status, verdict

PRIVATE = Path("private_data/saved-posts/instagram")
LINKS = PRIVATE / "links.txt"
STATUS = PRIVATE / "status.csv"  # also written by the saved links download
SAVED_URL = PRIVATE / "saved_url.txt"
UNSAVE_LOG = PRIVATE / "unsave_log.jsonl"
LOGIN_FILE = Path("zz_saved/logins/insta.json")
HISTORY = Path("downloads/vault.db")
DEFAULT_SCROLLS = 5
DEFAULT_LIMIT = 10
RESULTS = {
    "unsaved": "unsaved",
    "not_saved": "already not saved",
    "skipped": "skipped, page didn't look as expected",
    "kept": "stays saved, record or file missing",
    "unconfirmed": "unconfirmed",
}
NOT_CONFIRMED = (
    "LOG OUT NOT CONFIRMED. You may still be logged in on Instagram's side.\n"
    "End this session from another Instagram login, in the list of places where you're logged in."
)


class LinkFile:
    """Append posts that aren't in the links file yet. Existing lines are never changed."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.known: set[str | None] = set()
        self.added = 0
        self._read()

    def _read(self) -> bool:
        """Take in the posts now in the file. Return True if its last line has no newline."""
        text = self.path.read_text(encoding="utf-8-sig") if self.path.is_file() else ""
        lines = (line.strip() for line in text.split("\n"))
        self.known.update(saved.post_id(line) for line in lines if line and not line.startswith("#"))
        return bool(text) and not text.endswith("\n")

    def add(self, post_id: str) -> None:
        if post_id in self.known:
            return
        # Read again just before writing: the file may have changed during the run.
        # ponytail: no file lock, so two writes at the same instant could still repeat a link
        needs_newline = self._read()
        if post_id in self.known:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as file:
            if needs_newline:
                file.write("\n")
            file.write(f"https://www.instagram.com/p/{post_id}/\n")
        self.known.add(post_id)
        self.added += 1


def _guarded(work: Callable[[], None]) -> bool:
    """Run the work. Print why if it stops early. Return True if it finished."""
    try:
        work()
    except StopRun as error:
        print(f"Stopped: {error}", file=sys.stderr)
    except EOFError:
        print("Stopped: run this in a terminal, where you can press Enter.", file=sys.stderr)
    except KeyboardInterrupt:
        with contextlib.suppress(OSError):
            print("Stopped by you.", file=sys.stderr)
    except WebDriverException as error:
        print(f"Stopped: Chrome failed: {(error.msg or type(error).__name__).splitlines()[0]}", file=sys.stderr)
    else:
        return True
    return False


def _session(work: Callable[[Browser, login.Credentials | None], None]) -> bool:
    """Open Chrome, do the work and always try to log out. True only if both succeeded."""
    finished = False
    logged_out = True
    try:
        credentials = login.load(LOGIN_FILE)
    except ValueError as error:  # before Chrome opens
        print(f"Error: {error}", file=sys.stderr)
        return False
    if credentials is None:
        print(f"No {LOGIN_FILE}, so you log in yourself.")
    try:
        with chrome() as driver:
            browser = Browser(driver)
            try:
                finished = _guarded(lambda: work(browser, credentials))
            finally:  # also when an error is on its way out
                logged_out = saved.end_session(browser)
                with contextlib.suppress(OSError):
                    if not logged_out:
                        print(NOT_CONFIRMED, file=sys.stderr)
                    elif browser.login_prompted:
                        print("Instagram shows you're logged out.")
    except KeyboardInterrupt:
        print("Stopped by you.", file=sys.stderr)
    except WebDriverException as error:
        print(f"Stopped: Chrome failed: {(error.msg or type(error).__name__).splitlines()[0]}", file=sys.stderr)
    return finished and logged_out


def _walk_saved(max_scrolls: int, found) -> bool:
    """Log in and read the saved list."""

    def work(browser: Browser, credentials: login.Credentials | None) -> None:
        url = saved.log_in(browser, SAVED_URL, credentials=credentials)
        print("Reading your saved posts. There are 10 to 20 seconds between actions.", flush=True)
        count, ended = saved.collect(browser, url.removeprefix("https://www.instagram.com"), max_scrolls, found)
        more = "No new posts in the last scrolls." if ended else "Stopped at the scroll limit. SCROLLS=all reads on."
        print(f"Read {count} saved posts. {more}")

    return _session(work)


def collect(max_scrolls: int) -> int:
    try:
        links = LinkFile(LINKS)
    except (OSError, UnicodeError) as error:
        print(f"Error: cannot read {LINKS.resolve()}: {error}", file=sys.stderr)
        return 1
    try:
        finished = _walk_saved(max_scrolls, links.add)
    except (OSError, UnicodeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        finished = False
    print(f"Added {links.added} new links to {LINKS}.")
    return 0 if finished else 1


def _sync_status(history: sqlite3.Connection, log: UnsaveLog) -> bool:
    """Read the status file afresh and bring its unsave columns up to date with the log."""
    try:
        update_status(Marks(STATUS), history, log)
    except (OSError, UnicodeError, ValueError, sqlite3.Error) as error:
        print(f"Error: couldn't update {STATUS}: {error}", file=sys.stderr)
        return False
    return True


def unsave(limit: int, preview: bool) -> int:
    """Unsave downloaded posts from the saved links file, one link at a time. limit 0 means all."""
    try:
        history = open_history(HISTORY)  # checked first, so you don't log in for nothing
    except sqlite3.Error as error:
        print(f"Error: cannot use the download history: {error}\nNo post can qualify for unsaving.", file=sys.stderr)
        return 1
    with closing(history):
        log = UnsaveLog(UNSAVE_LOG)
        try:
            ready, notes = pick_links(history, LINKS, log.done())
        except (OSError, UnicodeError, ValueError, sqlite3.Error) as error:
            print(f"Error: {error}", file=sys.stderr)
            return 1
        for note in notes:
            print(note)
        batch = ready[:limit] if limit else ready
        print(f"{len(ready)} posts in {LINKS} are downloaded and not yet unsaved. This run covers {len(batch)}.")
        if preview:
            for post_id in batch:
                print(post.POST_URL.format(post_id))
            print("Preview only. Chrome wasn't opened and nothing changed.")
            return 0
        if not _sync_status(history, log):  # before Chrome, so a bad status file stops the run early
            return 1
        if not batch:
            print("Nothing to unsave. Chrome wasn't opened.")
            return 0
        print(f"THIS UNSAVES up to {len(batch)} posts from your Instagram account.", flush=True)
        results: Counter[str] = Counter()

        def report(post_id: str, result: str) -> None:
            results[result] += 1
            print(f"{post_id}: {RESULTS[result]}", flush=True)

        def work(browser: Browser, credentials: login.Credentials | None) -> None:
            saved.sign_in(browser, credentials)
            post.unsave_posts(browser, batch, lambda post_id: verdict(history, post_id)[0], log, report)

        finished = False
        try:
            finished = _session(work)
        except (OSError, sqlite3.Error) as error:
            print(f"Error: {error}", file=sys.stderr)
        finally:  # also after a stopped run
            synced = _sync_status(history, log)
    print(", ".join(f"{text}: {results[result]}" for result, text in RESULTS.items()) + f". Log: {UNSAVE_LOG}")
    return 0 if finished and synced else 1


def _count(text: str) -> int:
    if text == "all":
        return 0
    if text.isascii() and text.isdigit() and int(text) > 0:
        return int(text)
    raise argparse.ArgumentTypeError("use a number above zero, or all")


def _interrupt(_number, _frame) -> None:
    raise KeyboardInterrupt


def main() -> None:
    parser = argparse.ArgumentParser(prog="saved-posts", description="Your own saved posts. Downloads nothing.")
    platforms = parser.add_subparsers(dest="platform", required=True)
    instagram = platforms.add_parser("instagram", help="Instagram saved posts")
    commands = instagram.add_subparsers(dest="command", required=True)
    text = f"append saved post links to {LINKS}; unsaves nothing"
    command = commands.add_parser("collect", help=text, description=f"{text}.")
    command.add_argument("--scrolls", type=_count, default=DEFAULT_SCROLLS, help="scroll limit, or all")
    text = "UNSAVE posts that public mode has downloaded, one link at a time"
    command = commands.add_parser("unsave", help=text, description=f"{text}.")
    command.add_argument("--limit", type=_count, default=DEFAULT_LIMIT, help="most posts to open, or all")
    command.add_argument("--preview", action="store_true", help="only list the links; no Chrome, nothing changed")
    arguments = parser.parse_args()
    for number in (signal.SIGTERM, signal.SIGHUP):  # closing the terminal also logs out first
        signal.signal(number, _interrupt)
    if arguments.command == "collect":
        sys.exit(collect(arguments.scrolls))
    sys.exit(unsave(arguments.limit, arguments.preview))


if __name__ == "__main__":
    main()
