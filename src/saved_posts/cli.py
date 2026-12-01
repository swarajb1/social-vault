"""Command line entry point. Paths are relative to the folder the command runs in."""

import argparse
import contextlib
import signal
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from selenium.common.exceptions import WebDriverException

from saved_posts.instagram import login, saved
from saved_posts.instagram.browser import Browser, StopRun, chrome
from saved_posts.unsave import open_history, verdict

PRIVATE = Path("private_data/saved-posts/instagram")
LINKS = PRIVATE / "links.txt"
SAVED_URL = PRIVATE / "saved_url.txt"
LOGIN_FILE = Path("zz_saved/logins/insta.json")
HISTORY = Path("downloads/vault.db")
DEFAULT_SCROLLS = 5
NOT_CONFIRMED = (
    "LOG OUT NOT CONFIRMED. You may still be logged in on Instagram's side.\n"
    "End this session from another Instagram login, in the list of places where you're logged in."
)


class LinkFile:
    """Append posts that aren't in the links file yet. Existing lines are never changed."""

    def __init__(self, path: Path) -> None:
        self.path = path
        text = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
        lines = (line.strip() for line in text.split("\n"))
        self.known = {saved.post_id(line) for line in lines if line and not line.startswith("#")}
        self.needs_newline = bool(text) and not text.endswith("\n")
        self.added = 0

    def add(self, post_id: str) -> None:
        if post_id in self.known:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as file:
            if self.needs_newline:
                file.write("\n")
                self.needs_newline = False
            file.write(f"https://www.instagram.com/p/{post_id}/\n")
        self.known.add(post_id)
        self.added += 1


def _read_saved(browser: Browser, credentials: login.Credentials | None, max_scrolls: int, found) -> bool:
    """Log in and read the saved list. Print why if it stops early. Return True if it finished."""
    try:
        url = saved.log_in(browser, SAVED_URL, credentials=credentials)
        print("Reading your saved posts. There are 10 to 20 seconds between actions.", flush=True)
        count, ended = saved.collect(browser, url.removeprefix("https://www.instagram.com"), max_scrolls, found)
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
        more = "No new posts in the last scrolls." if ended else "Stopped at the scroll limit. SCROLLS=all reads on."
        print(f"Read {count} saved posts. {more}")
        return True
    return False


def _walk_saved(max_scrolls: int, found) -> bool:
    """Open Chrome, read the saved list and always try to log out. True only if both succeeded."""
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
                finished = _read_saved(browser, credentials, max_scrolls, found)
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


def collect(max_scrolls: int) -> int:
    try:
        links = LinkFile(LINKS)
    except (OSError, UnicodeError) as error:
        print(f"Error: cannot read {LINKS.resolve()}: {error}", file=sys.stderr)
        return 1
    try:
        finished = _walk_saved(max_scrolls, links.add)
    except OSError as error:
        print(f"Error: {error}", file=sys.stderr)
        finished = False
    print(f"Added {links.added} new links to {LINKS}.")
    return 0 if finished else 1


def preview(max_scrolls: int) -> int:
    """Report what would be unsaved. Nothing is clicked."""
    try:
        history = open_history(HISTORY)  # checked first, so you don't log in for nothing
    except sqlite3.Error as error:
        print(f"Error: cannot use the download history: {error}\nNo post can qualify for unsaving.", file=sys.stderr)
        return 1
    totals = {True: 0, False: 0}

    def report(post_id: str) -> None:
        qualifies, reason = verdict(history, post_id)
        totals[qualifies] += 1
        print(f"{post_id}: {reason}", flush=True)

    with closing(history):
        print("Preview only. Nothing is clicked or unsaved.")
        try:
            finished = _walk_saved(max_scrolls, report)
        except (OSError, sqlite3.Error) as error:
            print(f"Error: {error}", file=sys.stderr)
            finished = False
    print(f"Would be unsaved: {totals[True]}. Would stay saved: {totals[False]}.")
    return 0 if finished else 1


def _scrolls(text: str) -> int:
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
    for name, text in (
        ("collect", f"append saved post links to {LINKS}; unsaves nothing"),
        ("unsave", "preview which saved posts could be unsaved; clicking isn't built yet"),
    ):
        command = commands.add_parser(name, help=text, description=f"{text}.")
        command.add_argument("--scrolls", type=_scrolls, default=DEFAULT_SCROLLS, help="scroll limit, or all")
    arguments = parser.parse_args()
    for number in (signal.SIGTERM, signal.SIGHUP):  # closing the terminal also logs out first
        signal.signal(number, _interrupt)
    run = collect if arguments.command == "collect" else preview
    sys.exit(run(arguments.scrolls))


if __name__ == "__main__":
    main()
