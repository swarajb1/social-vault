"""Offline checks with a fake browser and timer. Run from the project root: make test

They don't open Chrome or Instagram, so they can't show that the real page handling works.
"""

import contextlib
import http.cookiejar
import io
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from selenium.webdriver.common.keys import Keys

from public_reels import cli as public_cli
from public_reels import core, pictures, video
from public_reels.marks import Completed, Marks
from public_reels.store import Store
from saved_posts import cli
from saved_posts.instagram import login, post, saved
from saved_posts.instagram.browser import PAGE_STATE, PAUSE_SECONDS, READY_STATE, Browser, StopRun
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
        self.loading = 0  # how many more load checks say the page is still loading

    def get(self, url: str) -> None:
        self.log.append(("open", url))
        self.current_url = url

    def execute_script(self, script: str, *arguments):
        if script == READY_STATE:
            self.log.append(("load check", self.loading))
            self.loading = max(self.loading - 1, 0)
            return "loading" if self.log[-1][1] else "complete"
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
    actions = kinds(log)
    waits = [value for kind, value in log if kind == "wait"]
    assert PAUSE_SECONDS == (5, 10) and all(5 <= value <= 10 for value in waits)
    # Between every two consecutive actions: a load check, then a wait.
    steps = [kind for kind, _ in log]
    for n, kind in enumerate(steps[1:], 1):
        if kind not in ("wait", "load check"):
            assert steps[n - 2 : n] == ["load check", "wait"], steps[n - 2 : n]
    assert len(actions) == 5 + saved.QUIET_SCROLLS and len(waits) >= len(actions) - 1

    # A page still loading: the pause starts only once it has loaded. One that never loads stops the run.
    browser, driver, log = fake_browser()
    browser.act(lambda: None)
    driver.loading = 2
    browser.act(lambda: log.append(("act", None)))
    assert [kind for kind, _ in log] == ["load check", "wait", "load check", "wait", "load check", "wait", "act"]
    assert [value for kind, value in log if kind == "wait"][:2] == [0.5, 0.5] and 5 <= log[-2][1] <= 10
    driver.loading = 1000
    stops(lambda: browser.act(lambda: None), "didn't finish loading")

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
    return [kind for kind, _ in log if kind not in ("wait", "load check")]


def check_logout() -> None:
    browser, driver, log = signed_in_browser()
    browser.act(lambda: None)  # an earlier action, so every logout action must wait
    assert end(browser) and kinds(log) == ["menu", "log out"]
    assert [kind for kind, _ in log][:6] == ["load check", "wait", "menu", "load check", "wait", "log out"]
    assert all(5 <= value <= 10 for kind, value in log if kind == "wait" and value > 2)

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
FIELDS = {login.USERNAME_FIELD: "name", login.PASSWORD_FIELD: "password", login.CODE_FIELD: "code"}
CODE_PAGE = "https://www.instagram.com/accounts/login/two_step_verification?flow=x"


