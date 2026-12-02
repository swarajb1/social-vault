"""Automatic login with your own login file. The username and password are never printed or logged."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from saved_posts.instagram.browser import BLOCKED_PATHS, BLOCKED_TEXT, PAGE_STATE, Browser, StopRun

USERNAME_FIELD = 'form input[name="email"]'
PASSWORD_FIELD = 'form input[name="pass"]'
LOGIN_WAIT_SECONDS = 30  # in total, from sending the form to opening the saved page
# Instagram's login code page ("Go to your authentication app"), as seen in a real login: one text field in a form.
CODE_PATHS = ("/accounts/login/two_step_verification", "/auth_platform/codeentry")
CODE_FIELD = 'form input[type="text"]'
CODE_TRIES = 5
CODE_CHECK_SECONDS = 10  # after each code; still on the code page after this means the code was refused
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


def _on_login_page(path: str) -> bool:
    return path == "/" or path.startswith("/accounts/login")


def _on_code_page(path: str) -> bool:
    return path.startswith(CODE_PATHS)


def _only_visible(driver, selector: str, on_page: Callable[[str], bool] = _on_login_page):
    """Check the address, then return the single visible element. Nothing is typed anywhere else."""
    parts = urlsplit(driver.current_url)
    if parts.scheme != "https" or parts.netloc != "www.instagram.com" or not on_page(parts.path):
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

    step(USERNAME_FIELD, credentials.username)
    step(PASSWORD_FIELD, credentials.password)
    step(PASSWORD_FIELD, Keys.ENTER)


def on_code_page(driver) -> bool:
    """True only on Instagram's login code page with a single field for the code."""
    try:
        _only_visible(driver, CODE_FIELD, _on_code_page)
    except FormNotFound:
        return False
    return True


def enter_code(browser: Browser, code: str) -> None:
    """Type the code into the code page and send it with Enter. The code is never printed or logged."""
    driver = browser.driver

    def type_code() -> None:
        field = _only_visible(driver, CODE_FIELD, _on_code_page)  # checked after the wait, before typing
        field.clear()  # a refused code may still be in the field
        field.send_keys(code)

    browser.act(type_code)
    browser.act(lambda: _only_visible(driver, CODE_FIELD, _on_code_page).send_keys(Keys.ENTER))


def wait_after_login(browser: Browser, seconds: int = LOGIN_WAIT_SECONDS, until: Callable | None = None) -> None:
    """Wait the seconds, or less once until(driver) is true. A rate limit or security message stops the run."""
    for _ in range(seconds // 2):
        browser.pause(2)
        try:
            text = browser.driver.execute_script(PAGE_STATE)["text"]
            if until and until(browser.driver):
                return
        except Exception:  # reading fails while the page is changing
            continue
        if any(message in text for message in BLOCKED_TEXT):
            raise StopRun("Instagram is showing a rate limit or security message.")
