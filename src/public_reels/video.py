"""yt-dlp extraction and download, ffprobe inspection and ffmpeg conversion."""

import json
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from http.cookiejar import Cookie
from pathlib import Path

import yt_dlp

PUBLIC_ONLY = "Only public posts that open without login are supported."
SESSION_COOKIE = "sessionid"
EXTRACTORS = ["instagram", "facebook", "facebook:reel"]
PICTURE_TYPE, VIDEO_TYPE = 1, 2  # Instagram media_type values
PICTURE_WARNINGS = ("No video formats found", "Requested format is not available", "There is no video in this post")


class ReelError(Exception):
    """A failure with a message that can be shown to the user."""


class SessionLost(Exception):
    """yt-dlp dropped the login cookie. It would carry on without a login, so the run must stop."""


@dataclass
class Item:
    """A downloaded video (path), or a picture still to be fetched (picture_url and its original size)."""

    path: Path | None = None
    picture_url: str | None = None
    size: tuple[int, int] | None = None
    other_urls: tuple[str, ...] = ()  # tried in order if picture_url isn't the full picture


@dataclass
class Post:
    info: dict
    items: list[Item]
    numbered: bool  # a carousel, whose file names carry the item's position


class _Logger:
    """Show yt-dlp warnings only. Errors reach the caller as exceptions."""

    def __init__(self, hidden: tuple[str, ...] = ()) -> None:
        self.hidden = hidden

    def debug(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        if any(text in message for text in self.hidden):
            return
        print(f"yt-dlp warning: {message}", file=sys.stderr)

    def error(self, message: str) -> None:
        pass


def without_cookie_advice(message: str) -> str:
    """Cut yt-dlp's message before the sentence suggesting cookies, which this mode doesn't support."""
    head, found, _ = message.partition("--cookies")
    if not found:
        return message
    reason, separator, _ = head.rpartition(". ")
    return f"{reason}." if separator else "yt-dlp could not access this post."


def classify(item: dict, media: tuple | None, hint: str = f"\n{PUBLIC_ONLY}") -> str:
    """Return "picture" or "video". Fail unless Instagram's own media type agrees with what yt-dlp found.

    Without this, a video whose data went missing would look like a picture and only its cover would be saved.
    """
    has_video = any(f.get("vcodec") != "none" for f in item.get("formats") or [])
    if media is None:
        raise ReelError("Cannot confirm whether this is a picture or a video. yt-dlp may have changed.")
    if media[0] == PICTURE_TYPE and not has_video:
        return "picture"
    if media[0] == VIDEO_TYPE and has_video:
        return "video"
    if media[0] == VIDEO_TYPE:
        raise ReelError(f"A video could not be retrieved, so nothing was saved.{hint}")
    raise ReelError(f"Unsupported or unexpected Instagram media type: {media[0]!r}")


def _watch_media_types(ydl: yt_dlp.YoutubeDL) -> dict:
    """Record {item id: (media_type, width, height)}, which yt-dlp otherwise drops.

    ponytail: wraps a private yt-dlp method on this one instance. An update can break it; classify() then fails
    closed. Replace this if yt-dlp starts returning the media type itself.
    """
    extractor = ydl.get_info_extractor("Instagram")
    original = getattr(extractor, "_extract_product_media", None)
    if original is None:
        raise ReelError("Pictures cannot be checked with this yt-dlp. Nothing was saved.")
    seen = {}

    def watch(media, *args, **kwargs):
        result = original(media, *args, **kwargs)
        if result.get("id"):
            seen[result["id"]] = (media.get("media_type"), media.get("original_width"), media.get("original_height"))
        return result

    extractor._extract_product_media = watch
    return seen


def _download_video(ydl: yt_dlp.YoutubeDL, info: dict) -> Item:
    done = ydl.process_ie_result(info, download=True)
    path = Path(done["requested_downloads"][0]["filepath"])
    if path.suffix != ".mp4":
        raise ReelError(f"Unsupported: the download is a {path.suffix or 'unknown'} file, not an MP4 video.")
    return Item(path=path)


def _picture(info: dict, media: tuple) -> Item:
    thumbnails = info.get("thumbnails") or []
    width, height = media[1], media[2]
    if not thumbnails or not width or not height:
        raise ReelError("The picture's address or original size is missing. Nothing was saved.")
    # The last link was the full picture in testing; for some WebP posts it is a 750px copy and the first is full size.
    # pictures.verify() rejects any that isn't the original size.
    # ponytail: only the last and the first are tried. Try every link if another post needs it.
    first, last = thumbnails[0]["url"], thumbnails[-1]["url"]
    return Item(picture_url=last, size=(width, height), other_urls=(first,) if first != last else ())


def download(url: str, work: Path, allow_pictures: bool = False, cookies: Sequence[Cookie] = ()) -> Post:
    """Extract one post. Videos are downloaded into work; pictures are only listed.

    Without cookies, which is all public mode ever does, there is no login. Cookies stay in memory.
    """
    hint = "" if cookies else f"\n{PUBLIC_ONLY}"
    options = {
        "allowed_extractors": EXTRACTORS,
        "outtmpl": {"default": "source_%(id)s.%(ext)s"},
        "paths": {"home": str(work)},
        "merge_output_format": "mp4",
        "quiet": True,
        "noprogress": True,
        "ignore_no_formats_error": allow_pictures,
        # classify() checks every item, which replaces these two warnings when pictures are allowed.
        "logger": _Logger(PICTURE_WARNINGS if allow_pictures else ()),
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            for cookie in cookies:
                ydl.cookiejar.set_cookie(cookie)
            media_types = _watch_media_types(ydl) if allow_pictures else {}
            try:
                info = ydl.extract_info(url, download=False)
            finally:  # yt-dlp removes a rejected session and retries logged out, which may succeed or fail
                if cookies and not any(cookie.name == SESSION_COOKIE for cookie in ydl.cookiejar):
                    raise SessionLost
            numbered = info.get("_type") in ("playlist", "multi_video")
            if not allow_pictures:
                if numbered:
                    raise ReelError("Unsupported: this link is a multi-item post, not a single reel.")
                return Post(info, [_download_video(ydl, info)], numbered=False)
            entries = list(info.get("entries") or []) if numbered else [info]
            if not entries:
                raise ReelError(f"No pictures or videos were found.{hint}")
            # Check every item before downloading any of them.
            checked = [(entry, media_types.get(entry.get("id"))) for entry in entries]
            kinds = [classify(entry, media, hint) for entry, media in checked]
            items = [
                _picture(entry, media) if kind == "picture" else _download_video(ydl, entry)
                for kind, (entry, media) in zip(kinds, checked)
            ]
            return Post(info, items, numbered)
    except (ReelError, SessionLost):
        raise
    except Exception as error:  # third-party boundary: one bad link must not stop the run
        raise ReelError(f"{without_cookie_advice(str(error))}{hint}") from error


def run_tool(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True, errors="replace")
    if result.returncode != 0:
        raise ReelError(f"{command[0]} failed: {result.stderr.strip()}")
    return result.stdout


def probe(path: Path) -> tuple[str, float | None]:
    """Return (video codec, duration in seconds)."""
    command = ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name:format=duration"]
    data = json.loads(run_tool([*command, "-of", "json", str(path)]))
    codecs = [stream.get("codec_name") for stream in data.get("streams", []) if stream.get("codec_type") == "video"]
    if not codecs:
        raise ReelError("Unsupported: the download has no video stream.")
    duration = data.get("format", {}).get("duration")
    return codecs[0], None if duration is None else float(duration)


def convert_to_h264(source: Path, target: Path) -> Path:
    command = ["ffmpeg", "-v", "error", "-n", "-i", str(source), "-c:v", "libx264", "-crf", "18"]
    run_tool([*command, "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(target)])
    return target
