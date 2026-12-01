"""Automatic login with your own login file. The username and password are never printed or logged."""

import json
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from saved_posts.instagram.browser import BLOCKED_PATHS, BLOCKED_TEXT, PAGE_STATE, Browser, StopRun

USERNAME_FIELD = 'form input[name="email"]'
PASSWORD_FIELD = 'form input[name="pass"]'
LOGIN_WAIT_SECONDS = 30  # in total, from sending the form to opening the saved page
LOGIN_PAUSE_SECONDS = (5, 9)  # random wait between the login form steps, average 7
HAS_SITE_MENU = """return !!document.querySelector('svg[aria-label="Settings"], svg[aria-label="Home"]');"""


class FormNotFound(Exception):
    """The page isn't the login form this code knows."""


@dataclass(frozen=True)
class Credentials:
    username: str = field(repr=False)  # kept out of any printed form of this object
    password: str = field(repr=False)


def load(path: Path) -> Credentials | None:
    """Return None if there is no login file. Error messages never include its contents."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise ValueError(f"cannot read {path} as JSON") from None
    values = [data.get(key) for key in ("username", "password")] if isinstance(data, dict) else []
    if len(values) != 2 or not all(isinstance(value, str) and value for value in values):
        raise ValueError(f'{path} needs a "username" and a "password"')
    return Credentials(*values)


def _only_visible(driver, selector: str):
    """Check the address, then return the single visible element. Nothing is typed anywhere else."""
    parts = urlsplit(driver.current_url)
    on_login_page = parts.path == "/" or parts.path.startswith("/accounts/login")
    if parts.scheme != "https" or parts.netloc != "www.instagram.com" or not on_login_page:
        raise FormNotFound
    found = [element for element in driver.find_elements(By.CSS_SELECTOR, selector) if element.is_displayed()]
    if len(found) != 1:
        raise FormNotFound
    return found[0]


def logged_in(driver) -> bool:
    """True only if the page shows a login: the site menu, or the offer to save the login."""
    parts = urlsplit(driver.current_url)
    if parts.netloc != "www.instagram.com" or parts.path.startswith(BLOCKED_PATHS):
        return False
    if driver.execute_script(PAGE_STATE)["password"]:
        return False
    # After logging in, Instagram may first ask whether to save the login. That page has no site menu.
    return parts.path.startswith("/accounts/onetap") or driver.execute_script(HAS_SITE_MENU)


def submit(browser: Browser, credentials: Credentials) -> None:
    """Fill in and send the form once, with the Enter key. A click on the button was once blocked."""
    driver = browser.driver

    def step(selector: str, keys: str) -> None:
        # The address and field are checked after the wait, immediately before typing.
        browser.act(lambda: _only_visible(driver, selector).send_keys(keys))

    previous, browser.pause_seconds = browser.pause_seconds, LOGIN_PAUSE_SECONDS
    try:
        step(USERNAME_FIELD, credentials.username)
        step(PASSWORD_FIELD, credentials.password)
        step(PASSWORD_FIELD, Keys.ENTER)
    finally:
        browser.pause_seconds = previous


def wait_after_login(browser: Browser) -> None:
    """Wait LOGIN_WAIT_SECONDS in total. A rate limit or security message ends the wait at once."""
    for _ in range(LOGIN_WAIT_SECONDS // 2):
        browser.pause(2)
        try:
            text = browser.driver.execute_script(PAGE_STATE)["text"]
        except Exception:  # reading fails while the page is changing
            continue
        if any(message in text for message in BLOCKED_TEXT):
            raise StopRun("Instagram is showing a rate limit or security message.")
    browser.waited()