class FakeElement:
    def __init__(self, driver, kind):
        self.driver, self.kind = driver, kind

    def is_displayed(self):
        return True

    def clear(self):
        self.driver.typed.pop(self.kind, None)

    def send_keys(self, text):
        if text != Keys.ENTER:
            self.driver.log.append(("type " + self.kind, None))
            self.driver.typed[self.kind] = text
            if self.driver.typing_fails:
                raise RuntimeError(f"could not type {text}")
            return
        if self.kind == "code":
            self.driver.log.append(("send code", None))
            if self.driver.typed.get("code") == self.driver.good_code:
                self.driver.current_url = "https://www.instagram.com/accounts/onetap/"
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
        self.menu, self.code_page, self.good_code = False, None, None

    def get(self, url):
        super().get(url)
        self.current_url = self.landing or url
        self.state = {"password": "/accounts/login" in url, "text": ""}

    def find_elements(self, _by, selector):
        on_code_page = urlsplit(self.current_url).path.startswith(login.CODE_PATHS)
        return [FakeElement(self, FIELDS[selector])] if on_code_page == (selector == login.CODE_FIELD) else []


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

    def run(codes=(), **setup):
        log: list = []
        driver = LoginDriver(log)
        for name, value in setup.items():
            setattr(driver, name, value)
        browser = Browser(driver, sleep=lambda seconds: log.append(("wait", seconds)))
        asked: list = []
        replies = iter(codes)

        def ask(prompt):
            asked.append(prompt)
            return next(replies, "")

        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                result = saved.log_in(browser, url_file, ask, credentials)
            except StopRun as error:
                result = str(error)
        printed = output.getvalue() + str(result) + str(asked)
        assert SECRET_PASSWORD not in printed and SECRET_NAME not in printed
        assert not any(code in printed for code in codes)
        return result, driver, log, asked

    result, driver, log, asked = run(menu=True)
    assert result == SAVED_URL and not asked
    assert driver.typed == {"name": SECRET_NAME, "password": SECRET_PASSWORD}
    assert kinds(log) == ["open", "type name", "type password", "press enter", "open"]
    # 5 to 10 seconds between the login form steps. After Enter, the wait ends at the first read that shows the login,
    # then 5 to 10 more before the saved page.
    positions = [n for n, (kind, _) in enumerate(log) if kind not in ("wait", "load check")]
    gaps = [sum(value for kind, value in log[a + 1 : b] if kind == "wait") for a, b in zip(positions, positions[1:])]
    assert all(5 <= gap <= 10 for gap in gaps[:3]) and 7 <= gaps[3] <= 12 and login.LOGIN_WAIT_SECONDS == 30

    # Wrong password or two-factor: one attempt, 30 seconds, then stop without opening the saved page.
    result, driver, log, asked = run(accepts=False)
    assert "login or security" in result and not asked
    assert kinds(log).count("press enter") == 1 and kinds(log).count("open") == 1
    assert sum(value for kind, value in log if kind == "wait" and value == 2) == 30
    # A login code page: the code is asked for in the terminal and typed in. The second code is accepted.
    result, driver, log, asked = run(("111111", " 222222 "), accepts=False, code_page=CODE_PAGE, good_code="222222")
    assert result == SAVED_URL and len(asked) == 2 and "try 2 of 5" in asked[1]
    assert kinds(log) == ["open", "type name", "type password", "press enter"] + ["type code", "send code"] * 2 + ["open"]
    assert driver.typed["code"] == "222222"
    # Every code refused: the code page ends the login wait at the first read; each code gets a 10 second check,
    # 5 tries, then stop without trying to log out.
    result, driver, log, asked = run(("901234", "912345", "923456", "934567", "945678"), accepts=False, code_page=CODE_PAGE)
    assert "any of 5 login codes" in result and len(asked) == 5 and kinds(log).count("send code") == 5
    assert sum(value for kind, value in log if kind == "wait" and value == 2) == 2 + 5 * 10
    # An empty answer types nothing and counts as a try.
    result, driver, log, asked = run(accepts=False, code_page=CODE_PAGE)
    assert "any of 5 login codes" in result and len(asked) == 5 and "type code" not in kinds(log)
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
    waits = [value for kind, value in log if kind == "wait"]
    assert waits[:15] == [2] * 15 and len(waits) == 16 and 5 <= waits[15] <= 10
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
        if script == READY_STATE:
            return "complete"
        if script == PAGE_STATE:
            return {"password": self.state["password"],
                    "text": self.popup if arguments[0] else self.state["text"] + self.popup}
        if script == post.READ_BUTTON:
            remove, save = {"saved": (1, 0), "not_saved": (0, 1), "two": (2, 0), "none": (0, 0),
                            "both": (1, 1)}.get(self.shown, (1, 0))
            return {"host": "evil.example" if self.shown == "elsewhere" else "www.instagram.com",
                    "post": "another" if self.shown == "another" else self.post, "remove": remove, "save": save}
        if script == post.DESCRIBE_PAGE:
            return {"labels": ["Like"]}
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
    # 5 to 10 seconds between every two actions; the 2 second waits only read the page.
    positions = [n for n, (kind, _) in enumerate(actions) if kind != "wait"]
    for first, second in zip(positions, positions[1:]):
        assert sum(1 for _, value in actions[first + 1 : second] if 5 <= value <= 10) == 1
        assert not any(10 < value for _, value in actions[first + 1 : second])

    # Already not saved: nothing clicked.
    message, _, actions, results, _ = unsave_run(folder, {"a": "not_saved"})
    assert not message and not clicks(actions) and results == [("a", "not_saved")]

    # Pages that don't clearly show this post as saved are skipped without a click; the run goes on to the end.
    odd = {"a": "two", "b": "none", "c": "both", "d": "saved"}
    message, _, actions, results, _ = unsave_run(folder, odd)
    assert not message and clicks(actions) == ["d"]
    assert results[:3] == [("a", "skipped"), ("b", "skipped"), ("c", "skipped")] and results[-1] == ("d", "unsaved")
    for kind in ("another", "elsewhere"):
        message, _, actions, results, _ = unsave_run(folder, {"a": kind})
        assert not clicks(actions) and results == [("a", "skipped")], kind
    mixed = {"a": "none", "b": "none", "c": "saved", "d": "none", "e": "none"}
    message, _, actions, _, reports = unsave_run(folder, mixed)
    assert not message and clicks(actions) == ["c"] and len(reports) == 5

    # The click didn't last: unconfirmed, not clicked again, and the run moves on, even after three in a row.
    message, _, actions, results, _ = unsave_run(folder, {"a": "saved", "b": "saved"}, sticks=False)
    assert not message and clicks(actions) == ["a", "b"]
    assert results == [("a", "attempt"), ("a", "unconfirmed"), ("b", "attempt"), ("b", "unconfirmed")]
    message, _, actions, _, _ = unsave_run(folder, dict.fromkeys("abcd", "saved"), sticks=False)
    assert not message and clicks(actions) == ["a", "b", "c", "d"]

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
        if seconds >= 5:
            driver.shown = "not_saved"

    message, _, actions, results, _ = unsave_run(folder, {"a": "saved"}, on_wait=changed)
    assert not clicks(actions) and results == [("a", "not_saved")]

    # The button can't be clicked after all.
    message, _, actions, results, _ = unsave_run(folder, {"a": "saved"}, clickable=False)
    assert not clicks(actions) and results == [("a", "attempt"), ("a", "skipped")]

    # Ctrl-C after the click is still recorded.
    def interrupt(driver, seconds):
        if seconds >= 5 and driver.shown == "not_saved":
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
    for post_id in ("first", "empty", "done", "second", "moved"):
        source = store.new_work_dir() / f"{post_id}.jpg"
        source.write_text("data")
        record = {"platform": "instagram", "post_id": post_id, "source_url": "u", "account": "a", "caption": "",
                  "upload_date": None, "duration": None, "downloaded_at": "t"}
        stored = store.save([(source, source.name)], record, False)
        if post_id == "empty":  # a broken download: stays saved and is marked failed to download again
            Path(stored["files"][0]).write_bytes(b"")
    links = folder / "links.txt"
    base = "https://www.instagram.com/p/"
    links.write_text(f"# {base}second/\n{base}first/\nhttps://evil.example/p/second/\n{base}never/\n{base}empty/\n"
                     f"{base}done/\nhttps://www.instagram.com/reel/first/?x=1\n{base}second/\n")
    log_file = folder / "log.jsonl"
    log_file.write_text('{"post_id": "done", "result": "unsaved"}')  # no final newline
    log = UnsaveLog(log_file)
    log.write("second", "unconfirmed")  # not final: it is opened again
    log.write("gone", "skipped")  # final: a page that didn't look as expected while logged in isn't opened again
    assert log.done() == {"done", "gone"} and len(log_file.read_text().splitlines()) == 3
    entry = json.loads(log_file.read_text().splitlines()[1])
    assert list(entry) == ["time", "post_id", "link", "result"] and entry["link"] == base + "second/"
    database = folder / "downloads" / "vault.db"
    before = database.read_bytes()
    with contextlib.closing(open_history(database)) as history:
        ready, notes, retry = pick_links(history, links.read_text().split("\n"), log.done())
    assert ready == ["first", "second"] and len(notes) == 1 and notes[0].startswith(f"{base}empty/ : stays saved, marked")
    assert [post_id for post_id, _ in retry] == ["empty"]

    originals = cli.HISTORY, cli.LINKS, cli.UNSAVE_LOG, cli.STATUS, cli.LOGIN_FILE, cli.chrome, cli.Browser
    cli.HISTORY, cli.LINKS, cli.UNSAVE_LOG, cli.LOGIN_FILE = database, links, log_file, folder / "no-login.json"
    status = cli.STATUS = folder / "status.csv"
    # An older five-column file. "first" has no row yet; "done" was unsaved earlier; "never" wasn't downloaded.
    # "moved" was moved out of the links file once downloaded, so only this file lists it.
    status.write_text("post_id,link,status,reason,checked_at\nsecond,u2,available,,t2\nnever,u3,failed,no,t3\n"
                      f"moved,{base}moved/,available,,t4\n")
    log.write("never", "unsaved")

    def rows() -> dict:
        return {key: (row["status"], row["unsave"]) for key, row in Marks(status).rows.items()}
    actions: list = []
    opened: list = []

    @contextlib.contextmanager
    def fake_chrome():
        opened.append(True)
        yield PostDriver({"first": "saved", "second": "saved", "moved": "saved"}, actions, log_file)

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
        assert code == 0 and not opened and all(f"{base}{i}/" in output for i in ("first", "second", "moved"))
        assert log_file.stat().st_size == size and status.read_bytes() == status_before
        code, output = run(1, False)
        assert code == 0 and clicks(actions) == ["first"] and "unsaved: 1" in output and "THIS UNSAVES" in output
        # The earlier unsave is filled in, this run's is added, and a post never downloaded stays as it was.
        assert rows() == {"second": ("available", ""), "never": ("failed", ""), "moved": ("available", ""),
                          "done": ("available", "unsaved"), "first": ("available", "unsaved"),
                          "empty": ("failed", "")}
        assert "empty" in Marks(status).get("empty")["reason"]
        assert Marks(status).get("first")["unsave_at"].endswith("Z") and Marks(status).get("second")["link"] == "u2"
        code, output = run(10, False)  # the first one is in the log now; the links file comes before the status file
        assert code == 0 and clicks(actions) == ["first", "second", "moved"] and len(opened) == 2
        code, output = run(10, False)
        assert code == 0 and len(opened) == 2 and "Chrome wasn't opened" in output
        assert rows()["second"] == rows()["moved"] == ("available", "unsaved")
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
        assert code == 1 and rows() == {"first": ("available", "not_saved"), "empty": ("failed", "")}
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
        saved_files["one"][0].unlink()  # removed by hand: still unsaved
        assert verdict(history, "one") == (True, "qualifies")
        try:
            history.execute("DELETE FROM downloads")
        except sqlite3.OperationalError:
            pass
        else:
            raise AssertionError("the history was writable")
    assert database.read_bytes() == before


