"""KOReader delivery: progress state, partial MD5, text slicing, spoiler guard, selection,
the plugin server, and a dated-edition build. No network, no LLM, no Calibre."""
import hashlib
import importlib
import json
import shutil
import subprocess
import sys
import threading
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
OURS = ["kobo_config", "koreader_state", "llm", "gather_candidates", "curate", "book_companion", "paper_server", "epub_meta",
        "recommend", "shelves", "briefings", "weather"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Fresh imports of the pipeline modules against a temp data_dir."""
    cfg = {"data_dir": str(tmp_path / "data"), "calibre_library": str(tmp_path / "lib"),
           "llm_base_url": "http://127.0.0.1:9/v1", "articles_per_edition": 4}
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setenv("KOBO_PAPER_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.syspath_prepend(str(SCRIPTS))
    for m in OURS:
        sys.modules.pop(m, None)
    yield lambda name: importlib.import_module(name)
    for m in OURS:
        sys.modules.pop(m, None)


def test_partial_md5_samples_koreader_offsets(env, tmp_path):
    ks = env("koreader_state")
    data = bytes(range(256)) * 20000  # ~5 MB
    f = tmp_path / "b.epub"
    f.write_bytes(data)
    h = hashlib.md5()
    for off in [0] + [1024 << (2 * i) for i in range(11)]:
        if off >= len(data):
            break
        h.update(data[off:off + 1024])
    assert ks.partial_md5(f) == h.hexdigest()


def test_snapshot_state_and_currently_reading(env):
    ks = env("koreader_state")
    now = datetime.now(timezone.utc)
    t = int(now.timestamp())
    ks.record_snapshot({"books": [{"md5": "abc", "title": "Dune", "authors": "Frank Herbert",
                                   "percent": 0.3, "chapter": "Book I", "updated": t - 100}],
                        "stats": [{"md5": "abc", "date": "2026-11-24", "pages": 30, "seconds": 1800}]})
    # an older snapshot arriving late must not move progress backwards
    ks.record_snapshot({"books": [{"md5": "abc", "percent": 0.1, "updated": t - 5000}]})
    cur = ks.currently_reading(now=now)
    assert len(cur) == 1 and cur[0]["percent"] == 0.3 and cur[0]["stats"]["2026-11-24"]["pages"] == 30
    assert ks.HISTORY.read_text().count("\n") == 2


def test_currently_reading_skips_non_books(env):
    ks = env("koreader_state")
    t = int(datetime.now(timezone.utc).timestamp())
    ks.record_snapshot({"books": [
        {"md5": "a", "title": "Advent", "percent": 0.3, "updated": t,
         "file": "/mnt/us/documents/Books/Advent.epub"},
        {"md5": "b", "title": "2026-12-01-12-18-18 all-books", "percent": 0.1, "updated": t,
         "file": "/mnt/us/koreader/clipboard/2026-12-01-12-18-18 all-books.md"},
        {"md5": "c", "title": "notes", "percent": 0.1, "updated": t, "file": "/mnt/us/documents/notes.txt"}]})
    assert [b["title"] for b in ks.currently_reading()] == ["Advent"]


def test_editions_are_never_books(env, tmp_path):
    kc = env("kobo_config")
    kc.CFG["edition_title"] = "The Daily Owl"
    assert kc.is_edition("The Daily Owl \u2014 Dec 10, 2026")
    assert kc.is_edition("Morning Paper 2026-11-25")              # an older edition name
    assert kc.is_edition("Anything", series="The Daily Owl 2026")  # CWA kept the series
    assert kc.is_edition("Renamed in CWA", tags=["Fantasy", "Morning Paper edition"])
    assert not kc.is_edition("The Owl Service", series="Owls")
    ks = env("koreader_state")
    t = int(datetime.now(timezone.utc).timestamp())
    ks.record_snapshot({"books": [
        {"md5": "a", "title": "Advent", "percent": 0.3, "updated": t, "file": "/mnt/us/documents/Books/Advent.epub"},
        {"md5": "p", "title": "Morning Paper \u2014 Dec 9, 2026", "percent": 0.4, "updated": t,
         "file": "/mnt/us/documents/Morning Paper/Morning Paper 2026-12-09.epub"}]})
    assert [b["title"] for b in ks.currently_reading()] == ["Advent"]


def test_slice_text_stops_before_position(env):
    bc = env("book_companion")
    text = "\n\n".join(f"Paragraph {i} " + "x" * 90 for i in range(100))
    s = bc.slice_text(text, 0.10, 0.20)
    assert s.startswith("Paragraph 1") and "Paragraph 20 " not in s
    assert bc.slice_text(text, 0.5, 0.5) == ""
    parts = bc.chunks(text, 1000)
    assert "".join(parts) == text and all(len(p) <= 1000 for p in parts)


def test_spoiler_guard_without_llm_drops_mentions(env):
    cu = env("curate")
    books = [{"name": "The Name of the Wind", "creator": "Patrick Rothfuss", "progress_pct": 40}]
    cands = [
        {"url": "https://a.com/1", "title": "The Name of the Wind ending explained", "snippet": ""},
        {"url": "https://b.com/2", "title": "Rothfuss on Wind and doors", "snippet": ""},
        {"url": "https://c.com/3", "title": "A new fantasy map of the world", "snippet": ""},
    ]
    kept, dropped = cu.guard(cands, books, use_llm=False)
    assert [c["url"] for c in kept] == ["https://c.com/3"]
    assert len(dropped) == 2


def test_select_honours_quota_and_site_cap(env):
    cu = env("curate")
    interests = {"inputs": {"books_reading": {"weight": 0.5}, "topics": {"weight": 0.5}}}
    cands = [{"url": f"https://same.com/{i}", "score": 9, "interest": "topics"} for i in range(5)]
    cands += [{"url": f"https://s{i}.com/x", "score": 6, "interest": "books_reading"} for i in range(3)]
    picked = cu.select(cands, interests, 4)
    sites = [c["url"].split("/")[2] for c in picked]
    assert len(picked) == 4 and sites.count("same.com") == 2


def test_server_manifest_and_progress(env, tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_TOKEN", "t0k")
    ps = env("paper_server")
    ps.EDITIONS.mkdir(parents=True)
    (ps.EDITIONS / "Morning Paper 2026-11-25.epub").write_bytes(b"epub-bytes")
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ps.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(path, body=None, token="t0k"):
        req = urllib.request.Request(base + path, data=body, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()

    with pytest.raises(urllib.error.HTTPError):
        call("/api/manifest", token="wrong")
    _, body = call("/api/manifest")
    items = json.loads(body)["items"]
    assert items[0]["filename"] == "Morning Paper 2026-11-25.epub"
    assert items[0]["sha256"] == hashlib.sha256(b"epub-bytes").hexdigest()
    assert " " not in items[0]["url"]  # KOReader sends URLs as-is: spaces break the request
    assert call(items[0]["url"])[1] == b"epub-bytes"
    with pytest.raises(urllib.error.HTTPError):
        call("/files/edition/..%2F..%2Fconfig.json")
    call("/api/progress", json.dumps({"books": [{"md5": "m", "title": "T", "percent": 0.5}]}).encode())
    assert json.loads((tmp_path / "data" / "reading" / "state.json").read_text())["m"]["percent"] == 0.5
    # "Full article in tomorrow's paper": alone, or riding along with a progress upload
    call("/api/request", json.dumps({"url": "https://example.com/a"}).encode())
    call("/api/progress", json.dumps({"books": [], "requests": ["https://example.com/a", "https://example.com/b",
                                                                "file:///etc/passwd", "https://x\ny"]}).encode())
    assert (tmp_path / "data" / "requested.txt").read_text().split() == ["https://example.com/a", "https://example.com/b"]
    with pytest.raises(urllib.error.HTTPError):
        call("/api/request", json.dumps({"url": "https://example.com/c"}).encode(), token="wrong")
    srv.shutdown()


def test_koreader_edition_build(tmp_path):
    data = tmp_path / "data"
    shutil.copytree(ROOT / "fixtures" / "articles", data / "articles")
    urls = [json.loads(p.read_text())["url"] for p in (data / "articles").glob("*.json")]
    # a fixture article whose file name is its URL slug is "already stored": no network
    for p in list((data / "articles").glob("*.json")):
        p.rename(data / "articles" / f"{hashlib.sha1(json.loads(p.read_text())['url'].encode()).hexdigest()[:16]}.json")
    (data / "queue.txt").write_text("\n".join(urls[1:]) + "\n")
    (data / "requested.txt").write_text(urls[0] + "\n")  # asked for from the Kindle
    (data / f"weather-{datetime.now().date().isoformat()}.json").write_text(
        json.dumps({"name": "Colorado Springs", "line": "HIGH 45° · LOW 22° · SUNNY", "alerts": ["Winter Storm Warning"]}))
    ingest = tmp_path / "ingest"
    ingest.mkdir()
    (tmp_path / "c.json").write_text(json.dumps({"data_dir": str(data), "delivery": "koreader",
                                                 "lead_image_avoid_faces": False, "articles_per_edition": 1,
                                                 "cwa_ingest_dir": str(ingest)}))
    r = subprocess.run([sys.executable, str(SCRIPTS / "kobo-digest-build.py")], capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "KOBO_PAPER_CONFIG": str(tmp_path / "c.json")})
    assert r.returncode == 0, r.stdout + r.stderr
    eds = list((data / "editions").glob("Morning Paper *.epub"))
    assert len(eds) == 1
    with zipfile.ZipFile(eds[0]) as z:
        assert "EPUB/frontpage.xhtml" in z.namelist()
        opf = next(z.read(n).decode() for n in z.namelist() if n.endswith(".opf"))
        assert "Morning Paper edition</dc:subject>" in opf  # CWA imports it as a tag
        assert any(n.startswith("EPUB/img/qr_") and n.endswith(".png") for n in z.namelist())
    # the requested article does not count against articles_per_edition (1)
    assert len((data / "seen.jsonl").read_text().splitlines()) == 2
    assert (data / "queue.txt").read_text() == ""
    assert (data / "requested.txt").read_text() == ""
    # a copy went to CWA's ingest folder, once: a same-day rebuild does not send it again
    assert [p.name for p in ingest.iterdir()] == [eds[0].name]
    (ingest / eds[0].name).unlink()  # CWA consumed it
    (data / "queue.txt").write_text("\n".join(urls[1:]) + "\n")
    (data / "seen.jsonl").write_text("")
    r = subprocess.run([sys.executable, str(SCRIPTS / "kobo-digest-build.py")], capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "KOBO_PAPER_CONFIG": str(tmp_path / "c.json")})
    assert r.returncode == 0, r.stdout + r.stderr
    assert list(ingest.iterdir()) == []


def test_quotes_must_be_verbatim(env):
    bc = env("book_companion")
    src = "He said, \u201cThe barrier holds because we feed it.\u201d Then he left the room quietly."
    qs = [{"quote": '"The barrier holds because we feed it."', "note": "x"},
          {"quote": "The barrier holds because the gods will it.", "note": "invented"},
          {"quote": "short", "note": "too short"}]
    kept = bc.verified_quotes(qs, src)
    assert [q["quote"] for q in kept] == ["The barrier holds because we feed it."]
    # a near-miss of a real passage is replaced by the passage itself
    near = bc.verified_quotes([{"quote": "Then he left the room very quietly.", "note": "x"}], src, near=src)
    assert near and near[0]["quote"] == "Then he left the room quietly."


def test_companion_render_sections(env):
    bc = env("book_companion")
    c = {"kind": "fiction", "recap": ["A happened."], "session_summary": "A.", "story_so_far": "S",
         "key_points": ["k"], "people": [{"name": "Sciona", "note": "mage"}], "terms": [], "threads": ["t?"],
         "quotes": [{"quote": "q" * 25, "note": "n"}], "recall": [{"q": "Who?", "a": "Sciona"}], "tips": ["tip"]}
    sessions = [{"label": "Mon", "from": 0.1, "to": 0.2, "pages": 20, "minutes": 30, "summary": "s1"},
                {"label": "Tue", "from": 0.2, "to": 0.3, "pages": 10, "minutes": 15, "summary": "s2"}]
    out = bc.render("Book", "Author", {"percent": 0.3, "chapter": "Ch 7"}, c, sessions,
                    {"text": "Bio.", "url": ""}, first=False)
    for h in ("Previously", "Your recent sessions", "Key moments", "Passages worth remembering",
              "Test your recall", "About the author", "The story so far", "Recall answers"):
        assert h in out, h
    assert out.index("Test your recall") < out.index("Recall answers")


def _epub(path, opf, extra=()):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml",
                   '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", opf)
        for name, data in extra:
            z.writestr(name, data)


def test_shelf_copy_gets_library_metadata_and_cover(env, tmp_path):
    import xml.etree.ElementTree as ET
    em = env("epub_meta")
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">'
           '<dc:title>Old: Series Book 2</dc:title><dc:creator opf:role="aut">Someone</dc:creator>'
           '<meta name="cover" content="c"/></metadata>'
           '<manifest><item id="c" href="old.png" media-type="image/png"/></manifest></package>')
    src, cover = tmp_path / "b.epub", tmp_path / "cover.jpg"
    _epub(src, opf, [("OEBPS/old.png", b"PNG")])
    cover.write_bytes(b"\xff\xd8JPEG")
    book = {"id": 7, "title": "New & Better", "authors": "A. Writer, B. Writer", "path": src,
            "series": "The Saga", "series_index": 2.0, "cover": cover}
    p = em.prepared(book)
    assert p != src and p.parent == em.CACHE
    z = zipfile.ZipFile(p)
    assert z.namelist()[0] == "mimetype" and z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
    new = z.read("OEBPS/content.opf").decode()
    ET.fromstring(new)  # still well-formed
    assert "<dc:title>New &amp; Better</dc:title>" in new and "Old:" not in new
    assert new.count("<dc:creator") == 2 and "Someone" not in new
    assert 'name="calibre:series" content="The Saga"' in new
    assert 'name="calibre:series_index" content="2"' in new
    assert 'name="cover" content="mp-cover"' in new and 'content="c"' not in new
    assert z.read("OEBPS/mp-cover.jpg") == cover.read_bytes()  # PNG cover: added as a new item
    assert em.prepared(book) == p  # cached
    book["series_index"] = 3.0
    p2 = em.prepared(book)
    assert p2 != p and not p.exists()  # metadata change -> rebuilt, old copy pruned
    assert em.cached_copies() == {p2: 7}


def test_shelf_copy_replaces_jpeg_cover_in_place(env, tmp_path):
    em = env("epub_meta")
    opf = ('<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>T</dc:title></metadata>'
           '<manifest><item id="x" href="img/c.jpg" media-type="image/jpeg" properties="cover-image"/>'
           '</manifest></package>')
    src, cover = tmp_path / "b.epub", tmp_path / "cover.jpg"
    _epub(src, opf, [("OEBPS/img/c.jpg", b"old")])
    cover.write_bytes(b"new")
    p = em.prepared({"id": 1, "title": "T", "authors": "A", "path": src, "cover": cover})
    z = zipfile.ZipFile(p)
    assert z.read("OEBPS/img/c.jpg") == b"new" and "OEBPS/mp-cover.jpg" not in z.namelist()


def test_shelf_copy_falls_back_to_original_on_bad_epub(env, tmp_path):
    em = env("epub_meta")
    bad = tmp_path / "bad.epub"
    bad.write_bytes(b"not a zip")
    assert em.prepared({"id": 2, "title": "T", "authors": "A", "path": bad}) == bad


def test_reading_page_every_edition_without_llm(env, monkeypatch):
    ks = env("koreader_state")
    bc = env("book_companion")
    monkeypatch.setattr(bc.llm, "available", lambda: False)
    monkeypatch.setattr(bc, "author_bio", lambda a: None)  # no network
    now = datetime.now(timezone.utc)
    t = int(now.timestamp())
    ks.record_snapshot({"books": [
        {"md5": "bob", "title": "Blood Over Bright Haven", "authors": "M. L. Wang", "percent": 0.46,
         "page": 452, "pages": 990, "chapter": "Chapter 12", "updated": t - 3600},
        {"md5": "dcc", "title": "Dungeon Crawler Carl", "authors": "Matt Dinniman", "percent": 0.001,
         "updated": t - 60}]})
    bc.COMPANION.mkdir(parents=True, exist_ok=True)
    (bc.COMPANION / "bob.json").write_text(json.dumps({
        "covered_pct": 0.28, "story_so_far": "Sciona studies magic.\nThomil scouts.", "last_day": "2026-11-25",
        "sessions": [{"label": "First catch-up", "from": 0, "to": 0.28, "summary": "Sciona passes her trial."}],
        "last_companion": {"people": [{"name": "Sciona", "note": "a mage"}], "threads": ["Who sent the letter?"]}}))
    assert bc.main() == 0
    arts = sorted(bc.ARTICLES.glob("companion-*.json"))
    assert len(arts) == 1  # the 0.1% book does not crowd out the one being read
    art = json.loads(arts[0].read_text())
    assert art["pin_top"] and art["title"] == "Your reading: Blood Over Bright Haven"
    h = art["html"]
    assert "46% read" in h and "page 452 of 990" in h and "not reachable" in h
    assert "Sciona passes her trial." in h and "Who sent the letter?" in h and "Thomil scouts." in h


def test_error_pages_are_not_articles(tmp_path, monkeypatch):
    import importlib.util
    (tmp_path / "config.json").write_text(json.dumps({"data_dir": str(tmp_path / "data")}))
    monkeypatch.setenv("KOBO_PAPER_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("kdb", SCRIPTS / "kobo-digest-build.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    real = "<p>" + "A real paragraph about Stoic practice and daily habits. " * 30 + "</p>"
    assert b.broken_reason("On Stoic habits", real) is None
    assert "error page" in b.broken_reason("IMDb", "<p>JavaScript is disabled. Enable it to continue.</p>")
    assert "error page" in b.broken_reason("Just a moment...", "<p>Checking your browser</p>")
    assert "too short" in b.broken_reason("Home", "<p>Welcome to our site. Sign in.</p>")
    # a long real article that merely mentions such a phrase is kept
    assert b.broken_reason("Why sites say access denied", "<p>access denied</p>" + real * 3) is None
    preview = "<p>" + "word " * 400 + "</p>"
    assert b.paywalled('{"audience":"only_paid","title":"x"}', preview)
    assert b.paywalled('{"isAccessibleForFree": false}', preview)
    assert not b.paywalled('{"audience":"everyone"}', preview)
    assert not b.paywalled('{"audience":"only_paid"}', "<p>" + "word " * 1500 + "</p>")


def _fake_library(tmp_path):
    """A tiny metadata.db + CWA app.db: a series read up to #2, an unread author, a read standalone."""
    import sqlite3
    lib = tmp_path / "lib"
    lib.mkdir(exist_ok=True)
    m = sqlite3.connect(lib / "metadata.db")
    m.executescript("""
        CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, path TEXT, has_cover INT,
                            series_index REAL, pubdate TEXT);
        CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_authors_link (book INT, author INT);
        CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_series_link (book INT, series INT);
        CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_tags_link (book INT, tag INT);
        CREATE TABLE comments (book INT, text TEXT);
        INSERT INTO authors VALUES (1, 'Pierce Brown'), (2, 'Brandon Sanderson'), (3, 'Ray Bradbury');
        INSERT INTO series VALUES (1, 'Red Rising');
        INSERT INTO books VALUES (1, 'Red Rising', 'a/1', 0, 1, '2014-01-28'),
            (2, 'Golden Son', 'a/2', 0, 2, '2015-01-06'), (3, 'Morning Star', 'a/3', 0, 3, '2016-02-09'),
            (4, 'Iron Gold', 'a/4', 0, 4, '2018-01-16'), (5, 'Elantris', 'b/5', 0, 1, '2005-04-21'),
            (6, 'Fahrenheit 451', 'c/6', 0, 1, '1953-10-19'), (7, 'Morning Paper 2026-11-25', 'p/7', 0, 1, '');
        INSERT INTO books_authors_link VALUES (1,1),(2,1),(3,1),(4,1),(5,2),(6,3);
        INSERT INTO books_series_link VALUES (1,1),(2,1),(3,1),(4,1);
        INSERT INTO comments VALUES (3, '<p>The <b>war</b> ends.</p><p>Or does it?</p>'), (5, '<p>A city falls.</p>');
    """)
    m.commit()
    m.close()
    a = sqlite3.connect(tmp_path / "app.db")
    a.executescript("""
        CREATE TABLE user (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE book_read_link (id INTEGER PRIMARY KEY, book_id INT, user_id INT, read_status INT,
                                     last_modified TEXT, last_time_started_reading TEXT,
                                     times_started_reading INT);
        CREATE TABLE shelf (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE book_shelf_link (id INTEGER PRIMARY KEY, book_id INT, shelf INT, [order] INT);
        INSERT INTO user VALUES (1, 'admin'), (2, 'Guest');
        INSERT INTO book_read_link VALUES (1, 2, 1, 1, '', '', 0), (2, 6, 1, 1, '', '', 0),
                                          (3, 5, 1, 0, '', '', 0), (4, 1, 2, 1, '', '', 0);
        INSERT INTO shelf VALUES (1, 'Kindle');
    """)
    a.commit()
    a.close()


def test_shelves_pages_without_network_or_llm(env, tmp_path, monkeypatch):
    _fake_library(tmp_path)
    cfg = json.loads((tmp_path / "config.json").read_text())
    cfg["cwa_app_db"] = str(tmp_path / "app.db")
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    s = env("shelves")
    books = s.library()
    assert "Morning Paper 2026-11-25" not in {b["title"] for b in books}  # the paper's own editions
    done = s.read_ids(books)
    assert done == {2, 6}  # the admin's marks only; a mark set back to unread does not count
    cands = {b["title"]: why for _, b, why in s.unread_books(books, done, set(), set())}
    # Red Rising #1 was never marked but #2 was: #1 is not offered, #3 is next, #4 waits for #3
    assert "Morning Star" in cands and "next in the series" in cands["Morning Star"]
    assert "Red Rising" not in cands and "Iron Gold" not in cands
    assert s._text("<p>The <b>war</b> ends.</p><p>Or does it?</p>") == ["The war ends.", "Or does it?"]

    # no network, no LLM: author pages need a Wikipedia bio, so book pages are used instead
    monkeypatch.setattr(s, "author_bio", lambda a: None)
    monkeypatch.setattr(s, "wikipedia", lambda *a: None)
    monkeypatch.setattr(s, "bibliography", lambda *a, **k: [])
    monkeypatch.setattr(s.llm, "available", lambda *a, **k: False)
    assert s.main() == 0
    arts = {p.name.split("-")[1]: json.loads(p.read_text()) for p in (s.ARTICLES).glob("shelves-*.json")}
    assert set(arts) == {"unread", "read"}
    assert all(a["pin_bottom"] and a["title"].startswith("From your shelves: ") for a in arts.values())
    assert arts["read"]["title"].endswith(("Golden Son", "Fahrenheit 451"))
    hist = json.loads(s.HISTORY.read_text())
    assert set(hist) == {"unread", "read"}
    # a same-day rerun picks the same books again
    first = {k: a["title"] for k, a in arts.items()}
    assert s.main() == 0
    again = {p.name.split("-")[1]: json.loads(p.read_text())["title"] for p in s.ARTICLES.glob("shelves-*.json")}
    assert again == first


def test_shelves_spoiler_rules(env, tmp_path):
    _fake_library(tmp_path)
    s = env("shelves")
    books = s.library()
    done = {2, 6}  # Red Rising #2 and Fahrenheit 451 read
    # finished #2: #1-#3 descriptions are safe (#3 is next), #4 would spoil #3
    assert s.safe_ids(books, done, set()) >= {1, 2, 3, 5, 6} and 4 not in s.safe_ids(books, done, set())
    # reading #3 right now: nothing from the series is offered (Iron Gold's blurb spoils #3), and
    # only books up to #3 are safe to describe
    titles = {b["title"] for _, b, _ in s.unread_books(books, done, {3}, set())}
    assert "Iron Gold" not in titles and "Morning Star" not in titles and "Elantris" in titles
    assert 4 not in s.safe_ids(books, done, {3})
    # nothing in the series read: only #1 is safe
    assert s.safe_ids(books, {6}, set()) & {1, 2, 3, 4} == {1}
    # names the model brings from memory are caught; names in the facts are fine
    facts = "Owned: Foundation, Prelude to Foundation. Wikipedia: Isaac Asimov taught at Boston University."
    assert s.unsourced_names("Read Prelude to Foundation to meet Hari Seldon and the Mule.", facts) == \
        ["Hari", "Seldon", "Mule"]
    assert s.unsourced_names("Asimov taught at Boston University. Start with Foundation.", facts) == []


def test_shelves_read_book_synopsis(env, tmp_path, monkeypatch):
    _fake_library(tmp_path)
    s = env("shelves")
    b = next(x for x in s.library() if x["title"] == "Fahrenheit 451")
    plot = "Guy Montag is a fireman who burns books.\nHe meets Clarisse and begins to doubt.\n" * 20
    monkeypatch.setattr(s, "companion_source", lambda b: None)
    monkeypatch.setattr(s, "wiki_source", lambda b: (plot, "https://en.wikipedia.org/wiki/Fahrenheit_451"))
    monkeypatch.setattr(s, "author_bio", lambda a: None)
    monkeypatch.setattr(s, "wikipedia", lambda *a: None)
    # no LLM: Wikipedia's own words, trimmed, and not cached
    syn = s.synopsis(b, llm_up=False)
    assert syn["credit"] == "From Wikipedia" and syn["synopsis"][0].startswith("Guy Montag")
    assert not (s.SYNOPSES / f"{b['id']}.json").exists()
    # with the LLM: a name not in the source triggers one rewrite; the result is cached
    calls = []

    def fake_chat(msgs, *a, **k):
        calls.append(msgs)
        who = "Beatty" if len(calls) == 1 else "Clarisse"
        return {"plan": "p", "kind": "fiction", "synopsis": [f"Montag burns books until {who} changes him."],
                "short": "A fireman learns to read.", "people": [{"name": "Montag", "note": "a fireman"}]}
    monkeypatch.setattr(s.llm, "chat_json", fake_chat)
    syn = s.synopsis(b, llm_up=True)
    assert len(calls) == 2 and "Clarisse" in syn["synopsis"][0] and "plan" not in syn
    assert syn["credit"] == "Based on Wikipedia"
    assert s.synopsis(b, llm_up=True) == syn and len(calls) == 2  # served from the cache
    page = s.book_page(b, "", "read", s.library(), {b["id"]}, False)
    assert "A fireman learns to read." == page["teaser"] and "From the book&rsquo;s description" not in page["html"]
    # capitalised words the facts use in lower case are not names
    assert s.unsourced_names("He was a fireman. Then the Fireman ran.", "a fireman burns") == []


def test_editions_sorted_by_date_not_title(tmp_path):
    """A changed edition_title must not sort today's edition last (it was pruned right after build)."""
    sys.path.insert(0, str(SCRIPTS))
    from kobo_config import editions_newest_first
    for n in ["The Mutzebaugh Times 2026-12-02.epub", "The Mutzebaugh Times 2026-12-03.epub",
              "Morning Paper 2026-12-04.epub"]:
        (tmp_path / n).write_bytes(b"x")
    names = [p.name for p in editions_newest_first(tmp_path)]
    assert names[0] == "Morning Paper 2026-12-04.epub"
    assert names[-1] == "The Mutzebaugh Times 2026-12-02.epub"


def test_cover_and_front_page_share_the_lead_photo(tmp_path, monkeypatch):
    import importlib.util
    (tmp_path / "config.json").write_text(json.dumps({"data_dir": str(tmp_path / "data")}))
    monkeypatch.setenv("KOBO_PAPER_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("kdb", SCRIPTS / "kobo-digest-build.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    monkeypatch.setattr(b, "_has_prominent_face", lambda url: url == "face.jpg")
    monkeypatch.setattr(b, "_photo_score", lambda url: 50.0)
    book = {"title": "Your reading", "image": "cover.jpg", "pin_top": True}
    face = {"title": "Interview", "image": "face.jpg"}
    news = {"title": "Bridge opens", "image": "bridge.jpg"}
    # edition order puts the companion page first; the lead is still the news photo
    assert b._lead_article([book, face, news]) is news
    assert b._lead_article([book, face]) is book  # only a book cover left: use it
