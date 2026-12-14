"""Command line entry point. Paths are relative to the folder the command runs in."""

import argparse
import contextlib
import signal
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from functools import partial
from http.cookiejar import Cookie
from pathlib import Path

from selenium.common.exceptions import WebDriverException

from public_reels import cli as public_cli
from public_reels.cli import PostLine
from public_reels.core import parse_url, save_post, saved_record
from public_reels.marks import FAILED, Completed, Marks
from public_reels.store import Store
from public_reels.video import SESSION_COOKIE, SessionLost
from saved_posts.instagram import login, post, saved
from saved_posts.instagram.browser import Browser, StopRun, chrome
from saved_posts.unsave import UnsaveLog, open_history, pick_links, update_status, verdict

PRIVATE = Path("private_data/saved-posts/instagram")
LINKS = PRIVATE / "links.txt"
STATUS = PRIVATE / "status.csv"  # also written by the saved links download
SAVED_URL = PRIVATE / "saved_url.txt"
UNSAVE_LOG = PRIVATE / "unsave_log.jsonl"
COMPLETED = PRIVATE / "completed.csv"  # also written by the saved links download
ORIGINAL = Path("private_data/saved_posts_original.txt")  # the source of insta-move-links
LOGIN_FILE = Path("zz_saved/logins/insta.json")
HISTORY = Path("downloads/vault.db")
DEFAULT_SCROLLS = 5
DEFAULT_LIMIT = 10

# For downloads while logged in.
POST_GAP_SECONDS = 20  # between posts; a carousel's items go together
LOGGED_IN_MAX_FAILURES = 3
PUBLIC_TRIES = 2  # for the saved page download: one public retry before the logged-in try
LOGGED_IN_STOP_SIGNS = public_cli.RATE_LIMIT_SIGNS + (
    "HTTP Error 401", "HTTP Error 403", "HTTPError 401", "HTTPError 403", "checkpoint", "challenge",
)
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
        print("Reading your saved posts. Each action waits for the page to load, then 5 to 10 seconds.", flush=True)
        count, ended = saved.collect(browser, url.removeprefix("https://www.instagram.com"), max_scrolls, found)
        more = "No new posts in the last scrolls." if ended else "Stopped at the scroll limit. SCROLLS=all reads on."
        print(f"Read {count} saved posts. {more}")

    return _session(work)


