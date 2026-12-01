"""Offline checks with a fake browser and timer. Run from the project root: make test

They don't open Chrome or Instagram, so they can't show that the real page handling works.
"""

import contextlib
import io
import json
import sqlite3
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from selenium.webdriver.common.keys import Keys

from public_reels.marks import Marks
from public_reels.store import Store
from saved_posts import cli
from saved_posts.instagram import login, post, saved
from saved_posts.instagram.browser import PAGE_STATE, Browser, StopRun
from saved_posts.unsave import UnsaveLog, open_history, pick_links, verdict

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

    def execute_script(self, script: str, *arguments):
        if script == PAGE_STATE:
            return self.state
        if script == saved.LOGIN_STATE:
            return {"menu": self.menu and not self.signed_out, "password": self.state["password"],
                    "otherProfile": self.signed_out}
        if script == saved.HAS_MENU:
            return self.menu
        if script == login.HAS_SITE_MENU:
            return self.menu and not self.signed_out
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
    originals = cli.chrome, cli.Browser, saved.log_in, saved.collect, cli.LOGIN_FILE
    cli.LOGIN_FILE = Path("no-such-login-file.json")  # the checks never read your real one
    current: dict = {}

    @contextlib.contextmanager
    def fake_chrome():
        current["driver"] = FakeDriver([["a"]], current.setdefault("log", []))
        current["driver"].signs_out = current["signs_out"]
        yield current["driver"]
        current["closed_after"] = list(kinds(current["log"]))

    def fake_log_in(browser, _url_file, **_options):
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
        cli.chrome, cli.Browser, saved.log_in, saved.collect, cli.LOGIN_FILE = originals


SECRET_NAME, SECRET_PASSWORD = "made-up-user", "made-up-p4ss!"
FIELDS = {login.USERNAME_FIELD: "name", login.PASSWORD_FIELD: "password"}


class FakeElement:
    def __init__(self, driver, kind):
        self.driver, self.kind = driver, kind

    def is_displayed(self):
        return True

    def send_keys(self, text):
        if text != Keys.ENTER:
            self.driver.log.append(("type " + self.kind, None))
            self.driver.typed[self.kind] = text
            if self.driver.typing_fails:
                raise RuntimeError(f"could not type {text}")
            return
        assert self.kind == "password"
        self.driver.log.append(("press enter", None))
        if self.driver.accepts:
            self.driver.current_url = "https://www.instagram.com/accounts/onetap/"
            self.driver.state = {"password": False, "text": ""}
        elif self.driver.code_page:
            self.driver.current_url, self.driver.state = self.driver.code_page, {"password": False, "text": ""}
        else:
            self.driver.state = {"password": True, "text": self.driver.reply}


class LoginDriver(FakeDriver):
    def __init__(self, log):
        super().__init__([["a"]], log)
        self.typed, self.accepts, self.typing_fails, self.reply, self.landing = {}, True, False, "", None
        self.menu, self.code_page = False, None

    def get(self, url):
        super().get(url)
        self.current_url = self.landing or url
        self.state = {"password": "/accounts/login" in url, "text": ""}

    def find_elements(self, _by, selector):
        return [FakeElement(self, FIELDS[selector])]