def cookie_dict(name: str, value: str) -> dict:
    return {"name": name, "value": value, "domain": ".instagram.com", "path": "/", "secure": True, "expiry": 2**31}


def check_session_cookies(folder: Path) -> None:
    """The real video.download and save_post, with yt-dlp and the picture fetch replaced."""
    folder.mkdir()
    state = {"drop_session": False, "jar": [], "events": [], "entries": 3}

    class FakeYoutubeDL:
        def __init__(self, options):
            self.cookiejar = http.cookiejar.CookieJar()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def extract_info(self, url, download):
            state["jar"] = sorted(c.name for c in self.cookiejar)
            if state["drop_session"]:
                self.cookiejar.clear(".instagram.com", "/", "sessionid")
            entries = [{"id": str(n)} for n in range(state["entries"])]
            return {"_type": "playlist", "channel": "who", "entries": entries}

    def fake_video(ydl, entry):
        state["events"].append("video")
        path = folder / f"source_{entry['id']}.mp4"
        path.write_text("data")
        return video.Item(path=path)

    def fake_fetch(url, target, size):
        state["events"].append("picture")
        target = target.with_suffix(".jpg")
        target.write_text("data")
        return target

    originals = (video.yt_dlp.YoutubeDL, video._watch_media_types, video._download_video, video.classify,
                 video._picture, video.probe, pictures.fetch)
    video.yt_dlp.YoutubeDL, video._download_video, video.probe = FakeYoutubeDL, fake_video, lambda _: ("h264", 1.0)
    video._watch_media_types = lambda ydl: {}
    video.classify = lambda entry, media, hint="": "video" if entry["id"] == "1" else "picture"
    video._picture = lambda entry, media: video.Item(picture_url="u", size=(1, 1))
    pictures.fetch = fake_fetch
    try:
        store = Store(folder / "downloads")
        cookies = [cli.jar_cookie(cookie_dict("sessionid", "secret")), cli.jar_cookie(cookie_dict("csrftoken", "t"))]
        core.save_post("https://www.instagram.com/p/many/", store, cookies=cookies)
        assert state["jar"] == ["csrftoken", "sessionid"]
        assert state["events"] == ["video", "picture", "picture"]  # a carousel goes as one batch

        core.save_post("https://www.instagram.com/p/public/", store)
        assert state["jar"] == []  # public mode passes no cookies

        state.update(drop_session=True, events=[])
        try:
            core.save_post("https://www.instagram.com/p/lost/", store, cookies=cookies)
        except video.SessionLost:
            pass
        else:
            raise AssertionError("a dropped session was accepted")
        assert state["events"] == [] and store.get("instagram", "lost") is None
    finally:
        (video.yt_dlp.YoutubeDL, video._watch_media_types, video._download_video, video.classify,
         video._picture, video.probe, pictures.fetch) = originals