def collect(max_scrolls: int) -> int:
    try:
        links = LinkFile(LINKS)
        links.known.update(Marks(STATUS).rows)  # tried links were moved there, so they aren't added again
    except (OSError, UnicodeError, ValueError) as error:
        print(f"Error: cannot read {LINKS.resolve()} or {STATUS}: {error}", file=sys.stderr)
        return 1
    try:
        finished = _walk_saved(max_scrolls, links.add)
    except (OSError, UnicodeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        finished = False
    print(f"Added {links.added} new links to {LINKS}.")
    return 0 if finished else 1


def _mark_retries(retry: list[tuple[str, str]]) -> bool:
    """Mark downloads with an empty file failed, so the download commands fetch them again.

    One already marked failed is left alone, so its place in the retry order doesn't change.
    """
    try:
        marks = Marks(STATUS)
        for post_id, reason in retry:
            if (marks.get(post_id) or {}).get("status") != FAILED:
                marks.mark(post_id, post.POST_URL.format(post_id), FAILED, reason)
    except (OSError, UnicodeError, ValueError) as error:
        print(f"Error: couldn't update {STATUS}: {error}", file=sys.stderr)
        return False
    return True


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
            # Downloaded links were moved from the links file to the status file.
            lines = LINKS.read_text(encoding="utf-8-sig").split("\n")
            lines += [row["link"] for row in Marks(STATUS).rows.values()]
            ready, _, retry = pick_links(history, lines, log.done())
        except (OSError, UnicodeError, ValueError, sqlite3.Error) as error:
            print(f"Error: {error}", file=sys.stderr)
            return 1
        batch = ready[:limit] if limit else ready
        for post_id, reason in retry:  # downloads with an empty file: not in this run's count
            PostLine.start(0, len(batch), post.POST_URL.format(post_id), link_width=public_cli.POST_LINK_WIDTH)
            PostLine.say("check", reason)
        print(f"{len(ready)} posts in {LINKS} and {STATUS.name} are downloaded and not yet unsaved. "
              f"This run covers {len(batch)}.")
        if preview:
            for count, post_id in enumerate(batch, 1):
                PostLine.start(count, len(batch), post.POST_URL.format(post_id), link_width=public_cli.POST_LINK_WIDTH)
                PostLine.say("check", "to unsave")
            print("Preview only. Chrome wasn't opened and nothing changed.")
            return 0
        if not _mark_retries(retry) or not _sync_status(history, log):  # before Chrome, so a bad status file stops the run early
            return 1
        if not batch:
            print("Nothing to unsave. Chrome wasn't opened.")
            return 0
        print(f"THIS UNSAVES up to {len(batch)} posts from your Instagram account.", flush=True)
        results: Counter[str] = Counter()

        def report(_post_id: str, result: str) -> None:
            results[result] += 1
            PostLine.say("unsave", RESULTS[result])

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


def jar_cookie(data: dict) -> Cookie:
    """A browser cookie, as Selenium returns it, for yt-dlp's cookie jar. It is never written or printed."""
    domain = data["domain"]
    return Cookie(
        version=0, name=data["name"], value=data["value"], port=None, port_specified=False, domain=domain,
        domain_specified=True, domain_initial_dot=domain.startswith("."), path=data.get("path", "/"),
        path_specified=True, secure=data.get("secure", False), expires=data.get("expiry"), discard=False,
        comment=None, comment_url=None, rest={},
    )


def _to_handle(
    links: list, marks: Marks, store: Store, done: set[str], failed_only: bool, invalid: list | None = None
) -> list[tuple[int, str, bool]]:
    """(line number, link, already downloaded) for posts to download or unsave, in the order they are handled.

    With failed_only, only failed posts that aren't downloaded. Otherwise also downloaded posts not yet unsaved.
    Lines that aren't Instagram links are added to invalid, as (line number, link).
    """
    chosen: list[tuple[bool, str, int, str]] = []
    seen: set[str] = set()
    for number, link in links:
        try:
            platform, post_id, _ = parse_url(link)
        except ValueError:
            platform = post_id = None
        if platform != "instagram":
            if invalid is not None:
                invalid.append((number, link))
            continue
        if post_id in seen:
            continue
        seen.add(post_id)
        if failed_only and (marks.get(post_id) or {}).get("status") != FAILED:
            continue
        downloaded = bool(saved_record(link, store, redo_empty=True))
        if downloaded and (failed_only or post_id in done):
            continue
        chosen.append((not downloaded, public_cli.last_failure(marks, post_id), number, link))
    chosen.sort(key=lambda entry: entry[:2])  # the download loop also handles downloaded posts first
    return [(number, link, not new) for new, _, number, link in chosen]


def download(links_path: Path | None, limit: int, preview: bool) -> int:
    """Download while logged in, and unsave each post once it is downloaded.

    Without links_path, only links marked failed in the status file. limit caps the posts handled; 0 means all.
    """
    links = [] if links_path is None else public_cli.load_links(links_path)
    if links is None or not public_cli.tools_found():
        return 1
    log = UnsaveLog(UNSAVE_LOG)
    try:
        done = log.done()
        marks = Marks(STATUS)
        completed = Completed(COMPLETED)
        if links_path is None:  # failed links were moved from the links file to the status file
            links = [(0, row["link"]) for row in marks.rows.values()]
        invalid: list[tuple[int, str]] = []
        ready = _to_handle(links, marks, Store(public_cli.DOWNLOADS), done, links_path is None, invalid)
    except (OSError, ValueError, sqlite3.Error) as error:  # before Chrome, so you don't log in for nothing
        print(f"Error: {error}", file=sys.stderr)
        return 1
    batch = ready[:limit] if limit else ready
    widths = PostLine.widths(links)
    for number, link in invalid:
        PostLine.start(0, len(batch), link, number, *widths)
        PostLine.say("check", "skipped, not a supported Instagram link", error=True)
    kind = "marked failed and not downloaded" if links_path is None else "not downloaded or not yet unsaved"
    print(f"{len(ready)} posts in {links_path or STATUS} are {kind}. This run covers {len(batch)}.")
    if preview:
        for count, (number, link, downloaded) in enumerate(batch, 1):
            PostLine.start(count, len(batch), link, number, *widths)
            PostLine.say("check", "unsave only" if downloaded else "to download, then unsave")
        print("Preview only. Chrome wasn't opened and nothing changed.")
        return 0
    if not batch:
        print("Nothing to do. Chrome wasn't opened.")
        return 0

    def steps(browser: Browser, credentials: login.Credentials | None, marks: Marks, store: Store, unsave_post) -> int:
        saved.sign_in(browser, credentials)
        cookies = _cookies(browser)

        def unsave_unfinished(post_id: str) -> None:
            if post_id not in done:
                unsave_post(post_id)

        return public_cli.run_saved(
            [(number, link) for number, link, _ in batch], marks, store, limit=0,
            retry_failed=True, fetch=partial(save_post, cookies=cookies),
            pause_seconds=(POST_GAP_SECONDS, POST_GAP_SECONDS), stop_signs=LOGGED_IN_STOP_SIGNS,
            max_failures=LOGGED_IN_MAX_FAILURES, reason_prefix="Logged in: ",
            on_available=unsave_unfinished, completed=completed, method="logged_in",
        )

    return _logged_in_run(
        log, f"THIS DOWNLOADS, THEN UNSAVES, up to {len(batch)} posts from your Instagram account.", steps, post.PAGE
    )


def public_first(
    cookies: list[Cookie], methods: dict[str, str], fetch: Callable = save_post, sleep: Callable = time.sleep
) -> Callable:
    """A fetch for SavedRun: public, one public retry, then logged in. methods records how each post came."""

    def run(link: str, store: Store, redo_empty: bool = False) -> tuple[dict, bool]:
        _, post_id, _ = parse_url(link)
        methods[post_id] = "public"  # recorded before each try, so a failure shows its stage too
        for attempt in range(1, PUBLIC_TRIES + 1):
            try:
                return fetch(link, store, redo_empty)
            except public_cli.ERRORS as error:
                if any(sign in str(error) for sign in public_cli.RATE_LIMIT_SIGNS):
                    raise  # the run stops and leaves the link unmarked
                PostLine.say("public", f"try {attempt} failed: {error}", error=True)
            sleep(public_cli.DOWNLOAD_PAUSE_SECONDS)
        methods[post_id] = "logged_in"
        return fetch(link, store, redo_empty, cookies=cookies)  # its errors meet the logged-in stop rules

    return run


def _cookies(browser: Browser) -> list[Cookie]:
    """The browser's cookies for yt-dlp, in memory only. Stop if there is no login session."""
    cookies = [jar_cookie(data) for data in browser.driver.get_cookies()]
    if not any(cookie.name == SESSION_COOKIE for cookie in cookies):
        raise StopRun("No login session was found. Nothing was requested.")
    return cookies


def _logged_in_run(log: UnsaveLog, banner: str, steps: Callable[..., int], scope: str) -> int:
    """Open Chrome and run steps(browser, credentials, marks, store, unsave_post), which logs in, downloads and
    unsaves, and returns the exit code. unsave_post(post_id) unsaves on the post's page or in its window (scope).
    """
    try:
        history = open_history(HISTORY)
    except sqlite3.Error as error:
        print(f"Error: cannot use the download history: {error}", file=sys.stderr)
        return 1
    codes: list[int] = []
    results: Counter[str] = Counter()

    def report(_post_id: str, result: str) -> None:
        results[result] += 1
        PostLine.say("unsave", RESULTS[result])

    with closing(history):
        if not _sync_status(history, log):
            return 1
        print(banner, flush=True)

        def work(browser: Browser, credentials: login.Credentials | None) -> None:
            marks = Marks(STATUS)  # read after the sync; this one copy is rewritten throughout the run
            store = Store(public_cli.DOWNLOADS)
            unsave_post = post.unsaver(browser, lambda post_id: verdict(history, post_id)[0], log, report, scope)
            try:
                codes.append(steps(browser, credentials, marks, store, unsave_post))
            except SessionLost:
                raise StopRun("Instagram ended the login session. That link was not marked.") from None

        finished = False
        try:
            finished = _session(work)
        except (OSError, ValueError, sqlite3.Error) as error:
            print(f"Error: {error}", file=sys.stderr)
        finally:  # also after a stopped run; the log is what records progress during the run
            synced = _sync_status(history, log)
    print(", ".join(f"{text}: {results[result]}" for result, text in RESULTS.items()) + f". Log: {UNSAVE_LOG}")
    return 0 if finished and synced and codes == [0] else 1


def _drop_original(post_id: str) -> None:
    """Take the post's lines out of the move-links source, so insta-move-links doesn't bring it back."""
    if ORIGINAL.is_file():
        public_cli.remove_link(ORIGINAL, post_id)


def saved_page_download(limit: int) -> int:
    """Log in, open the saved page and its first post, then for each post: download it (public first, then logged
    in) and unsave it in the post window, then press the right arrow key for the next one.

    No post's link is opened in Chrome. limit (above zero; there is no "all") caps the posts that need a download
    or an unsave; posts passed over don't count.
    """
    if not public_cli.tools_found():
        return 1
    log = UnsaveLog(UNSAVE_LOG)
    try:
        done = log.done()
        completed = Completed(COMPLETED)
    except (OSError, ValueError) as error:  # before Chrome, so you don't log in for nothing
        print(f"Error: {error}", file=sys.stderr)
        return 1

    def steps(browser: Browser, credentials: login.Credentials | None, marks: Marks, store: Store, unsave_post) -> int:
        saved.log_in(browser, SAVED_URL, credentials=credentials)
        cookies = _cookies(browser)
        methods: dict[str, str] = {}

        def unsave_unfinished(post_id: str) -> None:
            if post_id not in done:
                unsave_post(post_id)

        run = public_cli.SavedRun(
            marks, store, public_first(cookies, methods, fetch=save_post), LOGGED_IN_STOP_SIGNS,
            LOGGED_IN_MAX_FAILURES, "Logged in: ", on_available=unsave_unfinished, on_marked=_drop_original,
            completed=completed, method=methods.get,
        )
        print("Opening your first saved post. Each action waits for the page to load, then 5 to 10 seconds.",
              flush=True)
        post_id: str | None = post.open_first(browser)
        handled = 0
        while post_id:
            link = post.POST_URL.format(post_id)
            needed = _to_handle([(0, link)], marks, store, done, failed_only=False)
            if not needed:  # outside the run's count, so no counter
                PostLine.start(0, limit, link, link_width=public_cli.POST_LINK_WIDTH)
                PostLine.say("check", "already downloaded and unsaved, passed")
            else:
                handled += 1
                PostLine.start(handled, limit, link, link_width=public_cli.POST_LINK_WIDTH)
                record = saved_record(link, store, redo_empty=True)
                if record:  # downloaded earlier: only the unsave is left
                    run.keep(post_id, link, record)
                else:
                    run.attempt(post_id, link)
                if run.stopped or handled >= limit:
                    break
                time.sleep(POST_GAP_SECONDS)
            post_id = post.next_post(browser, post_id)
        if post_id is None:
            print("The next post didn't show: the end of your saved posts, or the page didn't move on.")
        return run.summary()

    return _logged_in_run(
        log, f"THIS DOWNLOADS, THEN UNSAVES, up to {limit} posts from your saved page.", steps, post.WINDOW
    )


def _interrupt(_number, _frame) -> None:
    raise KeyboardInterrupt


def main() -> None:
    parser = argparse.ArgumentParser(prog="saved-posts", description="Your own saved posts.")
    platforms = parser.add_subparsers(dest="platform", required=True)
    instagram = platforms.add_parser("instagram", help="Instagram saved posts")
    commands = instagram.add_subparsers(dest="command", required=True)
    text = f"append saved post links to {LINKS}; unsaves nothing"
    command = commands.add_parser("collect", help=text, description=f"{text}.")
    command.add_argument("--scrolls", type=public_cli._limit, default=DEFAULT_SCROLLS, help="scroll limit, or all")
    text = "UNSAVE downloaded posts, one link at a time"
    command = commands.add_parser("unsave", help=text, description=f"{text}.")
    command.add_argument("--limit", type=public_cli._limit, default=DEFAULT_LIMIT, help="most posts to open, or all")
    command.add_argument("--preview", action="store_true", help="only list the links; no Chrome, nothing changed")
    text = "download while logged in, then UNSAVE each downloaded post"
    command = commands.add_parser("download", help=text, description=f"{text}. Takes links marked failed in {STATUS}.")
    command.add_argument("--links", type=Path, help="take every link in this file not yet downloaded or unsaved")
    command.add_argument("--limit", type=public_cli._limit, default=DEFAULT_LIMIT, help="most posts to handle, or all")
    command.add_argument("--preview", action="store_true", help="only list the links; no Chrome, nothing changed")
    text = "read your saved page, download public first, then logged in, then UNSAVE each downloaded post"
    command = commands.add_parser("saved-download", help=text, description=f"{text}.")
    command.add_argument("--limit", type=public_cli._count, default=DEFAULT_LIMIT, help="most posts to handle")
    arguments = parser.parse_args()
    for number in (signal.SIGTERM, signal.SIGHUP):  # closing the terminal also logs out first
        signal.signal(number, _interrupt)
    if arguments.command == "collect":
        sys.exit(collect(arguments.scrolls))
    if arguments.command == "download":
        sys.exit(download(arguments.links, arguments.limit, arguments.preview))
    if arguments.command == "saved-download":
        sys.exit(saved_page_download(arguments.limit))
    sys.exit(unsave(arguments.limit, arguments.preview))


if __name__ == "__main__":
    main()
