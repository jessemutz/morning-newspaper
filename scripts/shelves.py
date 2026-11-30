#!/usr/bin/env python3
""""From your shelves": two pages a day about books you already own.

  * one about something UNREAD in your library: a book (next in a series you are reading through,
    another book by an author you have read, something on the Kindle shelf...) or an author whose
    books you own but have not read yet;
  * one about something you have READ: a book to look back on, or one of your authors, with what
    else they have written.

The two alternate between a book and an author day by day (one of each every day). Facts come
from the library (metadata.db: description, series, tags, cover), Wikipedia (author bios; plot
summaries only for books you have read) and Open Library (bibliographies). The LLM, when it is up,
only writes a short "why this, why now" from those facts; without it the pages still print.

Read status: CWA's "Mark as read" (app.db book_read_link, read_status 1), plus books KOReader
reports finished, matched to the library by title. Books you are reading right now are left out.
Picks are remembered in shelves.json and not repeated until the pool runs out.

config.json: "shelves": {"enabled": true}, "cwa_user": "" (empty = the CWA user with the most
read marks).
"""
import html
import json
import random
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kobo_config import CFG, DATA_DIR  # noqa: E402
import koreader_state as ks  # noqa: E402
import llm  # noqa: E402
from book_companion import author_bio  # noqa: E402
from recommend import norm, same_title, wikipedia  # noqa: E402

HISTORY = DATA_DIR / "shelves.json"
ARTICLES = DATA_DIR / "articles"
UA = {"User-Agent": "Mozilla/5.0 (compatible; morning-paper/1.0)"}
REPEAT_AFTER_DAYS = 180
e = html.escape


def log(msg):
    print(f"{datetime.now():%F %T} shelves: {msg}", flush=True)


# --- the library -------------------------------------------------------------------------------

def _text(comment_html: str, max_words: int = 260) -> list[str]:
    """Calibre's description (HTML) as plain paragraphs, capped."""
    if not comment_html:
        return []
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", comment_html)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    paras = [" ".join(p.split()) for p in s.split("\n") if p.strip()]
    out, n = [], 0
    for p in paras:
        w = p.split()
        if n + len(w) > max_words:
            if n < max_words // 2:
                out.append(" ".join(w[: max_words - n]) + " …")
            break
        out.append(p)
        n += len(w)
    return out


def library() -> list[dict]:
    """Every book in metadata.db (any format): title, authors, series, tags, description, cover."""
    lib = Path(CFG["calibre_library"])
    db = lib / "metadata.db"
    if not db.exists():
        return []
    c = ks._ro(db)
    rows = c.execute("""
        SELECT b.id, b.title, b.path, b.has_cover, b.series_index, b.pubdate,
               (SELECT group_concat(a.name, '|') FROM authors a
                  JOIN books_authors_link l ON l.author = a.id WHERE l.book = b.id),
               (SELECT s.name FROM series s JOIN books_series_link l ON l.series = s.id WHERE l.book = b.id),
               (SELECT group_concat(t.name, '|') FROM tags t
                  JOIN books_tags_link l ON l.tag = t.id WHERE l.book = b.id),
               (SELECT text FROM comments WHERE book = b.id)
        FROM books b""").fetchall()
    c.close()
    paper = CFG["edition_title"].lower()
    out = []
    for bid, title, rel, has_cover, idx, pub, authors, series, tags, desc in rows:
        if not title or title.lower().startswith(paper) or title == "Read Later":
            continue
        year = (pub or "")[:4]
        out.append({
            "id": bid, "title": title, "authors": [a for a in (authors or "").split("|") if a],
            "series": series or "", "series_index": idx if series else None,
            "tags": [t for t in (tags or "").split("|") if t], "desc": desc or "",
            "year": year if year.isdigit() and int(year) > 1000 else "",
            "cover": str(lib / rel / "cover.jpg") if has_cover and (lib / rel / "cover.jpg").exists() else None,
        })
    return out


