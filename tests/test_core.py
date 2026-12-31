"""Offline checks. Run from the project root: make test"""

import base64
import contextlib
import csv
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from public_reels import cli, pictures, video
from public_reels.core import allows_pictures, file_stem, parse_url, read_links, safe_name, save_post, saved_record
from public_reels.marks import Marks
from public_reels.store import SessionCsv, Store, csv_safe
from public_reels.video import Item, Post, ReelError, classify, without_cookie_advice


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
    first = {"files": ["downloads/instagram/a.mp4"], "caption": caption}
    session.add(first)
    session.add(first)
    session.add({"files": ["downloads/instagram/b.jpg", "downloads/instagram/c.mp4"], "caption": "=1+1"})
    assert session.path.read_bytes().count(b"\xef\xbb\xbf") == 1
    with session.path.open(newline="", encoding="utf-8-sig") as file:
        rows = list(csv.reader(file))
    assert rows == [["file_name", "description"], ["a.mp4", caption], ["b.jpg", "'=1+1"], ["c.mp4", "'=1+1"]]


def check_error_messages() -> None:
    reason = "ERROR: [facebook] 1: No video found. Check if this post is accessible without being logged-in."
    advice = " If it is not, then use --cookies-from-browser or --cookies for the authentication. See https://x"
    assert without_cookie_advice(reason + advice) == reason
    assert without_cookie_advice("Use --cookies for the authentication.") == "yt-dlp could not access this post."
    assert without_cookie_advice("ERROR: network is unreachable") == "ERROR: network is unreachable"


def fails(action, expected: str = "") -> None:
    try:
        action()
    except ReelError as error:
        assert expected in str(error), str(error)
        return
    raise AssertionError("expected a ReelError")


def check_picture_rules() -> None:
    assert allows_pictures("https://www.instagram.com/p/abc/?img_index=3")
    for link in ("https://www.instagram.com/reel/abc/", "https://www.instagram.com/reels/abc/",
                 "https://www.facebook.com/reel/123"):
        assert not allows_pictures(link)

    info = {"channel": "philosophaire_", "timestamp": 1796043032}
    assert file_stem(info, "DgXcddWEbIk", 1) == "philosophaire__20261130-125032Z__DgXcddWEbIk__01"
    assert file_stem({"channel": "a"}, "id", 13) == "a__id__13"

    with_video, without = {"formats": [{"vcodec": "vp9"}]}, {"formats": []}
    assert classify(without, (1, 10, 10)) == "picture"
    assert classify(with_video, (2, 10, 10)) == "video"
    fails(lambda: classify(without, (2, 10, 10)), "video could not be retrieved")
    fails(lambda: classify(with_video, (1, 10, 10)))
    fails(lambda: classify(without, None), "Cannot confirm")
    for unknown in (None, 8, 99):
        fails(lambda: classify(without, (unknown, 10, 10)))


class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes, content_type: str = "image/jpeg") -> None:
        super().__init__(body)
        self.headers = {"Content-Type": content_type}


