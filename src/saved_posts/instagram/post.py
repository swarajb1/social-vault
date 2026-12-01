"""Unsave posts one link at a time, on each post's own page. The bookmark button is the only thing clicked.

The saved state is read from the page's English labels: a "Remove" icon means saved, a "Save" icon means not saved.
"""

from collections.abc import Callable

from saved_posts.instagram.browser import Browser, StopRun
from saved_posts.unsave import UnsaveLog

POST_URL = "https://www.instagram.com/p/{}/"
BUTTON_READS = 10  # two seconds apart
MAX_SKIPPED_IN_A_ROW = 3
UNSAVE_PAUSE_SECONDS = (10, 14)  # random wait between unsave actions, average 12

_PAGE_POST = """
const match = location.pathname.match(/\\/(?:p|reel|reels)\\/([A-Za-z0-9_-]+)(?:\\/|$)/);
const icons = (label) => document.querySelectorAll(`main svg[aria-label="${label}"]`);
"""
READ_BUTTON = _PAGE_POST + """
return {host: location.hostname, post: match && match[1],
        remove: icons('Remove').length, save: icons('Save').length};
"""
# The checks and the click happen in one script, so the page can't change between them.
CLICK_REMOVE = _PAGE_POST + """
if (location.hostname !== 'www.instagram.com' || !match || match[1] !== arguments[0]) return false;
if (icons('Remove').length !== 1 || icons('Save').length !== 0) return false;
const button = icons('Remove')[0].closest('button, [role="button"]');
if (!button) return false;
button.click();
return true;
"""


def button_state(browser: Browser, post_id: str) -> str | None:
    """Return "saved" or "not_saved" only when this post's page clearly says so."""
    page = browser.driver.execute_script(READ_BUTTON)
    if page["host"] != "www.instagram.com" or page["post"] != post_id:
        return None
    return {(1, 0): "saved", (0, 1): "not_saved"}.get((page["remove"], page["save"]))


def wait_for_button(browser: Browser, post_id: str) -> str | None:
    """Wait up to 20 seconds for the button. A login page, security check or rate limit stops the run."""
    for _ in range(BUTTON_READS):
        browser.pause(2)
        state = button_state(browser, post_id)
        # With the button there, captions and comments aren't searched for rate limit words. Pop-ups still are.
        browser.check_page(dialogs_only=state is not None)
        if state:
            return state
    return None


def unsave_one(browser: Browser, post_id: str, qualifies: Callable[[str], bool], log: UnsaveLog) -> str:
    """Return "unsaved", "not_saved", "skipped", "kept" or "unconfirmed". At most one click."""
    browser.open(POST_URL.format(post_id))
    state = wait_for_button(browser, post_id)
    if state != "saved":
        result = state or "skipped"
        log.write(post_id, result)
        return result
    attempted = False

    def click() -> str:
        # Everything is checked again after the wait, immediately before the click.
        nonlocal attempted
        now = button_state(browser, post_id)
        browser.check_page(dialogs_only=now is not None)
        if now != "saved":
            return now or "skipped"
        if not qualifies(post_id):
            return "kept"
        log.write(post_id, "attempt")  # on disk before the click; if this fails, nothing is clicked
        attempted = True
        return "clicked" if browser.driver.execute_script(CLICK_REMOVE, post_id) else "skipped"

    def reload() -> None:
        browser.check_page(dialogs_only=True)  # a "try again later" pop-up after the click
        browser.driver.refresh()

    try:
        outcome = browser.act(click)
        if outcome == "clicked":
            browser.act(reload)
            outcome = "unsaved" if wait_for_button(browser, post_id) == "not_saved" else "unconfirmed"
    except BaseException:
        if attempted:
            log.write(post_id, "unconfirmed")
        raise
    if outcome != "kept":
        log.write(post_id, outcome)
    return outcome


def unsaver(
    browser: Browser, qualifies: Callable[[str], bool], log: UnsaveLog, report: Callable[[str, str], None]
) -> Callable[[str], None]:
    """Unsave one post per call. Stop at the first unconfirmed unsave, or when pages keep looking wrong."""
    skipped = 0
    browser.pause_seconds = UNSAVE_PAUSE_SECONDS

    def unsave(post_id: str) -> None:
        nonlocal skipped
        result = unsave_one(browser, post_id, qualifies, log)
        report(post_id, result)
        if result == "unconfirmed":
            raise StopRun("The last unsave couldn't be confirmed. It wasn't clicked again. Check that post yourself.")
        skipped = skipped + 1 if result == "skipped" else 0
        if skipped >= MAX_SKIPPED_IN_A_ROW:
            raise StopRun(f"{skipped} posts in a row didn't look as expected. Instagram's page may have changed.")

    return unsave


def unsave_posts(
    browser: Browser, post_ids: list[str], qualifies: Callable[[str], bool], log: UnsaveLog,
    report: Callable[[str, str], None],
) -> None:
    """Work through the links."""
    unsave = unsaver(browser, qualifies, log, report)
    for post_id in post_ids:
        unsave(post_id)
