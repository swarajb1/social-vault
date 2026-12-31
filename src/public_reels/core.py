"""Link reading, URL validation, file naming and the download flow."""

import re
import shutil
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from public_reels import pictures, video
from public_reels.store import Store

SITES = {
    "instagram": (
        {"instagram.com", "www.instagram.com"},
        re.compile(r"/(?:p|reel|reels)/([A-Za-z0-9_-]+)/?"),
        "https://www.instagram.com/p/{}/",
    ),
    "facebook": (
        {"facebook.com", "www.facebook.com", "m.facebook.com"},
        re.compile(r"/reel/([0-9]+)/?"),
        "https://www.facebook.com/reel/{}",
    ),
}


def read_links(path: Path) -> list[tuple[int, str]]:
    """Return (line_number, link) pairs, skipping blank lines and comments."""
    lines = path.read_text(encoding="utf-8-sig").split("\n")
    stripped = ((number, line.strip()) for number, line in enumerate(lines, start=1))
    return [(number, line) for number, line in stripped if line and not line.startswith("#")]


def parse_url(url: str) -> tuple[str, str, str]:
    """Return (platform, post_id, clean_url), or raise ValueError."""
    parts = urlsplit(url.strip())
    for platform, (hosts, path, template) in SITES.items():
        match = path.fullmatch(parts.path)
        if parts.scheme == "https" and parts.netloc.lower() in hosts and match:
            return platform, match[1], template.format(match[1])
    raise ValueError("Unsupported URL: use an Instagram post or reel link, or a Facebook reel link")


def safe_name(name: str | None) -> str:
    text = unicodedata.normalize("NFC", name or "")
    text = "".join(c if c in "._-" or unicodedata.category(c)[0] in "LMN" else "-" for c in text)
    text = re.sub(r"([._-])[._-]+", r"\1", text)
    text = text.encode()[:100].decode(errors="ignore").strip("._-")
    return text or "unknown"


def allows_pictures(link: str) -> bool:
    """Only an Instagram /p/ link may save pictures. Reel links and Facebook must give one video."""
    return parse_url(link)[0] == "instagram" and urlsplit(link.strip()).path.startswith("/p/")


def file_stem(info: dict, post_id: str, sequence: int | None = None) -> str:
    user = safe_name(info.get("channel") or info.get("uploader"))
    ts = info.get("timestamp")
    when = None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%d-%H%M%SZ")
    number = None if sequence is None else f"{sequence:02d}"
    return "__".join(part for part in (user, when, post_id, number) if part)


def _upload_date(info: dict) -> str | None:
    """yt-dlp fills upload_date for single items but not for a carousel as a whole."""
    ts = info.get("timestamp")
    from_timestamp = None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%d")
    return info.get("upload_date") or from_timestamp


def saved_record(link: str, store: Store, redo_empty: bool = False) -> dict | None:
    """Return the post's record if every file is present.

    With redo_empty, for saved posts, only a zero byte file counts as missing: an absent one was moved away on purpose.
    """
    platform, post_id, _ = parse_url(link)
    record = store.get(platform, post_id)
    if record is None:
        return None
    paths = [Path(name) for name in record["files"]]
    if redo_empty:
        return None if any(path.is_file() and path.stat().st_size == 0 for path in paths) else record
    return record if all(path.is_file() for path in paths) else None


def save_post(link: str, store: Store, redo_empty: bool = False, cookies: tuple | list = ()) -> tuple[dict, bool]:
    """Return (record, downloaded). downloaded is False when every file of the post is already saved."""
    platform, post_id, clean_url = parse_url(link)
    record = saved_record(link, store, redo_empty)
    if record:
        return record, False

    work = store.new_work_dir()
    keep_work = False
    try:
        post = video.download(clean_url, work, allows_pictures(link), cookies=cookies)
        outputs = []
        duration = None
        # Every item is prepared before anything is saved, so a post is saved completely or not at all.
        for position, item in enumerate(post.items, start=1):
            stem = file_stem(post.info, post_id, position if post.numbered else None)
            label = f"Item {position} of {len(post.items)}: " if post.numbered else ""
            try:
                if item.path is None:
                    for url in (item.picture_url, *item.other_urls):
                        try:
                            path = pictures.fetch(url, work / f"picture_{position}", item.size)
                            break
                        except video.ReelError as error:
                            rejected = error
                    else:
                        raise rejected
                    outputs.append((path, f"{stem}{path.suffix}"))
                    continue
                path = item.path
                codec, seconds = video.probe(path)
                if codec == "vp9":
                    try:
                        path = video.convert_to_h264(path, work / f"h264_{position}.mp4")
                    except video.ReelError as error:
                        keep_work = True
                        kept = f"The original download is kept at {item.path.resolve()}"
                        raise video.ReelError(f"{error}\n{kept}") from error
            except video.ReelError as error:
                raise video.ReelError(f"{label}{error}") from error
            outputs.append((path, f"{stem}.mp4"))
            duration = None if post.numbered else seconds
        record = {
            "platform": platform,
            "post_id": post_id,
            "source_url": link,
            "account": post.info.get("channel") or post.info.get("uploader"),
            "caption": post.info.get("description") or "",
            "upload_date": _upload_date(post.info),
            "duration": duration,
            "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        return store.save(outputs, record, post.numbered), True
    finally:
        if not keep_work:
            shutil.rmtree(work, ignore_errors=True)
