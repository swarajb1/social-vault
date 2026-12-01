"""Fetch and verify one picture. Image addresses carry access tokens, so they are never printed."""

import http.client
import json
import subprocess
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from public_reels.video import ReelError, run_tool

HOSTS = (".cdninstagram.com", ".fbcdn.net")
MAX_BYTES = 30_000_000


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs) -> None:
        return None  # urllib then raises HTTPError instead of following


_OPENER = urllib.request.build_opener(_NoRedirect)


def check_url(url: str) -> None:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or parts.netloc.lower() != host or not host.endswith(HOSTS):
        raise ReelError("Picture rejected: unexpected image address.")


def verify(path: Path, size: tuple[int, int]) -> None:
    """Require a fully decodable JPEG at the post's original size, so crops and thumbnails fail.

    An Ultra HDR JPEG also holds a smaller gain map image after the picture. It is allowed and kept in the file.
    """
    command = ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height", "-of", "json"]
    streams = json.loads(run_tool([*command, str(path)])).get("streams", [])
    found = [(s.get("codec_name"), s.get("width"), s.get("height")) for s in streams]
    main, *extra = found or [None]
    smaller = all(kind == "mjpeg" and (width or 0) < size[0] and (height or 0) < size[1] for kind, width, height in extra)
    if main != ("mjpeg", *size) or not smaller:
        raise ReelError(f"Picture rejected: expected a {size[0]}x{size[1]} JPEG, got {found}.")
    decode = ["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"]
    result = subprocess.run(decode, capture_output=True, text=True, errors="replace")
    if result.returncode != 0 or result.stderr:
        raise ReelError("Picture rejected: it does not decode cleanly.")


def fetch(url: str, target: Path, size: tuple[int, int], open_url=_OPENER.open) -> Path:
    check_url(url)
    try:
        with open_url(url, timeout=60) as response:
            content_type = response.headers.get("Content-Type")
            body = response.read(MAX_BYTES + 1)
    except (OSError, http.client.HTTPException, ValueError) as error:
        # The error text can contain the address, so report only its type and status code.
        status = getattr(error, "code", "")
        raise ReelError(f"Picture download failed: {type(error).__name__} {status}".rstrip()) from error
    if len(body) > MAX_BYTES:
        raise ReelError("Picture rejected: larger than 30 MB.")
    if content_type != "image/jpeg" or not body.startswith(b"\xff\xd8\xff"):
        raise ReelError("Unsupported: only JPEG pictures can be saved.")
    target.write_bytes(body)
    verify(target, size)
    return target
