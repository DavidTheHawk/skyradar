# SkyRadar

**EN:** A live airspace map in one small Python program with no dependencies. It combines several free ADS-B networks and shows airplanes, helicopters, drones, balloons, gliders, military aircraft and weather balloons. It runs on a PC or on Android (Pydroid 3) and can be installed as a web app. For private, non-commercial use.

**DE:** Eine Live-Luftraumkarte als kleines Python-Programm ohne Zusatzpakete. Sie kombiniert mehrere freie ADS-B-Netzwerke und zeigt Flugzeuge, Hubschrauber, Drohnen, Ballons, Segler, Militärmaschinen und Wetterballons. Läuft auf dem PC und auf Android (Pydroid 3) und lässt sich als Web-App installieren. Nur für private, nicht-kommerzielle Nutzung.

<!-- Screenshots: lege sie in docs/ ab und verlinke sie hier, z. B. ![Karte](docs/map.png) -->

## Features
- Four data sources merged, freshest report per aircraft wins (adsb.fi, adsb.lol, OpenSky, optional FlyItalyADSB)
- Types: planes, helicopters, drones, balloons, gliders, military, ground vehicles, radiosondes (SondeHub)
- Search by callsign, registration or hex code; filter by type and altitude; list view
- Details: photo, route (origin/destination), progress and estimated arrival, altitude-coloured track
- Emergency squawk alert (7500/7600/7700)
- Airports with arrivals/departures among currently loaded aircraft
- Playback of the last 3 hours (recorded while the program runs)
- Maps: dark, streets, terrain, satellite; rain radar
- Installable as web app (PWA)

## Quick start
Needs Python 3.8+. No packages to install.

    git clone https://github.com/DavidTheHawk/skyradar.git
    cd skyradar
    python3 skyradar.py

Open http://localhost:8001 (opens automatically). Option: `--port 9000`.

### Android (Pydroid 3)
1. Download this repo as ZIP (Code → Download ZIP) and unpack it. The `web/` folder must stay next to `skyradar.py`.
2. Install **Pydroid 3**, open `skyradar.py`, tap Start.
3. Open `http://localhost:8001` in Chrome. Menu (⋮) → *Install app* / *Add to home screen*.
4. Pydroid must keep running; exclude it from battery optimisation if Android stops it.

## Optional free keys (more data / higher limits)
Copy `config.example.json` to `config.json` and fill in what you have, or set environment variables. `config.json` is git-ignored. **Never commit keys.**

| config.json | Environment variable | Where |
|---|---|---|
| `flyitaly_key` | `SKYRADAR_FLYITALY_KEY` | https://flyitalyadsb.com/data/api/ (free, e-mail only; adds a source) |
| `adsblol_key` | `SKYRADAR_ADSBLOL_KEY` | https://adsb.lol/mmb (more requests per day) |
| `opensky_id`, `opensky_secret` | `SKYRADAR_OPENSKY_ID`, `SKYRADAR_OPENSKY_SECRET` | https://opensky-network.org (account → API client) |

## Limits and honest notes
- Shows only what receivers pick up. Drones and balloons appear only if they broadcast ADS-B. Many military flights are not visible.
- Playback starts when the program starts and covers the last shown area. Radiosondes are not recorded.
- Routes come from a community database and can differ from the real flight.
- Radio (ATC) listening is intentionally not included; in Germany see [§ 5 TDDDG](https://www.gesetze-im-internet.de/ttdsg/__5.html).
- Tested with unit tests and mocked data. Real-world feedback welcome via issues.

## Data sources and terms
This project is a viewer; the data belongs to the providers. Check their terms before use.

| Source | Use | Terms |
|---|---|---|
| [adsb.fi](https://adsb.fi) | aircraft | personal, non-commercial only; attribution required |
| [adsb.lol](https://adsb.lol) | aircraft | ODbL 1.0 |
| [FlyItalyADSB](https://flyitalyadsb.com) | aircraft (optional) | CC BY-SA 4.0 |
| [OpenSky Network](https://opensky-network.org) | aircraft, tracks | licence required for commercial use |
| [SondeHub](https://sondehub.org) | radiosondes | see site |
| [adsbdb](https://www.adsbdb.com) | routes | see site |
| [planespotters.net](https://www.planespotters.net) | photos | credit photographer; link back |
| [OurAirports](https://ourairports.com) | airports | public domain |
| OpenStreetMap, OpenTopoMap, Esri, RainViewer | maps | see their attribution on the map |

Because several sources are non-commercial, **do not use SkyRadar commercially**. The code itself is MIT-licensed.

## Development
    python3 -m unittest discover -s tests

Structure: `skyradar.py` (server, source merging, recording), `web/index.html` (map UI), `tests/`. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License
MIT © 2026 David Ruben Abich — see [LICENSE](LICENSE).
