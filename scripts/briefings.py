#!/usr/bin/env python3
"""Briefing pages: a short roundup of the day's headlines per section (local, national, business).

config.json:
  "briefings": [
    {"name": "Colorado Springs", "feeds": ["https://gazette.com/feed/", ...], "count": 6,
     "focus": "news from Colorado Springs and the Pikes Peak region"},
    {"name": "Business", "feeds": [...], "count": 5}
  ],
  "briefing_max_age_hours": 36

Per section: recent feed items not shown before -> the LLM groups items about the same story,
rates importance and picks `count` stories -> a second call writes a 2-3 sentence summary of
each from the feed text (the page is fetched when the feed gives too little). No LLM: the
newest items, summarised by the feed's own first sentences.

Each story on the page: headline (a link: KOReader's link menu offers "Full article in
tomorrow's paper"), summary, sources, and a QR code placeholder the build turns into an image.
Writes one pinned article per section, after the reading companion and before the news.
"""
import html
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kobo_config import CFG, DATA_DIR  # noqa: E402
import llm  # noqa: E402
from gather_candidates import normalize, strip_html  # noqa: E402

SEEN = DATA_DIR / "briefings_seen.json"
ARTICLES = DATA_DIR / "articles"
UA = {"User-Agent": "Mozilla/5.0 (compatible; morning-paper/1.0)"}
MAX_CANDIDATES = 40     # newest items per section given to the LLM
SEEN_DAYS = 30
PIN_ORDER_START = 2     # companion pages are 0, behind-the-book 1
e = html.escape


def log(msg):
    print(f"{datetime.now():%F %T} briefings: {msg}", flush=True)


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "briefing"


# --- items ------------------------------------------------------------------------------

def _when(entry) -> "datetime | None":
    for k in ("published_parsed", "updated_parsed"):
        t = entry.get(k)
        if t:
            return datetime(*t[:6], tzinfo=timezone.utc)
    return None


# WordPress / syndication footers that feeds append to the description
BOILERPLATE = re.compile(r"The post .{0,300}? appeared first on [^.]{0,80}\.?|This story was originally published by [^.]{0,80}\.(?:\s*Sign up for [^.]{0,120}\.(?:\w+/\w+\.?)?)?", re.I)


def feed_items(url: str) -> list[dict]:
    import feedparser
    r = requests.get(url, headers=UA, timeout=30)
    r.raise_for_status()
    fp = feedparser.parse(r.content)
    site = urlparse(url).netloc.lower().removeprefix("www.").removeprefix("feeds.")
    out = []
    for en in fp.entries:
        link, when = en.get("link"), _when(en)
        if not link or not when:
            continue
        out.append({"url": link, "title": strip_html(en.get("title", ""), 200),
                    "text": BOILERPLATE.sub("", strip_html(en.get("summary", ""), 1200)).strip()[:900],
                    "source": urlparse(link).netloc.lower().removeprefix("www.") or site,
                    "when": when.isoformat()})
    return out


def load_seen() -> dict:
    try:
        return json.loads(SEEN.read_text())
    except (OSError, ValueError):
        return {}


def save_seen(seen: dict, today: str) -> None:
    cutoff = (datetime.fromisoformat(today) - timedelta(days=SEEN_DAYS)).date().isoformat()
    seen = {u: d for u, d in seen.items() if d >= cutoff}
    SEEN.parent.mkdir(parents=True, exist_ok=True)
    SEEN.write_text(json.dumps(seen, indent=0, sort_keys=True))


def candidates(items: list[dict], seen: dict, today: str, now: datetime, max_age_hours: float,
               taken: "set | None" = None) -> list[dict]:
    """Recent, unseen (before today: a same-day rerun may pick the same stories), not used by
    an earlier section in this run (`taken`, normalized URLs and titles), newest first."""
    cutoff = now - timedelta(hours=max_age_hours)
    taken = taken or set()
    out, urls = [], set()
    for it in sorted(items, key=lambda i: i["when"], reverse=True):
        key = normalize(it["url"])
        if key in urls or key in taken or it["title"].lower() in taken or seen.get(key, today) < today:
            continue
        if datetime.fromisoformat(it["when"]) < cutoff:
            continue
        urls.add(key)
        out.append(it)
    return out[:MAX_CANDIDATES]


# --- picking + summaries ----------------------------------------------------------------

PICK_SCHEMA = {
    "type": "object",
    "properties": {"stories": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "items": {"type": "array", "items": {"type": "integer"}},
            "reason": {"type": "string"},
            "importance": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        "required": ["items", "reason", "importance"], "additionalProperties": False}}},
    "required": ["stories"], "additionalProperties": False,
}

