# CLAUDE.md: working notes for this repo

A daily personalized "newspaper" EPUB for e-readers. Originally Kobo + Calibre-Web Kobo Sync
(`"delivery": "kobo"`, still works). The active path is **`"delivery": "koreader"`**: a jailbroken
Kindle running KOReader with a custom plugin, a small HTTP server, a local LLM. See
`CLAUDE.local.md` (gitignored) for the owner's environment and current status.

## Pipeline (`scripts/run_daily.py` runs these in order, each step failure-isolated)
1. `fetch_fonts.py`: downloads UnifrakturMaguntia (blackletter masthead) + PT Serif into `<data_dir>/fonts` if missing.
2. `kobo-interests.py`: builds `interests.json` (REGENERATED every run; users edit `config.json`, never this).
   `koreader_reading()` reads `reading/state.json`; current books get `spoiler_sensitive: true`.
   `currently_reading()` skips non-books by path (`is_book()`: KOReader's clipboard highlight exports
   `koreader/clipboard/*.md|.txt` once became "Your reading: … all-books" pages).
   Inputs: `books_reading` (+ their authors; the paper's own editions are skipped), `topics`
   (config; no `genres` any more), `own_media` (`media_dirs` recent additions, dated by newest
   file inside: folder mtimes were bulk-touched). Empty inputs give their
   weight away in proportion; `interest_weights` overrides. `avoid_topics`/`extra_rules` become rules.
3. `gather_candidates.py` → `candidates.jsonl`: `feeds`, `blog_pages` (feed discovery, else link scrape),
   `podcasts` (RSS URL or show name → Apple lookup cached in `podcast_feeds.json`; episodes are
   **prebuilt** from show notes into `prebuilt/` because feed links point at the show homepage),
   web search (LLM writes queries → Kagi `KAGI_API_KEY` → SearXNG fallback; skipped if neither;
   `is_listing()` drops homepages/tag/section pages and /news-style indexes). Dedupes against `seen.jsonl`.
4. `curate.py` → appends URLs to `queue.txt` (~1.5× `articles_per_edition`, rank order; build caps).
   Spoiler guard first (LLM check vs progress; no LLM = drop every mention). Adds a synthetic
   `followed_sources` interest (`followed_sources_weight`) or general feeds all score 0.
   Report in `curation.json` (includes all scores).
5. `book_companion.py`: per book read since last run: find EPUB (KOReader partial MD5, else title
   match ignoring subtitle; Calibre-sent copies never md5-match), slice text from `covered_pct` to
   `percent - companion_safety_pct`, fold long catch-ups into a running summary, one LLM call
   (thinking on) → recap, session summary, key points, people, terms, threads, quotes, recall Q&A,
   tips. Quotes verified verbatim (`verified_quotes`, near-miss repaired via difflib). Author bio
   from Wikipedia only (never model memory: it hallucinated). "Behind the book": search
   (Kagi/SearXNG) → fetch → LLM spoiler check against story-so-far → max 2/day, pool refreshed weekly.
   State: `reading/companion/<md5>.json` (covered_pct, story_so_far, sessions, author_bio, behind_*).
   Every edition gets a page for the book being read: with no new reading or no LLM, `daily_page()`
   builds "Your reading: …" from saved state (`last_companion`, story_so_far; never past
   covered_pct). A same-day rerun never replaces a `full` recap.
   A rerun deletes today's `companion-*` pages for anything no longer a current book.
6. `sports.py`: config `sports: [{"league","follow":[...]}, ...]`. ESPN public site API for team
   leagues (`LEAGUES` map; `"espn": "sport/league"` override), Jolpica/Ergast for F1 + ESPN F1 news.
   Name matching is substring of follow-in-name; abbreviations only by exact match (the "LA" in
   "avalanche" bug).
6b. `briefings.py`: config `briefings: [{"name","feeds","count","focus"}]` → one `pin_top` page per
   section (`pin_order` 2, 3, … after the companion). Feed items ≤ `briefing_max_age_hours`, not in
   `briefings_seen.json` before today, not used by an earlier section this run (`taken`; earlier
   headlines also go in the prompt since outlets word stories differently). LLM call 1 picks/groups
   (prompt insists one event per group: it once merged unrelated stories), call 2 summarises with
   one REQUIRED key per story (with a free-length array the model wrote one summary and stopped).
   Stub descriptions → page fetched for summary input. Feed footers ("The post … appeared first on")
   stripped. Each story carries `<span data-qr="URL">`, which the build turns into a QR PNG.
6c. `weather.py`: `weather: {"zip"}` (zippopotam.us, cached `weather_location.json`) or `lat`/`lon` →
   NWS forecast + alerts → `weather-YYYY-MM-DD.json` → a line under the front-page dateline.
7. `recommend.py`: LLM (thinking OFF; with thinking it burned the token budget and returned
   nothing) suggests books/podcasts/screen/blogs; each routed by its own `kind` (model misfiles)
   and verified: books Hardcover (`HARDCOVER_API_KEY`, GraphQL `search`, untested) → Open Library →
   Wikipedia; podcasts Apple; film/TV Wikipedia (Apple returns nothing for these); blogs live fetch.
   History in `recommendations.json`, never repeated.
8. `shelves.py` ("From your shelves", `shelves.enabled`): two `pin_bottom` pages a day (order 0.5
   unread, 0.6 read; sports 0 and recommendations 1 bracket them), alternating book/author by day.
   Read = CWA "Mark as read" (app.db `book_read_link.read_status = 1`, user `cwa_user` or the one
   with most marks) + KOReader finished (≥99.5%, title match). Books being read are excluded.
   Spoilers: `safe_ids()` = books whose blurb spoils nothing unread (in a series: up to the book
   being read, else up to the next after the last finished); only those descriptions are printed
   or given to the LLM. Unread pick in a series = that next book, never from a series in progress.
   `unsourced_names()` rejects a note naming anything not in the facts (one retry, then no note).
   Facts: metadata.db description/tags/series/cover, Wikipedia (bios; book plot summaries only for
   read books), Open Library bibliography (`sort=editions`: `sort=new` lists reissues as new).
   Read-book pages open with a full synopsis (ending included), cached forever in `synopses/<id>.json`:
   source = companion `story_so_far` (finished in KOReader) → Wikipedia plot/summary sections →
   the EPUB folded in chunks (≤12; never for author-page briefs). No LLM = Wikipedia's text, uncached.
   LLM note optional, schema has a `plan` field before `note` (with thinking off the model planned
   inside the note). Picks remembered 180 days in `shelves.json`; same-day rerun = same picks.
9. `kobo-digest-build.py`: fetch/extract (trafilatura, images on; `broken_reason()` rejects
   HTTP-200 error pages (JS/bot walls, 404 text), non-English text (`lang.not_english()`, a stopword
   heuristic; gather checks title + snippet and, if flagged, confirms on the fetched article before
   dropping; "Behind the book" checks the article only) and fetched pages under 120 words, `paywalled()` rejects
   paid-only previews (Substack `"audience":"only_paid"`, JSON-LD `isAccessibleForFree: false`, <1000 words), so a queued
   spare takes the slot; stored items get the error-page check only: podcast notes are short), build
   `editions/<edition_title> YYYY-MM-DD.epub` (series "Morning Paper YYYY", index MM.DD via `edition_series()`), record `seen.jsonl`, clear queue, prune editions (`editions_keep`, which the plugin mirrors on the device),
   copy the new edition once into `cwa_ingest_dir` (CWA archives it; `cwa_ingested.json` stops same-day rebuild duplicates).
   Editions carry dc:subject "Morning Paper edition" (a CWA tag); `kobo_config.is_edition()` (tag, "<name> YYYY"
   series, or title prefix) keeps them out of `currently_reading`, `library_books` and `shelves.library`.
   `requested.txt` (Kindle link-menu requests) is stored first, bypasses the stale filter and is not
   counted in `articles_per_edition`. QR codes: `_epub_qr()` (segno, 1-bit PNG, not the JPEG path);
   `qr_codes` also puts one in every article header.
   Edition order via `_section_key`: `pin_top` (companion `pin_order` 0, behind-the-book 1, briefings 2+) → news
   in queue order → `pin_bottom` (sports 0, recommendations 1). Images: `embed_images()` → grayscale
   JPEG ≤1000×1300, min side 200px, ≤6/article; local paths allowed (book covers).

Special article JSON (same shape as fetched ones, in `articles/`): url `morning-paper://...`,
`pin_top`/`pin_bottom`, `pin_order`, `published` = today (only today's specials enter an edition). Optional `teaser`:
front-page text instead of the first sentences of `html`. `edition.txt` = "N YYYY-MM-DD": same-day
rebuilds keep the issue number.

## Delivery
- `scripts/paper_server.py` (stdlib, needs `PAPER_TOKEN`): `POST /api/progress` (may carry
  `requests: [url]`), `POST /api/request {url}` → `requested.txt`, `GET /api/manifest`,
  `GET /files/edition/<urlquoted name>`, `GET /files/book/<id>` (CWA shelf `kindle_shelf`), `/health`.
  Manifest URLs MUST be URL-quoted (KOReader sends raw spaces → broken request; that bug happened).
  Shelf books are sent as rewritten copies (`epub_meta.py`, cached in `<data_dir>/bookcache/`):
  title/authors/series/cover from metadata.db + cover.jpg, because CWA/Calibre edits don't reach
  the EPUB file. `find_book_file` also md5-matches these copies.
- `koreader/morningpaper.koplugin/main.lua`: snapshot progress on close/suspend → outbox; on
  wake/Wi-Fi (≥2h apart) flush + download manifest items to `<home>/<edition_title>/` and `Books/`,
  prune old editions. Link menu (`addToExternalLinkDialog`): "Full article in tomorrow's paper" →
  outbox `requests`, flushed now if online. Books: a changed library copy replaces the file in place (same path,
  keeps progress); a book deleted on the device stays deleted only if its record is `verified`;
  downloads retry 3×. Menu: Status, Check connection, Open latest edition, Sync now, Re-download library books, auto-sync
  toggle, Wi-Fi-on-wake, Server URL, Token. All entry points wrapped by `guard()` (a Lua error in a
  menu callback kills KOReader). JSON via rapidjson→json fallback; `extend`→`new` fallback.
  Syntax check: `luajit -bl main.lua`. No KOReader emulator here: test on the device; errors land
  in `koreader/crash.log` (grep `MorningPaper`).

## Library access gotcha
CWA keeps `metadata.db`/`app.db` in **WAL mode**; read-only SQLite over SMB fails ("unable to open
database file") and `immutable=1` would skip the WAL. `koreader_state._ro()` copies db + `-wal`
into `<data_dir>/dbcache/` when mtime/size change and reads the copy. Never write to the library.

## LLM
`scripts/llm.py`: OpenAI-compatible (llama-server router mode), `LLAMA_API_KEY` optional,
`chat_template_kwargs.enable_thinking` per call, `json_schema` response_format. Under a JSON
grammar put a reason field BEFORE a score (else the model copies the previous row's score:
the all-zeros bug). Empty content + finish_reason=length → thinking ate `max_tokens`.
Models are configured per task in `llm_models` (`rank`, `write`). `llm.available()` checks `/v1/models`
(needs the key; `/health` does not, so a wrong key used to look "up").

## Config / run / test
- Config lookup: `KOBO_PAPER_CONFIG` → `./config.json` → repo root. Defaults + comments: `scripts/kobo_config.py`.
- Local run: `KOBO_PAPER_CONFIG=$PWD/config.mac.json .venv/bin/python scripts/run_daily.py`
- Single steps: run any script directly with the same env var.
- Running against the NAS data from the Mac: translate paths in a copy of its config and set
  `db_cache_dir` to a LOCAL dir (SQLite cannot open the db copies on SMB).
- Rebuild today's edition after a code change without re-curating: copy URLs from today's
  `seen.jsonl` rows back into `queue.txt`, empty `seen.jsonl`, run `kobo-digest-build.py`.
- Tests: `.venv/bin/python -m pytest -q` (no network/LLM). `tests/test_koreader.py` uses an `env`
  fixture that re-imports modules against a temp data_dir.
- Deploy: `deploy/truenas/` (Dockerfile + supercronic crontab 05:15 + compose with server and
  scheduler services, library mounted read-only), `deploy/mac/` (LaunchAgent runs `morning-llm.sh` at
  05:06: llama-server + caffeinate for 1 h, then stops the server; pair with `sudo pmset repeat wakeorpoweron MTWRFSU 05:05:00`).
  Inside Docker, `.local` hostnames usually don't resolve: use IPs.

## Ideas queued by the owner (not built)
Interest sources: Jellyfin (watched + unwatched), Navidrome/Feishin and/or Spotify listening, Immich
"on this day" photos on the front page. Keep sources pluggable like `kobo-interests.py` `run()`.
