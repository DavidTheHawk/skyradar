#!/usr/bin/env python3
"""SkyRadar: Live-Luftraum aus mehreren offenen Quellen. Nur für private Nutzung.

Start: python3 skyradar.py   (Android: in Pydroid 3 öffnen und starten)
Optionale Schlüssel: config.json oder SKYRADAR_*-Umgebungsvariablen, siehe README.
"""
import argparse
import csv
import json
import math
import os
import re
import sqlite3
import struct
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
import zlib
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

def load_config():
    """Schlüssel aus config.json (neben dem Skript) oder Umgebungsvariablen lesen. Beides ist optional."""
    cfg = {}
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        pass
    except ValueError as exc:
        print("config.json ist kein gültiges JSON:", exc)
    names = ("flyitaly_key", "adsblol_key", "opensky_id", "opensky_secret")
    return {n: os.environ.get("SKYRADAR_" + n.upper()) or cfg.get(n, "") for n in names}


CONFIG = load_config()
FLYITALY_KEY = CONFIG["flyitaly_key"]
ADSBLOL_KEY = CONFIG["adsblol_key"]
OPENSKY_ID = CONFIG["opensky_id"]
OPENSKY_SECRET = CONFIG["opensky_secret"]

AGENT = "SkyRadar/3.0 (private, non-commercial)"
FI = "https://opendata.adsb.fi/api"
ITALY = "https://api.flyitalyadsb.com/api/aircraft/v2"
LOL = "https://api.adsb.lol/v2"
# Mindestabstand je Quelle in Sekunden (adsb.lol: ohne Schlüssel nur 500 Abfragen pro Tag)
GAP = {"adsb.fi": 2, "adsb.lol": 90 if ADSBLOL_KEY else 180, "flyitaly": 10, "sondehub": 60, "opensky": 25 if OPENSKY_ID else 90, "track": 3}

lock = threading.Lock()
next_try = {}   # Quelle -> frühester Zeitpunkt der nächsten Abfrage
cache = {}      # URL -> (Zeit, Daten)
pool = ThreadPoolExecutor(8)


token = {"value": "", "until": 0}


def opensky_token():
    if time.time() > token["until"]:
        body = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": OPENSKY_ID,
                                       "client_secret": OPENSKY_SECRET}).encode()
        url = "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"
        with urllib.request.urlopen(url, body, timeout=12) as resp:
            token.update(value=json.load(resp)["access_token"], until=time.time() + 1500)
    return token["value"]


def download(url):
    headers = {"User-Agent": AGENT}
    if "flyitalyadsb" in url:
        headers["X-Api-Key"] = FLYITALY_KEY
    if "api.adsb.lol" in url and ADSBLOL_KEY:
        headers["X-API-Key"] = ADSBLOL_KEY
    if "opensky-network.org/api" in url and OPENSKY_ID:
        headers["Authorization"] = "Bearer " + opensky_token()
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=12) as resp:
        return json.load(resp)


def fetch(source, url):
    """Liefert (Daten, Alter in s, Fehler). Hält die Limits der Quelle ein."""
    if source.endswith("*"):  # nur aus dem Zwischenspeicher
        hit = cache.get(url)
        return (hit[1], time.time() - hit[0], None) if hit else (None, None, None)
    with lock:
        now = time.time()
        wait = next_try.get(source, 0) - now
        # kurze Sperren abwarten, wenn noch keine Daten da sind; lange (adsb.lol) überspringen
        allowed = wait <= 0 or (url not in cache and wait <= 6)
        if allowed:
            next_try[source] = now + max(0, wait) + GAP.get(source, 1)
    error = None
    if allowed:
        time.sleep(max(0, wait))
        try:
            data = download(url)
            with lock:
                if len(cache) > 300:
                    cache.clear()
                cache[url] = (time.time(), data)
        except Exception as exc:
            error = f"{source}: {exc}"
            if getattr(exc, "code", None) == 429:
                retry = exc.headers.get("Retry-After", "")
                next_try[source] = time.time() + (int(retry) if retry.isdigit() else 300)
    hit = cache.get(url)
    if hit:
        return hit[1], time.time() - hit[0], error
    return None, None, error