def summary_schema(n: int) -> dict:
    """One required field per story: with a free-length array the model stopped after one."""
    keys = [f"story_{i}" for i in range(n)]
    return {"type": "object", "properties": {k: {"type": "string"} for k in keys},
            "required": keys, "additionalProperties": False}


def pick_llm(section: dict, items: list[dict], count: int, covered: "list[str] | None" = None) -> list[list[int]]:
    """Groups of item indices, most important story first. `covered`: headlines already in an
    earlier section today (outlets word the same story differently, so URLs do not match)."""
    lines = "\n".join(f"[{i}] {it['title']} ({it['source']}): {it['text'][:240]}" for i, it in enumerate(items))
    focus = section.get("focus") or f"the most important {section['name']} news of the day"
    avoid = "; ".join(CFG.get("avoid_topics") or [])
    done = "\n".join(f"- {h}" for h in (covered or []))
    prompt = (
        f"You edit the '{section['name']}' briefing of a personal morning newspaper: {focus}.\n"
        f"Below are today's headlines from several outlets. Choose up to {count + 3} distinct "
        "stories a reader would most want to know about: real news that affects people, not "
        "promotions, opinion columns, quizzes, horoscopes, obituaries, lottery results, or sports "
        "(the paper has its own sports page). Leave out stories outside the section's focus."
        + (f" Leave out: {avoid}." if avoid else "")
        + "\nUsually a story is ONE item. List several items for a story only when they report the "
        "very same event (e.g. two outlets on the same court ruling); never group different events "
        "on a similar subject. When unsure, keep them separate.\n"
        + (f"These stories are already in an earlier section today; do not pick them again:\n{done}\n" if done else "")
        + "For each story give the item numbers, a short reason, then importance 1-10.\n\n" + lines)
    out = llm.chat_json([{"role": "user", "content": prompt}], PICK_SCHEMA, task="rank",
                        think=False, max_tokens=3000)
    groups, used = [], set()
    for s in sorted(out.get("stories", []), key=lambda s: -int(s.get("importance") or 0)):
        g = [i for i in dict.fromkeys(s.get("items") or []) if isinstance(i, int)
             and 0 <= i < len(items) and i not in used]
        if g:
            used.update(g)
            groups.append(g)
    return groups[:count]


def pick_plain(items: list[dict], count: int) -> list[list[int]]:
    """Newest first, taking turns between outlets so one busy feed does not fill the page."""
    by_source: dict = {}
    for i, it in enumerate(items):
        by_source.setdefault(it["source"], []).append(i)
    picks, queues = [], list(by_source.values())
    while len(picks) < count and any(queues):
        for q in queues:
            if q and len(picks) < count:
                picks.append([q.pop(0)])
    return picks


def first_sentences(text: str, n: int = 2, limit: int = 320) -> str:
    parts = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    out = " ".join(parts[:n]).strip()
    return out if len(out) <= limit else out[:limit].rsplit(" ", 1)[0] + "…"


def page_text(url: str, words: int = 400) -> str:
    """Opening of the article itself, for stories whose feed text is a stub."""
    try:
        import trafilatura
        r = requests.get(url, headers=UA, timeout=20)
        if r.status_code != 200:
            return ""
        text = trafilatura.extract(r.text, include_comments=False, include_tables=False) or ""
        return " ".join(text.split()[:words])
    except Exception:
        return ""


def summarize_llm(section: dict, stories: list[list[dict]]) -> dict:
    blocks = []
    for n, group in enumerate(stories):
        parts = []
        for it in group:
            text = it["text"]
            if len(text.split()) < 25:
                text = page_text(it["url"]) or text
            parts.append(f"{it['title']} ({it['source']}): {text[:1500]}")
        blocks.append(f"story_{n}\n" + "\n".join(parts))
    prompt = (
        f"Write the '{section['name']}' news briefing. For each story below, write a 2-3 sentence "
        "summary in plain wire-service style: what happened and the key details (who, where, "
        "numbers). The story is the FIRST item; use the other items only for details of that same "
        "event and ignore anything else they mention. Use only facts stated in the text given; do "
        "not add names, numbers or context that are not there. No headline, no opinion, no "
        "commentary on what it means or signals. If the text is thin, write one sentence.\n\n"
        + "\n\n".join(blocks))
    out = llm.chat_json([{"role": "user", "content": prompt}], summary_schema(len(stories)),
                        task="write", think=False, max_tokens=4000)
    return {i: out[f"story_{i}"].strip() for i in range(len(stories))
            if isinstance(out.get(f"story_{i}"), str) and out[f"story_{i}"].strip()}


