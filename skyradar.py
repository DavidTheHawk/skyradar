#!/usr/bin/env python3
"""SkyRadar: Live-Luftraum aus mehreren offenen Quellen. Nur für private Nutzung.

Start: python3 skyradar.py   (Android: in Pydroid 3 öffnen und starten)
Daten: adsb.fi, adsb.lol, FlyItalyADSB (CC BY-SA 4.0), SondeHub, adsbdb, planespotters.net
"""
import argparse
import csv
import io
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

# ---- Optionale Gratis-Schlüssel: zwischen die Anführungszeichen eintragen ----
FLYITALY_KEY = ""      # https://flyitalyadsb.com/data/api/  (nur E-Mail nötig)
ADSBLOL_KEY = ""       # https://adsb.lol/mmb  (doppelt so viele Abfragen)
OPENSKY_ID = ""        # https://opensky-network.org  (Konto, dann "API client" anlegen)
OPENSKY_SECRET = ""    # (zehnmal so viele Abfragen)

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
db = sqlite3.connect(os.path.join(HERE, "skyradar.db"), check_same_thread=False)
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


PAGE = r"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>SkyRadar</title>
<link rel="manifest" href="/manifest.json">
<meta name="theme-color" content="#0d141c">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<style>
  *{box-sizing:border-box}
  html,body{margin:0;height:100%;font:14px system-ui,sans-serif;background:#0d141c;color:#e8eef4}
  body{display:flex;flex-direction:column;height:100dvh}
  header{padding:8px;display:flex;flex-direction:column;gap:6px}
  .row{display:flex;gap:6px;align-items:center;overflow-x:auto}
  input,button,select{background:#1b2735;color:inherit;border:1px solid #34475a;border-radius:8px;padding:7px 10px;font:inherit;white-space:nowrap}
  input[type=search]{flex:1;min-width:0;font-size:16px}
  button.on{background:#f5b301;color:#111;border-color:#f5b301}
  #status{font-size:12px;opacity:.75}
  #alert{display:none;background:#c62828;padding:8px;font-weight:600}
  #map{flex:1;min-height:0}
  .ac{background:none;border:0}
  .ac svg{display:block;stroke:#000;stroke-width:1}
  .sheet{display:none;max-height:48%;overflow:auto;padding:10px 12px;background:#131d28;border-top:2px solid #f5b301}
  .sheet h2{margin:0 0 4px;font-size:18px}
  .sheet img{max-width:100%;max-height:170px;border-radius:8px}
  .sheet a{color:#6cc4ff}
  .sheet table{width:100%;border-collapse:collapse;margin:6px 0}
  .sheet td{padding:3px 6px 3px 0;border-bottom:1px solid #243445}
  .sheet img{width:100%;max-height:220px;object-fit:cover}
  .bar{height:6px;background:#2a3a4c;border-radius:3px}.bar div{height:100%;background:#f5b301;border-radius:3px}
  #play{display:none;padding:6px 8px;gap:6px;align-items:center}
  #play input{flex:1;min-width:0}
  #legend{height:5px;background:linear-gradient(90deg,hsl(20,95%,55%),hsl(60,95%,50%),hsl(120,80%,45%),hsl(200,95%,55%),hsl(300,80%,60%))}
  .ap{background:#fff;color:#111;border:2px solid #1565c0;border-radius:4px;font:700 10px system-ui;text-align:center}
  .darktiles{filter:invert(1) hue-rotate(180deg) brightness(.85) contrast(.9)}
  .item{display:block;width:100%;text-align:left;margin-bottom:4px}
</style>
</head>
<body>
<div id="alert"></div>
<header>
  <form class="row" id="form">
    <input type="search" id="search" placeholder="Rufzeichen, Kennung oder Hex weltweit">
    <button>Suchen</button>
  </form>
  <div class="row">
    <button id="mil">Militär weltweit</button>
    <select id="kind">
      <option value="all">Alles</option><option value="plane">Flugzeuge</option>
      <option value="heli">Hubschrauber</option><option value="drone">Drohnen</option>
      <option value="balloon">Ballons &amp; Sonden</option><option value="glider">Segler &amp; Co.</option>
      <option value="military">Militär hier</option><option value="ground">Am Boden</option>
    </select>
    <select id="minalt">
      <option value="0">Jede Höhe</option><option value="10000">ab 10.000 ft</option>
      <option value="25000">ab 25.000 ft</option>
    </select>
    <button id="list">Liste</button>
    <button id="here">📍</button>
    <button id="replay">⏪ 3 Std.</button>
    <button id="ports" class="on">Flughäfen</button>
    <button id="rain">Regen</button>
  </div>
  <div id="status">Lade Daten …</div>
</header>
<div id="map"></div>
<div id="legend" title="Höhe: 0 bis 40.000 ft"></div>
<div id="play"><button id="pp">▶</button><input type="range" id="slider" min="0" value="0">
  <select id="speed"><option value="1">1×</option><option value="3">3×</option><option value="8">8×</option></select>
  <span id="clock"></span></div>
<div class="sheet" id="sheet"></div>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
const $ = id => document.getElementById(id);
const el = (tag, text, parent) => {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  if (parent) parent.appendChild(n);
  return n;
};
function load(key, fallback) { try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; } }
function save(key, v) { try { localStorage.setItem(key, JSON.stringify(v)); } catch {} }

const view = load('view', [51, 10, 7]);
const map = L.map('map', {worldCopyJump: true, zoomControl: false}).setView([view[0], view[1]], view[2]);
const tiles = (url, attribution) => L.tileLayer(url, {maxZoom: 18, attribution: attribution + ' | adsb.fi, adsb.lol, FlyItalyADSB (CC BY-SA 4.0), OpenSky, SondeHub, OurAirports'});
const layers = {
  'Dunkel': L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 18, className: 'darktiles', attribution: '&copy; OpenStreetMap | adsb.fi, adsb.lol, FlyItalyADSB (CC BY-SA 4.0), OpenSky, SondeHub, OurAirports'}),
  'Straßen': tiles('https://tile.openstreetmap.org/{z}/{x}/{y}.png', '&copy; OpenStreetMap'),
  'Gelände': tiles('https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png', '&copy; OpenStreetMap, OpenTopoMap'),
  'Satellit': tiles('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', 'Esri')
};
(layers[load('layer', 'Dunkel')] || layers['Dunkel']).addTo(map);
L.control.layers(layers).addTo(map);
map.on('baselayerchange', e => save('layer', e.name));
let rain = null, milMode = false, selected = null, follow = false, searchHit = null;
const items = new Map();   // id -> {d, marker, trail}
const trailLine = L.layerGroup().addTo(map);
const portLayer = L.layerGroup().addTo(map);
let past = [], trailState = '', frames = [], replay = false, playing = null, portsOn = true;
const routeLine = L.polyline([], {color: '#1565c0', weight: 2, dashArray: '6 6'}).addTo(map);

const SHAPES = {
  plane: 'M12 2c.8 0 1.5 1 1.5 2.5V9l8 5v2l-8-2.5V19l2.5 2v1.5L12 21.5 8 22.5V21l2.500-2v-5.500l-8 2.500v-2l8-5V4.500C10.500 3 11.200 2 12 2z',
  heli: 'M4 4l7 6V8h2v2l7-6 1 1-6 7 6 7-1 1-6-6v6l3 1v1H7v-1l3-1v-6l-6 6-1-1 6-7-6-7z',
  drone: 'M5 2a3 3 0 110 6 3 3 0 010-6zm14 0a3 3 0 110 6 3 3 0 010-6zM5 16a3 3 0 110 6 3 3 0 010-6zm14 0a3 3 0 110 6 3 3 0 010-6zM8 6.5l4 3.5 4-3.5 1.500 1.500-3.500 4 3.500 4-1.500 1.500-4-3.500-4 3.500L6.500 16l3.500-4-3.500-4z',
  balloon: 'M12 2a7 7 0 017 7c0 4-4 7-5.500 8h-3C9 16 5 13 5 9a7 7 0 017-7zm-2 17h4v3h-4z',
  glider: 'M11 3h2v7l10 2v2l-10-.5v5l3 1.500v1l-4-.5-4 .5v-1L11 18.500v-5L1 14v-2l10-2z',
  vehicle: 'M6 6h12v12H6z'
};
const NAMES = {plane: 'Flugzeug', heli: 'Hubschrauber', drone: 'Drohne', balloon: 'Ballon / Sonde', glider: 'Segler / Leichtfluggerät', vehicle: 'Bodenfahrzeug'};

function kindOf(a) {
  if (a.sonde) return 'balloon';
  const c = a.category;
  if (c === 'A7') return 'heli';
  if (c === 'B6') return 'drone';
  if (c === 'B2') return 'balloon';
  if (c === 'B1' || c === 'B4') return 'glider';
  if (c && c[0] === 'C') return 'vehicle';
  return 'plane';
}
const isMil = a => (a.dbFlags & 1) === 1;
const nameOf = a => (a.flight || '').trim() || a.r || a.serial || a.hex;
const altText = a => a.alt_baro === 'ground' ? 'am Boden' : typeof a.alt_baro === 'number'
  ? `${Math.round(a.alt_baro)} ft (${Math.round(a.alt_baro * 0.3048)} m)` : '';
function color(a) {
  const h = a.alt_baro;
  if (a.sonde) return '#e040fb';
  if (isMil(a)) return '#ff3d3d';
  if (typeof h !== 'number') return '#9aa5b1';
  return h < 10000 ? '#ff8c1a' : h < 25000 ? '#f5d301' : '#2b9dff';
}

function shown(a) {
  const k = $('kind').value, min = +$('minalt').value;
  if (min && !(a.alt_baro >= min)) return false;
  if (k === 'all') return true;
  if (k === 'military') return isMil(a);
  if (k === 'ground') return a.alt_baro === 'ground';
  return kindOf(a) === k;
}

// Position zwischen zwei Abfragen aus Tempo und Kurs weiterrechnen
function estimate(d) {
  const dt = Math.min(30, (Date.now() - d.t0) / 1000);
  if (d.gs == null || d.track == null || d.alt_baro === 'ground') return [d.lat, d.lon];
  const nm = d.gs * dt / 3600, rad = d.track * Math.PI / 180;
  return [d.lat + nm * Math.cos(rad) / 60,
          d.lon + nm * Math.sin(rad) / 60 / Math.max(.1, Math.cos(d.lat * Math.PI / 180))];
}

const altColor = h => typeof h !== 'number' ? '#9aa5b1'
  : `hsl(${20 + 280 * Math.max(0, Math.min(1, h / 40000))},90%,55%)`;
function drawTrail(it) {
  const from = it.trail[0]?.[3] ?? Infinity;
  const pts = past.filter(p => replay ? false : p[3] < from).concat(it.trail);
  const state = `${it.id}:${pts.length}:${pts.at(-1)?.[3]}`;
  if (state === trailState) return;
  trailState = state;
  trailLine.clearLayers();
  for (let i = 1; i < pts.length; i++)
    L.polyline([[pts[i-1][0], pts[i-1][1]], [pts[i][0], pts[i][1]]],
      {color: altColor(pts[i][2]), weight: 4, interactive: false}).addTo(trailLine);
}

function draw(it) {
  const d = it.d, k = kindOf(d), col = color(d);
  const rot = (k === 'plane' || k === 'glider') ? Math.round(d.track ?? d.true_heading ?? 0) : 0;
  const size = it.id === selected ? 36 : 24;
  const key = [k, col, rot, size].join();
  if (key === it.key) return;
  it.key = key;
  it.marker.setIcon(L.divIcon({className: 'ac', iconSize: [size, size], iconAnchor: [size / 2, size / 2],
    html: `<svg width="${size}" height="${size}" viewBox="0 0 24 24" style="transform:rotate(${rot}deg)"><path fill="${col}" d="${SHAPES[k]}"/></svg>`}));
}

function upsert(id, d, when = Date.now()) {
  if (d.lat == null || d.lon == null) return;
  d.t0 = when - (d.age || 0) * 1000;
  let it = items.get(id);
  if (!it) {
    it = {id, trail: [], marker: L.marker([d.lat, d.lon])};
    it.marker.on('click', () => select(id));
    items.set(id, it);
  }
  it.d = d;
  it.updated = Date.now();
  const last = it.trail[it.trail.length - 1];
  if (!last || last[0] !== d.lat || last[1] !== d.lon) it.trail.push([d.lat, d.lon, d.alt_baro === 'ground' ? 0 : d.alt_baro, d.t0 / 1000]);
  if (it.trail.length > 1500) it.trail.shift();
  draw(it);
}

function render() {
  const bounds = map.getBounds().pad(.2);
  let count = 0;
  const alarms = [];
  for (const [id, it] of items) {
    if (!replay && Date.now() - it.updated > (it.d.sonde ? 180000 : 45000) && id !== selected) {
      it.marker.remove(); items.delete(id); continue;
    }
    const pos = replay ? [it.d.lat, it.d.lon] : estimate(it.d);
    it.marker.setLatLng(pos);
    const ok = shown(it.d) || id === selected;
    if (ok) count++;
    if (ok && bounds.contains(pos)) it.marker.addTo(map); else it.marker.remove();
    if (['7500', '7600', '7700'].includes(it.d.squawk)) alarms.push(it);
    if (id === selected) {
      drawTrail(it);
      if (follow) map.panTo(pos, {animate: false});
    }
  }
  const box = $('alert');
  box.style.display = alarms.length ? 'block' : 'none';
  if (alarms.length) {
    box.textContent = `⚠ Notfallcode: ${alarms.map(i => `${nameOf(i.d)} (${i.d.squawk})`).join(', ')}`;
    box.onclick = () => { map.setView(estimate(alarms[0].d), 9); select(alarms[0].id); };
  }
  return count;
}

async function getJSON(url) {
  const res = await fetch(url, {cache: 'no-store'});
  if (!res.ok) throw new Error(`Fehler ${res.status}`);
  return res.json();
}

function boxQuery() {
  const b = map.getBounds(), lim = (v, m) => Math.max(-m, Math.min(m, v));
  return `s=${lim(b.getSouth(), 90)}&w=${lim(b.getWest(), 180)}&n=${lim(b.getNorth(), 90)}&e=${lim(b.getEast(), 180)}`;
}
function areaQuery() {
  const c = map.getCenter().wrap(), b = map.getBounds();
  const dist = map.distance(map.getCenter(), b.getNorthEast()) / 1852;
  return {qs: `lat=${c.lat}&lon=${c.lng}&dist=${Math.ceil(dist)}&${boxQuery()}`, tooBig: dist > 250};
}

let timer = null, busy = false;
async function refresh() {
  clearTimeout(timer);
  if (replay) return;
  if (busy) { timer = setTimeout(refresh, 1000); return; }
  busy = true;
  try {
    const {qs, tooBig} = areaQuery();
    const data = await getJSON(milMode ? '/api/mil' : `/api/area?${qs}`);
    if (replay) { busy = false; return; }
    for (const a of data.ac) upsert(a.hex, a);
    if (!milMode) {
      const s = await getJSON(`/api/sondes?${qs}`);
      for (const x of s.sondes) {
        const age = (Date.now() - Date.parse(x.datetime)) / 1000;
        if (!(age < 1800)) continue;
        upsert('sonde-' + x.serial, {sonde: true, serial: x.serial, hex: x.serial, lat: x.lat, lon: x.lon,
          alt_baro: Math.round(x.alt / 0.3048), gs: x.vel_h != null ? x.vel_h * 1.944 : null,
          track: x.heading, type: x.type, vel_v: x.vel_v, frequency: x.frequency, raw: x, age: 0});
      }
    }
    const n = render();
    $('status').textContent = `${n} Objekte · Quellen: ${data.sources.join(', ') || 'keine'}`
      + (tooBig && !milMode ? ' · großer Ausschnitt: Abdeckung lückenhaft' : '')
      + (data.errors.length ? ` · ${data.errors.join(' | ')}` : '');
  } catch (err) {
    $('status').textContent = `${err.message}. Läuft das Programm noch?`;
  }
  busy = false;
  timer = setTimeout(refresh, milMode ? 10000 : 5000);
}

function openSheet() { const s = $('sheet'); s.style.display = 'block'; s.textContent = ''; map.invalidateSize(); return s; }
function closeSheet() {
  selected = null; follow = false;
  $('sheet').style.display = 'none';
  past = []; trailState = ''; trailLine.clearLayers(); routeLine.setLatLngs([]);
  map.invalidateSize();
}

async function select(id) {
  const it = items.get(id);
  if (!it) return;
  selected = id; follow = false; it.key = null; draw(it);
  past = []; trailState = ''; trailLine.clearLayers(); render();
  routeLine.setLatLngs([]);
  const d = it.d, s = openSheet();
  el('h2', nameOf(d) + (isMil(d) ? ' · Militär' : ''), s);
  const bar = el('div', null, s); bar.className = 'row';
  const f = el('button', 'Verfolgen', bar);
  f.onclick = () => { follow = !follow; f.classList.toggle('on', follow); };
  el('button', 'Schließen', bar).onclick = closeSheet;
  const extra = el('div', null, s);
  const table = el('table', null, s);
  const rows = [['Art', NAMES[kindOf(d)]], ['Typ', d.desc || d.t || d.type], ['Betreiber', d.ownOp], ['Kennung', d.r],
    ['Hex / Seriennr.', d.hex], ['Höhe', altText(d)],
    ['Tempo', d.gs != null ? `${Math.round(d.gs * 1.852)} km/h` : null],
    ['Kurs', d.track != null ? `${Math.round(d.track)}°` : null],
    ['Steigen', d.sonde ? (d.vel_v != null ? `${d.vel_v} m/s` : null) : d.baro_rate != null ? `${d.baro_rate} ft/min` : null],
    ['Squawk', d.squawk], ['Frequenz', d.frequency ? `${d.frequency} MHz` : null]];
  const raw = d.raw || {};
  for (const [key, label, unit] of [['temp', 'Temperatur', ' °C'], ['humidity', 'Luftfeuchte', ' %'],
      ['pressure', 'Luftdruck', ' hPa'], ['sats', 'GPS-Satelliten', ''], ['batt', 'Batterie', ' V'],
      ['burst_timer', 'Platz-Timer', ' s'], ['snr', 'Signal (SNR)', ' dB'], ['manufacturer', 'Hersteller', ''],
      ['uploader_callsign', 'Empfangen von', ''], ['datetime', 'Letzte Meldung (UTC)', '']])
    rows.push([label, raw[key] != null ? `${raw[key]}${unit}` : null]);
  for (const [k, v] of rows) {
    if (v == null || v === '') continue;
    const tr = table.insertRow();
    tr.insertCell().textContent = k;
    tr.insertCell().textContent = v;
  }
  if (d.sonde) return;

  getJSON(`/api/track?q=${encodeURIComponent(d.hex)}`).then(j => {
    if (selected !== id) return;
    past = (j.path || []).filter(p => p[1] != null)
      .map(p => [p[1], p[2], p[3] == null ? null : p[3] / 0.3048, p[0]]);
    el('div', past.length ? 'Spur seit dem Start: OpenSky' : 'Spur erst ab Beobachtungsbeginn verfügbar', extra);
    trailState = ''; render();
  }).catch(() => {});
  const callsign = (d.flight || '').trim();
  if (callsign) getRoute(callsign).then(r => {
    if (selected !== id || !r) return;
    const box = el('div', null, extra), o = r.origin, z = r.destination;
    el('h2', `${o.iata_code || o.icao_code} → ${z.iata_code || z.icao_code}`, box);
    el('div', `Abflugort: ${o.name}, ${o.municipality}`, box);
    el('div', `Zielort: ${z.name}, ${z.municipality}`, box);
    if (r.airline) el('div', `Airline: ${r.airline.name}`, box);
    const km = (a, b) => map.distance(a, b) / 1000, here = [it.d.lat, it.d.lon];
    const done = km([o.latitude, o.longitude], here), left = km(here, [z.latitude, z.longitude]);
    const bar = el('div', null, box); bar.className = 'bar';
    el('div', null, bar).style.width = `${100 * done / (done + left)}%`;
    const eta = it.d.gs > 100 ? new Date(Date.now() + left / (it.d.gs * 1.852) * 3600000) : null;
    el('div', `Noch ca. ${Math.round(left)} km` + (eta && !replay ? `, Ankunft geschätzt ${eta.toLocaleTimeString('de', {hour: '2-digit', minute: '2-digit'})}` : ''), box);
    el('small', 'Start und Ziel laut Routendatenbank, können abweichen', box);
    routeLine.setLatLngs([here, [z.latitude, z.longitude]]);
  });
  const showPhoto = p => {
    if (selected !== id || !p.link?.startsWith('https://')) return;
    const box = document.createElement('div');
    const a = el('a', null, box); a.href = p.link; a.target = '_blank';
    el('img', null, a).src = p.thumbnail_large.src;
    el('small', `Foto: ${p.photographer} / planespotters.net`, box);
    extra.prepend(box);
  };
  getJSON(`/api/photo?q=${encodeURIComponent(d.hex)}`).then(async j => {
    let p = j.photos?.[0];
    if (!p && d.r) p = (await getJSON(`/api/photo?by=reg&q=${encodeURIComponent(d.r)}`)).photos?.[0];
    if (p) showPhoto(p);
  }).catch(() => {});
}

const routes = {};
async function getRoute(cs) {
  if (cs in routes) return routes[cs];
  try {
    const r = (await getJSON(`/api/route?q=${encodeURIComponent(cs)}`)).response?.flightroute;
    if (r) routes[cs] = r;
    return r;
  } catch { return null; }
}

async function showAirport(p) {
  closeSheet();
  const s = openSheet();
  el('h2', `${p.name} (${p.iata || p.icao})`, s);
  el('div', `${p.city} · ICAO ${p.icao}`, s);
  el('button', 'Schließen', s).onclick = closeSheet;
  const groups = {};
  for (const [key, title] of [['arr', 'Ankünfte (in der Luft)'], ['dep', 'Abflüge'], ['near', 'Sonst in der Nähe']]) {
    el('h3', title, s); groups[key] = el('div', null, s);
  }
  const info = el('small', 'Nur Flüge, die gerade auf der Karte geladen sind. Kein offizieller Flugplan.', s);
  const near = [...items.values()].filter(i => !i.d.sonde)
    .map(i => [map.distance([p.lat, p.lon], [i.d.lat, i.d.lon]) / 1000, i])
    .filter(x => x[0] < 250).sort((a, b) => a[0] - b[0]).slice(0, 30);
  for (const [dist, i] of near) {
    const cs = (i.d.flight || '').trim();
    const r = cs ? await getRoute(cs) : null;
    if (!info.isConnected) return;
    const to = r?.destination.icao_code === p.icao, from = r?.origin.icao_code === p.icao;
    if (!to && !from && dist > 40) continue;
    const other = to ? `aus ${r.origin.municipality}` : from ? `nach ${r.destination.municipality}` : altText(i.d);
    const b = el('button', `${nameOf(i.d)} · ${other} · ${Math.round(dist)} km`, groups[to ? 'arr' : from ? 'dep' : 'near']);
    b.className = 'item';
    b.onclick = () => select(i.id);
  }
}

async function loadAirports() {
  if (!portsOn || map.getZoom() < 5) { portLayer.clearLayers(); return; }
  try {
    const list = await getJSON(`/api/airports?${boxQuery()}&zoom=${map.getZoom()}`);
    portLayer.clearLayers();
    for (const p of list) {
      const label = document.createElement('span'); label.textContent = p.iata || p.icao;
      L.marker([p.lat, p.lon], {zIndexOffset: -1000, icon: L.divIcon({className: 'ap', html: label, iconSize: [34, 15]})})
        .on('click', () => showAirport(p)).addTo(portLayer);
    }
  } catch {}
}

function clearAll() {
  closeSheet();
  for (const i of items.values()) i.marker.remove();
  items.clear();
}
async function showFrame(index, jump) {
  const t = frames[index];
  const list = await getJSON(`/api/frame?t=${t}`);
  if (!replay) return;
  if (jump) clearAll();
  const ids = new Set(list.map(a => a.hex));
  for (const [id, i] of items) if (!ids.has(id)) { i.marker.remove(); items.delete(id); }
  for (const a of list) upsert(a.hex, {...a, age: 0}, t * 1000);
  $('clock').textContent = new Date(t * 1000).toLocaleTimeString('de');
  $('status').textContent = `Playback · ${render()} Objekte`;
}
function stop() { clearInterval(playing); playing = null; $('pp').textContent = '▶'; }
$('replay').onclick = async () => {
  if (replay) {
    replay = false; stop(); clearAll();
    $('play').style.display = 'none'; $('replay').classList.remove('on');
    map.invalidateSize(); refresh(); return;
  }
  frames = await getJSON('/api/times');
  if (frames.length < 2) { $('status').textContent = 'Noch keine Aufzeichnung. Lass die App eine Weile laufen.'; return; }
  replay = true; clearTimeout(timer); clearAll();
  $('replay').classList.add('on'); $('play').style.display = 'flex';
  $('slider').max = frames.length - 1; $('slider').value = 0;
  map.invalidateSize(); showFrame(0, true);
};
$('slider').onchange = () => { stop(); showFrame(+$('slider').value, true); };
$('pp').onclick = () => {
  if (playing) return stop();
  $('pp').textContent = '⏸';
  let waiting = false;
  playing = setInterval(async () => {
    const next = +$('slider').value + +$('speed').value;
    if (waiting) return;
    if (next >= frames.length) return stop();
    waiting = true; $('slider').value = next;
    try { await showFrame(next); } finally { waiting = false; }
  }, 700);
};
$('ports').onclick = () => { portsOn = !portsOn; $('ports').classList.toggle('on', portsOn); loadAirports(); };

$('list').onclick = () => {
  const s = openSheet();
  el('button', 'Schließen', s).onclick = closeSheet;
  const bounds = map.getBounds();
  [...items.values()].filter(i => shown(i.d) && bounds.contains(estimate(i.d)))
    .sort((a, b) => nameOf(a.d).localeCompare(nameOf(b.d))).slice(0, 300).forEach(i => {
      const b = el('button', [nameOf(i.d), i.d.t || NAMES[kindOf(i.d)], altText(i.d)].filter(Boolean).join(' · '), s);
      b.className = 'item';
      b.onclick = () => select(i.id);
    });
};

$('form').onsubmit = async e => {
  e.preventDefault();
  const q = $('search').value.replace(/\s/g, '');
  if (!q) return;
  $('status').textContent = 'Suche …';
  try {
    const data = await getJSON(`/api/search?q=${encodeURIComponent(q)}`);
    const a = data.ac.find(x => x.lat != null);
    if (!a) { $('status').textContent = 'Nichts gefunden. Gerade nicht in der Luft oder ohne Empfang.'; return; }
    upsert(a.hex, a);
    map.setView([a.lat, a.lon], 8);
    select(a.hex);
    render();
  } catch { $('status').textContent = 'Suche fehlgeschlagen. Rufzeichen wie DLH400 oder Kennung wie D-AIMA eingeben.'; }
};

$('mil').onclick = () => {
  milMode = !milMode;
  $('mil').classList.toggle('on', milMode);
  if (replay) $('replay').click();
  clearAll();
  if (milMode) map.setZoom(4);
  refresh();
};
$('kind').onchange = $('minalt').onchange = render;
$('here').onclick = () => map.locate({setView: true, maxZoom: 9});
map.on('locationerror', () => { $('status').textContent = 'Standort nicht verfügbar. Standortfreigabe prüfen.'; });
$('rain').onclick = async () => {
  if (rain) { rain.remove(); rain = null; $('rain').classList.remove('on'); return; }
  try {
    const j = await (await fetch('https://api.rainviewer.com/public/weather-maps.json')).json();
    rain = L.tileLayer(`${j.host}${j.radar.past.at(-1).path}/256/{z}/{x}/{y}/2/1_1.png`,
      {opacity: .6, maxNativeZoom: 7, attribution: 'RainViewer'}).addTo(map).setZIndex(5);
    $('rain').classList.add('on');
  } catch { $('status').textContent = 'Regenradar nicht erreichbar.'; }
};
map.on('moveend', () => {
  loadAirports();
  const c = map.getCenter();
  save('view', [c.lat, c.lng, map.getZoom()]);
  if (!follow) { clearTimeout(timer); timer = setTimeout(refresh, 700); }
});
setInterval(render, 1000);
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js');
loadAirports();
refresh();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/":
            return self.send(200, PAGE.encode(), "text/html; charset=utf-8")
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
