"""Link reading, URL validation, file naming and the download flow."""

import re
import shutil
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from public_reels import video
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
    raise ValueError("Unsupported URL: use an Instagram or Facebook reel link")


def safe_name(name: str | None) -> str:
    text = unicodedata.normalize("NFC", name or "")
    text = "".join(c if c in "._-" or unicodedata.category(c)[0] in "LMN" else "-" for c in text)
    text = re.sub(r"([._-])[._-]+", r"\1", text)
    text = text.encode()[:100].decode(errors="ignore").strip("._-")
    return text or "unknown"


def file_stem(info: dict, post_id: str) -> str:
    user = safe_name(info.get("channel") or info.get("uploader"))
    ts = info.get("timestamp")
    when = None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%d-%H%M%SZ")
    return "__".join(part for part in (user, when, post_id) if part)


def save_reel(link: str, store: Store) -> tuple[dict, bool]:
    """Return (record, downloaded). downloaded is False when the reel was already saved."""
    platform, post_id, clean_url = parse_url(link)
    record = store.get(platform, post_id)
    if record and Path(record["file_path"]).is_file():
        return record, False

    work = store.new_work_dir()
    keep_work = False
    try:
        path, info = video.download(clean_url, work)
        codec, duration = video.probe(path)
        if codec == "vp9":
            try:
                path = video.convert_to_h264(path, work / "h264.mp4")
            except video.ReelError as error:
                keep_work = True
                raise video.ReelError(f"{error}\nThe original download is kept at {path.resolve()}") from error
        record = {
            "platform": platform,
            "post_id": post_id,
            "source_url": link,
            "account": info.get("channel") or info.get("uploader"),
            "caption": info.get("description") or "",
            "upload_date": info.get("upload_date"),
            "duration": duration,
            "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        return store.save(path, file_stem(info, post_id), record), True
    finally:
        if not keep_work:
            shutil.rmtree(work, ignore_errors=True)