# --- page -------------------------------------------------------------------------------

def story_html(group: list[dict], summary: str) -> str:
    lead = group[0]
    sources = list(dict.fromkeys(it["source"] for it in group))
    first = {}
    for it in group[1:]:
        if it["source"] != lead["source"]:
            first.setdefault(it["source"], it)
    also = "".join(f" · <a href='{e(it['url'], quote=True)}'>{e(src)}</a>" for src, it in first.items())
    return (
        "<table style='width:100%;border-collapse:collapse;margin:0 0 .9em 0'><tr>"
        f"<td style='width:22%;vertical-align:top;padding:0 .6em 0 0'><span data-qr=\"{e(lead['url'], quote=True)}\"></span></td>"
        "<td style='vertical-align:top'>"
        f"<p style='margin:0 0 .2em 0;font-weight:bold'><a href='{e(lead['url'], quote=True)}'>{e(lead['title'])}</a></p>"
        f"<p style='margin:0 0 .2em 0'>{e(summary)}</p>"
        f"<p style='margin:0;font-size:.8em'><em>{e(sources[0])}</em>{also}</p>"
        "</td></tr></table>")


def build_section(section: dict, seen: dict, today: str, now: datetime, use_llm: bool,
                  taken: "set | None" = None) -> "tuple[str, list[dict]] | None":
    count = int(section.get("count") or 6)
    items = []
    for url in section.get("feeds") or []:
        try:
            items += feed_items(url)
        except Exception as ex:
            log(f"{section['name']}: feed failed {url}: {type(ex).__name__}: {ex}")
    pool = candidates(items, seen, today, now, float(CFG.get("briefing_max_age_hours") or 36), taken)
    if not pool:
        log(f"{section['name']}: nothing new")
        return None
    groups, summaries = None, {}
    if use_llm:
        try:
            covered = sorted(t for t in (taken or set()) if not t.startswith("http"))
            groups = pick_llm(section, pool, count, covered)
            stories = [[pool[i] for i in g] for g in groups]
            summaries = summarize_llm(section, stories)
        except llm.LLMError as ex:
            log(f"{section['name']}: LLM failed ({ex}); using the newest headlines")
            groups, summaries = None, {}
    if not groups:
        groups = pick_plain(pool, count)
    stories = [[pool[i] for i in g] for g in groups]
    if taken is not None:
        for g in stories:
            for it in g:
                taken.update({normalize(it["url"]), it["title"].lower()})
    body = "".join(story_html(g, summaries.get(n) or first_sentences(g[0]["text"]))
                   for n, g in enumerate(stories))
    return body, [g[0] for g in stories]


def main() -> int:
    sections = CFG.get("briefings") or []
    if not sections:
        return 0
    now = datetime.now(timezone.utc)
    today = datetime.now().date().isoformat()
    ARTICLES.mkdir(parents=True, exist_ok=True)
    use_llm = llm.available()
    seen = load_seen()
    taken: set = set()  # stories used by an earlier section today (BBC World and Business overlap)
    for n, section in enumerate(sections):
        if not section.get("name") or not section.get("feeds"):
            log(f"skipped briefing #{n + 1}: needs a name and feeds")
            continue
        path = ARTICLES / f"briefing-{slugify(section['name'])}-{today}.json"
        if path.exists() and not use_llm:
            try:
                if json.loads(path.read_text()).get("llm"):
                    log(f"{section['name']}: keeping today's LLM briefing")
                    continue
            except (OSError, ValueError):
                pass
        built = build_section(section, seen, today, now, use_llm, taken)
        if not built:
            continue
        body, leads = built
        for it in leads:
            seen[normalize(it["url"])] = today
        art = {"url": f"morning-paper://briefing/{slugify(section['name'])}/{today}",
               "title": section["name"], "domain": "Briefing", "published": today,
               "saved": now.isoformat(), "image": None, "pin_top": True,
               "pin_order": PIN_ORDER_START + n, "llm": use_llm,
               "teaser": " · ".join(it["title"] for it in leads[:3]),
               "html": f"<p><em>{len(leads)} stories · scan a code to read one on your phone</em></p>" + body}
        path.write_text(json.dumps(art, ensure_ascii=False))
        log(f"{section['name']}: wrote {len(leads)} stories" + ("" if use_llm else " (no LLM)"))
    save_seen(seen, today)
    return 0


if __name__ == "__main__":
    sys.exit(main())