def check_login_download(folder: Path) -> None:
    """Download, then unsave. Chrome, the login and the downloader are replaced. History, status and log are real."""
    folder.mkdir()
    store_root = folder / "downloads"
    base = "https://www.instagram.com/p/"
    links, batch, status = folder / "links.txt", folder / "batch.txt", folder / "status.csv"
    log_file = folder / "unsave.jsonl"
    # No links file: by default, failed links come from the status file, where they were moved.
    status.write_text("post_id,link,status,reason,checked_at\n"
                      f"recent,{base}recent/,failed,x,2026-02-01\nold,{base}old/,failed,x,2026-01-01\n"
                      f"done,{base}done/,available,,t\n")

    tried, waits, opened, ends, actions = [], [], [], [], []
    broken: dict = {}
    pages: dict = {}  # what a post's page shows, when it isn't simply saved
    setup = {"sticks": True}
    session = {"cookies": [cookie_dict("sessionid", "TOPSECRET")]}

    def store_post(store, post_id, link):
        source = store.new_work_dir() / "x"
        source.write_text("data")
        record = {"platform": "instagram", "post_id": post_id, "source_url": link, "account": "a", "caption": "c",
                  "upload_date": None, "duration": None, "downloaded_at": "t"}
        return store.save([(source, f"{post_id}.jpg")], record, False)

    def fake_save(link, store, redo_empty=False, cookies=()):
        record = core.saved_record(link, store, redo_empty)
        if record:
            return record, False
        assert [c.value for c in cookies] == ["TOPSECRET"]
        post_id = core.parse_url(link)[1]
        tried.append(post_id)
        if post_id in broken:
            raise broken[post_id]
        actions.append(("fetch", post_id))
        return store_post(store, post_id, link), True

    class DownloadDriver(PostDriver):
        def get_cookies(self):
            return session["cookies"]

        def get(self, url):
            self.server.setdefault(url.rstrip("/").split("/")[-1], "saved")
            super().get(url)
            # By the time a post's page is opened, its files and its mark are written.
            assert Marks(status).get(self.post)["status"] == "available"
            assert Store(store_root).get("instagram", self.post)

    @contextlib.contextmanager
    def fake_chrome():
        opened.append(True)
        driver = DownloadDriver(dict(pages), actions, log_file)
        driver.sticks = setup["sticks"]
        yield driver

    def end_session(_browser):
        ends.append(True)
        return True

    originals = (cli.LINKS, cli.STATUS, cli.UNSAVE_LOG, cli.HISTORY, cli.LOGIN_FILE, cli.chrome, cli.Browser,
                 cli.save_post, saved.sign_in, saved.end_session, public_cli.DOWNLOADS, public_cli.time.sleep,
                 public_cli.shutil.which)
    cli.LINKS, cli.STATUS, cli.UNSAVE_LOG, cli.LOGIN_FILE = links, status, log_file, folder / "no-login.json"
    cli.HISTORY = store_root / "vault.db"
    original_completed, cli.COMPLETED = cli.COMPLETED, folder / "completed.csv"
    cli.chrome, cli.save_post = fake_chrome, fake_save
    cli.Browser = lambda driver: Browser(driver, sleep=lambda _: None)
    saved.sign_in = lambda browser, _credentials: setattr(browser, "login_prompted", False)
    saved.end_session = end_session
    public_cli.DOWNLOADS, public_cli.time.sleep = store_root, waits.append
    public_cli.shutil.which = lambda tool: tool

    def run(path=None, limit=10, preview=False):
        for seen in (tried, waits, actions, ends):
            seen.clear()
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = cli.download(path, limit, preview)
        assert "TOPSECRET" not in output.getvalue() and "TOPSECRET" not in status.read_text(encoding="utf-8-sig")
        return code, output.getvalue()

    def write_batch(*ids):
        batch.write_text("".join(f"{base}{i}/\n" for i in ids))

    def unsave_column(post_id):
        return (Marks(status).get(post_id) or {}).get("unsave")

    def steps():
        """Downloads, page opens and clicks, in order."""
        return [(kind, value.rstrip("/").split("/")[-1]) for kind, value in actions
                if kind in ("fetch", "open", "click")]

    try:
        # By default only failed links, the longest ago first. "new" was never tried.
        before = status.read_bytes()
        code, text = run(preview=True)
        assert code == 0 and not opened and status.read_bytes() == before and not log_file.exists()
        assert text.index(base + "old/") < text.index(base + "recent/") and base + "done/" not in text

        # A failed download stays saved. A good one is downloaded first, then unsaved.
        broken["old"] = video.ReelError("gone")
        code, text = run()
        assert code == 1 and tried == ["old", "recent"] and waits == [20] and ends == [True]
        assert steps() == [("fetch", "recent"), ("open", "recent"), ("click", "recent")]
        assert Marks(status).get("old")["reason"] == "Logged in: gone" and unsave_column("old") == ""
        assert unsave_column("recent") == "unsaved" and any(
            "https://www.instagram.com/p/recent/ " in line and line.endswith(" : unsave    : unsaved")
            for line in text.splitlines())
        assert Completed(cli.COMPLETED).known == {"recent"} and ",logged_in," in cli.COMPLETED.read_text()

        # A failed CSV write means no unsave.
        broken.clear()
        write_batch("csv")
        real_add = public_cli.SessionCsv.add

        def failing_add(self, record):
            raise OSError("disk full")

        public_cli.SessionCsv.add = failing_add
        try:
            code, _ = run(batch)
        finally:
            public_cli.SessionCsv.add = real_add
        assert code == 1 and steps() == [("fetch", "csv")] and Marks(status).get("csv")["status"] == "failed"

        # Downloaded earlier and not yet unsaved: unsaved without another download. LIMIT=1 opens one post.
        for post_id in ("b1", "b2"):
            store_post(Store(store_root), post_id, f"{base}{post_id}/")
        write_batch("b3", "b1", "b2")
        code, text = run(batch, limit=1, preview=True)
        assert any(base + "b1/ " in line and line.endswith(" : check     : unsave only") for line in text.splitlines())
        assert base + "b3/" not in text
        code, _ = run(batch, limit=1)
        assert code == 0 and tried == [] and steps() == [("open", "b1"), ("click", "b1")]
        write_batch("b3", "b1", "b2", "b4")
        code, _ = run(batch, limit=0)
        assert code == 0 and tried == ["b3", "b4"] and waits == [20]
        assert steps() == [("open", "b2"), ("click", "b2"), ("fetch", "b3"), ("open", "b3"), ("click", "b3"),
                           ("fetch", "b4"), ("open", "b4"), ("click", "b4")]
        # Later download marks keep the unsave columns.
        assert [unsave_column(i) for i in ("recent", "b1", "b2", "b3", "b4")] == ["unsaved"] * 5

        # All finished: Chrome stays closed.
        count = len(opened)
        code, text = run(batch)
        assert code == 0 and len(opened) == count and "Chrome wasn't opened" in text

        # A finished post whose file is empty is downloaded again, but not opened to unsave again.
        b4 = Path(Store(store_root).get("instagram", "b4")["files"][0])
        b4.write_text("")
        code, _ = run(batch)
        assert code == 0 and steps() == [("fetch", "b4")]

        # A file moved away isn't downloaded again: a finished post is left alone, another is only unsaved.
        b4.unlink()
        Path(store_post(Store(store_root), "b5", f"{base}b5/")["files"][0]).unlink()
        write_batch("b4", "b5")
        code, _ = run(batch)
        assert code == 0 and tried == [] and steps() == [("open", "b5"), ("click", "b5")]

        # A skipped unsave keeps the download, and skipped unsaves never stop the run.
        pages.update(dict.fromkeys(("s1", "s2", "s3", "s4"), "two"))
        write_batch("s1", "s2", "s3", "s4")
        code, text = run(batch)
        assert tried == ["s1", "s2", "s3", "s4"] and clicks(actions) == [] and ends == [True], (code, text)
        assert "posts in a row" not in text and Marks(status).get("s1")["status"] == "available"

        # An unconfirmed unsave keeps the download and the run moves on to the next link.
        pages.clear()
        setup["sticks"] = False
        write_batch("u1", "u2")
        code, text = run(batch)
        assert tried == ["u1", "u2"] and ends == [True] and "posts in a row" not in text, (code, text)
        assert Marks(status).get("u1")["status"] == "available" and unsave_column("u1") == ""
        setup["sticks"] = True

        # A security check or limit while downloading stops at once and unsaves nothing. A limit leaves the link
        # unmarked; a refusal marks it failed so it can't lead every later run.
        write_batch("d1", "d2", "d3", "d4", "d5")
        before = status.read_bytes()
        for sign in ("HTTP Error 401: Unauthorized", "HTTP Error 403: Forbidden", "HTTP Error 429",
                     "checkpoint_required", "challenge_required"):
            broken["d1"] = video.ReelError(sign)
            code, text = run(batch)
            mark = (Marks(status).get("d1") or {}).get("status")
            assert code == 1 and tried == ["d1"] and not steps(), sign
            assert mark == (None if "429" in sign else "failed") and "Stopped" in text, sign
            status.write_bytes(before)

        # A lost session stops the run, still logs out and marks nothing.
        broken["d1"] = video.SessionLost()
        code, text = run(batch)
        assert code == 1 and tried == ["d1"] and ends == [True] and "ended the login session" in text
        assert Marks(status).get("d1") is None

        # Three download failures in a row stop the run.
        broken.update({name: video.ReelError("no") for name in ("d1", "d2", "d3")})
        code, text = run(batch)
        assert tried == ["d1", "d2", "d3"] and "3 links failed in a row" in text and not steps()

        # HTTP 400 is that post only: any number in a row neither stops nor fails the run.
        broken.update({name: video.ReelError("Video info extraction failed: HTTP Error 400: Bad Request")
                       for name in ("d1", "d2", "d3")})
        code, text = run(batch)
        assert code == 0 and tried == ["d4", "d5", "d1", "d2", "d3"] and "Stopped" not in text, (code, text)

        # No session cookie after login: nothing is requested.
        session["cookies"] = [cookie_dict("csrftoken", "TOPSECRET")]
        code, text = run(batch)
        assert code == 1 and tried == [] and not steps() and "No login session" in text

        # An unreadable unsave log stops the run before Chrome.
        count = len(opened)
        log_file.write_text("not json\n")
        code, text = run(batch)
        assert code == 1 and len(opened) == count and "line 1" in text
    finally:
        (cli.LINKS, cli.STATUS, cli.UNSAVE_LOG, cli.HISTORY, cli.LOGIN_FILE, cli.chrome, cli.Browser,
         cli.save_post, saved.sign_in, saved.end_session, public_cli.DOWNLOADS, public_cli.time.sleep,
         public_cli.shutil.which) = originals
        cli.COMPLETED = original_completed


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

    # Collect doesn't add back a post that was moved to the status file.
    status = folder / "moved-status.csv"
    status.write_text("post_id,link,status,reason,checked_at\nmoved,https://www.instagram.com/p/moved/,failed,x,t\n")
    originals = cli.LINKS, cli.STATUS, cli._walk_saved
    cli.LINKS, cli.STATUS = path, status
    cli._walk_saved = lambda _scrolls, found: [found(i) for i in ("moved", "e")] and True
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            assert cli.collect(1) == 0
    finally:
        cli.LINKS, cli.STATUS, cli._walk_saved = originals
    assert "/moved/" not in path.read_text() and path.read_text().endswith("/p/d/\nhttps://www.instagram.com/p/e/\n")

    missing, cli.HISTORY = cli.HISTORY, folder / "no" / "vault.db"
    original_walk, cli._walk_saved = cli._walk_saved, lambda *a: (_ for _ in ()).throw(AssertionError("opened"))
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            assert cli.unsave(1, False) == 1  # no history: stop before Chrome opens
    finally:
        cli.HISTORY, cli._walk_saved = missing, original_walk
    assert urlsplit(SAVED_URL).path == SAVED_PATH


