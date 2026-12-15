"""Unsave posts one at a time. The bookmark button is the only thing clicked.

Either on each post's own page, opened by its link, or in the post window over the saved page, where the right
arrow key moves to the next saved post. The saved state is read from the page's English labels: a "Remove" icon
means saved, a "Save" icon means not saved.
"""

from collections.abc import Callable

from selenium.webdriver.common.keys import Keys

from public_reels.cli import POST_LINK_WIDTH, PostLine
from saved_posts.instagram.browser import Browser, StopRun
from saved_posts.unsave import UnsaveLog

POST_URL = "https://www.instagram.com/p/{}/"
BUTTON_READS = 10  # two seconds apart
MAX_SKIPPED_IN_A_ROW = 3
PAGE, WINDOW = "main", '[role="dialog"]'  # where the post's bookmark is looked for

_PAGE_POST = """
const match = location.pathname.match(/\\/(?:p|reel|reels)\\/([A-Za-z0-9_-]+)(?:\\/|$)/);
const icons = (label) => document.querySelectorAll(`SCOPE svg[aria-label="${label}"]`);
"""
_READ_BUTTON = _PAGE_POST + """
return {host: location.hostname, post: match && match[1],
        remove: icons('Remove').length, save: icons('Save').length};
"""
# For a skipped post: what the page had instead. Icon labels only; no captions or comments.
_DESCRIBE_PAGE = _PAGE_POST + """
return {host: location.hostname, path: location.pathname, post: match && match[1],
        scope: !!document.querySelector('SCOPE'), remove: icons('Remove').length, save: icons('Save').length,
        labels: [...new Set([...document.querySelectorAll('SCOPE svg[aria-label]')]
            .map((s) => s.getAttribute('aria-label')))],
        dialogs: document.querySelectorAll('[role="dialog"]').length};
"""
# The checks and the click happen in one script, so the page can't change between them.
_CLICK_REMOVE = _PAGE_POST + """
if (location.hostname !== 'www.instagram.com' || !match || match[1] !== arguments[0]) return false;
if (icons('Remove').length !== 1 || icons('Save').length !== 0) return false;
const button = icons('Remove')[0].closest('button, [role="button"]');
if (!button) return false;
button.click();
return true;
"""
READ_BUTTON, DESCRIBE_PAGE, CLICK_REMOVE = (script.replace("SCOPE", PAGE)
                                            for script in (_READ_BUTTON, _DESCRIBE_PAGE, _CLICK_REMOVE))
WINDOW_BUTTON, DESCRIBE_WINDOW, WINDOW_REMOVE = (script.replace("SCOPE", WINDOW)
                                                 for script in (_READ_BUTTON, _DESCRIBE_PAGE, _CLICK_REMOVE))
SCRIPTS = {PAGE: (READ_BUTTON, DESCRIBE_PAGE, CLICK_REMOVE), WINDOW: (WINDOW_BUTTON, DESCRIBE_WINDOW, WINDOW_REMOVE)}

# The saved grid's first post. Clicking it opens the post window and changes the address to the post's.
OPEN_FIRST = """
const tile = document.querySelector('main a[href*="/p/"]');
if (!tile) return null;
tile.click();
return tile.getAttribute('href');
"""
WINDOW_POST = """
const match = location.pathname.match(/\\/(?:p|reel|reels)\\/([A-Za-z0-9_-]+)(?:\\/|$)/);
return {host: location.hostname, post: match && match[1], window: !!document.querySelector('[role="dialog"]')};
"""


def button_state(browser: Browser, post_id: str, scope: str = PAGE) -> str | None:
    """Return "saved" or "not_saved" only when this post's page or window clearly says so."""
    page = browser.driver.execute_script(SCRIPTS[scope][0])
    if page["host"] != "www.instagram.com" or page["post"] != post_id:
        return None
    return {(1, 0): "saved", (0, 1): "not_saved"}.get((page["remove"], page["save"]))


def wait_for_button(browser: Browser, post_id: str, scope: str = PAGE) -> str | None:
    """Wait up to 20 seconds for the button. A login page, security check or rate limit stops the run."""
    for _ in range(BUTTON_READS):
        browser.pause(2)
        state = button_state(browser, post_id, scope)
        # With the button there, captions and comments aren't searched for rate limit words. Pop-ups still are.
        browser.check_page(dialogs_only=state is not None)
        if state:
            return state
    return None


