"""Offline checks with a fake browser and timer. Run from the project root: make test

They don't open Chrome or Instagram, so they can't show that the real page handling works.
"""

import contextlib
import io
import sqlite3
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from public_reels.store import Store
from saved_posts import cli
from saved_posts.instagram import saved
from saved_posts.instagram.browser import PAGE_STATE, Browser, StopRun
from saved_posts.unsave import open_history, verdict

SAVED_URL = "https://www.instagram.com/someuser/saved/all-posts/"
SAVED_PATH = "/someuser/saved/all-posts/"


class FakeDriver:
    """A saved grid that loads one batch per scroll and keeps only the last two batches in the page."""

    def __init__(self, batches: list[list[str]], log: list) -> None:
        self.batches, self.log = batches, log
        self.loaded = 1
        self.current_url = SAVED_URL
        self.state = {"password": False, "text": ""}
        # For logout. log_out_buttons and signs_out let a check break one step.
        self.menu, self.menu_open, self.signed_out = True, False, False
        self.log_out_buttons, self.signs_out = 1, True

    def get(self, url: str) -> None:
        self.log.append(("open", url))
        self.current_url = url

    def execute_script(self, script: str):
        if script == PAGE_STATE:
            return self.state
        if script == saved.LOGIN_STATE:
            return {"menu": self.menu and not self.signed_out, "password": self.state["password"],
                    "otherProfile": self.signed_out}
        if script == saved.HAS_MENU:
            return self.menu
        if script == saved.OPEN_MENU:
            self.log.append(("menu", None))
            self.menu_open = self.menu
            return self.menu
        if script == saved.CLICK_LOG_OUT:
            self.log.append(("log out", None))
            if self.menu_open and self.log_out_buttons == 1 and self.signs_out:
                self.signed_out, self.current_url = True, "https://www.instagram.com/?x=1"
            return self.log_out_buttons if self.menu_open else 0
        if script == saved.READ_LINKS:
            visible = self.batches[max(self.loaded - 2, 0) : self.loaded]
            return [f"/p/{identifier}/" for batch in visible for identifier in batch]
        assert script == saved.SCROLL_TO_END
        self.log.append(("scroll", None))
        self.loaded = min(self.loaded + 1, len(self.batches))
        return None


def fake_browser(batches=(("a", "b"),)) -> tuple[Browser, FakeDriver, list]:
    log: list = []
    driver = FakeDriver([list(batch) for batch in batches], log)
    return Browser(driver, sleep=lambda seconds: log.append(("wait", seconds))), driver, log


def stops(action, expected: str = "") -> None:
    try:
        action()
    except StopRun as error:
        assert expected in str(error), str(error)
        return
    raise AssertionError("expected the run to stop")


def check_pacing_and_collect() -> None:
    batches = [["a", "b"], ["c", "d"], ["e", "f"], ["g", "a"], ["h"]]
    browser, _, log = fake_browser(batches)
    found: list[str] = []
    count, ended = saved.collect(browser, SAVED_PATH, 0, found.append)
    # Every post once and in order, although the page drops old ones.
    assert found == list("abcdefgh") and count == 8 and ended
    actions = [kind for kind, _ in log if kind != "wait"]
    waits = [value for kind, value in log if kind == "wait"]
    assert all(10 <= value <= 20 for value in waits)
    # A wait sits between every two consecutive actions.
    assert all(first[0] == "wait" or second[0] == "wait" for first, second in zip(log, log[1:]))
    assert len(actions) == 5 + saved.QUIET_SCROLLS and len(waits) >= len(actions) - 1

    browser, _, log = fake_browser(batches)
    found.clear()
    count, ended = saved.collect(browser, SAVED_PATH, 2, found.append)
    assert found == list("abcdef") and not ended and sum(kind == "scroll" for kind, _ in log) == 2

    browser, _, _ = fake_browser([[]])
    stops(lambda: saved.collect(browser, SAVED_PATH, 0, found.append), "No post links")


def check_stops() -> None:
    for url in ("https://www.instagram.com/accounts/login/?next=x", "https://www.instagram.com/challenge/abc/",
                "https://www.instagram.com/accounts/suspended/", "https://www.instagram.com/checkpoint/1/"):
        browser, driver, log = fake_browser()
        driver.current_url = url
        stops(browser.check_page, "login or security")
    for state in ({"password": True, "text": ""}, {"password": False, "text": "please try again later."}):
        browser, driver, log = fake_browser()
        driver.state = state
        stops(lambda: saved.collect(browser, SAVED_PATH, 0, lambda _: None))
        assert not any(kind == "scroll" for kind, _ in log)
    browser, driver, _ = fake_browser()
    driver.current_url = "https://www.instagram.com/explore/"
    stops(lambda: browser.check_page(SAVED_PATH), "left your saved posts")