def check_public_first(folder: Path) -> None:
    """Public, one public retry, then logged in. The method used reaches completed.csv per post."""
    folder.mkdir()
    base = "https://www.instagram.com/p/"
    calls: list[tuple[str, bool]] = []
    fails: dict[str, int] = {}  # post ID: how many calls fail before one succeeds
    errors: dict[str, Exception] = {}

    def fake_save(link, store, redo_empty=False, cookies=()):
        post_id = core.parse_url(link)[1]
        calls.append((post_id, bool(cookies)))
        if fails.get(post_id, 0) > 0:
            fails[post_id] -= 1
            raise errors.get(post_id, video.ReelError("login required"))
        return {"post_id": post_id, "downloaded_at": "t", "files": [f"{post_id}.jpg"]}, True

    waits: list[int] = []
    methods: dict[str, str] = {}
    fetch = cli.public_first(["cookie"], methods, fetch=fake_save, sleep=waits.append)
    with contextlib.redirect_stderr(io.StringIO()):
        fetch(base + "one/", None)  # public at once
        fails["two"] = 1
        fetch(base + "two/", None)  # public on the retry
        fails["three"] = 2
        fetch(base + "three/", None)  # logged in
        fails["four"] = 3
        try:
            fetch(base + "four/", None)  # everything fails: the logged-in error goes up
        except video.ReelError:
            pass
        else:
            raise AssertionError("expected the logged-in error")
        fails["five"], errors["five"] = 1, video.ReelError("HTTP Error 429: Too Many Requests")
        try:
            fetch(base + "five/", None)  # a public rate limit: no retry, no login
        except video.ReelError:
            pass
        else:
            raise AssertionError("expected the rate limit")
    assert calls == [("one", False), ("two", False), ("two", False), ("three", False), ("three", False),
                     ("three", True), ("four", False), ("four", False), ("four", True), ("five", False)]
    assert waits == [5, 5, 5, 5, 5]
    # The stage is recorded for a failure too: four failed logged in, five hit the rate limit while public.
    assert methods == {"one": "public", "two": "public", "three": "logged_in", "four": "logged_in", "five": "public"}

    # run_saved takes the method per post.
    completed = Completed(folder / "completed.csv")
    originals = public_cli.DOWNLOADS, public_cli.time.sleep, public_cli.SessionCsv
    public_cli.DOWNLOADS, public_cli.time.sleep = folder / "downloads", lambda _: None

    class NoCsv:
        created = False

        def __init__(self, _path) -> None:
            pass

        def add(self, _record) -> None:
            pass

    public_cli.SessionCsv = NoCsv
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            code = public_cli.run_saved(
                [(0, base + "a/"), (0, base + "b/")], Marks(folder / "status.csv"), Store(folder / "downloads"),
                limit=0, retry_failed=True, fetch=lambda link, *_a, **_k: fake_save(link, None),
                completed=completed, method={"a": "public", "b": "logged_in"}.get,
            )
    finally:
        public_cli.DOWNLOADS, public_cli.time.sleep, public_cli.SessionCsv = originals
    rows = (folder / "completed.csv").read_text(encoding="utf-8-sig").splitlines()
    assert code == 0 and rows[1:] == [f"a,{base}a/,public,t", f"b,{base}b/,logged_in,t"], rows

    # A handled post leaves the move-links source; other lines stay byte for byte. No file: nothing to do.
    original, cli.ORIGINAL = cli.ORIGINAL, folder / "original.txt"
    try:
        cli.ORIGINAL.write_text(f"# keep\n{base}a/\n{base}b/?igsh=x\n{base}a/?img_index=2\n")
        cli._drop_original("a")
        assert cli.ORIGINAL.read_text() == f"# keep\n{base}b/?igsh=x\n"
        cli.ORIGINAL.unlink()
        cli._drop_original("a")
        assert not cli.ORIGINAL.exists()
    finally:
        cli.ORIGINAL = original