def check_picture_fetch(folder: Path) -> None:
    address = "https://scontent.cdninstagram.com/a.jpg?token=SECRET"
    for bad in ("http://scontent.cdninstagram.com/a.jpg", "https://evil.example/a.jpg",
                "https://cdninstagram.com.evil.example/a.jpg", "https://evilcdninstagram.com/a.jpg",
                "https://u@x.fbcdn.net/a.jpg", "https://x.fbcdn.net:444/a.jpg", "file:///etc/passwd"):
        fails(lambda: pictures.check_url(bad))
    pictures.check_url("https://x.fbcdn.net/a.jpg")

    source = folder / "made.jpg"
    make = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=64x80", "-frames:v", "1", str(source)]
    subprocess.run(make, check=True)
    jpeg = source.read_bytes()

    def fetch(body: bytes, size=(64, 80), content_type="image/jpeg"):
        return pictures.fetch(address, folder / "out.jpg", size, lambda url, timeout: FakeResponse(body, content_type))

    assert fetch(jpeg).read_bytes() == jpeg
    fails(lambda: fetch(jpeg, size=(64, 64)), "expected a 64x64")
    fails(lambda: fetch(jpeg, content_type="image/png"), "only JPEG or WebP")
    fails(lambda: fetch(b"<html>"), "only JPEG or WebP")

    # WebP is saved as sent, with its own extension. The content type and the data must agree.
    webp = base64.b64decode("UklGRhoAAABXRUJQVlA4TA0AAAAvAAAAEAcQERGIiP4HAA==")  # 1x1, lossless
    saved = fetch(webp, size=(1, 1), content_type="image/webp")
    assert saved.suffix == ".webp" and saved.read_bytes() == webp
    fails(lambda: fetch(webp, size=(1, 1)), "only JPEG or WebP")
    fails(lambda: fetch(jpeg, content_type="image/webp"), "only JPEG or WebP")
    fails(lambda: fetch(webp, size=(2, 2), content_type="image/webp"), "expected a 2x2 WebP")
    fails(lambda: fetch(jpeg[: len(jpeg) // 2]))
    fails(lambda: fetch(b"\xff\xd8\xff" + b"0" * pictures.MAX_BYTES), "30 MB")

    # An Ultra HDR JPEG's smaller gain map is allowed after the picture; a larger or other extra image is not.
    real_tool = pictures.run_tool

    def probe_as(*extra):
        streams = [{"codec_name": "mjpeg", "width": 64, "height": 80}]
        streams += [{"codec_name": kind, "width": w, "height": h} for kind, w, h in extra]
        pictures.run_tool = lambda command: json.dumps({"streams": streams})

    try:
        probe_as(("mjpeg", 32, 40))
        assert fetch(jpeg).read_bytes() == jpeg
        for extra in (("mjpeg", 64, 80), ("mjpeg", 128, 40), ("png", 32, 40)):
            probe_as(extra)
            fails(lambda: fetch(jpeg), "expected a 64x80")
    finally:
        pictures.run_tool = real_tool

    def broken(url, timeout):
        raise OSError(f"cannot open {url}")

    try:
        pictures.fetch(address, folder / "out.jpg", (64, 80), broken)
    except ReelError as error:
        assert "SECRET" not in str(error)
    else:
        raise AssertionError("network error was not reported")
    # A redirect handler that returns None makes urllib raise instead of following.
    assert pictures._NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.example") is None


def check_save_flow(folder: Path) -> None:
    """The real flow and storage, with extraction and fetching replaced."""
    originals = video.download, video.probe, pictures.fetch
    state = {"kinds": ["picture"], "numbered": False, "fail_at": (), "text": "one", "calls": []}

    def fake_download(url, work, allow_pictures=False, **_login):
        state["calls"].append(allow_pictures)
        items = []
        for position, kind in enumerate(state["kinds"], start=1):
            if kind == "video":
                path = work / f"source_{position}.mp4"
                path.write_text(state["text"])
                items.append(Item(path=path))
            else:
                items.append(Item(picture_url=str(position), size=(1, 1), other_urls=(f"{position}b",)))
        return Post({"channel": "who", "timestamp": 0, "description": "cap"}, items, state["numbered"])

    def fake_fetch(url, target, size):
        if url in state["fail_at"]:
            raise ReelError("simulated")
        target = target.with_suffix(".webp" if url == "3" else ".jpg")  # like the real one: the type's extension
        target.write_text(state["text"])
        return target

    video.download, video.probe, pictures.fetch = fake_download, lambda path: ("h264", 2.0), fake_fetch
    try:
        store = Store(folder / "downloads")
        single, downloaded = save_post("https://www.instagram.com/p/one/", store)
        assert downloaded and [Path(f).name for f in single["files"]] == ["who__19700101-000000Z__one.jpg"]
        assert single["upload_date"] == "19700101" and single["duration"] is None

        link = "https://www.instagram.com/p/many/"
        state.update(kinds=["picture", "video", "picture"], numbered=True, fail_at=("3", "3b"))
        fails(lambda: save_post(link, store), "Item 3 of 3: simulated")
        assert store.get("instagram", "many") is None and not list((folder / "downloads").rglob("*many*"))

        state.update(fail_at=("1",))  # the first address is rejected; the other one is used
        many, _ = save_post(link, store)
        assert len(many["files"]) == 3
        Path(many["files"][0]).unlink()  # downloaded again below

        state.update(fail_at=())
        many, _ = save_post(link, store)
        names = [Path(f).name.split("__", 2)[2] for f in many["files"]]
        assert names == ["many__01.jpg", "many__02.mp4", "many__03.webp"] and many["duration"] is None
        assert store.get("instagram", "many")["files"] == many["files"]
        assert save_post(link, store)[1] is False

        # One file missing: the whole post is downloaded again. A failed database write restores the old files.
        Path(many["files"][1]).unlink()
        state["text"] = "two"
        real_write = store._write

        def failing_write(record, numbered):
            raise sqlite3.OperationalError("simulated")

        store._write = failing_write
        try:
            save_post(link, store)
        except sqlite3.OperationalError:
            pass
        else:
            raise AssertionError("database failure was not reported")
        assert [Path(f).read_text() for f in (many["files"][0], many["files"][2])] == ["one", "one"]
        assert not Path(many["files"][1]).exists()
        store._write = real_write
        assert save_post(link, store)[1] is True
        assert [Path(f).read_text() for f in many["files"]] == ["two"] * 3
        assert not list((folder / "downloads" / ".work").iterdir())

        # A record saved before this change has no post_files rows.
        with sqlite3.connect(store.database) as connection:
            assert connection.execute("SELECT count(*) FROM post_files WHERE post_id = 'one'").fetchone()[0] == 0
        assert save_post("https://www.instagram.com/p/one/", store)[1] is False

        state.update(kinds=["video"], numbered=False, calls=[])
        reel, _ = save_post("https://www.instagram.com/reel/clip/", store)
        assert state["calls"] == [False] and reel["duration"] == 2.0
    finally:
        video.download, video.probe, pictures.fetch = originals


def check_marks(folder: Path) -> None:
    path = folder / "marks" / "status.csv"
    marks = Marks(path)
    assert marks.get("a") is None and not path.exists()
    marks.mark("a", "https://www.instagram.com/p/a/", "failed", "=cmd\nsecond line")
    marks.mark("-b", "https://www.instagram.com/p/-b/", "available")
    marks.mark("a", "https://www.instagram.com/p/a/", "available")
    again = Marks(path)
    assert list(again.rows) == ["a", "-b"] and again.get("a")["status"] == "available"
    marks.mark("c", "x", "failed", "=cmd\nsecond line")
    assert Marks(path).get("c")["reason"] == "'=cmd second line"
    assert sorted(p.name for p in path.parent.iterdir()) == [".status.csv.lock", "status.csv"]

    # A file the app doesn't understand is refused and left alone.
    # A file from before the unsave columns is accepted and gains them at the next write.
    path.write_text("post_id,link,status,reason,checked_at\nold,u,available,,t\n")
    older = Marks(path)
    assert older.get("old")["unsave"] == ""
    assert older.set_unsaves([("old", "unsaved", "T1"), ("new", "not_saved", "T2")]) == 2
    assert older.set_unsaves([("old", "unsaved", "T1")]) == 0  # nothing to rewrite
    assert path.read_text(encoding="utf-8-sig").startswith("post_id,link,status,reason,checked_at,unsave,unsave_at")
    reread = Marks(path)
    assert (reread.get("old")["checked_at"], reread.get("old")["unsave"], reread.get("old")["unsave_at"]) == (
        "t", "unsaved", "T1")
    assert reread.get("new")["status"] == "available" and reread.get("new")["link"].endswith("/p/new/")
    # A later download mark keeps them.
    reread.mark("old", "https://www.instagram.com/p/old/", "available")
    assert Marks(path).get("old")["unsave"] == "unsaved" and Marks(path).get("old")["unsave_at"] == "T1"
    # A download and an unsave run with their own copies: each change starts from the file, so nothing is lost.
    download, unsave = Marks(path), Marks(path)
    download.mark("x", "https://www.instagram.com/p/x/", "failed", "r")
    unsave.set_unsaves([("old", "not_saved", "T3")])
    download.mark("z", "https://www.instagram.com/p/z/", "available")
    final = Marks(path)
    assert final.get("x")["status"] == "failed" and final.get("z")["status"] == "available"
    assert final.get("old")["unsave"] == "not_saved" and final.get("new")["unsave"] == "not_saved"

    good_header = "post_id,link,status,reason,checked_at\n"
    new_header = "post_id,link,status,reason,checked_at,unsave,unsave_at\n"
    path.write_text(new_header + "a,b,available,,,maybe,\n")
    try:
        Marks(path)
    except ValueError:
        pass
    else:
        raise AssertionError("accepted an unknown unsave value")
    for bad in ("something,else\n1,2\n", good_header + "a,b,maybe,,\n", good_header + "a,b\n",
                good_header + 'a,b,failed,"unclosed,\n', ""):
        path.write_text(bad)
        try:
            Marks(path)
        except ValueError:
            assert path.read_text() == bad
            continue
        raise AssertionError(f"accepted: {bad!r}")


def check_saved_run(folder: Path) -> None:
    """The saved links run with a fake downloader and timer. History and files are real."""
    originals = cli.DOWNLOADS, cli.save_post, cli.time.sleep, cli.shutil.which
    store = Store(folder / "saved-run")
    links, status = folder / "saved.txt", folder / "saved-status.csv"
    tried: list[str] = []
    waits: list[float] = []
    broken: dict[str, str] = {}

    def fake_save(link, store, redo_empty=False):
        record = saved_record(link, store, redo_empty)
        if record:
            return record, False
        post_id = parse_url(link)[1]
        tried.append(post_id)
        if post_id in broken:
            raise ReelError(broken[post_id])
        source = store.new_work_dir() / "x"
        source.write_text("data")
        record = {"platform": "instagram", "post_id": post_id, "source_url": link, "account": "a", "caption": "c",
                  "upload_date": None, "duration": None, "downloaded_at": "t"}
        return store.save([(source, f"{post_id}.jpg")], record, False), True

    def write_links(ids):
        links.write_text("".join(f"https://www.instagram.com/p/{i}/\n" for i in ids))

    def run(limit=10, retry=False) -> tuple[int, str]:
        tried.clear()
        waits.clear()
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = cli.download_saved(links, status, limit, retry)
        assert all(wait == 5 for wait in waits) and len(waits) == max(len(tried) - 1, 0)
        return code, output.getvalue()

    def statuses() -> dict:
        return {key: row["status"] for key, row in Marks(status).rows.items()}

    def completed() -> list:
        with (folder / "completed.csv").open(newline="", encoding="utf-8-sig") as file:
            return [(row["post_id"], row["method"], bool(row["downloaded_at"])) for row in csv.DictReader(file)]

    cli.DOWNLOADS, cli.save_post, cli.time.sleep = store.root, fake_save, waits.append
    cli.shutil.which = lambda tool: tool
    try:
        write_links(["a", "b", "c", "d"])
        fb = "https://www.facebook.com/reel/1\n"
        links.write_text("# mine\n\n" + links.read_text() + "https://www.instagram.com/reel/a/\n" + fb)
        broken["b"] = "restricted"
        code, text = run(limit=2)
        assert code == 1 and tried == ["a", "b"] and statuses() == {"a": "available", "b": "failed"}
        assert "2 not tried yet" in text and "invalid lines 1" in text
        # Marked links, with every line of the same post, move to the status file. Other lines stay as they were.
        assert links.read_text() == "# mine\n\nhttps://www.instagram.com/p/c/\nhttps://www.instagram.com/p/d/\n" + fb
        assert completed() == [("a", "public", True)]  # only downloads, not failures

        # Failed links come from the status file and are skipped; the limit counts only attempts.
        code, text = run(limit=2)
        assert tried == ["c", "d"] and "Skipped 1" in text and links.read_text() == "# mine\n\n" + fb
        broken.clear()
        write_links(["a", "b", "c", "d"])  # links already marked are moved without a download
        code, _ = run()
        assert code == 0 and tried == [] and statuses()["b"] == "failed" and links.read_text() == ""
        code, _ = run(retry=True)  # an empty links file still retries from the status file
        assert code == 0 and tried == ["b"] and set(statuses().values()) == {"available"}

        # A zero byte file is downloaded again when its link is added back. A file moved away isn't.
        files = [Path(store.get("instagram", i)["files"][0]) for i in ("a", "c")]
        files[0].unlink()
        files[1].write_bytes(b"")
        write_links(["a", "c"])
        run()
        assert tried == ["c"] and files[1].stat().st_size > 0 and not files[0].exists()
        assert statuses()["a"] == "available" and links.read_text() == ""
        # A re-download keeps the first row; already saved posts get none.
        assert [row[0] for row in completed()] == ["a", "c", "d", "b"]

        # A post downloaded earlier by other means is marked available without a download.
        status.unlink()
        write_links(["a", "b", "c", "d"])
        run()
        assert tried == [] and set(statuses().values()) == {"available"} and len(statuses()) == 4

        # Failures in a row don't stop the run. Retries then start with the ones tried longest ago.
        status.unlink()
        ids = [f"x{n}" for n in range(8)]
        broken.update(dict.fromkeys(ids, "restricted"))
        write_links(ids)
        code, text = run(limit=0)
        assert code == 1 and tried == ids and "in a row" not in text and "not tried yet" not in text
        run(limit=5, retry=True)
        assert tried == ids[:5]
        run(limit=5, retry=True)
        assert tried == ids[5:] + ids[:2]

        # An HTTP 400 is that post only: marked failed, but the command doesn't fail.
        status.unlink()
        write_links(["b1", "b2"])
        broken["b1"] = "ERROR: [Instagram] b1: Video info extraction failed: HTTP Error 400: Bad Request"
        code, _ = run()
        assert code == 0 and statuses() == {"b1": "failed", "b2": "available"}

        # A rate limit stops at once and leaves that link unmarked.
        status.unlink()
        write_links(["r1", "r2", "r3"])
        broken["r2"] = "ERROR: You have exceeded the rate-limit for accessing posts anonymously."
        code, text = run()
        assert code == 1 and tried == ["r1", "r2"] and statuses() == {"r1": "available"}
        assert "limiting requests" in text and "2 not tried yet" in text
        broken["r2"] = "Picture download failed: HTTPError 429"
        run()
        assert tried == ["r2"] and "r2" not in statuses()
        assert links.read_text() == "https://www.instagram.com/p/r2/\nhttps://www.instagram.com/p/r3/\n"

        # A logged-in refusal stops the run but marks that link failed, so it can't lead every later run.
        broken["f1"] = "Picture download failed: HTTPError 403"
        tried.clear()
        refused = Marks(folder / "refused-status.csv")
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = cli.run_saved([(1, f"https://www.instagram.com/p/{i}/") for i in ("f1", "f2")], refused,
                                 store, 0, False, stop_signs=cli.RATE_LIMIT_SIGNS + ("HTTPError 403",))
        text = output.getvalue()
        assert code == 1 and tried == ["f1"] and {k: r["status"] for k, r in refused.rows.items()} == {"f1": "failed"}
        assert "refused access" in text and "1 not tried yet" in text

        # A failed CSV write means the post isn't marked available.
        broken.clear()
        write_links(["r1"])
        real_add = cli.SessionCsv.add

        def failing_add(self, record):
            raise OSError("disk full")

        cli.SessionCsv.add = failing_add
        try:
            code, _ = run()
        finally:
            cli.SessionCsv.add = real_add
        assert code == 1 and statuses()["r1"] == "failed" and links.read_text() == ""
        run(retry=True)
        assert statuses()["r1"] == "available" and tried == []

        # An unreadable status file stops the run before any download.
        status.write_text("junk\n")
        write_links(["new"])
        code, text = run()
        assert code == 1 and tried == [] and status.read_text() == "junk\n" and "/new/" in links.read_text()
    finally:
        cli.DOWNLOADS, cli.save_post, cli.time.sleep, cli.shutil.which = originals

    for good, expected in (("all", 0), ("7", 7)):
        assert cli._limit(good) == expected
    for bad in ("0", "-1", "", "x", "1.5"):
        try:
            cli._limit(bad)
        except Exception:
            continue
        raise AssertionError(f"accepted limit {bad!r}")


def check_move_links(folder: Path) -> None:
    folder = folder / "move"
    folder.mkdir()
    source, links, status = folder / "original.txt", folder / "links.txt", folder / "status.csv"
    ig = "https://www.instagram.com/{}/{}/".format
    fb = "https://www.facebook.com/reel/2003613543827094"
    source.write_text("\n".join([ig("p", "a"), ig("reel", "b"), "", ig("p", "c"), fb, ig("reel", "d"), ig("p", "e")]))
    links.write_text(ig("p", "old"))  # no final newline
    Marks(status).mark("d", ig("reel", "d"), "failed")
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        assert cli.move_links(source, links, status, 3) == 0
    # The last 3 Instagram links leave the original; d was already tried, so only c and e are added, in order.
    assert links.read_text() == "\n".join([ig("p", "old"), ig("p", "c"), ig("p", "e")]) + "\n"
    assert source.read_text() == "\n".join([ig("p", "a"), ig("reel", "b"), "", fb])
    assert "Moved 3 links (2 added" in output.getvalue() and "2 Instagram links left" in output.getvalue()
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli.move_links(source, links, status, 100) == 0  # fewer left than asked: moves what is there
        assert cli.move_links(source, links, status, 100) == 0  # none left: nothing changes
    assert source.read_text() == "\n" + fb and links.read_text().endswith(ig("reel", "b") + "\n")


def check_post_lines() -> None:
    """Every post line's " : " separators sit in the same columns, whatever the counter, line number or link."""
    short, long = "https://www.instagram.com/p/A/", "https://www.instagram.com/reel/ABCDEFGHIJK/?igsh=xyz"
    links = [(3, short), (12, long), (0, short)]  # line 0: a link from the status file
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        for count, (number, link) in enumerate(links, 1):
            cli.PostLine.start(count, 10, link, number, *cli.PostLine.widths(links))
            cli.PostLine.say("logged in" if count == 2 else "public", "downloaded: x")
        cli.PostLine.start(0, 10, short, 5, *cli.PostLine.widths(links))  # a note outside the count
        cli.PostLine.say("check", "failed: y")
        cli.PostLine.start(85, 100, "https://www.instagram.com/p/Dg3ZjAwheHG/", link_width=cli.POST_LINK_WIDTH)
        reason = "ERROR: [Instagram] Dg3ZjAwheHG: This content isn't available to everyone: It can't be seen by"
        cli.PostLine.say("public", f"try 2 failed: {reason} certain audiences.\nOnly public posts are supported.")
    lines = output.getvalue().splitlines()
    lines, (first, *rest) = lines[:4], lines[4:]
    assert first.startswith("[ 85/100] https://www.instagram.com/p/Dg3ZjAwheHG/ : public    : try 2 failed: ERROR: ")
    column = first.index("try 2")
    assert rest and all(len(row) <= cli.LINE_LIMIT for row in [first, *rest]), [first, *rest]
    assert all(row[:column].isspace() and not row[column].isspace() for row in rest), rest
    assert " ".join(row.strip() for row in [first[column:], *rest]).endswith("audiences. Only public posts are supported.")
    assert len({(line.index(" : "), line.index(" : ", line.index(" : ") + 1)) for line in lines}) == 1, lines
    assert lines[0].startswith(f"[ 1/10] Line  3 {short} ") and lines[1].startswith(f"[ 2/10] Line 12 {long} : ")
    assert lines[2].startswith(f"[ 3/10] {' ' * len('Line 12 ')}{short} ")
    assert lines[3].startswith(f"{' ' * len('[ 1/10]')} Line  5 {short} ")
    assert lines[1].endswith(" : logged in : downloaded: x") and lines[0].endswith(" : public    : downloaded: x")


def check_only_run(folder: Path) -> None:
    """A second command exits, names the first and changes nothing. A killed command leaves no lock behind."""
    folder.mkdir()
    source, links = folder / "source.txt", folder / "links.txt"
    source.write_text("https://www.instagram.com/p/a/\n")
    hold = ("import time; from public_reels.cli import only_run\n"
            "with only_run():\n    print('held', flush=True); time.sleep(60)")
    holder = subprocess.Popen([sys.executable, "-c", hold, "first", "command"], cwd=folder, stdout=subprocess.PIPE,
                              text=True)

    def run(*arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "public_reels.cli", *arguments], cwd=folder, capture_output=True,
                              text=True, check=False)

    move = ("move-links", "--from", "source.txt", "--links", "links.txt", "--status", "status.csv")
    try:
        assert holder.stdout.readline() == "held\n"
        for command in (move, ("download",), ("download", "--links", "links.txt", "--status", "status.csv")):
            result = run(*command)
            assert result.returncode == 1 and "still running (first command)" in result.stderr, result
        assert source.read_text() == "https://www.instagram.com/p/a/\n" and not links.exists()
        assert run("list").returncode == 0  # only reads
    finally:
        holder.kill()
        holder.communicate()
    result = run(*move)
    assert result.returncode == 0 and links.read_text() == "https://www.instagram.com/p/a/\n", result


if __name__ == "__main__":
    check_error_messages()
    check_post_lines()
    check_picture_rules()
    check_parse_url()
    check_names()
    with tempfile.TemporaryDirectory() as temporary:
        check_links(Path(temporary))
        check_session_csv(Path(temporary))
        check_picture_fetch(Path(temporary))
        check_save_flow(Path(temporary))
        check_marks(Path(temporary))
        check_saved_run(Path(temporary))
        check_move_links(Path(temporary))
        check_only_run(Path(temporary) / "lock")
    print("all checks passed")