def from_opensky(data):
    out = []
    for v in data.get("states") or []:
        if v[5] is None or v[6] is None:
            continue
        out.append({"hex": v[0], "flight": v[1] or "", "lon": v[5], "lat": v[6],
                    "alt_baro": "ground" if v[8] else None if v[7] is None else round(v[7] / 0.3048),
                    "gs": None if v[9] is None else v[9] * 1.944, "track": v[10], "squawk": v[14],
                    "seen_pos": max(0, data.get("time", 0) - (v[3] or v[4]))})
        kinds = {2: "A1", 3: "A2", 4: "A3", 5: "A4", 6: "A5", 7: "A6", 8: "A7", 9: "B1",
                 10: "B2", 11: "B3", 12: "B4", 14: "B6", 16: "C1", 17: "C2"}
        if len(v) > 17 and v[17] in kinds:
            out[-1]["category"] = kinds[v[17]]
    return out


def merge(jobs):
    """Führt mehrere Quellen zusammen; je Flugzeug gewinnt die frischeste Meldung."""
    best, errors, used = {}, [], []
    results = pool.map(lambda job: (job[0], fetch(*job)), jobs)
    for source, (data, age, error) in results:
        if error:
            errors.append(error)
        if not data:
            continue
        used.append(source.rstrip("*"))
        for ac in from_opensky(data) if "states" in data else data.get("ac") or data.get("aircraft") or []:
            key = str(ac.get("hex", "")).lower()
            if not key:
                continue
            seen = (ac.get("seen_pos", ac.get("seen", 0)) or 0) + age
            if seen > 120:
                continue
            old = best.get(key)
            has_pos = "lat" in ac
            if not old or (has_pos, -seen) > ("lat" in old, -old["age"]):
                extra = {k: v for k, v in (old or {}).items() if k not in ac and k not in ("lat", "lon")}
                best[key] = {**extra, **ac, "hex": key, "age": round(seen, 1)}
            else:  # unterlegene Meldung: nur fehlende Zusatzfelder (Typ, Kennung ...) übernehmen
                for k, v in ac.items():
                    if k not in old and k not in ("lat", "lon", "seen", "seen_pos"):
                        old[k] = v
    return {"ac": list(best.values()), "sources": list(dict.fromkeys(used)), "errors": errors}


def area(q):
    lat = max(-90.0, min(90.0, float(q["lat"])))
    lon = (float(q["lon"]) + 180) % 360 - 180
    dist = max(5, min(250, int(float(q["dist"]))))
    return round(lat, 1), round(lon, 1), dist


HERE = os.path.dirname(os.path.abspath(__file__))
KEEP = 3 * 3600
FIELDS = ("hex", "flight", "r", "t", "desc", "ownOp", "lat", "lon", "alt_baro", "gs", "track",
          "squawk", "category", "dbFlags", "baro_rate")
db = sqlite3.connect(os.environ.get("SKYRADAR_DB") or os.path.join(HERE, "skyradar.db"), check_same_thread=False)
db.execute("CREATE TABLE IF NOT EXISTS frames (t INTEGER PRIMARY KEY, data BLOB)")
db_lock = threading.Lock()
last = {"saved": 0, "asked": 0, "query": None}
airport_list = []


def record(result):
    now = int(time.time())
    with db_lock:
        if now - last["saved"] < 10 or not result["ac"]:
            return
        last["saved"] = now
        slim = [{k: a[k] for k in FIELDS if k in a} for a in result["ac"]]
        db.execute("INSERT OR REPLACE INTO frames VALUES (?, ?)", (now, zlib.compress(json.dumps(slim).encode())))
        db.execute("DELETE FROM frames WHERE t < ?", (now - KEEP,))
        db.commit()