def check_automatic_login(folder: Path) -> None:
    path = folder / "login.json"
    assert login.load(path) is None
    for bad in ("not json " + SECRET_PASSWORD, "[]", '{"username": "x"}', '{"username": "", "password": "y"}',
                f'{{"user": "x", "password": "{SECRET_PASSWORD}"}}'):
        path.write_text(bad)
        try:
            login.load(path)
        except ValueError as error:
            assert SECRET_PASSWORD not in str(error)
            continue
        raise AssertionError(f"accepted: {bad}")
    path.write_text(f'{{"username": "{SECRET_NAME}", "password": "{SECRET_PASSWORD}"}}')
    credentials = login.load(path)
    assert SECRET_PASSWORD not in repr(credentials) and SECRET_NAME not in repr(credentials)

    url_file = folder / "auto_url.txt"
    url_file.write_text(SAVED_URL)

    def run(**setup):
        log: list = []
        driver = LoginDriver(log)
        for name, value in setup.items():
            setattr(driver, name, value)
        browser = Browser(driver, sleep=lambda seconds: log.append(("wait", seconds)))
        asked: list = []
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                result = saved.log_in(browser, url_file, asked.append, credentials)
            except StopRun as error:
                result = str(error)
        assert SECRET_PASSWORD not in output.getvalue() + str(result) + str(asked)
        assert SECRET_NAME not in output.getvalue() + str(result) + str(asked)
        return result, driver, log, asked

    result, driver, log, asked = run(menu=True)
    assert result == SAVED_URL and not asked
    assert driver.typed == {"name": SECRET_NAME, "password": SECRET_PASSWORD}
    assert kinds(log) == ["open", "type name", "type password", "press enter", "open"]
    # 10 to 20 seconds between the first actions. After Enter, exactly 30 seconds in total before the saved page.
    positions = [n for n, (kind, _) in enumerate(log) if kind != "wait"]
    gaps = [sum(value for _, value in log[a + 1 : b]) for a, b in zip(positions, positions[1:])]
    assert all(10 <= gap <= 20 for gap in gaps[:3]) and gaps[3] == login.LOGIN_WAIT_SECONDS == 30

    # Wrong password or two-factor: one attempt, 30 seconds, then stop without opening the saved page.
    result, driver, log, asked = run(accepts=False)
    assert "login or security" in result and not asked
    assert kinds(log).count("press enter") == 1 and kinds(log).count("open") == 1
    assert sum(value for kind, value in log if kind == "wait" and value == 2) == 30
    # A code page with no password box or menu isn't treated as logged in.
    result, driver, log, asked = run(accepts=False, code_page="https://www.instagram.com/auth_platform/codeentry/")
    assert "weren't logged in" in result and kinds(log).count("open") == 1
    # An error while typing doesn't repeat what was typed, and isn't retried.
    result, driver, log, asked = run(typing_fails=True)
    assert not asked and kinds(log).count("type name") == 1 and "press enter" not in kinds(log)
    # Anywhere but Instagram's login page, nothing is typed.
    for elsewhere in ("https://evil.example/accounts/login/", "http://www.instagram.com/accounts/login/",
                      "https://www.instagram.com.evil.example/accounts/login/",
                      "https://www.instagram.com/someone/"):
        result, driver, log, asked = run(landing=elsewhere)
        assert driver.typed == {}, elsewhere
    # A rate limit message stops the run at once, without waiting out the 30 seconds.
    result, driver, log, asked = run(accepts=False, reply="please wait a few minutes before you try again.")
    assert "rate limit" in result and not asked and sum(1 for kind, value in log if value == 2) == 1


def no_prompt(prompt: str) -> str:
    raise AssertionError(f"asked: {prompt}")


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
    # Later runs wait 30 seconds, then open it. No key press. You log in by hand during the wait.
    browser, driver, log = fake_browser()

    def wait_while_you_log_in(seconds):
        log.append(("wait", seconds))
        driver.current_url = "https://www.instagram.com/"

    browser._sleep = wait_while_you_log_in
    with contextlib.redirect_stdout(io.StringIO()):
        assert saved.log_in(browser, url_file, no_prompt) == SAVED_URL
    assert [value for kind, value in log if kind == "open"] == [saved.LOGIN_URL, SAVED_URL]
    assert [value for kind, value in log if kind == "wait"] == [2] * 15
    # Still on the login page after the wait: stop without opening anything else.
    # The same for a page that has no password box but doesn't show a login either.
    for moves, message in ((False, "login or security"), (True, "weren't logged in")):
        browser, driver, log = fake_browser()
        driver.menu = False
        if moves:
            browser._sleep = wait_while_you_log_in
        with contextlib.redirect_stdout(io.StringIO()):
            stops(lambda: saved.log_in(browser, url_file, no_prompt), message)
        assert len([1 for kind, _ in log if kind == "open"]) == 1


class PostDriver(FakeDriver):
    """Single post pages. server is what Instagram has; shown is what the open page displays."""

    def __init__(self, server: dict[str, str], log: list, log_file: Path) -> None:
        super().__init__([[]], log)
        self.server, self.log_file = dict(server), log_file
        self.post, self.shown, self.popup = None, None, ""
        self.sticks, self.popup_after_click, self.clickable, self.lands_on = True, "", True, None

    def get(self, url):
        self.log.append(("open", url))
        self.post = url.rstrip("/").split("/")[-1]
        self.current_url, self.shown, self.popup = self.lands_on or url, self.server[self.post], ""

    def refresh(self):
        self.log.append(("reload", self.post))
        self.shown = self.server[self.post]

    def execute_script(self, script, *arguments):
        if script == PAGE_STATE:
            return {"password": self.state["password"],
                    "text": self.popup if arguments[0] else self.state["text"] + self.popup}
        if script == post.READ_BUTTON:
            remove, save = {"saved": (1, 0), "not_saved": (0, 1), "two": (2, 0), "none": (0, 0),
                            "both": (1, 1)}.get(self.shown, (1, 0))
            return {"host": "evil.example" if self.shown == "elsewhere" else "www.instagram.com",
                    "post": "another" if self.shown == "another" else self.post, "remove": remove, "save": save}
        assert script == post.CLICK_REMOVE and arguments == (self.post,)
        # The attempt is already on disk when the click happens.
        last = json.loads(self.log_file.read_text().splitlines()[-1])
        assert (last["post_id"], last["result"]) == (self.post, "attempt")
        if not self.clickable:
            return False
        self.log.append(("click", self.post))
        self.shown, self.popup = "not_saved", self.popup_after_click
        if self.sticks:
            self.server[self.post] = "not_saved"
        return True


