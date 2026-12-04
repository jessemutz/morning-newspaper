#!/usr/bin/env python3
"""Today's forecast for the front page, from the US National Weather Service (no API key).

config.json, either a US zip code or coordinates ("name" is optional: the label on the page):
  "weather": {"zip": "80920"}
  "weather": {"name": "Colorado Springs", "lat": 38.83, "lon": -104.82}
A zip code is looked up once (zippopotam.us, no key) and cached in weather_location.json.

Writes <data_dir>/weather-YYYY-MM-DD.json: {"name", "line", "alerts": [...]}. The build draws
`line` (and any alerts) under the front page dateline; no file = no weather line.
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kobo_config import CFG, DATA_DIR  # noqa: E402

API = "https://api.weather.gov"
# NWS asks API clients for an identifying User-Agent; a generic one, no personal contact.
UA = {"User-Agent": "morning-paper/1.0 (personal e-reader newspaper)", "Accept": "application/geo+json"}


def log(msg):
    print(f"{datetime.now():%F %T} weather: {msg}", flush=True)


def get(url: str, **params) -> dict:
    r = requests.get(url, headers=UA, params=params or None, timeout=30)
    r.raise_for_status()
    return r.json()


def locate(w: dict) -> "tuple[float, float, str] | None":
    """(lat, lon, place name) from config: coordinates as given, else the zip code's centre."""
    if w.get("lat") and w.get("lon"):
        return float(w["lat"]), float(w["lon"]), ""
    zipcode = str(w.get("zip") or "").strip()
    if not zipcode:
        return None
    cache = DATA_DIR / "weather_location.json"
    try:
        c = json.loads(cache.read_text())
        if c.get("zip") == zipcode:
            return c["lat"], c["lon"], c.get("place", "")
    except (OSError, ValueError, KeyError):
        pass
    r = requests.get(f"https://api.zippopotam.us/us/{zipcode}", timeout=20)
    if r.status_code == 404:
        log(f"unknown zip code {zipcode}")
        return None
    r.raise_for_status()
    place = r.json()["places"][0]
    c = {"zip": zipcode, "lat": float(place["latitude"]), "lon": float(place["longitude"]),
         "place": place.get("place name", "")}
    cache.write_text(json.dumps(c))
    return c["lat"], c["lon"], c["place"]


def summary_line(periods: list[dict]) -> str:
    """'HIGH 45° · LOW 25° · MOSTLY SUNNY' from the forecast periods. Before dawn the first
    period can be the night: then the low comes first and the forecast is the day's."""
    day = next((p for p in periods if p.get("isDaytime")), None)
    first = periods[0] if periods else None
    night = None
    if first and not first.get("isDaytime"):
        night = first
    elif day:
        later = periods[periods.index(day) + 1:]
        night = next((p for p in later if not p.get("isDaytime")), None)
    parts = []
    if day:
        parts.append(f"HIGH {day['temperature']}°")
    if night:
        parts.append(f"LOW {night['temperature']}°")
    sky = (day or first or {}).get("shortForecast")
    if sky:
        parts.append(sky.upper())
    return " · ".join(parts)


def main() -> int:
    w = CFG.get("weather") or {}
    if not w:
        return 0
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now().date().isoformat()
    try:
        loc = locate(w)
    except (requests.RequestException, KeyError, IndexError, ValueError) as ex:
        log(f"zip code lookup failed: {type(ex).__name__}: {ex}")
        return 0
    if not loc:
        log("set weather.zip, or weather.lat and weather.lon")
        return 0
    lat, lon, place = round(loc[0], 4), round(loc[1], 4), loc[2]
    try:
        point = get(f"{API}/points/{lat},{lon}")["properties"]
        periods = get(point["forecast"])["properties"]["periods"]
    except (requests.RequestException, KeyError, ValueError) as ex:
        log(f"forecast failed: {type(ex).__name__}: {ex}")
        return 0
    alerts = []
    try:
        feats = get(f"{API}/alerts/active", point=f"{lat},{lon}").get("features", [])
        alerts = list(dict.fromkeys(f["properties"]["event"] for f in feats if f.get("properties", {}).get("event")))
    except (requests.RequestException, KeyError, ValueError) as ex:
        log(f"alerts failed: {type(ex).__name__}: {ex}")
    city = (point.get("relativeLocation") or {}).get("properties", {}).get("city")
    out = {"name": w.get("name") or place or city or "", "line": summary_line(periods), "alerts": alerts}
    for old in DATA_DIR.glob("weather-*.json"):
        if old.name != f"weather-{today}.json":
            old.unlink(missing_ok=True)
    (DATA_DIR / f"weather-{today}.json").write_text(json.dumps(out, ensure_ascii=False))
    log(f"{out['name']}: {out['line']}" + (f"; alerts: {', '.join(alerts)}" if alerts else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