class WindowDriver(FakeDriver):
    """The saved page's post window. posts are in saved order; the right arrow moves along them and stops at the end.

    server says whether Instagram has each post saved; the window shows that.
    """

    def __init__(self, posts: list[str], log: list, log_file: Path) -> None:
        super().__init__([[]], log)
        self.posts, self.log_file = posts, log_file
        self.server = dict.fromkeys(posts, "saved")
        self.index: int | None = None  # no window open yet
        self.sticks = True

        class Focused:
            @staticmethod
            def send_keys(key):
                assert key == Keys.ARROW_RIGHT
                self.log.append(("arrow", self.posts[self.index]))
                self.index = min(self.index + 1, len(self.posts) - 1)

        self.switch_to = type("SwitchTo", (), {"active_element": Focused})

    def get_cookies(self):
        return [cookie_dict("sessionid", "TOPSECRET")]

    def execute_script(self, script, *arguments):
        if script == READY_STATE:
            return "complete"
        if script == PAGE_STATE:
            return {"password": False, "text": ""}
        if script == post.OPEN_FIRST:
            self.index = 0
            return "/p/x/"
        shown = None if self.index is None else self.posts[self.index]
        if script == post.WINDOW_POST:
            return {"host": "www.instagram.com", "post": shown, "window": shown is not None}
        if script == post.WINDOW_BUTTON:
            remove, save = (1, 0) if self.server[shown] == "saved" else (0, 1)
            return {"host": "www.instagram.com", "post": shown, "remove": remove, "save": save}
        if script == post.DESCRIBE_WINDOW:
            return {"labels": []}
        assert script == post.WINDOW_REMOVE and arguments == (shown,), script
        last = json.loads(self.log_file.read_text().splitlines()[-1])
        assert (last["post_id"], last["result"]) == (shown, "attempt")  # on disk before the click
        self.log.append(("click", shown))
        if self.sticks:
            self.server[shown] = "not_saved"
        return True