def signed_in_browser() -> tuple[Browser, FakeDriver, list]:
    browser, driver, log = fake_browser()
    browser.login_prompted = True
    return browser, driver, log


def end(browser: Browser) -> bool:
    with contextlib.redirect_stdout(io.StringIO()):
        return saved.end_session(browser)


def kinds(log: list) -> list[str]:
    return [kind for kind, _ in log if kind != "wait"]


def check_logout() -> None:
    browser, driver, log = signed_in_browser()
    browser.act(lambda: None)  # an earlier action, so every logout action must wait
    assert end(browser) and kinds(log) == ["menu", "log out"]
    assert [kind for kind, _ in log][:4] == ["wait", "menu", "wait", "log out"]
    assert all(10 <= value <= 20 for kind, value in log if kind == "wait" and value > 2)

    # Never prompted to log in, or still on the login page: nothing to do.
    browser, driver, log = fake_browser()
    assert end(browser) and log == []
    browser, driver, log = signed_in_browser()
    driver.current_url, driver.menu, driver.state = saved.LOGIN_URL, False, {"password": True, "text": ""}
    assert end(browser) and log == []

    # A page without the menu: go home once. A security check is never navigated away from,
    # and its password box doesn't count as being logged out.
    browser, driver, log = signed_in_browser()
    driver.current_url, driver.menu = "https://www.instagram.com/p/x/", False
    assert not end(browser) and kinds(log) == ["open", "menu"]
    browser, driver, log = signed_in_browser()
    driver.current_url, driver.menu = "https://www.instagram.com/challenge/1/", False
    driver.state = {"password": True, "text": ""}
    assert not end(browser) and log == []
    # A rate limit message with the menu still there: one attempt.
    browser, driver, log = signed_in_browser()
    driver.state = {"password": False, "text": "try again later"}
    assert end(browser) and kinds(log) == ["menu", "log out"]

    # No or two buttons, or no logged-out page afterwards: one try, then not confirmed.
    for attribute, value in (("log_out_buttons", 0), ("log_out_buttons", 2), ("signs_out", False)):
        browser, driver, log = signed_in_browser()
        setattr(driver, attribute, value)
        assert not end(browser) and kinds(log) == ["menu", "log out"], attribute

    # A second Ctrl-C skips logout.
    browser, driver, log = signed_in_browser()

    def interrupted(_seconds):
        raise KeyboardInterrupt

    browser._sleep = interrupted
    browser.act(lambda: None)
    assert not end(browser) and "log out" not in kinds(log)


def check_every_exit_logs_out() -> None:
    """The command's own flow, with Chrome and the login prompt replaced."""
    originals = cli.chrome, cli.Browser, saved.log_in, saved.collect
    current: dict = {}

    @contextlib.contextmanager
    def fake_chrome():
        current["driver"] = FakeDriver([["a"]], current.setdefault("log", []))
        current["driver"].signs_out = current["signs_out"]
        yield current["driver"]
        current["closed_after"] = list(kinds(current["log"]))

    def fake_log_in(browser, _url_file):
        browser.login_prompted = True
        return SAVED_URL

    def run(failure=None, signs_out=True):
        current.clear()
        current["signs_out"] = signs_out

        def fake_collect(*_args):
            if failure:
                raise failure
            return 1, True

        saved.collect = fake_collect
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                result = cli._walk_saved(1, lambda _: None)
            except OSError:
                result = "raised"
        return result, output.getvalue()

    cli.chrome, saved.log_in = fake_chrome, fake_log_in
    cli.Browser = lambda driver: Browser(driver, sleep=lambda _: None)
    try:
        result, text = run()
        assert result is True and current["closed_after"] == ["menu", "log out"] and "logged out" in text
        for failure in (StopRun("check"), KeyboardInterrupt(), EOFError(), cli.WebDriverException("x")):
            result, _ = run(failure)
            assert result is False and current["closed_after"] == ["menu", "log out"], failure
        result, _ = run(OSError("disk full"))  # not handled here, but logout still happens first
        assert result == "raised" and kinds(current["log"]) == ["menu", "log out"]
        result, text = run(signs_out=False)
        assert result is False and "LOG OUT NOT CONFIRMED" in text
    finally:
        cli.chrome, cli.Browser, saved.log_in, saved.collect = originals