def read_ids(books: list[dict]) -> set[int]:
    """Books marked read in CWA, plus books KOReader reports finished."""
    done = set()
    app_db = CFG.get("cwa_app_db")
    if app_db and Path(app_db).exists():
        c = ks._ro(app_db)
        user = CFG.get("cwa_user") or ""
        if user:
            row = c.execute("SELECT id FROM user WHERE name = ?", (user,)).fetchone()
            uid = row[0] if row else None
        else:
            row = c.execute("SELECT user_id FROM book_read_link WHERE read_status = 1 "
                            "GROUP BY user_id ORDER BY count(*) DESC LIMIT 1").fetchone()
            uid = row[0] if row else None
        if uid is not None:
            done |= {r[0] for r in c.execute(
                "SELECT book_id FROM book_read_link WHERE user_id = ? AND read_status = 1", (uid,))}
        c.close()
    for b in ks.load_state().values():
        if (b.get("percent") or 0) >= 0.995:
            done |= {x["id"] for x in books if same_title(x["title"], b.get("title") or "")}
    return done


def reading_ids(books: list[dict]) -> set[int]:
    """Books KOReader says you are reading now (left out of both pages)."""
    cur = ks.currently_reading(days=60)
    return {x["id"] for x in books for b in cur if same_title(x["title"], b.get("title") or "")}


def shelf_ids() -> set[int]:
    try:
        return {b["id"] for b in ks.shelf_books()}
    except Exception:
        return set()


# --- picking -------------------------------------------------------------------------------------

def _recent(hist: dict, side: str, key: str, today: str) -> bool:
    day = hist.get(side, {}).get(key)
    if not day:
        return False
    return (datetime.fromisoformat(today) - datetime.fromisoformat(day)).days < REPEAT_AFTER_DAYS


def _series_label(b: dict) -> str:
    if not b["series"]:
        return ""
    idx = b["series_index"]
    n = (str(int(idx)) if idx == int(idx) else str(idx)) if idx is not None else ""
    return f"{b['series']} #{n}" if n else b["series"]


def safe_ids(books: list[dict], done: set, skip: set) -> set[int]:
    """Books whose description cannot spoil anything you have not read yet.

    Outside a series: all of them. In a series, a blurb gives away the books before it, so only
    books up to your place count: up to the one you are reading now, or else up to the next one
    after the last you finished (books before a finished one count as read: probably read before
    you started marking). Books you have read are always safe."""
    by_series = {}
    for b in books:
        if b["series"]:
            by_series.setdefault(b["series"], []).append(b)
    safe = {b["id"] for b in books if not b["series"] or b["id"] in done}
    for bs in by_series.values():
        idx = lambda b: b["series_index"] or 0  # noqa: E731
        reading = [idx(b) for b in bs if b["id"] in skip]
        if reading:
            limit = min(reading)
        else:
            last = max([idx(b) for b in bs if b["id"] in done], default=None)
            later = sorted(idx(b) for b in bs if last is None or idx(b) > last)
            limit = later[0] if later else float("inf")
        safe |= {b["id"] for b in bs if idx(b) <= limit}
    return safe


def unread_books(books, done, skip, shelf) -> list[tuple[float, dict, str]]:
    """(score, book, why) for unread books, best first. Within a series only the first unread
    book counts, so a blurb never gives away a book you skipped."""
    read_authors = {a for b in books if b["id"] in done for a in b["authors"]}
    read_tags = {}
    for b in books:
        if b["id"] in done:
            for t in b["tags"]:
                read_tags[t] = read_tags.get(t, 0) + 1
    # In a series only the next book counts: the one after the last you finished (an earlier
    # unmarked one was most likely read before you started marking). Never from a series you are
    # in the middle of: the next book's blurb gives away the end of the one you are reading.
    safe = safe_ids(books, done, skip)
    busy = {b["series"] for b in books if b["series"] and b["id"] in skip}
    last_read = {}
    for b in books:
        if b["series"] and b["id"] in done:
            last_read[b["series"]] = max(last_read.get(b["series"], -1), b["series_index"] or 0)
    out = []
    for b in books:
        if b["id"] in done or b["id"] in skip:
            continue
        if b["series"] and (b["series"] in busy or b["id"] not in safe
                            or (b["series_index"] or 0) <= last_read.get(b["series"], -1)):
            continue
        score, why = 0.0, []
        prev = [x for x in books if b["series"] and x["series"] == b["series"] and x["id"] in done]
        if prev:
            last = max(prev, key=lambda x: x["series_index"] or 0)
            score += 3
            why.append(f"You have read {e(last['title'])} ({e(_series_label(last))}); this is next in the series.")
        elif b["series"] and (b["series_index"] or 1) <= 1:
            score += 0.5
        by = [a for a in b["authors"] if a in read_authors]
        if by:
            n = len([x for x in books if x["id"] in done and by[0] in x["authors"]])
            score += 2
            if not prev:
                why.append(f"You have read {n} book{'s' if n != 1 else ''} by {e(by[0])}.")
        if b["id"] in shelf:
            score += 1
            why.append("It is already on your Kindle shelf.")
        score += min(1.5, sum(read_tags.get(t, 0) for t in b["tags"]) / 20)
        out.append((score, b, " ".join(why)))
    return out