def check_saved_page_walk(folder: Path) -> None:
    """Open the first saved post, then per post: download, unsave in the window, right arrow. No link is opened."""
    folder.mkdir()
    base = "https://www.instagram.com/p/"
    store_root, status, log_file = folder / "downloads", folder / "status.csv", folder / "unsave.jsonl"
    actions: list = []
    broken: set[str] = set()  # every try fails
    login_only: set[str] = set()  # public tries fail

    def store_post(post_id):
        store = Store(store_root)
        source = store.new_work_dir() / "x"
        source.write_text("data")
        record = {"platform": "instagram", "post_id": post_id, "source_url": f"{base}{post_id}/", "account": "a",
                  "caption": "c", "upload_date": None, "duration": None, "downloaded_at": "t"}
        return store.save([(source, f"{post_id}.jpg")], record, False)

    def fake_save(link, store, redo_empty=False, cookies=()):
        post_id = core.parse_url(link)[1]
        actions.append(("fetch", post_id))
        if post_id in broken or (post_id in login_only and not cookies):
            raise video.ReelError("gone")
        return store_post(post_id), True

    # b was downloaded and unsaved before, then saved again; e was downloaded, and its file was moved away.
    store_post("b")
    for name in store_post("e")["files"]:
        Path(name).unlink()
    for name in store_post("g")["files"]:  # a broken download
        Path(name).write_text("")
    UnsaveLog(log_file).write("b", "unsaved")
    original = folder / "original.txt"
    drivers: list[WindowDriver] = []

    @contextlib.contextmanager
    def fake_chrome():
        drivers.append(WindowDriver(["a", "b", "c", "e", "d", "g"], actions, log_file))
        yield drivers[-1]

    def log_in(browser, _url_file, credentials=None):
        browser.login_prompted = False
        return SAVED_URL

    originals = (cli.STATUS, cli.UNSAVE_LOG, cli.HISTORY, cli.LOGIN_FILE, cli.COMPLETED, cli.ORIGINAL, cli.chrome,
                 cli.Browser, cli.save_post, saved.log_in, saved.end_session, public_cli.DOWNLOADS,
                 public_cli.time.sleep, public_cli.shutil.which)
    cli.STATUS, cli.UNSAVE_LOG, cli.HISTORY = status, log_file, store_root / "vault.db"
    cli.LOGIN_FILE, cli.COMPLETED, cli.ORIGINAL = folder / "no-login.json", folder / "completed.csv", original
    cli.chrome, cli.save_post = fake_chrome, fake_save
    cli.Browser = lambda driver: Browser(driver, sleep=lambda _: None)
    saved.log_in, saved.end_session = log_in, lambda _browser: True
    public_cli.DOWNLOADS, public_cli.time.sleep = store_root, lambda seconds: actions.append(("gap", seconds))
    public_cli.shutil.which = lambda tool: tool

    def run(limit):
        actions.clear()
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = cli.saved_page_download(limit)
        assert "TOPSECRET" not in output.getvalue()
        return code, [(kind, value) for kind, value in actions if kind != "gap"], output.getvalue()

    try:
        # LIMIT=1: the first post only, with no arrow after it.
        original.write_text(f"# keep\n{base}a/\n{base}c/\n{base}z/\n")
        code, steps, _ = run(1)
        assert code == 0 and steps == [("fetch", "a"), ("click", "a")], steps
        assert drivers[-1].server["a"] == "not_saved"

        # a, b and e are only unsaved, c fails every try and stays saved, d needs the login, g is downloaded again.
        broken.add("c")
        login_only.add("d")
        code, steps, text = run(10)
        assert code == 1 and steps == [
            ("click", "a"), ("arrow", "a"), ("click", "b"), ("arrow", "b"),
            ("fetch", "c"), ("fetch", "c"), ("fetch", "c"), ("arrow", "c"),
            ("click", "e"), ("arrow", "e"),
            ("fetch", "d"), ("fetch", "d"), ("fetch", "d"), ("click", "d"), ("arrow", "d"),
            ("fetch", "g"), ("click", "g"), ("arrow", "g"),
        ], steps
        assert "the end of your saved posts" in text
        post_lines = [line for line in text.splitlines() if base in line]
        # Every line about a post has its two " : " separators in the same columns.
        assert len({(line.index(" : "), line.index(" : ", line.index(" : ") + 1)) for line in post_lines}) == 1
        stages = [line.split(" : ")[1].strip() for line in post_lines]
        assert stages == ["stored", "unsave", "stored", "unsave", "public", "public", "logged in",
                          "stored", "unsave", "public", "public", "logged in", "unsave",
                          "public", "unsave"], stages  # a, b, c, e, d, g
        assert post_lines[0].startswith(f"[ 1/10] {base}a/ ") and post_lines[-1].startswith(f"[ 6/10] {base}g/ ")
        assert ("Downloaded 2 (public 1, logged in 1), already saved 3, failed 1 (public 0, logged in 1), "
                "invalid lines 0.") in text
        assert drivers[-1].server == {**dict.fromkeys("abedg", "not_saved"), "c": "saved"}
        assert {post_id for post_id, row in Marks(status).rows.items() if row["unsave"] == "unsaved"} == set("abedg")
        rows = (folder / "completed.csv").read_text(encoding="utf-8-sig").splitlines()[1:]
        assert [row.split(",")[2] for row in rows] == ["public", "logged_in", "public"] and rows[1].startswith("d,")
        assert Marks(status).get("c")["reason"] == "Logged in: gone"
        assert original.read_text() == f"# keep\n{base}z/\n"  # a and c were marked, so they left the file

        # The window still shows the post as saved after the click: unconfirmed, and never a second click.
        driver = WindowDriver(["f"], [], folder / "window.jsonl")
        driver.index, driver.sticks = 0, False
        with contextlib.redirect_stdout(io.StringIO()):
            result = post.unsave_one(Browser(driver, sleep=lambda _: None), "f", lambda _: True,
                                     UnsaveLog(driver.log_file), post.WINDOW)
        assert result == "unconfirmed" and driver.log == [("click", "f")]
    finally:
        (cli.STATUS, cli.UNSAVE_LOG, cli.HISTORY, cli.LOGIN_FILE, cli.COMPLETED, cli.ORIGINAL, cli.chrome,
         cli.Browser, cli.save_post, saved.log_in, saved.end_session, public_cli.DOWNLOADS,
         public_cli.time.sleep, public_cli.shutil.which) = originals