def unsave_one(
    browser: Browser, post_id: str, qualifies: Callable[[str], bool], log: UnsaveLog, scope: str = PAGE
) -> str:
    """Return "unsaved", "not_saved", "skipped", "kept" or "unconfirmed". At most one click.

    On a page, the post's link is opened first and the page is reloaded after the click. In the window, the post
    must already be showing, and the click is confirmed without a reload, which would close the window.
    """
    read, describe, click_remove = SCRIPTS[scope]
    if scope == PAGE:
        browser.open(POST_URL.format(post_id))
    state = wait_for_button(browser, post_id, scope)
    if state is None:
        PostLine.say("unsave", f"page had {browser.driver.execute_script(describe)}")
    if state != "saved":
        result = state or "skipped"
        log.write(post_id, result)
        return result
    attempted = False

    def click() -> str:
        # Everything is checked again after the wait, immediately before the click.
        nonlocal attempted
        now = button_state(browser, post_id, scope)
        browser.check_page(dialogs_only=now is not None)
        if now != "saved":
            return now or "skipped"
        if not qualifies(post_id):
            return "kept"
        log.write(post_id, "attempt")  # on disk before the click; if this fails, nothing is clicked
        attempted = True
        return "clicked" if browser.driver.execute_script(click_remove, post_id) else "skipped"

    def reload() -> None:
        browser.check_page(dialogs_only=True)  # a "try again later" pop-up after the click
        browser.driver.refresh()

    try:
        outcome = browser.act(click)
        if outcome == "clicked":
            if scope == PAGE:
                browser.act(reload)
            outcome = "unsaved" if wait_for_button(browser, post_id, scope) == "not_saved" else "unconfirmed"
    except BaseException:
        if attempted:
            log.write(post_id, "unconfirmed")
        raise
    if outcome != "kept":
        log.write(post_id, outcome)
    return outcome


def unsaver(
    browser: Browser, qualifies: Callable[[str], bool], log: UnsaveLog, report: Callable[[str, str], None],
    scope: str = PAGE, max_skipped: int = MAX_SKIPPED_IN_A_ROW,
) -> Callable[[str], None]:
    """Unsave one post per call. An unconfirmed unsave moves on; stop when pages keep looking wrong.
    max_skipped 0 never stops."""
    skipped = 0

    def unsave(post_id: str) -> None:
        nonlocal skipped
        result = unsave_one(browser, post_id, qualifies, log, scope)
        report(post_id, result)
        skipped = skipped + 1 if result in ("skipped", "unconfirmed") else 0
        if max_skipped and skipped >= max_skipped:
            raise StopRun(f"{skipped} posts in a row were skipped or unconfirmed. Instagram's page may have changed, "
                          "or it is blocking unsaves.")

    return unsave


def unsave_posts(
    browser: Browser, post_ids: list[str], qualifies: Callable[[str], bool], log: UnsaveLog,
    report: Callable[[str, str], None],
) -> None:
    """Work through every link; skipped or unconfirmed posts never stop the run."""
    unsave = unsaver(browser, qualifies, log, report, max_skipped=0)
    for count, post_id in enumerate(post_ids, 1):
        PostLine.start(count, len(post_ids), POST_URL.format(post_id), link_width=POST_LINK_WIDTH)
        unsave(post_id)


def _window_post(browser: Browser) -> str | None:
    """The ID of the post showing in the post window, or None if no window shows a post."""
    page = browser.driver.execute_script(WINDOW_POST)
    return page["post"] if page["host"] == "www.instagram.com" and page["window"] else None


def _wait_for_other_post(browser: Browser, current: str | None) -> str | None:
    """Wait up to 20 seconds for the window to show a post other than current. None if it doesn't."""
    for _ in range(BUTTON_READS):
        browser.pause(2)
        shown = _window_post(browser)
        browser.check_page(dialogs_only=shown is not None)
        if shown and shown != current:
            return shown
    return None


def open_first(browser: Browser) -> str:
    """On the saved page: click the first post and return its ID once the post window shows it."""
    if not browser.act(lambda: browser.driver.execute_script(OPEN_FIRST)):
        raise StopRun("No post was found on your saved page. Instagram's page may have changed.")
    shown = _wait_for_other_post(browser, None)
    if not shown:
        raise StopRun("The post window didn't open. Instagram's page may have changed.")
    return shown


def next_post(browser: Browser, current: str) -> str | None:
    """Press the right arrow key in the post window. Return the next post's ID, or None at the end of the list."""
    browser.act(lambda: browser.driver.switch_to.active_element.send_keys(Keys.ARROW_RIGHT))
    return _wait_for_other_post(browser, current)