def pick(cands: list[tuple[float, dict, str]], rnd: random.Random, top: int = 6):
    """A random pick among the best few, so the page does not show the same top scorer forever."""
    if not cands:
        return None
    cands = sorted(cands, key=lambda x: (-x[0], x[1]["title"]))[:top]
    return rnd.choice(cands)


# --- outside facts -------------------------------------------------------------------------------

JUNK = re.compile(r"\b(set|box(ed)?|collection|books? \d|omnibus|bundle|summary of|study guide|"
                  r"trilogy|series)\b", re.I)


def bibliography(author: str, owned: list[str], limit: int = 6) -> list[dict]:
    """English works by the author from Open Library, newest first, minus what you own."""
    try:
        r = requests.get("https://openlibrary.org/search.json", headers=UA, timeout=20, params={
            "author": author, "sort": "editions", "limit": 40,
            "fields": "title,first_publish_year,author_name,language,edition_count"})
        docs = r.json().get("docs", []) if r.status_code == 200 else []
    except (requests.RequestException, ValueError):
        return []
    surname = author.split()[-1].lower()
    owned_n = {norm(t) for t in owned}
    works = {}  # best-known first (most editions); dated by the earliest record of the title
    for d in docs:
        t = d.get("title") or ""
        if not t or JUNK.search(t) or "eng" not in (d.get("language") or []):
            continue
        if not any(surname in (a or "").lower() for a in d.get("author_name") or []):
            continue
        if norm(t) in owned_n or any(same_title(t, o) for o in owned):
            continue
        k, y = norm(t), d.get("first_publish_year")
        if k not in works or (y and (not works[k]["year"] or y < works[k]["year"])):
            works[k] = {"title": t, "year": y}
    return list(works.values())[:limit]


# "plan" first: with thinking off the model plans inside its answer; give that a field of its own
NOTE = {"type": "object", "properties": {"plan": {"type": "string"}, "note": {"type": "string"}},
        "required": ["plan", "note"]}


def llm_note(kind: str, facts: str) -> str:
    """One short paragraph from the given facts only. Empty if the LLM is down or fails."""
    asks = {
        "unread-book": "Write 3-4 sentences on why this unread book could be a good next read for this reader. "
                       "Use ONLY the description given: reveal nothing about the plot beyond it.",
        "read-book": "Write 3-5 sentences that invite the reader to look back on a book they have finished: "
                     "what it is about at heart, a question worth sitting with, and how it connects to what "
                     "they are reading now. Use only the facts given; do not invent plot details.",
        "unread-author": "Write 3-4 sentences introducing this author to a reader who owns their books but has "
                         "not read them yet, and suggest which owned book to start with and why. Use only the "
                         "facts given; reveal nothing about plots beyond the descriptions.",
        "read-author": "Write 3-4 sentences about this author for a reader who has read some of their books: "
                       "what ties the work together and what to read next from the lists given. Use only the "
                       "facts given.",
    }
    rule = ("Never name a character, event, place or twist of any book: speak only of titles, "
            "kinds of book and what the descriptions say. ") if kind != "read-book" else (
            "Say nothing about later books in its series. ")
    prompt = (f"{asks[kind]} {rule}Plain prose, no headings, no lists, no flattery. Put any planning in "
              f"\"plan\" (one or two sentences); \"note\" is printed as is, addressed to the reader as "
              f"\"you\".\n\n{facts}\n\n"
              f"What the reader is reading now: {now_reading() or 'unknown'}")
    msgs = [{"role": "user", "content": prompt}]
    for _ in range(2):
        try:
            out = llm.chat_json(msgs, NOTE, task="write", think=False, max_tokens=3000, temperature=0.6)
        except Exception as ex:  # LLMError, schema problems: print the page without the note
            log(f"no note ({kind}): {type(ex).__name__}: {str(ex)[:120]}")
            return ""
        note = (out.get("note") or "").strip()
        extra = unsourced_names(note, prompt)
        if not extra:
            return note
        # A name that is not in the facts came from the model's memory: a possible spoiler
        log(f"note ({kind}) named {', '.join(extra)}: not in the facts; asking again")
        msgs = [*msgs[:1], {"role": "assistant", "content": json.dumps(out)},
                {"role": "user", "content": f"Rewrite the note without {', '.join(extra)}: use no name "
                                            "that is not in the facts above."}]
    log(f"no note ({kind}): kept naming things from outside the facts")
    return ""


