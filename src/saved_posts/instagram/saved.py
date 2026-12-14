"""Login wait, the saved posts address, reading post IDs while scrolling, and logout."""

import contextlib
import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from saved_posts.instagram import login
from saved_posts.instagram.browser import BLOCKED_PATHS, READY_STATE, Browser, StopRun

LOGIN_URL = "https://www.instagram.com/accounts/login/"
HOME_URL = "https://www.instagram.com/"
SAVED_PATH = re.compile(r"/[A-Za-z0-9._]{1,30}/saved/all-posts/")
POST_PATH = re.compile(r"/(?:p|reel|reels)/([A-Za-z0-9_-]+)(?:/|$)")
QUIET_SCROLLS = 3  # stop after this many scrolls in a row find nothing new
SETUP_TRIES = 3
CONFIRM_READS = 10  # two seconds apart

READ_LINKS = "return [...document.querySelectorAll('main a[href*=\"/p/\"]')].map((a) => a.getAttribute('href'));"
SCROLL_TO_END = "window.scrollTo(0, document.documentElement.scrollHeight);"

# Logout uses the page's own menu. These depend on the page language being English.
LOGIN_STATE = """
return {menu: !!document.querySelector('svg[aria-label="Settings"], svg[aria-label="Home"]'),
        password: !!document.querySelector('input[type="password"]'),
        otherProfile: [...document.querySelectorAll('button, [role="button"], a')]
            .some((el) => el.innerText.trim() === 'Use another profile')};
"""
HAS_MENU = """return !!document.querySelector('svg[aria-label="Settings"]');"""
OPEN_MENU = """
const button = document.querySelector('svg[aria-label="Settings"]')?.closest('a, button, [role="button"]');
if (!button) return false;
button.click();
return true;
"""
CLICK_LOG_OUT = """
const found = [...document.querySelectorAll('[role="dialog"] [role="button"]')]
    .filter((el) => el.innerText.trim() === 'Log out');
if (found.length === 1) found[0].click();
return found.length;
"""


def valid_saved_url(url: str) -> str | None:
    """Return the clean address if it is an Instagram "All posts" saved page."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or parts.netloc not in ("instagram.com", "www.instagram.com"):
        return None
    return f"https://www.instagram.com{parts.path}" if SAVED_PATH.fullmatch(parts.path) else None


def post_id(link: str) -> str | None:
    match = POST_PATH.search(urlsplit(link.strip()).path)
    return match[1] if match else None


def _log_in_automatically(browser: Browser, credentials: login.Credentials) -> None:
    """One attempt, never repeated."""
    print("Logging in automatically. Each action waits for the page to load, then 5 to 10 seconds.", flush=True)
    try:
        login.submit(browser, credentials)
    except StopRun:
        raise
    except Exception as error:  # only the type is shown: a message could repeat what was typed
        print(f"Automatic login failed: {type(error).__name__}. It won't be tried again.", flush=True)


def _start_login(browser: Browser, credentials: login.Credentials | None) -> None:
    browser.open(LOGIN_URL)
    browser.login_prompted = True
    if credentials is not None:
        _log_in_automatically(browser, credentials)


def _enter_codes(browser: Browser, ask: Callable[[str], str]) -> None:
    """Ask for the login code in the terminal and type it in, up to 5 times. A refused code is asked for again."""
    for attempt in range(1, login.CODE_TRIES + 1):
        code = ask(f"Enter the login code from Instagram (try {attempt} of {login.CODE_TRIES}): ").strip()
        if code:
            try:
                login.enter_code(browser, code)
            except login.FormNotFound:
                return  # the page moved on, perhaps a slow accept of the last code; the checks after this decide
            print(f"Checking for up to {login.CODE_CHECK_SECONDS} seconds that Instagram accepts it.", flush=True)
            login.wait_after_login(browser, login.CODE_CHECK_SECONDS,
                                   lambda driver: login.logged_in(driver) or not login.on_code_page(driver))
        if not login.on_code_page(browser.driver):
            return  # logged in, or another page that the checks after this handle
    browser.login_prompted = False  # never logged in, so there is nothing to log out of
    raise StopRun(f"Instagram didn't accept any of {login.CODE_TRIES} login codes. Chrome is closing.")


def _code_page_loaded(driver) -> bool:
    return login.on_code_page(driver) and driver.execute_script(READY_STATE) == "complete"


def _finish_login(browser: Browser, credentials: login.Credentials | None, ask: Callable[[str], str] = input) -> None:
    """Wait for the login, ask for a login code if Instagram wants one, then stop unless you're logged in.

    With your login file, the wait ends once you're logged in or the code page has loaded. Without it, you log in
    yourself in Chrome, so it is always the full 30 seconds.
    """
    seconds = login.LOGIN_WAIT_SECONDS
    if credentials:
        print(f"Waiting up to {seconds} seconds for the login or the login code page.", flush=True)
        login.wait_after_login(browser, until=lambda driver: login.logged_in(driver) or _code_page_loaded(driver))
    else:
        print(f"Continuing in {seconds} seconds. Log in in the Chrome window now.", flush=True)
        login.wait_after_login(browser)
    if credentials is not None and login.on_code_page(browser.driver):
        _enter_codes(browser, ask)
    browser.check_page()
    if not login.logged_in(browser.driver):
        raise StopRun(f"You weren't logged in after {seconds} seconds.")


def sign_in(browser: Browser, credentials: login.Credentials | None = None) -> None:
    """Log in without opening any particular page afterwards."""
    _start_login(browser, credentials)
    _finish_login(browser, credentials)


def log_in(
    browser: Browser,
    url_file: Path,
    ask: Callable[[str], str] = input,
    credentials: login.Credentials | None = None,
) -> str:
    """Log in with your login file if there is one, otherwise you do. Return the saved posts address, opened."""
    remembered = valid_saved_url(url_file.read_text(encoding="utf-8")) if url_file.is_file() else None
    _start_login(browser, credentials)
    if remembered:
        _finish_login(browser, credentials, ask)
        browser.open(remembered)
        return remembered
    prompt = "Log in in the Chrome window, open Saved, then All posts, and press Enter here. "
    for _ in range(SETUP_TRIES):
        ask(prompt)
        browser.check_page()
        found = valid_saved_url(browser.driver.current_url)
        if found:
            url_file.parent.mkdir(parents=True, exist_ok=True)
            url_file.write_text(found + "\n", encoding="utf-8")
            return found
        prompt = "That isn't your All posts saved page. Open it, then press Enter. "
    raise StopRun("The saved posts page wasn't opened.")


def is_logged_out(browser: Browser) -> bool:
    """True only on Instagram's logged-out page: a password box or account chooser, and no site menu."""
    parts = urlsplit(browser.driver.current_url)
    if parts.netloc not in ("instagram.com", "www.instagram.com"):
        return False
    if not (parts.path == "/" or parts.path.startswith("/accounts/login")):
        return False  # a security check can ask for a password while you are still logged in
    state = browser.driver.execute_script(LOGIN_STATE)
    return not state["menu"] and (state["password"] or state["otherProfile"])