def unsave_run(folder: Path, server: dict[str, str], qualifies=lambda _: True, on_wait=None, **setup):
    """Run the posts in server's order. Return (stop message, driver, actions, log results, reports)."""
    log_file = folder / f"log-{len(list(folder.iterdir()))}.jsonl"
    actions: list = []
    driver = PostDriver(server, actions, log_file)
    for name, value in setup.items():
        setattr(driver, name, value)

    def sleep(seconds):
        actions.append(("wait", seconds))
        if on_wait:
            on_wait(driver, seconds)

    reports: list = []
    message = ""
    try:
        post.unsave_posts(Browser(driver, sleep=sleep), list(server), qualifies, UnsaveLog(log_file),
                          lambda *item: reports.append(item))
    except StopRun as error:
        message = str(error)
    except (KeyboardInterrupt, OSError) as error:
        message = type(error).__name__
    lines = log_file.read_text().splitlines() if log_file.is_file() else []
    results = [(entry["post_id"], entry["result"]) for entry in map(json.loads, lines)]
    return message, driver, actions, results, reports


def clicks(actions: list) -> list:
    return [value for kind, value in actions if kind == "click"]


def check_unsave_posts(folder: Path) -> None:
    folder.mkdir()
    message, driver, actions, results, reports = unsave_run(folder, {"a": "saved", "b": "saved"})
    assert not message and reports == [("a", "unsaved"), ("b", "unsaved")]
    assert results == [("a", "attempt"), ("a", "unsaved"), ("b", "attempt"), ("b", "unsaved")]
    done = [kind for kind, value in actions if kind != "wait"]
    assert done == ["open", "click", "reload"] * 2
    assert [value for kind, value in actions if kind == "open"] == [post.POST_URL.format(i) for i in "ab"]
    # 10 to 20 seconds between every two actions; the 2 second waits only read the page.
    positions = [n for n, (kind, _) in enumerate(actions) if kind != "wait"]
    for first, second in zip(positions, positions[1:]):
        assert sum(1 for _, value in actions[first + 1 : second] if 10 <= value <= 20) == 1

    # Already not saved: nothing clicked.
    message, _, actions, results, _ = unsave_run(folder, {"a": "not_saved"})
    assert not message and not clicks(actions) and results == [("a", "not_saved")]

    # Pages that don't clearly show this post as saved are skipped without a click; three in a row stop the run.
    odd = {"a": "two", "b": "none", "c": "both", "d": "saved"}
    message, _, actions, results, _ = unsave_run(folder, odd)
    assert "3 posts in a row" in message and not clicks(actions)
    assert results == [("a", "skipped"), ("b", "skipped"), ("c", "skipped")]
    for kind in ("another", "elsewhere"):
        message, _, actions, results, _ = unsave_run(folder, {"a": kind})
        assert not clicks(actions) and results == [("a", "skipped")], kind
    mixed = {"a": "none", "b": "none", "c": "saved", "d": "none", "e": "none"}
    message, _, actions, _, reports = unsave_run(folder, mixed)
    assert not message and clicks(actions) == ["c"] and len(reports) == 5

    # The click didn't last: unconfirmed, stop, no second click and the next post isn't opened.
    message, _, actions, results, _ = unsave_run(folder, {"a": "saved", "b": "saved"}, sticks=False)
    assert "couldn't be confirmed" in message and clicks(actions) == ["a"]
    assert results == [("a", "attempt"), ("a", "unconfirmed")]
    assert sum(kind == "open" for kind, _ in actions) == 1

    # A "try again later" pop-up after the click stops the run before the reload.
    message, _, actions, results, _ = unsave_run(
        folder, {"a": "saved", "b": "saved"}, popup_after_click="try again later")
    assert "rate limit" in message and clicks(actions) == ["a"] and not any(k == "reload" for k, _ in actions)
    assert results == [("a", "attempt"), ("a", "unconfirmed")]

    # The same words in a caption, with the button there, don't stop anything.
    message, _, actions, results, _ = unsave_run(
        folder, {"a": "saved"}, state={"password": False, "text": "please try again later"})
    assert not message and results[-1] == ("a", "unsaved")

    # A login page, or a rate limit page with no button: stop, nothing clicked or logged.
    for setup in ({"lands_on": "https://www.instagram.com/accounts/login/"},
                  {"state": {"password": True, "text": ""}}):
        message, _, actions, results, _ = unsave_run(folder, {"a": "saved"}, **setup)
        assert message and not clicks(actions) and results == [], setup
    message, _, actions, results, _ = unsave_run(
        folder, {"a": "none"}, state={"password": False, "text": "try again later"})
    assert "rate limit" in message and results == []

    # Files gone by the time of the click: stays saved.
    message, _, actions, results, reports = unsave_run(folder, {"a": "saved"}, qualifies=lambda _: False)
    assert not message and not clicks(actions) and results == [] and reports == [("a", "kept")]

    # Unsaved by someone else during the wait: nothing clicked.
    def changed(driver, seconds):
        if seconds >= 10:
            driver.shown = "not_saved"

    message, _, actions, results, _ = unsave_run(folder, {"a": "saved"}, on_wait=changed)
    assert not clicks(actions) and results == [("a", "not_saved")]

    # The button can't be clicked after all.
    message, _, actions, results, _ = unsave_run(folder, {"a": "saved"}, clickable=False)
    assert not clicks(actions) and results == [("a", "attempt"), ("a", "skipped")]

    # Ctrl-C after the click is still recorded.
    def interrupt(driver, seconds):
        if seconds >= 10 and driver.shown == "not_saved":
            raise KeyboardInterrupt

    message, _, actions, results, _ = unsave_run(folder, {"a": "saved"}, on_wait=interrupt)
    assert message == "KeyboardInterrupt" and results == [("a", "attempt"), ("a", "unconfirmed")]

    # If the attempt can't be written, nothing is clicked.
    original = UnsaveLog.write

    def full_disk(*_):
        raise OSError("disk full")

    UnsaveLog.write = full_disk
    try:
        message, _, actions, _, _ = unsave_run(folder, {"a": "saved"})
    finally:
        UnsaveLog.write = original
    assert message == "OSError" and not clicks(actions)


