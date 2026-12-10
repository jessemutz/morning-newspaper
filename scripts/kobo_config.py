"""Shared configuration for the morning-paper scripts.

Settings come from a JSON file. Lookup order:
  1. the path in the KOBO_PAPER_CONFIG environment variable
  2. ./config.json (the current directory)
  3. config.json in the repo root (next to scripts/)
Every key has a default, so the scripts run with no config file at all.
Secrets (API keys, tokens) are read from environment variables, never from the file.
"""
import json
import os
from pathlib import Path

DEFAULTS = {
    # Where the pipeline keeps its files: queue.txt, articles/, interests.json, the EPUB, logs.
    "data_dir": "~/kobo-articles",
    # The paper itself.
    "paper_title": "The Morning Paper",
    "paper_tagline": "All the Reads Worth Your Time",
    "book_title": "Read Later",          # the single Calibre book that is refreshed daily
    "book_author": "Articles",
    "max_age_days": 7,                    # drop articles older than this (pinned.txt bypasses)
    # Fonts for the generated cover and front page (TTF files). See README, "Fonts".
    "fonts_dir": "fonts",                 # relative to data_dir unless absolute
    "masthead_font": "UnifrakturMaguntia-Book.ttf",
    "serif_bold_font": "PT_Serif-Web-Bold.ttf",
    "serif_regular_font": "PT_Serif-Web-Regular.ttf",
    # Calibre / Calibre-Web (all optional: without them the build stops after writing the EPUB).
    "calibre_enabled": True,
    "calibre_library": "/path/to/calibre/library",   # folder that holds metadata.db
    "calibre_docker_image": "lscr.io/linuxserver/calibre:latest",
    "calibre_web_container": "calibre-web",
    "calibre_web_app_db": "/path/to/calibre-web/config/app.db",
    "kobo_user_id": 1,                    # Calibre-Web user id that owns the Kobo
    # Interest model sources.
    "audiobookshelf_container": "",       # docker container name; empty = skip Audiobookshelf
    "audiobookshelf_db": "/config/absdatabase.sqlite",
    # Media folders -> kind (movie | tv | audiobook); recent additions become the own_media input.
    # e.g. {"/media/Movies": "movie", "/media/TV Shows": "tv", "/media/Audiobooks/Fiction": "audiobook"}
    "media_dirs": {},
    "media_recent_days": 60,              # what counts as "recently added"
    "media_max_per_dir": 8,               # newest N per folder at most
    "exclude_titles": [],                 # media titles to ignore (substring match), e.g. kids' shows
    "topics": [],                         # subjects you want covered, e.g. "ADHD research"
    # Share of the paper per interest input (renormalised; see kobo-interests.py), e.g.
    # {"books_reading": 0.38, "topics": 0.49, "own_media": 0.13}
    "interest_weights": {},
    "avoid_topics": [],                   # subjects to keep out (or cap), e.g. "crypto prices"
    "extra_rules": [],                    # extra plain-English rules appended to interests.json
    "lead_image_avoid_faces": True,       # skip photos with a prominent face for lead images
    "article_images": True,               # embed article / podcast / book-cover images in the edition
    "library_owner": "1000:1000",         # uid:gid that owns your Calibre library

    # --- KOReader delivery ------------------------------------------------------------
    # "koreader": dated editions served to the KOReader plugin (server/paper_server.py).
    # "kobo": the original single Calibre book refreshed over Calibre-Web Kobo Sync.
    "delivery": "koreader",
    "edition_title": "Morning Paper",     # file name prefix: "Morning Paper 2026-11-25.epub"
    "editions_keep": 7,                   # editions kept on the server and listed in the manifest
                                          # (the KOReader plugin keeps the same number on the device)
    # CWA's ingest folder (as the pipeline sees it). Each new edition is copied there once, so
    # CWA imports it and the library keeps every issue. Empty = off. Mount it read-write.
    "cwa_ingest_dir": "",
    "articles_per_edition": 10,
    "server_host": "0.0.0.0",
    "server_port": 8765,
    # Calibre-Web-Automated (the library the Kindle's books come from). Paths are as the
    # pipeline sees them (inside the container: mount the library read-only).
    "cwa_url": "http://truenas.local:30437",
    "cwa_app_db": "",                     # CWA's app.db (shelves); empty = no shelf sync
    "kindle_shelf": "Kindle",             # books on this CWA shelf sync to the Kindle
    "db_cache_dir": "",                   # local copies of the CWA dbs; empty = <data_dir>/dbcache (must not be SMB)

    # --- LLM (llama-server on the Mac, OpenAI-compatible) ---------------------------------
    "llm_base_url": "http://127.0.0.1:1234/v1",   # API key comes from LLAMA_API_KEY
    "llm_models": {"rank": "qwen3.6-35b-a3b-ud-q4_k_xl", "write": "qwen3.6-35b-a3b-ud-q4_k_xl"},
    "llm_timeout": 600,

    # --- Candidate sources ---------------------------------------------------------------
    "feeds": [],                          # RSS/Atom URLs
    "blog_pages": [],                     # sites without a known feed (feed is discovered, else links scraped)
    "podcasts": [],                       # podcast RSS URLs (transcripts used when published)
    "search_queries_max": 8,              # LLM-written web searches per day
    "search_results_per_query": 6,
    "kagi_enabled": True,                 # needs KAGI_API_KEY; falls back to SearXNG
    "searxng_url": "",                    # e.g. http://truenas.local:8080 (json format enabled)
    "candidates_per_feed": 15,
    "followed_sources_weight": 0.3,       # share of the paper for feeds/blogs/podcasts you follow

    # --- Sports & recommendations ------------------------------------------------------------
    # [{"league": "NHL", "follow": ["Avalanche"]}, {"league": "F1", "follow": ["Max Verstappen", "Ferrari"]}]
    "sports": [],
    "recommendations": {"enabled": True, "per_type": 3},
    # Briefing pages near the front: a few summarised headlines per section, each with a QR code.
    # [{"name": "Colorado Springs", "feeds": [...], "count": 6, "focus": "local news ..."}, ...]
    "briefings": [],
    "briefing_max_age_hours": 36,
    # Front-page forecast from the US National Weather Service: {"zip": "80920"} or
    # {"name": "...", "lat": .., "lon": ..}; "name" (optional) is the label on the page
    "weather": {},
    "qr_codes": True,                     # QR code to each full article's source, for reading on a phone
    # "From your shelves": one unread and one read book/author from your library a day
    "shelves": {"enabled": True},
    "cwa_user": "",                       # CWA user whose "Mark as read" counts; empty = the one with most

    # --- Book companion ---------------------------------------------------------------------
    "companion_enabled": True,
    "companion_max_chars": 120000,        # cap on the slice of book text sent per recap
    "companion_safety_pct": 0.5,          # stop this many percent before the reader's position
}