def check_addresses_and_login(folder: Path) -> None:
    assert saved.valid_saved_url(SAVED_URL + "?x=1") == SAVED_URL
    for bad in ("http://www.instagram.com/u/saved/all-posts/", "https://evil.example/u/saved/all-posts/",
                "https://www.instagram.com.evil.example/u/saved/all-posts/", "https://www.instagram.com/u/saved/",
                "https://www.instagram.com/u/saved/trip/123/", "https://x@www.instagram.com/u/saved/all-posts/", ""):
        assert saved.valid_saved_url(bad) is None, bad
    assert saved.post_id("https://www.instagram.com/reel/Ab_-1/?x=2") == "Ab_-1"
    assert saved.post_id("/p/Ab_-1/") == "Ab_-1" and saved.post_id("/reels/") is None

    # First run: you open the saved page yourself and it is remembered.
    url_file = folder / "private" / "saved_url.txt"
    browser, driver, _ = fake_browser()
    pages = iter(["https://www.instagram.com/", SAVED_URL])

    def ask(_prompt):
        driver.current_url = next(pages)

    assert saved.log_in(browser, url_file, ask) == SAVED_URL and url_file.read_text() == SAVED_URL + "\n"
    # Later runs open it after you log in.
    browser, driver, log = fake_browser()

    def logged_in(_prompt):
        driver.current_url = "https://www.instagram.com/"

    assert saved.log_in(browser, url_file, logged_in) == SAVED_URL
    assert [value for kind, value in log if kind == "open"] == [saved.LOGIN_URL, SAVED_URL]
    assert [kind for kind, _ in log] == ["open", "wait", "open"]
    # Still on the login page: stop without opening anything else.
    browser, driver, log = fake_browser()
    stops(lambda: saved.log_in(browser, url_file, lambda _: None))
    assert len([1 for kind, _ in log if kind == "open"]) == 1


def check_history(folder: Path) -> None:
    """The history is made by public mode's own code, so a table change that breaks this lookup fails here."""
    database = folder / "downloads" / "vault.db"
    try:
        open_history(database)
    except sqlite3.Error:
        assert not database.exists()
    else:
        raise AssertionError("a missing history was accepted")

    store = Store(folder / "downloads")
    saved_files = {}
    for post_id, names, numbered in (("one", ["one.jpg"], False), ("many", ["1.jpg", "2.mp4"], True)):
        outputs = []
        for name in names:
            source = store.new_work_dir() / name
            source.write_text("data")
            outputs.append((source, name))
        record = {"platform": "instagram", "post_id": post_id, "source_url": "u", "account": "a", "caption": "",
                  "upload_date": None, "duration": None, "downloaded_at": "t"}
        saved_files[post_id] = [Path(f) for f in store.save(outputs, record, numbered)["files"]]

    before = database.read_bytes()
    with contextlib.closing(open_history(database)) as history:
        assert verdict(history, "one") == (True, "would be unsaved")  # an empty caption doesn't matter
        assert verdict(history, "many")[0]
        assert verdict(history, "unknown") == (False, "stays saved: no download record")
        saved_files["many"][1].write_bytes(b"")
        assert not verdict(history, "many")[0] and "2.mp4" in verdict(history, "many")[1]
        saved_files["one"][0].unlink()
        assert not verdict(history, "one")[0]
        try:
            history.execute("DELETE FROM downloads")
        except sqlite3.OperationalError:
            pass
        else:
            raise AssertionError("the history was writable")
    assert database.read_bytes() == before


def check_link_file(folder: Path) -> None:
    path = folder / "saved-links.txt"
    path.write_text("# mine\nhttps://www.instagram.com/reel/a/?igsh=1")  # no final newline
    links = cli.LinkFile(path)
    for identifier in ("a", "b", "b"):
        links.add(identifier)
    assert path.read_text() == "# mine\nhttps://www.instagram.com/reel/a/?igsh=1\nhttps://www.instagram.com/p/b/\n"
    again = cli.LinkFile(path)
    again.add("b")
    assert links.added == 1 and again.added == 0

    missing, cli.HISTORY = cli.HISTORY, folder / "no" / "vault.db"
    original_walk, cli._walk_saved = cli._walk_saved, lambda *a: (_ for _ in ()).throw(AssertionError("opened"))
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            assert cli.preview(1) == 1  # no history: stop before Chrome opens
    finally:
        cli.HISTORY, cli._walk_saved = missing, original_walk
    assert urlsplit(SAVED_URL).path == SAVED_PATH


if __name__ == "__main__":
    check_pacing_and_collect()
    check_stops()
    check_logout()
    check_every_exit_logs_out()
    with tempfile.TemporaryDirectory() as temporary:
        check_addresses_and_login(Path(temporary))
        check_history(Path(temporary))
        check_link_file(Path(temporary))
    print("saved posts checks passed")
