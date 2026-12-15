# Contributing / Mitmachen

Danke fürs Mitmachen! Thanks for helping.

- **Tests:** `python3 -m unittest discover -s tests` muss grün sein / must pass.
- **Keine Zusatzpakete:** Die App läuft bewusst nur mit der Python-Standardbibliothek (wichtig für Pydroid 3 auf Android). Bitte keine pip-Abhängigkeiten hinzufügen.
- **Neue Datenquellen:** Nur freie Quellen, deren Bedingungen private Nutzung erlauben. Rate-Limits einhalten (`GAP` in `skyradar.py`), Quelle in README und Karten-Attribution nennen.
- **Keine Geheimnisse:** Schlüssel gehören in `config.json` oder Umgebungsvariablen, nie in den Code.
- **Sicherheit der Oberfläche:** Fremddaten (Rufzeichen, Typen ...) nur per `textContent` anzeigen, nie als HTML.
- **Pull Requests:** klein halten, Änderung kurz beschreiben, Test ergänzen wenn möglich.