def config_path() -> Path:
    env = os.environ.get("KOBO_PAPER_CONFIG")
    if env:
        return Path(env).expanduser()
    for p in (Path.cwd() / "config.json", Path(__file__).resolve().parent.parent / "config.json"):
        if p.exists():
            return p
    return Path("config.json")


def load() -> dict:
    cfg = dict(DEFAULTS)
    p = config_path()
    if p.exists():
        cfg.update({k: v for k, v in json.loads(p.read_text()).items() if not k.startswith("_")})
    return cfg


CFG = load()
DATA_DIR = Path(CFG["data_dir"]).expanduser()


EDITION_TAG = "Morning Paper edition"  # dc:subject of every edition; CWA imports it as a tag


def is_edition(title: str, series: str = "", tags=()) -> bool:
    """True for the paper's own editions (in KOReader's history or, archived via
    cwa_ingest_dir, in the library): never a book to recap, recommend or reread.
    By the marker tag, a "<name> YYYY" series, or a title starting with the paper's names."""
    if EDITION_TAG.lower() in {str(t).lower() for t in tags or ()}:
        return True
    names = {n.strip().lower() for n in (CFG.get("edition_title"), CFG.get("paper_title"), "Morning Paper") if n and n.strip()}
    low, ser = (title or "").strip().lower(), (series or "").strip().lower()
    if any(ser == n or (ser.startswith(n + " ") and ser[len(n) + 1:].isdigit()) for n in names):
        return True
    return any(low.startswith(n) for n in names) or low == str(CFG.get("book_title") or "").lower()


def editions_newest_first(folder: Path) -> list[Path]:
    """Edition EPUBs newest first, by the YYYY-MM-DD in the name (not the whole name: a changed
    edition_title would otherwise sort today's edition last and prune it)."""
    import re

    def key(p: Path):
        m = re.search(r"(\d{4}-\d{2}-\d{2})\.epub$", p.name)
        return (m.group(1) if m else "", p.stat().st_mtime)
    return sorted(folder.glob("*.epub"), key=key, reverse=True)