COMMON = {"I", "You", "Your", "If", "As", "In", "It", "Its", "This", "That", "These", "Those", "The",
          "A", "An", "And", "But", "Or", "For", "With", "While", "When", "Since", "Both", "Each",
          "Where", "What", "Why", "How", "Here", "There", "Start", "Read", "Book", "Books", "Series",
          "God", "English", "American", "British", "Christian"}


def unsourced_names(note: str, facts: str) -> list[str]:
    """Capitalised words inside sentences that appear nowhere in the facts (sentence starts and
    common words aside): names the model brought in from memory."""
    out = []
    for m in re.finditer(r"(?<![.!?:]\s)(?<!^)\b([A-Z][a-z'’]+(?:\s+[A-Z][a-z'’]+)*)", note):
        for w in m.group(1).split():
            w = w.rstrip("'’s").rstrip("'’") or w
            if w not in COMMON and w not in facts and w not in out:
                out.append(w)
    return out


_NOW = None


def now_reading() -> str:
    global _NOW
    if _NOW is None:
        cur = ks.currently_reading(days=60)
        _NOW = "; ".join(f"{b.get('title')} by {b.get('authors')}" for b in cur[:2])
    return _NOW


# --- pages ---------------------------------------------------------------------------------------

def _meta_line(b: dict) -> str:
    bits = [", ".join(b["authors"]), _series_label(b), b["year"]]
    return " &middot; ".join(e(x) for x in bits if x)


def _tags(b: dict) -> str:
    tags = [t for t in b["tags"] if t.lower() not in ("fiction", "nonfiction", "general")][:5]
    return f"<p style='color:#333'>Shelved under: {e(', '.join(tags))}</p>" if tags else ""


def _book_list(books: list[dict], done: set) -> str:
    items = []
    for b in sorted(books, key=lambda x: (x["series"], x["series_index"] or 0, x["title"])):
        mark = "read" if b["id"] in done else "unread"
        s = f" ({e(_series_label(b))})" if b["series"] else ""
        items.append(f"<li><b>{e(b['title'])}</b>{s}: {mark}</li>")
    return "<ul>" + "".join(items) + "</ul>"


