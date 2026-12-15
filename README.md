# SkyRadar

Live-Luftraumkarte als einzelne Python-Datei, ohne Zusatzpakete (Python 3.8+). Läuft auch auf Android mit Pydroid 3 und lässt sich in Chrome als App installieren.

## Start

    python3 skyradar.py        # öffnet http://localhost:8001

## Funktionen
- Flugzeuge, Hubschrauber, Drohnen, Ballons, Segler, Militär, Wetterballons (SondeHub)
- Suche, Flugroute, Foto, Verfolgen, farbige Höhenspur, Notfall-Squawk-Warnung
- Flughäfen mit Ankünften/Abflügen, Playback der letzten 3 Stunden (ab Programmstart)
- Karten: Dunkel, Straßen, Gelände, Satellit; Regenradar

## Optionale Gratis-Schlüssel
Oben in `skyradar.py` eintragen (nie committen): FlyItalyADSB, adsb.lol, OpenSky.

## Datenquellen und Lizenzen
adsb.fi (nur nicht-kommerziell, Quellenangabe), adsb.lol (ODbL), FlyItalyADSB (CC BY-SA 4.0), OpenSky, SondeHub, adsbdb, planespotters.net, OurAirports, OpenStreetMap, RainViewer. Bitte jeweilige Bedingungen beachten; private, nicht-kommerzielle Nutzung.

## Hinweis
Zeigt nur, was Empfänger auffangen. Kein Ersatz für amtliche Flugsicherungsdaten. Funk wird nicht mitgehört.