def recorder():
    """Zeichnet den zuletzt gezeigten Ausschnitt weiter auf, wenn der Browser pausiert."""
    while True:
        time.sleep(15)
        if last["query"] and time.time() - last["asked"] > 12:
            try:
                record(live(*last["query"]))
            except Exception as exc:
                print("Aufzeichnung:", exc)


def tiles_for(q):
    """Bis zu 9 Abfragepunkte, die einen großen Ausschnitt abdecken."""
    s, w, n, e = (float(q[k]) for k in ("s", "w", "n", "e"))
    lat0, lon0, _ = area(q)
    points = []
    for i in range(int((n - s) / 6) + 1):
        lat = s + (i + .5) * (n - s) / (int((n - s) / 6) + 1)
        cols = int((e - w) * max(.2, math.cos(math.radians(lat))) / 6) + 1
        points += [(round(lat, 1), round(w + (j + .5) * (e - w) / cols, 1)) for j in range(cols)]
    points.sort(key=lambda p: (p[0] - lat0) ** 2 + (p[1] - lon0) ** 2)
    return [(lat0, lon0)] + points[:8]


turn = [0]


def live(path, q):
    if path == "/api/mil":
        jobs = [("adsb.fi", f"{FI}/v2/mil"), ("adsb.lol", f"{LOL}/mil")]
        if FLYITALY_KEY:
            jobs.append(("flyitaly", f"{ITALY}/mil"))
        return merge(jobs)
    lat, lon, d = area(q)
    jobs = [("adsb.lol", f"{LOL}/point/{lat}/{lon}/{d}")]
    if FLYITALY_KEY:
        jobs.append(("flyitaly", f"{ITALY}/lat/{lat}/lon/{lon}/dist/{d}/"))
    # adsb.fi: bei großem Ausschnitt reihum mehrere Kreise abfragen, die übrigen aus dem Speicher
    points = tiles_for(q) if float(q["dist"]) > 250 else [(lat, lon)]
    turn[0] += 1
    for i, (a, b) in enumerate(points):
        jobs.append(("adsb.fi" if i == turn[0] % len(points) else "adsb.fi*",
                     f"{FI}/v3/lat/{a}/lon/{b}/dist/{d}"))
    box = [round(float(q[k]), 1) for k in ("s", "w", "n", "e")]
    jobs.append(("opensky", "https://opensky-network.org/api/states/all?extended=1"
                 "&lamin={}&lomin={}&lamax={}&lomax={}".format(*box)))
    return merge(jobs)