def book_page(b: dict, why: str, side: str, books: list[dict], done: set, llm_up: bool) -> dict:
    parts = [f"<p><em>{_meta_line(b)}</em></p>"]
    if why:
        parts.append(f"<p>{why}</p>")
    desc = _text(b["desc"])
    wiki = None
    if side == "read":  # a plot summary is fine for a book you have finished
        wiki = wikipedia(b["title"], f"{b['authors'][0] if b['authors'] else ''} novel book")
        if wiki and not re.search(r"novel|book|memoir|non-?fiction|collection|series|story", f"{wiki['desc']} {wiki['extract'][:300]}", re.I):
            wiki = None
    if llm_up:
        facts = (f"Book: {b['title']} by {', '.join(b['authors'])}" + (f" ({_series_label(b)})" if b["series"] else "")
                 + f"\nTags: {', '.join(b['tags'])}\nDescription: {' '.join(desc)}"
                 + (f"\nWikipedia: {wiki['extract']}" if wiki else ""))
        note = llm_note(f"{side}-book", facts)
        if note:
            parts.append(f"<h2>{'Why it, why now' if side == 'unread' else 'A second look'}</h2><p>{e(note)}</p>")
    if desc:
        parts.append("<h2>From the book&rsquo;s description</h2>" + "".join(f"<p>{e(p)}</p>" for p in desc))
    if wiki and wiki.get("extract"):
        parts.append(f"<h2>About the book</h2><p>{e(wiki['extract'])}</p><p style='color:#333'>From Wikipedia</p>")
    parts.append(_tags(b))
    if b["series"]:
        rest = [x for x in books if x["series"] == b["series"] and x["id"] != b["id"]]
        if rest:
            parts.append(f"<h2>{e(b['series'])} in your library</h2>" + _book_list(rest + [b], done))
    a = b["authors"][0] if b["authors"] else ""
    others = [x for x in books if a and a in x["authors"] and x["id"] != b["id"] and x["series"] != b["series"]]
    if others:
        parts.append(f"<h2>More by {e(a)} in your library</h2>" + _book_list(others, done))
    if side == "unread" and b["id"] not in shelf_ids() and CFG.get("cwa_app_db"):
        parts.append(f"<p><em>Want it on the Kindle? Add it to the &ldquo;{e(CFG['kindle_shelf'])}&rdquo; "
                     "shelf in Calibre-Web and it arrives with the next sync.</em></p>")
    teaser = html.unescape(re.sub(r"<[^>]+>", "", why)) or " ".join(
        re.split(r"(?<=[.!?])\s+", desc[0])[:2] if desc else [])
    return {"title": b["title"], "image": b["cover"], "html": "".join(p for p in parts if p),
            "teaser": teaser, "key": f"book:{b['id']}"}


def author_page(a: str, side: str, books: list[dict], done: set, llm_up: bool,
                safe: "set | None" = None) -> "dict | None":
    bio = author_bio(a)
    if not bio or not bio.get("text"):
        return None
    mine = sorted((b for b in books if a in b["authors"]),
                  key=lambda b: (b["series"], b["series_index"] or 0, b["title"]))
    bib = bibliography(a, [b["title"] for b in mine])
    parts = []
    n_read = len([b for b in mine if b["id"] in done])
    parts.append(f"<p><em>You own {len(mine)} book{'s' if len(mine) != 1 else ''} by {e(a)}"
                 + (f" and have read {n_read}" if n_read else ", none of them read yet") + ".</em></p>")
    if llm_up:
        facts = (f"Author: {a}\nWikipedia: {bio['text']}\nOwned books:\n"
                 + "\n".join(f"- {b['title']}" + (f" ({_series_label(b)})" if b["series"] else "")
                             + f" [{'read' if b['id'] in done else 'unread'}]: "
                             + (" ".join(_text(b["desc"], 80)) if safe is None or b["id"] in safe
                                else "(later in a series the reader has not reached; say nothing about it "
                                     "beyond its title)")
                             for b in mine[:8])
                 + ("\nOther works (not owned): " + "; ".join(f"{w['title']} ({w['year']})" for w in bib) if bib else ""))
        note = llm_note(f"{side}-author", facts)
        if note:
            parts.append(f"<h2>{'Where to start' if side == 'unread' else 'Why they matter to you'}</h2><p>{e(note)}</p>")
    parts.append(f"<h2>About {e(a)}</h2><p>{e(bio['text'])}</p><p style='color:#333'>From Wikipedia</p>")
    parts.append("<h2>On your shelves</h2>" + _book_list(mine, done))
    if bib:
        parts.append("<h2>Also by " + e(a) + "</h2><ul>" + "".join(
            f"<li><b>{e(w['title'])}</b>{' (' + str(w['year']) + ')' if w.get('year') else ''}</li>" for w in bib)
            + "</ul><p style='color:#333'>Best known first, from Open Library; not in your library</p>")
    cover = next((b["cover"] for b in mine if b["cover"]), None)
    teaser = bio["text"].split(". ")[0] + "."
    return {"title": a, "image": cover, "html": "".join(parts), "teaser": teaser, "key": f"author:{a}"}