def check_unsave_command(folder: Path) -> None:
    """Link selection, the log, preview, the limit and logout, using public mode's own history."""
    folder.mkdir()
    store = Store(folder / "downloads")
    for post_id in ("first", "gone", "done", "second"):
        source = store.new_work_dir() / f"{post_id}.jpg"
        source.write_text("data")
        record = {"platform": "instagram", "post_id": post_id, "source_url": "u", "account": "a", "caption": "",
                  "upload_date": None, "duration": None, "downloaded_at": "t"}
        stored = store.save([(source, source.name)], record, False)
        if post_id == "gone":
            Path(stored["files"][0]).unlink()
    links = folder / "links.txt"
    base = "https://www.instagram.com/p/"
    links.write_text(f"# {base}second/\n{base}first/\nhttps://evil.example/p/second/\n{base}never/\n{base}gone/\n"
                     f"{base}done/\nhttps://www.instagram.com/reel/first/?x=1\n{base}second/\n")
    log_file = folder / "log.jsonl"
    log_file.write_text('{"post_id": "done", "result": "unsaved"}')  # no final newline
    log = UnsaveLog(log_file)
    log.write("second", "unconfirmed")  # not final: it is opened again
    assert log.done() == {"done"} and len(log_file.read_text().splitlines()) == 2
    entry = json.loads(log_file.read_text().splitlines()[1])
    assert list(entry) == ["time", "post_id", "link", "result"] and entry["link"] == base + "second/"
    database = folder / "downloads" / "vault.db"
    before = database.read_bytes()
    with contextlib.closing(open_history(database)) as history:
        ready, notes = pick_links(history, links, log.done())
    assert ready == ["first", "second"] and len(notes) == 1 and notes[0].startswith("gone: stays saved: missing")

    originals = cli.HISTORY, cli.LINKS, cli.UNSAVE_LOG, cli.STATUS, cli.LOGIN_FILE, cli.chrome, cli.Browser
    cli.HISTORY, cli.LINKS, cli.UNSAVE_LOG, cli.LOGIN_FILE = database, links, log_file, folder / "no-login.json"
    status = cli.STATUS = folder / "status.csv"
    # An older five-column file. "first" has no row yet; "done" was unsaved earlier; "never" wasn't downloaded.
    status.write_text("post_id,link,status,reason,checked_at\nsecond,u2,available,,t2\nnever,u3,failed,no,t3\n")
    log.write("never", "unsaved")

    def rows() -> dict:
        return {key: (row["status"], row["unsave"]) for key, row in Marks(status).rows.items()}
    actions: list = []
    opened: list = []

    @contextlib.contextmanager
    def fake_chrome():
        opened.append(True)
        yield PostDriver({"first": "saved", "second": "saved"}, actions, log_file)

    def run(limit, preview):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            return cli.unsave(limit, preview), output.getvalue()

    cli.chrome = fake_chrome
    cli.Browser = lambda driver: Browser(driver, sleep=lambda _: None)
    original_sign_in = saved.sign_in
    saved.sign_in = lambda browser, _credentials: setattr(browser, "login_prompted", False)
    try:
        size, status_before = log_file.stat().st_size, status.read_bytes()
        code, output = run(0, True)
        assert code == 0 and not opened and base + "first/" in output and base + "second/" in output
        assert log_file.stat().st_size == size and status.read_bytes() == status_before
        code, output = run(1, False)
        assert code == 0 and clicks(actions) == ["first"] and "unsaved: 1" in output and "THIS UNSAVES" in output
        # The earlier unsave is filled in, this run's is added, and a post never downloaded stays as it was.
        assert rows() == {"second": ("available", ""), "never": ("failed", ""), "done": ("available", "unsaved"),
                          "first": ("available", "unsaved")}
        assert Marks(status).get("first")["unsave_at"].endswith("Z") and Marks(status).get("second")["link"] == "u2"
        code, output = run(10, False)  # the first one is in the log now, so only the second is opened
        assert code == 0 and clicks(actions) == ["first", "second"] and len(opened) == 2
        code, output = run(10, False)
        assert code == 0 and len(opened) == 2 and "Chrome wasn't opened" in output
        assert rows()["second"] == ("available", "unsaved")
        # A stopped run still updates the file.
        status.write_text("post_id,link,status,reason,checked_at\n")
        saved.sign_in = lambda *_: (_ for _ in ()).throw(StopRun("check"))
        log_file.write_text("")
        original_end = cli.saved.end_session

        def end_and_log(browser):
            UnsaveLog(log_file).write("first", "not_saved")
            return True

        cli.saved.end_session = end_and_log
        try:
            code, output = run(10, False)
        finally:
            cli.saved.end_session = original_end
        assert code == 1 and rows() == {"first": ("available", "not_saved")}
        # An unexpected status file stops the run before Chrome and is left alone.
        status.write_text("something,else\n")
        count = len(opened)
        code, output = run(10, False)
        assert code == 1 and len(opened) == count and status.read_text() == "something,else\n"
        status.unlink()
        log_file.write_text("not json\n")
        code, output = run(10, False)  # an unreadable log stops the run before Chrome
        assert code == 1 and len(opened) == count and "line 1" in output
    finally:
        cli.HISTORY, cli.LINKS, cli.UNSAVE_LOG, cli.STATUS, cli.LOGIN_FILE, cli.chrome, cli.Browser = originals
        saved.sign_in = original_sign_in
    assert database.read_bytes() == before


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
        assert verdict(history, "one") == (True, "qualifies")  # an empty caption doesn't matter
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
    # A link added by someone else during the run isn't appended again, and a missing newline is handled.
    with path.open("a") as file:
        file.write("https://www.instagram.com/reel/c/")
    again.add("c")
    again.add("d")
    assert again.added == 1
    assert path.read_text().endswith("/p/b/\nhttps://www.instagram.com/reel/c/\nhttps://www.instagram.com/p/d/\n")

    missing, cli.HISTORY = cli.HISTORY, folder / "no" / "vault.db"
    original_walk, cli._walk_saved = cli._walk_saved, lambda *a: (_ for _ in ()).throw(AssertionError("opened"))
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            assert cli.unsave(1, False) == 1  # no history: stop before Chrome opens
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
        check_automatic_login(Path(temporary))
        check_history(Path(temporary))
        check_link_file(Path(temporary))
        check_unsave_posts(Path(temporary) / "posts")
        check_unsave_command(Path(temporary) / "command")
    print("saved posts checks passed")