def check_one_command_at_a_time(folder: Path) -> None:
    """While another command holds the lock, only previews start."""
    started: list[str] = []
    names = ("collect", "download", "saved_page_download", "unsave")
    originals = [getattr(cli, name) for name in names]
    lock, arguments, set_signal = public_cli.LOCK, sys.argv, cli.signal.signal
    for name in names:
        setattr(cli, name, lambda *_, name=name: started.append(name) or 0)
    public_cli.LOCK, cli.signal.signal = folder / "private" / ".run.lock", lambda *_: None

    def run(*command: str):
        sys.argv = ["saved-posts", "instagram", *command]
        try:
            cli.main()
        except SystemExit as stopped:
            return stopped.code
        raise AssertionError("main didn't exit")

    try:
        sys.argv = ["x", "first", "command"]
        with public_cli.only_run():
            for command in ("collect", "download", "saved-download", "unsave"):
                assert "still running (first command)" in run(command)
            assert started == []
            assert run("unsave", "--preview") == 0 and run("download", "--preview") == 0
            assert started == ["unsave", "download"]
        started.clear()
        assert [run(command) for command in ("collect", "download", "saved-download", "unsave")] == [0] * 4
        assert started == list(names)
    finally:
        public_cli.LOCK, sys.argv, cli.signal.signal = lock, arguments, set_signal
        for name, original in zip(names, originals):
            setattr(cli, name, original)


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
        check_session_cookies(Path(temporary) / "items")
        check_login_download(Path(temporary) / "login-download")
        check_public_first(Path(temporary) / "public-first")
        check_saved_page_walk(Path(temporary) / "walk")
        check_one_command_at_a_time(Path(temporary) / "lock")
    print("saved posts checks passed")