# --- main ----------------------------------------------------------------------------------------

def build_side(side: str, mode: str, books, done, skip, shelf, hist, today, rnd, llm_up) -> "dict | None":
    def fresh(key):
        return not _recent(hist, side, key, today)

    def by_book():
        if side == "unread":
            cands = unread_books(books, done, skip, shelf)
        else:
            cands = [(0.0, b, "") for b in books if b["id"] in done and b["id"] not in skip]
        cands = [c for c in cands if fresh(f"book:{c[1]['id']}")] or cands
        p = pick(cands, rnd)
        return book_page(p[1], p[2], side, books, done, llm_up) if p else None

    def by_author():
        authors = {}
        for b in books:
            for a in b["authors"][:1]:
                authors.setdefault(a, []).append(b)
        if side == "unread":
            pool = [a for a, bs in authors.items() if not any(b["id"] in done for b in bs)
                    and not any(b["id"] in skip for b in bs)]
        else:
            pool = [a for a, bs in authors.items() if any(b["id"] in done for b in bs)]
        pool = [a for a in pool if a.lower() not in ("unknown", "various")]
        pool = [a for a in pool if fresh(f"author:{a}")] or pool
        rnd.shuffle(pool)
        pool.sort(key=lambda a: -len(authors[a]))  # authors you own more of first (stable shuffle)
        for a in pool[:5]:  # the first with a Wikipedia bio
            page = author_page(a, side, books, done, llm_up, safe_ids(books, done, skip))
            if page:
                return page
        return None

    order = [by_book, by_author] if mode == "book" else [by_author, by_book]
    for f in order:
        page = f()
        if page:
            return page
    return None


def main() -> int:
    opts = {"enabled": True, **(CFG.get("shelves") or {})}
    if not opts["enabled"]:
        return 0
    books = library()
    if not books:
        log("no library (calibre_library/metadata.db not found)")
        return 0
    done = read_ids(books)
    skip = reading_ids(books)
    shelf = shelf_ids()
    now = datetime.now(timezone.utc)
    today = datetime.now().date().isoformat()
    try:
        hist = json.loads(HISTORY.read_text())
    except (OSError, ValueError):
        hist = {}
    # a same-day rerun keeps today's picks out of the "recent" check, so it picks the same again
    for side in ("unread", "read"):
        hist[side] = {k: d for k, d in hist.get(side, {}).items() if d != today}
    llm_up = llm.available()
    rnd = random.Random(today)
    day_no = datetime.fromisoformat(today).toordinal()
    modes = {"unread": "book" if day_no % 2 == 0 else "author"}
    modes["read"] = "author" if modes["unread"] == "book" else "book"
    log(f"{len(books)} books, {len(done)} read, {len(skip)} being read; today: unread {modes['unread']}, "
        f"read {modes['read']}")
    for order, side in ((0.5, "unread"), (0.6, "read")):
        if side == "read" and not done:
            log("nothing marked read yet (CWA: Mark as read); no 'read' page")
            continue
        try:
            page = build_side(side, modes[side], books, done, skip, shelf, hist, today, rnd, llm_up)
        except Exception as ex:
            log(f"{side} page failed: {type(ex).__name__}: {str(ex)[:200]}")
            continue
        if not page:
            log(f"nothing to show for {side}")
            continue
        hist.setdefault(side, {})[page["key"]] = today
        label = "Unread on your shelves" if side == "unread" else "Read and remembered"
        art = {"url": f"morning-paper://shelves/{side}/{today}", "title": f"From your shelves: {page['title']}",
               "domain": label, "published": today, "saved": now.isoformat(), "image": page["image"],
               "pin_bottom": True, "pin_order": order, "html": page["html"], "teaser": page["teaser"]}
        ARTICLES.mkdir(parents=True, exist_ok=True)
        (ARTICLES / f"shelves-{side}-{today}.json").write_text(json.dumps(art, ensure_ascii=False))
        log(f"wrote {side} page: {page['key']}")
    HISTORY.write_text(json.dumps(hist, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
