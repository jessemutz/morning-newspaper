"""Briefing pages and the weather line. No network, no LLM."""
import json
from datetime import datetime, timedelta, timezone

from test_koreader import env  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
TODAY = "2026-12-03"


def item(n, source="KRDO", hours=2, text="First sentence here. Second one. Third one."):
    return {"url": f"https://{source.lower()}.example/{n}", "title": f"Story {n}", "text": text,
            "source": source, "when": (NOW - timedelta(hours=hours)).isoformat()}


def test_candidates_drop_old_seen_and_taken(env):  # noqa: F811
    b = env("briefings")
    items = [item(1), item(2, hours=50), item(3), item(4), item(1)]
    seen = {b.normalize(item(3)["url"]): "2026-12-01",  # shown before: gone
            b.normalize(item(4)["url"]): TODAY}         # shown today: a rerun may keep it
    taken = {b.normalize(item(1)["url"])}               # used by an earlier section today
    got = b.candidates(items, seen, TODAY, NOW, 36, taken)
    assert [i["title"] for i in got] == ["Story 4"]


def test_plain_pick_alternates_sources_and_summarises(env):  # noqa: F811
    b = env("briefings")
    pool = [item(1, "KRDO"), item(2, "KRDO"), item(3, "KRDO"), item(4, "KOAA")]
    assert b.pick_plain(pool, 3) == [[0], [3], [1]]
    assert b.first_sentences("One. Two! Three?") == "One. Two!"


def test_llm_pick_groups_and_orders(env, monkeypatch):  # noqa: F811
    b = env("briefings")
    pool = [item(i) for i in range(5)]
    monkeypatch.setattr(b.llm, "chat_json", lambda *a, **k: {"stories": [
        {"items": [4], "reason": "minor", "importance": 3},
        {"items": [0, 2, 99], "reason": "big", "importance": 9},   # 99: out of range
        {"items": [2], "reason": "dup", "importance": 8}]})         # 2 already used
    assert b.pick_llm({"name": "Local"}, pool, 5) == [[0, 2], [4]]


def test_section_page_and_article(env, monkeypatch):  # noqa: F811
    b = env("briefings")
    b.CFG["briefings"] = [{"name": "Colorado Springs", "feeds": ["https://feed.example/rss"], "count": 2}]
    monkeypatch.setattr(b, "feed_items", lambda url: [item(1), item(2, "KOAA")])
    monkeypatch.setattr(b.llm, "available", lambda: False)
    monkeypatch.setattr(b, "datetime", type("D", (datetime,), {"now": staticmethod(lambda tz=None: NOW)}))
    assert b.main() == 0
    art = json.loads((b.ARTICLES / f"briefing-colorado-springs-{TODAY}.json").read_text())
    assert art["pin_top"] and art["pin_order"] == 2 and art["published"] == TODAY
    assert art["html"].count('data-qr="https://') == 2 and "First sentence here. Second one." in art["html"]
    assert set(json.loads(b.SEEN.read_text()).values()) == {TODAY}


def test_weather_line_day_and_night_first(env):  # noqa: F811
    w = env("weather")
    day = {"isDaytime": True, "temperature": 45, "shortForecast": "Mostly Sunny"}
    night = {"isDaytime": False, "temperature": 22, "shortForecast": "Clear"}
    assert w.summary_line([day, night]) == "HIGH 45° · LOW 22° · MOSTLY SUNNY"
    assert w.summary_line([night, day]) == "HIGH 45° · LOW 22° · MOSTLY SUNNY"
    assert w.summary_line([]) == ""
