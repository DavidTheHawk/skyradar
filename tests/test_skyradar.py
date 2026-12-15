import os
import re
import sys
import tempfile
import unittest

os.environ["SKYRADAR_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import skyradar as sr  # noqa: E402


def fake_fetch(responses):
    """Ersetzt fetch(): liefert vorbereitete Antworten je Quelle, ohne Netzwerk."""
    def fetch(source, url):
        return responses.get(source.rstrip("*"), (None, None, None))
    return fetch


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.orig = sr.fetch

    def tearDown(self):
        sr.fetch = self.orig

    def test_freshest_report_wins(self):
        sr.fetch = fake_fetch({
            "a": ({"ac": [{"hex": "ABC", "lat": 1, "lon": 1, "seen_pos": 50}]}, 0, None),
            "b": ({"ac": [{"hex": "abc", "lat": 2, "lon": 2, "seen_pos": 3}]}, 0, None)})
        out = sr.merge([("a", "u1"), ("b", "u2")])
        self.assertEqual(len(out["ac"]), 1)
        self.assertEqual(out["ac"][0]["lat"], 2)
        self.assertEqual(out["ac"][0]["hex"], "abc")

    def test_stale_reports_are_dropped(self):
        sr.fetch = fake_fetch({"a": ({"ac": [{"hex": "x", "lat": 1, "lon": 1, "seen_pos": 500}]}, 0, None)})
        self.assertEqual(sr.merge([("a", "u")])["ac"], [])

    def test_errors_are_reported_not_raised(self):
        sr.fetch = fake_fetch({"a": (None, None, "a: HTTP Error 403")})
        out = sr.merge([("a", "u")])
        self.assertEqual(out["errors"], ["a: HTTP Error 403"])
        self.assertEqual(out["sources"], [])

    def test_missing_position_is_filled_from_other_source(self):
        sr.fetch = fake_fetch({
            "a": ({"ac": [{"hex": "x", "lat": 1, "lon": 1, "seen_pos": 1}]}, 0, None),
            "b": ({"ac": [{"hex": "x", "t": "A320", "seen": 1}]}, 0, None)})
        ac = sr.merge([("a", "u"), ("b", "u")])["ac"][0]
        self.assertEqual(ac["lat"], 1)
        self.assertEqual(ac.get("t"), "A320")


class OpenSkyTest(unittest.TestCase):
    def test_conversion(self):
        state = ["aa1", "CALL", "", 99, 99, 10.0, 51.0, 1000.0, False, 100.0, 90.0, 0, None, None, "7700", False, 0, 8]
        out = sr.from_opensky({"time": 100, "states": [state, ["bb2", "", "", 1, 1, None, None] + [None] * 11]})
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["alt_baro"], round(1000 / 0.3048))
        self.assertEqual(out[0]["category"], "A7")
        self.assertEqual(out[0]["squawk"], "7700")

    def test_ground(self):
        state = ["aa1", "", "", 1, 1, 10.0, 51.0, None, True, 0, 0, 0, None, None, None, False, 0]
        self.assertEqual(sr.from_opensky({"time": 1, "states": [state]})[0]["alt_baro"], "ground")


class AreaTest(unittest.TestCase):
    def test_clamping(self):
        lat, lon, dist = sr.area({"lat": "95", "lon": "190", "dist": "9999"})
        self.assertEqual((lat, dist), (90.0, 250))
        self.assertAlmostEqual(lon, -170.0)

    def test_tiles_are_limited(self):
        q = {"lat": "51", "lon": "10", "dist": "900", "s": "30", "w": "-20", "n": "70", "e": "40"}
        self.assertLessEqual(len(sr.tiles_for(q)), 9)


class ApiValidationTest(unittest.TestCase):
    def test_rejects_bad_search_terms(self):
        for bad in ("", "a", "x" * 20, "ab;cd", "../etc", "ab cd"):
            with self.assertRaises(ValueError):
                sr.api("/api/search", {"q": bad})

    def test_unknown_path(self):
        with self.assertRaises(KeyError):
            sr.api("/api/nope", {"q": "ABC123"})


class AssetsTest(unittest.TestCase):
    def test_icon_is_png(self):
        self.assertTrue(sr.icon(32).startswith(b"\x89PNG"))

    def test_page_exists_and_has_script(self):
        html = sr.page().decode()
        self.assertIn("<title>SkyRadar</title>", html)
        self.assertRegex(html, r"(?s)<script>.*</script>")

    def test_no_secrets_in_source(self):
        for name in ("skyradar.py", "web/index.html"):
            path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), name)
            with open(path, encoding="utf-8") as f:
                self.assertIsNone(re.search(r"ghp_[A-Za-z0-9]{20,}", f.read()))


if __name__ == "__main__":
    unittest.main()
