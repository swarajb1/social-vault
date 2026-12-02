"""A Chrome session with a temporary profile, paced actions and stop checks.

Nothing here hides that the browser is automated.
"""

import os
import random
import shutil
import signal
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from selenium import webdriver

PAUSE_SECONDS = (5, 10)  # random wait between actions, counted from when the page has loaded
LOAD_READS = 60  # half a second apart: 30 seconds for a page to finish loading
READY_STATE = "return document.readyState;"
BLOCKED_PATHS = ("/accounts/login", "/accounts/suspended", "/challenge", "/checkpoint")
# These messages haven't been seen in a real run. The page checks above don't depend on them.
BLOCKED_TEXT = ("try again later", "please wait a few minutes before you try again", "suspicious activity")

# With arguments[0] true, only pop-ups are searched, not the whole page.
PAGE_STATE = """
const parts = arguments[0] ? [...document.querySelectorAll('[role="dialog"], [role="alert"]')]
    : [document.body].filter(Boolean);
return {password: !!document.querySelector('input[type="password"]'),
        text: parts.map((el) => el.innerText).join(' ').slice(0, 20000).toLowerCase()};
"""


class StopRun(Exception):
    """The run must stop. The message is shown to the user."""


class Browser:
    def __init__(self, driver, sleep: Callable[[float], None] = time.sleep) -> None:
        self.driver = driver
        self._sleep = sleep
        self._has_acted = False
        self.login_prompted = False  # from here on, every handled exit tries to log out

    def pause(self, seconds: float) -> None:
        """Wait before reading the page again. This isn't an action."""
        self._sleep(seconds)

    def act(self, action: Callable):
        """Every action on the page goes through here: after the first, wait for the page to load, then pause."""
        if self._has_acted:
            self._wait_for_load()
            self._sleep(random.uniform(*PAUSE_SECONDS))
        self._has_acted = True
        return action()

    def _wait_for_load(self) -> None:
        """Wait until the page has fully loaded. Scripts may still add posts after that."""
        for _ in range(LOAD_READS):
            if self.driver.execute_script(READY_STATE) == "complete":
                return
            self._sleep(0.5)
        raise StopRun("An Instagram page didn't finish loading in 30 seconds.")

    def open(self, url: str) -> None:
        self.act(lambda: self.driver.get(url))

    def check_page(self, expected_path: str | None = None, dialogs_only: bool = False) -> None:
        """Stop on a login page, security check or rate limit. With expected_path, also stop on another page."""
        path = urlsplit(self.driver.current_url).path
        state = self.driver.execute_script(PAGE_STATE, dialogs_only)
        if path.startswith(BLOCKED_PATHS) or state["password"]:
            box = ", with a password box" if state["password"] else ""
            raise StopRun(f"Instagram is showing a login or security page: {path}{box}")
        if any(message in state["text"] for message in BLOCKED_TEXT):
            raise StopRun("Instagram is showing a rate limit or security message.")
        if expected_path and path != expected_path:
            raise StopRun("The browser left your saved posts page.")


@contextmanager
def chrome(*arguments: str) -> Iterator[webdriver.Chrome]:
    """Chrome with a new profile that is deleted afterwards, so no login is kept."""
    os.environ.setdefault("SE_AVOID_STATS", "true")  # Selenium's driver manager otherwise sends usage statistics
    profile = Path(tempfile.mkdtemp(prefix="social-vault-chrome-"))
    try:
        options = webdriver.ChromeOptions()
        for argument in (f"--user-data-dir={profile}", *arguments):
            options.add_argument(argument)
        # Chrome must not offer to keep the password.
        options.add_experimental_option(
            "prefs", {"credentials_enable_service": False, "profile.password_manager_enabled": False}
        )
        # A new session keeps Ctrl-C in the terminal from killing the driver and Chrome before logout.
        service = webdriver.ChromeService(popen_kw={"start_new_session": True})
        driver = webdriver.Chrome(options=options, service=service)
        try:
            yield driver
        finally:
            with _ignore_interrupts():  # Chrome is outside the terminal's reach, so closing it must finish
                driver.quit()
    finally:
        with _ignore_interrupts():
            shutil.rmtree(profile, ignore_errors=True)
        if profile.exists():
            warning = "Warning: delete this temporary browser profile, it may hold your login:"
            print(f"{warning} {profile}", file=sys.stderr)


@contextmanager
def _ignore_interrupts() -> Iterator[None]:
    stops = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = [signal.signal(number, signal.SIG_IGN) for number in stops]
    try:
        yield
    finally:
        for number, handler in zip(stops, previous):
            signal.signal(number, handler)
