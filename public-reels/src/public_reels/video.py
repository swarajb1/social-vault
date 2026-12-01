"""yt-dlp download, ffprobe inspection and ffmpeg conversion."""

import json
import subprocess
import sys
from pathlib import Path

import yt_dlp

PUBLIC_ONLY = "Only public reels that open without login are supported."
EXTRACTORS = ["instagram", "facebook", "facebook:reel"]


class ReelError(Exception):
    """A failure with a message that can be shown to the user."""


class _Logger:
    """Show yt-dlp warnings only. Errors reach the caller as exceptions."""

    def debug(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        print(f"yt-dlp warning: {message}", file=sys.stderr)

    def error(self, message: str) -> None:
        pass


def without_cookie_advice(message: str) -> str:
    """Cut yt-dlp's message before the sentence suggesting cookies, which this mode doesn't support."""
    head, found, _ = message.partition("--cookies")
    if not found:
        return message
    reason, separator, _ = head.rpartition(". ")
    return f"{reason}." if separator else "yt-dlp could not access this reel."


def download(url: str, work: Path) -> tuple[Path, dict]:
    """Download one video into work, without cookies or login."""
    options = {
        "allowed_extractors": EXTRACTORS,
        "outtmpl": {"default": "source.%(ext)s"},
        "paths": {"home": str(work)},
        "merge_output_format": "mp4",
        "quiet": True,
        "noprogress": True,
        "logger": _Logger(),
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
            if info.get("_type") in ("playlist", "multi_video"):
                raise ReelError("Unsupported: this link is a multi-item post, not a single reel.")
            info = ydl.process_ie_result(info, download=True)
        path = Path(info["requested_downloads"][0]["filepath"])
    except ReelError:
        raise
    except Exception as error:  # third-party boundary: one bad link must not stop the run
        raise ReelError(f"{without_cookie_advice(str(error))}\n{PUBLIC_ONLY}") from error
    if path.suffix != ".mp4":
        raise ReelError(f"Unsupported: the download is a {path.suffix or 'unknown'} file, not an MP4 video.")
    return path, info


def _run(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True, errors="replace")
    if result.returncode != 0:
        raise ReelError(f"{command[0]} failed: {result.stderr.strip()}")
    return result.stdout


def probe(path: Path) -> tuple[str, float | None]:
    """Return (video codec, duration in seconds)."""
    command = ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name:format=duration"]
    data = json.loads(_run([*command, "-of", "json", str(path)]))
    codecs = [stream.get("codec_name") for stream in data.get("streams", []) if stream.get("codec_type") == "video"]
    if not codecs:
        raise ReelError("Unsupported: the download has no video stream.")
    duration = data.get("format", {}).get("duration")
    return codecs[0], None if duration is None else float(duration)


def convert_to_h264(source: Path, target: Path) -> Path:
    command = ["ffmpeg", "-v", "error", "-n", "-i", str(source), "-c:v", "libx264", "-crf", "18"]
    _run([*command, "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(target)])
    return target
