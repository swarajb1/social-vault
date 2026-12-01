"""Offline checks. Run from public-reels/: poetry run python tests/test_core.py"""

import csv
import tempfile
from pathlib import Path

from public_reels.core import file_stem, parse_url, read_links, safe_name
from public_reels.store import SessionCsv, csv_safe
from public_reels.video import without_cookie_advice


def check_parse_url() -> None:
    instagram = ("instagram", "DgXsWEvvl3N", "https://www.instagram.com/p/DgXsWEvvl3N/")
    for kind in ("p", "reel", "reels"):
        assert parse_url(f"https://www.instagram.com/{kind}/DgXsWEvvl3N/?igsh=abc") == instagram
    assert parse_url("  https://INSTAGRAM.com/p/DgXsWEvvl3N ") == instagram
    facebook = ("facebook", "2003613543827094", "https://www.facebook.com/reel/2003613543827094")
    for host in ("facebook.com", "www.facebook.com", "m.facebook.com"):
        assert parse_url(f"https://{host}/reel/2003613543827094/") == facebook

    rejected = [
        "http://www.instagram.com/p/abc/",
        "https://instagram.com.evil.example/p/abc/",
        "https://evilinstagram.com/p/abc/",
        "https://www.instagram.com@evil.example/p/abc/",
        "https://user@www.instagram.com/p/abc/",
        "https://www.instagram.com:443/p/abc/",
        "https://www.instagram.com/someone/reel/abc/",
        "https://www.instagram.com/stories/someone/123/",
        "https://www.instagram.com/p/abc/extra",
        "https://www.facebook.com/share/r/abc/",
        "https://fb.watch/abc/",
        "https://www.facebook.com/reel/abc",
        "https://www.linkedin.com/posts/abc",
        "file:///etc/passwd",
        "not a link",
        "",
    ]
    for url in rejected:
        try:
            parse_url(url)
        except ValueError:
            continue
        raise AssertionError(f"accepted: {url!r}")


def check_names() -> None:
    cases = {
        "Business Thinking": "Business-Thinking",
        "john__doe_": "john_doe",
        "Café & Co. | Official": "Café-Co.Official",
        "बिज़नेस सोच": "बिज़नेस-सोच",
        "../../etc/passwd": "etc-passwd",
        "🔥🔥": "unknown",
        None: "unknown",
    }
    for given, expected in cases.items():
        assert safe_name(given) == expected, (given, safe_name(given))
    assert len(safe_name("é" * 500).encode()) <= 100

    instagram = {"channel": "khushimpatell", "uploader": "Khushi", "timestamp": 1796051402}
    assert file_stem(instagram, "DgXsWEvvl3N") == "khushimpatell__20261130-151002Z__DgXsWEvvl3N"
    facebook = {"channel": None, "uploader": "Business Thinking", "timestamp": 1790031699}
    assert file_stem(facebook, "2003613543827094") == "Business-Thinking__20260921-230139Z__2003613543827094"
    assert file_stem({"uploader": "sample_user"}, "AbC123xyz") == "sample_user__AbC123xyz"


def check_links(folder: Path) -> None:
    path = folder / "links.txt"
    path.write_bytes("﻿# comment\r\n\r\n  https://a.example/1  \r\n   # another\r\nsecond\r\n".encode())
    assert read_links(path) == [(3, "https://a.example/1"), (5, "second")]


def check_session_csv(folder: Path) -> None:
    for start in ("=", "+", "-", "@", "\t", "\r"):
        assert csv_safe(f"{start}x") == f"'{start}x"
    assert csv_safe("plain = text") == "plain = text"
    assert csv_safe("") == ""

    session = SessionCsv(folder / "sessions")
    assert not session.path.exists()
    caption = 'line one\n\n"quoted", 🤍'
    first = {"file_path": "downloads/instagram/a.mp4", "caption": caption}
    session.add(first)
    session.add(first)
    session.add({"file_path": "downloads/facebook/b.mp4", "caption": "=1+1"})
    assert session.path.read_bytes().count(b"\xef\xbb\xbf") == 1
    with session.path.open(newline="", encoding="utf-8-sig") as file:
        rows = list(csv.reader(file))
    assert rows == [["file_name", "description"], ["a.mp4", caption], ["b.mp4", "'=1+1"]]


def check_error_messages() -> None:
    reason = "ERROR: [facebook] 1: No video found. Check if this post is accessible without being logged-in."
    advice = " If it is not, then use --cookies-from-browser or --cookies for the authentication. See https://x"
    assert without_cookie_advice(reason + advice) == reason
    assert without_cookie_advice("Use --cookies for the authentication.") == "yt-dlp could not access this reel."
    assert without_cookie_advice("ERROR: network is unreachable") == "ERROR: network is unreachable"


if __name__ == "__main__":
    check_error_messages()
    check_parse_url()
    check_names()
    with tempfile.TemporaryDirectory() as temporary:
        check_links(Path(temporary))
        check_session_csv(Path(temporary))
    print("all checks passed")