def end_session(browser: Browser) -> bool:
    """Try once to log out. Return False if you may still be logged in."""
    if not browser.login_prompted:
        return True
    try:
        if is_logged_out(browser):
            return True
        with contextlib.suppress(OSError):  # the terminal may be gone
            print("Logging out. Press Ctrl-C again to skip.", flush=True)
        if not browser.driver.execute_script(HAS_MENU):
            if urlsplit(browser.driver.current_url).path.startswith(BLOCKED_PATHS):
                return False  # don't navigate away from a security check
            browser.open(HOME_URL)
        if not browser.act(lambda: browser.driver.execute_script(OPEN_MENU)):
            return False
        if browser.act(lambda: browser.driver.execute_script(CLICK_LOG_OUT)) != 1:
            return False
        for _ in range(CONFIRM_READS):
            browser.pause(2)
            with contextlib.suppress(Exception):  # reading fails while the page is changing
                if is_logged_out(browser):
                    return True
        return False
    except (Exception, KeyboardInterrupt):  # whatever goes wrong, report it and still close Chrome
        return False


def collect(
    browser: Browser,
    saved_path: str,
    max_scrolls: int,
    found: Callable[[str], None],
    enough: Callable[[], bool] = lambda: False,
) -> tuple[int, bool]:
    """Scroll the saved list, calling found(post_id) once per post, in page order. max_scrolls 0 means no limit.

    Scrolling also stops once enough() is True.

    The page removes posts that scroll out of view, so it is read before every scroll.
    Return (number of posts, reached_a_quiet_end). A quiet end doesn't prove every post was found.
    """
    seen: set[str] = set()
    quiet = scrolls = 0

    def read() -> int:
        browser.check_page(saved_path)
        new = 0
        for href in browser.driver.execute_script(READ_LINKS):
            identifier = post_id(href or "")
            if identifier and identifier not in seen:
                seen.add(identifier)
                found(identifier)
                new += 1
        return new

    def read_then_scroll() -> int:
        new = read()
        browser.driver.execute_script(SCROLL_TO_END)
        return new

    first = True
    while quiet < QUIET_SCROLLS and not (max_scrolls and scrolls >= max_scrolls) and not enough():
        # The read happens after the pause, when the posts from the previous scroll have had time to load.
        new = browser.act(read_then_scroll)
        if not first:
            quiet = 0 if new else quiet + 1
        first = False
        scrolls += 1
    ended = quiet >= QUIET_SCROLLS
    browser.act(read)  # whatever the last scroll loaded
    if not seen:
        raise StopRun("No post links were found. Instagram's page may have changed.")
    return len(seen), ended