def airports(q):
    if not airport_list:
        path = os.path.join(HERE, "airports.csv")
        if not os.path.exists(path):
            req = urllib.request.Request("https://davidmegginson.github.io/ourairports-data/airports.csv",
                                         headers={"User-Agent": AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
            with open(path, "wb") as f:
                f.write(raw)
        with open(path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r["type"] in ("large_airport", "medium_airport"):
                    airport_list.append({"icao": r["icao_code"] or r["ident"], "iata": r["iata_code"],
                                         "name": r["name"], "city": r["municipality"],
                                         "big": r["type"] == "large_airport",
                                         "lat": float(r["latitude_deg"]), "lon": float(r["longitude_deg"])})
    s, w, n, e = (float(q[k]) for k in ("s", "w", "n", "e"))
    big_only = float(q["zoom"]) < 7
    return [a for a in airport_list if s <= a["lat"] <= n and w <= a["lon"] <= e
            and (a["big"] or not big_only)][:400]


def icon(size):
    """App-Symbol (Flugzeug-Raute) ohne Bildbibliothek erzeugen."""
    c, rows = size / 2, bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            dx, dy = abs(x - c) / size, (y - c) / size
            plane = (dx < .04 and abs(dy) < .32) or (-.1 < dy - dx * .5 < .06 and dx < .32) \
                or (.2 < dy - dx * .5 < .3 and dx < .14)
            rows += bytes((245, 179, 1) if plane else (13, 20, 28))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b""))


MANIFEST = json.dumps({"name": "SkyRadar", "short_name": "SkyRadar", "start_url": "/", "display": "standalone",
                       "background_color": "#0d141c", "theme_color": "#0d141c",
                       "icons": [{"src": f"/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"}
                                 for n in (192, 512)]})
WORKER = """self.addEventListener('fetch', e => { if (e.request.mode === 'navigate')
  e.respondWith(fetch(e.request).catch(() => new Response('<h2>SkyRadar ist nicht gestartet.</h2>'
  + '<p>Bitte skyradar.py in Pydroid 3 starten und neu laden.</p>',
  {headers: {'Content-Type': 'text/html; charset=utf-8'}}))); });"""


def api(path, q):
    if path in ("/api/area", "/api/mil"):
        last.update(asked=time.time(), query=(path, q))
        result = live(path, q)
        record(result)
        return result
    if path == "/api/times":
        with db_lock:
            rows = db.execute("SELECT t FROM frames WHERE t >= ? ORDER BY t", (time.time() - KEEP,)).fetchall()
        return [r[0] for r in rows]
    if path == "/api/frame":
        with db_lock:
            row = db.execute("SELECT data FROM frames WHERE t = ?", (int(q["t"]),)).fetchone()
        return json.loads(zlib.decompress(row[0])) if row else []
    if path == "/api/airports":
        try:
            return airports(q)
        except OSError:
            return []
    if path == "/api/sondes":
        lat, lon, d = area(q)
        data, _, error = fetch("sondehub", "https://api.v2.sondehub.org/sondes?"
                               f"lat={lat}&lon={lon}&distance={d * 1852}&last=1800")
        return {"sondes": list((data or {}).values()), "errors": [error] if error else []}

    term = q.get("q", "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9~-]{2,10}", term):
        raise ValueError("ungültige Eingabe")
    if path == "/api/search":
        kinds = [("callsign", "callsign"), ("registration", "reg")]
        if re.fullmatch(r"[0-9A-F]{6}", term):
            kinds = [("hex", "hex")]
        for fi_kind, lol_kind in kinds:
            result = merge([("adsb.fi", f"{FI}/v2/{fi_kind}/{term}"),
                            ("adsb.lol-Suche", f"{LOL}/{lol_kind}/{term}")])
            if result["ac"]:
                break
        return result
    if path == "/api/route":
        data, _, _ = fetch("adsbdb", f"https://api.adsbdb.com/v0/callsign/{term}")
        return data or {}
    if path == "/api/track":
        data, _, _ = fetch("track", f"https://opensky-network.org/api/tracks/all?icao24={term.lower()}&time=0")
        return data or {}
    if path == "/api/photo":
        data, _, _ = fetch("planespotters", f"https://api.planespotters.net/pub/photos/{'reg' if q.get('by') == 'reg' else 'hex'}/{term}")
        return data or {}
    raise KeyError(path)


def page():
    with open(os.path.join(HERE, "web", "index.html"), "rb") as f:
        return f.read()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/":
            return self.send(200, page(), "text/html; charset=utf-8")
        static = {"/manifest.json": (MANIFEST.encode, "application/manifest+json"),
                  "/sw.js": (WORKER.encode, "text/javascript"),
                  "/icon-192.png": (lambda: icon(192), "image/png"),
                  "/icon-512.png": (lambda: icon(512), "image/png")}
        if url.path in static:
            make, kind = static[url.path]
            return self.send(200, make(), kind)
        try:
            result = api(url.path, dict(urllib.parse.parse_qsl(url.query)))
            self.send(200, json.dumps(result).encode(), "application/json")
        except (KeyError, ValueError):
            self.send(400, b"{}", "application/json")
        except Exception as exc:  # Netzwerk- oder Dateifehler nicht als Verbindungsabbruch zeigen
            print("Fehler:", exc)
            self.send(502, b"{}", "application/json")

    def send(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description="SkyRadar")
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://localhost:{args.port}"
    print(f"SkyRadar läuft: {url}")
    threading.Thread(target=recorder, daemon=True).start()
    threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
