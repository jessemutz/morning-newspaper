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
