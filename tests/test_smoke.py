"""Smoke test: build an EPUB from two fixture articles. No network, no Calibre."""
import importlib.util
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_dry_build_makes_epub(tmp_path):
    shutil.copytree(ROOT / "fixtures" / "articles", tmp_path / "articles")
    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "kobo-digest-build.py"), "--dry-build", str(tmp_path)],
        capture_output=True, text=True, cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "KOBO_PAPER_CONFIG": str(tmp_path / "none.json"),
             "KOBO_DATELINE_DATE": "2026-11-29"},
    )
    assert r.returncode == 0, r.stdout + r.stderr
    epub = tmp_path / "read-later.epub"
    assert epub.exists()
    with zipfile.ZipFile(epub) as z:
        names = z.namelist()
        assert "mimetype" in names
        assert "EPUB/art_0.xhtml" in names and "EPUB/art_1.xhtml" in names
        assert "EPUB/frontpage.xhtml" in names
        body = z.read("EPUB/art_0.xhtml").decode()
        opf = z.read("EPUB/content.opf").decode()
    assert "Example Article" in body
    # one series per year, numbered month.day, for Calibre-style and EPUB 3 readers alike
    assert '<meta name="calibre:series" content="Morning Paper 2026"' in opf
    assert '<meta name="calibre:series_index" content="11.29"' in opf
    assert 'property="belongs-to-collection"' in opf and ">11.29</meta>" in opf


def test_queue_extracts_kobo_lines():
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("kq", ROOT / "scripts" / "kobo-queue.py")
    kq = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kq)
    assert kq.extract_urls("hi\nkobo: https://example.com/x\nkobo: <https://example.org/y>\nnope") == [
        "https://example.com/x", "https://example.org/y"]


def test_english_filter():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from lang import is_english, not_english
    assert not_english("»Advent im Hochgebirge« von Gunnar Gunnarsson")
    assert not_english("Útvarpsþáttur á ensku þar sem fjallað er um fréttir vikunnar á Íslandi")
    assert is_english("Holly Black Returns to Folk of the Air Series With New Book Liar’s Rule")
    assert is_english("ADHD planners: do they help, and which kind works?")
    assert not not_english("2026 Advent Devotional")  # too short to tell: kept
    body = ("Gunnar Gunnarsson var íslenskur rithöfundur sem skrifaði flestar bækur sínar á dönsku. "
            "Hann fæddist á Valþjófsstað í Fljótsdal og bjó lengi í Danmörku. ") * 3
    assert not_english(body)
    assert is_english("The novel follows a shepherd who goes into the mountains every Advent "
                      "to find the sheep that were lost, and it is one of the most loved books "
                      "of the twentieth century in the north of Europe.")


def test_foreign_looking_title_is_verified_against_article(monkeypatch):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import gather_candidates as gc
    english = "The driver said that he was happy with the car and would be back for more of it. " * 5
    foreign = "Gunnar var íslenskur rithöfundur sem skrifaði flestar bækur sínar á dönsku. " * 5
    fetched = []

    def page(text):
        def get(c):
            fetched.append(c["title"])
            return text
        monkeypatch.setattr(gc, "article_text", get)

    flagged = ["Kimi Räikkönen Returns", "Kimi Räikkönen Wins Belgian Grand Prix",
               "Avalanche Beat Los Angeles Kings Again"]
    page(english)
    assert not any(gc.foreign_article({"url": "https://x.com/a", "title": t}) for t in flagged)
    assert fetched == flagged
    assert not gc.foreign_article({"url": "https://x.com/a", "title": "What the new study says about sleep"})
    assert fetched == flagged  # a title that looks English costs no fetch
    for text in (foreign, ""):
        page(text)
        assert gc.foreign_article({"url": "https://x.com/a", "title": flagged[0]})

    def fail(c):
        raise OSError("down")
    monkeypatch.setattr(gc, "article_text", fail)
    assert gc.foreign_article({"url": "https://x.com/a", "title": flagged[0]})
