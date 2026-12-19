import importlib.util
import json
import os
import ssl
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import requests

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from easywrapper import cli as main
from easywrapper.html_report import generate_html_report
from easywrapper.loader import (
    NIGHT_BASELINE_PCT,
    NIGHT_END_HOUR,
    NIGHT_START_HOUR,
    build_wrapped_summary,
    load_listening_history,
    load_listening_history_with_stats,
)
from easywrapper.models import ListeningEvent

REPORTLAB_AVAILABLE = importlib.util.find_spec("reportlab") is not None


class ReportGenerationTests(unittest.TestCase):
    def test_main_opens_browser_with_resolved_html_uri(self):
        events = [
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 1, 21, 0)),
        ]

        with patch.object(main, "load_listening_history", return_value=events), \
             patch.object(main, "generate_html_report", return_value=Path("relative_report.html")), \
             patch.object(main.webbrowser, "open") as mock_open, \
             patch.object(sys, "argv", ["main.py", "data/test.csv", "--html", "--open-browser"]):
            main.main()

        mock_open.assert_called_once_with(Path("relative_report.html").resolve().as_uri())

    def test_build_wrapped_summary_includes_time_analysis(self):
        events = [
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 1, 21, 0)),
            ListeningEvent("Laufey", "Bewitched Hand", "Like the Movies", datetime(2025, 1, 1, 21, 15)),
            ListeningEvent("Faye Webster", "Underdressed at the Symphony", "Lifetime", datetime(2025, 1, 2, 10, 0)),
            ListeningEvent("Faye Webster", "Underdressed at the Symphony", "But Not Kiss", datetime(2025, 1, 2, 9, 30)),
        ]

        summary = build_wrapped_summary(events)

        self.assertIn("time_analysis", summary)
        self.assertIn("peak_hour", summary["time_analysis"])
        self.assertIn("monthly_trend", summary)
        self.assertIn("day_part", summary["time_analysis"])
        self.assertIn("listener_profile", summary)
        self.assertIn("mood_profile", summary)
        self.assertIn("analysis_categories", summary)

    def test_listener_profile_stays_descriptive_not_personality_based(self):
        events = [
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 1, 21, 0)),
            ListeningEvent("Laufey", "Bewitched Hand", "Like the Movies", datetime(2025, 1, 1, 21, 15)),
            ListeningEvent("Faye Webster", "Underdressed at the Symphony", "Lifetime", datetime(2025, 1, 2, 10, 0)),
            ListeningEvent("Faye Webster", "Underdressed at the Symphony", "But Not Kiss", datetime(2025, 1, 2, 9, 30)),
        ]

        summary = build_wrapped_summary(events)
        profile = summary["listener_profile"]

        self.assertIn("selected window", profile["summary"].lower())
        self.assertNotIn("listener", profile["archetype"].lower())
        self.assertNotIn("personality", profile["summary"].lower())

    @unittest.skipUnless(REPORTLAB_AVAILABLE, "reportlab is not installed")
    def test_generate_report_creates_pdf(self):
        from easywrapper.report_generator import generate_report
        summary = {
            "total_tracks": 12,
            "unique_artists": 4,
            "top_artists": [
                {"artist": "Laufey", "plays": 6},
                {"artist": "Faye Webster", "plays": 3},
            ],
            "top_tracks": [
                {"artist": "Laufey", "track": "Misty", "plays": 4},
            ],
            "most_active_day": "Friday",
            "listening_window": {"first": "2025-01-01T00:00:00", "last": "2025-01-07T00:00:00"},
            "time_analysis": {
                "peak_hour": "21:00",
                "peak_hour_count": 4,
                "day_part": "Evening",
                "day_of_week": {"Friday": 6, "Tuesday": 4},
                "hourly_distribution": [{"hour": "21", "count": 4}],
            },
            "monthly_trend": [{"month": "2025-01", "plays": 12}],
            "audio_features": [],
        }

        output_path = Path("test_wrapped_report.pdf")
        if output_path.exists():
            output_path.unlink()

        result = generate_report(summary, output_path)

        self.assertTrue(result.exists())
        self.assertGreater(result.stat().st_size, 1000)

        if output_path.exists():
            output_path.unlink()

    def test_generate_html_report_creates_dashboard(self):
        summary = {
            "total_tracks": 5,
            "unique_artists": 2,
            "top_artists": [{"artist": "Laufey", "plays": 3}],
            "top_tracks": [{"artist": "Laufey", "track": "Misty", "plays": 2}],
            "most_active_day": "Friday",
            "listening_window": {"first": "2025-01-01T00:00:00", "last": "2025-01-07T00:00:00"},
            "time_analysis": {"peak_hour": "21:00", "peak_hour_count": 2, "day_part": "Evening", "day_of_week": {"Friday": 5}, "hourly_distribution": [{"hour": "21:00", "count": 2}]},
            "monthly_trend": [{"month": "2025-01", "plays": 5}],
            "audio_features": [],
        }
        events = [{"artist": "Laufey", "album": "Bewitched Hand", "track": "Misty", "timestamp": "2025-01-03T21:30:00"}]

        output_path = Path("test_wrapped_report.html")
        if output_path.exists():
            output_path.unlink()

        result = generate_html_report(summary, events, output_path)
        rendered = result.read_text(encoding="utf-8")

        self.assertTrue(result.exists())
        self.assertIn("Update report", rendered)
        self.assertIn("Top track", rendered)
        self.assertIn("Listening window", rendered)

        if output_path.exists():
            output_path.unlink()

    def test_spotify_client_loads_local_dotenv_credentials(self):
        from easywrapper.spotify_client import SpotifyAudioClient

        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                'SPOTIFY_CLIENT_ID="test-id-123"\n'
                "SPOTIFY_CLIENT_SECRET='test-secret-456'\n",
                encoding="utf-8",
            )
            old_id = os.environ.pop("SPOTIFY_CLIENT_ID", None)
            old_secret = os.environ.pop("SPOTIFY_CLIENT_SECRET", None)
            old_cwd = Path.cwd()
            try:
                os.chdir(tmpdir)
                with patch("easywrapper.audio_enrichment.Path.resolve", return_value=Path(tmpdir) / "a" / "b" / "c.py"):
                    client = SpotifyAudioClient()
                self.assertEqual(client.client_id, "test-id-123")
                self.assertEqual(client.client_secret, "test-secret-456")
            finally:
                os.chdir(old_cwd)
                if old_id is not None:
                    os.environ["SPOTIFY_CLIENT_ID"] = old_id
                if old_secret is not None:
                    os.environ["SPOTIFY_CLIENT_SECRET"] = old_secret

    def test_spotify_client_enrich_tracks_handles_network_failures(self):
        from easywrapper.spotify_client import SpotifyAudioClient

        client = SpotifyAudioClient("client-id", "client-secret")
        client.search_track = lambda artist, track: {"id": "abc123"}
        client.get_audio_features = lambda track_id: (_ for _ in ()).throw(OSError("network unreachable"))

        events = [
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 1, 21, 0)),
            ListeningEvent("Faye Webster", "Underdressed at the Symphony", "Lifetime", datetime(2025, 1, 2, 10, 0)),
        ]

        self.assertEqual(client.enrich_tracks(events), [])

    def test_spotify_client_enrich_tracks_handles_header_auth_failures(self):
        from easywrapper.spotify_client import SpotifyAudioClient

        client = SpotifyAudioClient("client-id", "client-secret")
        client._headers = lambda: (_ for _ in ()).throw(RuntimeError("token request failed"))

        events = [
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 1, 21, 0)),
        ]

        self.assertEqual(client.enrich_tracks(events), [])

    def test_spotify_client_enrich_tracks_handles_ssl_failures(self):
        from easywrapper.spotify_client import SpotifyAudioClient

        client = SpotifyAudioClient("client-id", "client-secret")
        client._headers = lambda: (_ for _ in ()).throw(ssl.SSLError("tls handshake failed"))

        events = [
            ListeningEvent("Faye Webster", "Underdressed at the Symphony", "Lifetime", datetime(2025, 1, 2, 10, 0)),
        ]

        self.assertEqual(client.enrich_tracks(events), [])

    def test_spotify_client_does_not_swallow_keyboard_interrupts(self):
        from easywrapper.spotify_client import SpotifyAudioClient

        client = SpotifyAudioClient("client-id", "client-secret")
        client.search_track = lambda artist, track: (_ for _ in ()).throw(KeyboardInterrupt())

        events = [
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 1, 21, 0)),
        ]

        with self.assertRaises(KeyboardInterrupt):
            client.enrich_tracks(events)

    def test_spotify_client_enrich_tracks_respects_max_track_limit(self):
        from easywrapper.spotify_client import SpotifyAudioClient

        client = SpotifyAudioClient("client-id", "client-secret", max_tracks=2)
        calls = []

        def fake_search(artist, track):
            calls.append((artist, track))
            return {"id": f"id-{artist}-{track}"}

        def fake_get(track_id):
            return {
                "tempo": 120.0,
                "danceability": 0.7,
                "energy": 0.8,
                "valence": 0.6,
                "acousticness": 0.2,
                "speechiness": 0.1,
                "instrumentalness": 0.05,
            }

        client.search_track = fake_search
        client.get_audio_features_batch = lambda track_ids: {}
        client.get_audio_features = fake_get

        events = [
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 1, 21, 0)),
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 1, 21, 5)),
            ListeningEvent("Laufey", "Bewitched Hand", "Like the Movies", datetime(2025, 1, 2, 22, 0)),
            ListeningEvent("Faye Webster", "Underdressed at the Symphony", "Lifetime", datetime(2025, 1, 3, 10, 0)),
        ]

        result = client.enrich_tracks(events)

        self.assertEqual(len(result), 2)
        self.assertEqual(len(calls), 2)

    def test_summary_reports_honest_audio_signal_metrics(self):
        class FakeAudioClient:
            def enrich_tracks(self, events):
                return [
                    {"artist": "Sienna", "track": "Track A", "energy": 1.0, "valence": 0.8, "tempo": 120.0},
                    {"artist": "Over the Moon", "track": "Track B", "energy": 0.32, "valence": 0.2, "tempo": 87.0},
                    {"artist": "Laufey", "track": "Track C", "energy": 0.55, "valence": 0.5, "tempo": 95.0},
                    {"artist": "Faye", "track": "Track D", "energy": 0.7, "valence": 0.6, "tempo": 110.0},
                ]

        events = [
            ListeningEvent("Sienna", "Album", "Track A", datetime(2025, 1, 1, 21, 0)),
            ListeningEvent("Over the Moon", "Album", "Track B", datetime(2025, 1, 1, 21, 15)),
            ListeningEvent("Laufey", "Album", "Track C", datetime(2025, 1, 2, 10, 0)),
            ListeningEvent("Faye", "Album", "Track D", datetime(2025, 1, 2, 10, 15)),
        ]

        summary = build_wrapped_summary(events, audio_client=FakeAudioClient())

        self.assertEqual(summary["audio_profile"]["energy"]["sample_size"], 4)
        self.assertEqual(summary["audio_profile"]["energy"]["median"], 0.625)
        self.assertEqual(summary["audio_profile"]["energy"]["coverage"], 1.0)
        self.assertIn("note", summary["audio_profile"]["energy"])

    def test_summary_avoids_duplicate_and_capped_categories(self):
        events = [
            ListeningEvent("A", "Album", "Alpha", datetime(2025, 1, 1, 22, 0)),
            ListeningEvent("A", "Album", "Alpha", datetime(2025, 1, 1, 22, 30)),
            ListeningEvent("A", "Album", "Alpha", datetime(2025, 1, 2, 22, 10)),
            ListeningEvent("B", "Album", "Beta", datetime(2025, 1, 3, 10, 0)),
            ListeningEvent("C", "Album", "Gamma", datetime(2025, 1, 4, 11, 0)),
        ]

        summary = build_wrapped_summary(events)
        category_names = {item["name"] for item in summary["analysis_categories"]}

        self.assertNotIn("Late-night drift", category_names)
        self.assertNotIn("Mood intensity", category_names)
        self.assertEqual(summary["analysis_categories"][0]["score"], 60)

    def test_audio_provider_adapter_supports_non_spotify_enrichment(self):
        class FakeClient:
            def enrich_tracks(self, events):
                return [{
                    "artist": "Laufey",
                    "track": "Dreamer",
                    "album": "Bewitched",
                    "tempo": 101.5,
                    "danceability": 0.61,
                    "energy": 0.74,
                    "valence": 0.8,
                    "acousticness": 0.2,
                    "speechiness": 0.1,
                    "instrumentalness": 0.05,
                }]

        events = [
            ListeningEvent("Laufey", "Bewitched", "Dreamer", datetime(2025, 1, 1, 21, 0)),
        ]

        summary = build_wrapped_summary(events, spotify_client=FakeClient())

        self.assertEqual(summary["audio_features"][0]["artist"], "Laufey")
        self.assertEqual(summary["audio_features"][0]["tempo"], 101.5)

    def test_load_listening_history_handles_duplicates_timezone_and_bad_rows(self):
        csv_path = Path("test_duplicate_csv.csv")
        csv_path.write_text(
            "Laufey, Bewitched Hand, Dreamer, 2025-01-01 21:00:00\n"
            "Laufey, Bewitched Hand, Dreamer, 2025-01-01 21:00:00\n"
            "Faye Webster, Underdressed, Lifetime, not-a-time\n"
            "Faye Webster feat. Yannis, Underdressed, But Not Kiss, 2025-01-02 09:30:00\n",
            encoding="utf-8",
        )
        try:
            events = load_listening_history(csv_path, timezone_name="UTC")
        finally:
            if csv_path.exists():
                csv_path.unlink()

        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].artist, "Laufey")
        self.assertEqual(events[1].artist, "Faye Webster")
        self.assertEqual(events[0].listened_at.tzinfo is not None, True)

    def test_wrapped_summary_has_diversity_and_discovery_stats(self):
        events = [
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 1, 21, 0)),
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 2, 21, 0)),
            ListeningEvent("Faye Webster", "Underdressed at the Symphony", "Lifetime", datetime(2025, 1, 3, 10, 0)),
            ListeningEvent("Faye Webster feat. Yannis", "Underdressed at the Symphony", "But Not Kiss", datetime(2025, 1, 4, 9, 30)),
        ]

        summary = build_wrapped_summary(events)

        self.assertIn("listening_diversity", summary)
        self.assertIn("discovery_by_month", summary)
        self.assertEqual(summary["discovery_by_month"][0]["new_artists"], 2)

    def test_summary_includes_research_signals_and_taste_drift(self):
        events = [
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 1, 21, 0)),
            ListeningEvent("Laufey", "Bewitched Hand", "Dreamer", datetime(2025, 1, 2, 21, 0)),
            ListeningEvent("Faye Webster", "Underdressed at the Symphony", "Lifetime", datetime(2025, 2, 1, 10, 0)),
            ListeningEvent("Faye Webster", "Underdressed at the Symphony", "Lifetime", datetime(2025, 2, 2, 10, 0)),
            ListeningEvent("The National", "Trouble Will Find Me", "Slow Show", datetime(2025, 2, 3, 18, 0)),
        ]

        summary = build_wrapped_summary(events)

        self.assertIn("research_signals", summary)
        self.assertIn("taste_drift", summary)
        self.assertIn("familiarity_curve", summary)
        self.assertGreaterEqual(summary["taste_drift"], 0.0)
        self.assertIsInstance(summary["familiarity_curve"], list)

    def test_local_json_audio_provider_matches_track_payloads_without_live_requests(self):
        from easywrapper.audio_enrichment import LocalJsonAudioClient

        with tempfile.TemporaryDirectory() as tmpdir:
            track = {
                "track_name": "Uptown Funk",
                "artist_name": "Mark Ronson featuring Bruno Mars",
                "album_name": "Uptown Special",
                "release_date": "2015-01-13",
                "bpm": 116.69,
                "key": "C-Major",
                "camelot": "8B",
                "energy": 0.451,
                "danceability": 0.851,
                "valence": 0.503,
            }
            json_path = Path(tmpdir) / "uptown_funk.json"
            json_path.write_text(json.dumps(track), encoding="utf-8")

            client = LocalJsonAudioClient(data_dir=tmpdir)
            events = [
                ListeningEvent("Mark Ronson featuring Bruno Mars", "Uptown Special", "Uptown Funk", datetime(2025, 1, 1, 21, 0)),
            ]

            result = client.enrich_tracks(events)

            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["tempo"], 116.69)
            self.assertEqual(result[0]["danceability"], 0.851)
            self.assertEqual(result[0]["track"], "Uptown Funk")

    def test_spotify_client_retries_after_rate_limit(self):
        from easywrapper.spotify_client import SpotifyAudioClient

        client = SpotifyAudioClient("client-id", "client-secret")
        client._token = "test-token"

        class FakeResponse:
            def __init__(self, status_code, payload=None, headers=None):
                self.status_code = status_code
                self._payload = payload or {}
                self.headers = headers or {}

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise requests.HTTPError(f"HTTP {self.status_code}")

            def json(self):
                return self._payload

        with patch("easywrapper.spotify_client.requests.request") as mock_request:
            mock_request.side_effect = [
                FakeResponse(429, {}, {"Retry-After": "0"}),
                FakeResponse(200, {"tracks": {"items": [{"id": "abc123"}]}}),
            ]

            track = client.search_track("Laufey", "Dreamer")

            self.assertEqual(track["id"], "abc123")
            self.assertEqual(mock_request.call_count, 2)

    def test_spotify_client_batches_audio_features_lookup(self):
        from easywrapper.spotify_client import SpotifyAudioClient

        client = SpotifyAudioClient("client-id", "client-secret")
        client._token = "test-token"

        class FakeResponse:
            def __init__(self, status_code, payload=None, headers=None):
                self.status_code = status_code
                self._payload = payload or {}
                self.headers = headers or {}

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise requests.HTTPError(f"HTTP {self.status_code}")

            def json(self):
                return self._payload

        with patch("easywrapper.spotify_client.requests.request") as mock_request:
            mock_request.return_value = FakeResponse(
                200,
                {
                    "audio_features": [
                        {"id": "abc123", "tempo": 110.0, "danceability": 0.7},
                        {"id": "def456", "tempo": 120.0, "danceability": 0.8},
                    ]
                },
            )

            result = client.get_audio_features_batch(["abc123", "def456"])

            self.assertEqual(result["abc123"]["tempo"], 110.0)
            self.assertEqual(mock_request.call_count, 1)
            self.assertEqual(mock_request.call_args.kwargs["params"]["ids"], "abc123,def456")

    def test_spotify_client_enrich_tracks_prioritizes_top_artists_then_top_tracks(self):
        from easywrapper.spotify_client import SpotifyAudioClient

        client = SpotifyAudioClient("client-id", "client-secret", top_artists=2, tracks_per_artist=2)
        calls = []

        def fake_search(artist, track):
            calls.append((artist, track))
            return {"id": f"id-{artist}-{track}"}

        def fake_get(track_id):
            return {
                "tempo": 120.0,
                "danceability": 0.7,
                "energy": 0.8,
                "valence": 0.6,
                "acousticness": 0.2,
                "speechiness": 0.1,
                "instrumentalness": 0.05,
            }

        client.search_track = fake_search
        client.get_audio_features_batch = lambda track_ids: {}
        client.get_audio_features = fake_get

        events = [
            ListeningEvent("Artist A", "Album 1", "Song A1", datetime(2025, 1, 1, 21, 0)),
            ListeningEvent("Artist A", "Album 1", "Song A1", datetime(2025, 1, 1, 21, 5)),
            ListeningEvent("Artist A", "Album 1", "Song A2", datetime(2025, 1, 1, 21, 10)),
            ListeningEvent("Artist A", "Album 1", "Song A2", datetime(2025, 1, 1, 21, 15)),
            ListeningEvent("Artist A", "Album 1", "Song A3", datetime(2025, 1, 1, 21, 20)),
            ListeningEvent("Artist B", "Album 2", "Song B1", datetime(2025, 1, 2, 21, 0)),
            ListeningEvent("Artist B", "Album 2", "Song B1", datetime(2025, 1, 2, 21, 5)),
            ListeningEvent("Artist B", "Album 2", "Song B2", datetime(2025, 1, 2, 21, 10)),
            ListeningEvent("Artist C", "Album 3", "Song C1", datetime(2025, 1, 3, 21, 0)),
            ListeningEvent("Artist C", "Album 3", "Song C1", datetime(2025, 1, 3, 21, 5)),
            ListeningEvent("Artist C", "Album 3", "Song C1", datetime(2025, 1, 3, 21, 10)),
            ListeningEvent("Artist C", "Album 3", "Song C1", datetime(2025, 1, 3, 21, 15)),
            ListeningEvent("Artist C", "Album 3", "Song C1", datetime(2025, 1, 3, 21, 20)),
        ]

        result = client.enrich_tracks(events)

        self.assertEqual(len(result), 3)
        self.assertEqual({(item["artist"], item["track"]) for item in result}, {("Artist A", "Song A1"), ("Artist A", "Song A2"), ("Artist C", "Song C1")})
        self.assertEqual(len(calls), 3)

    def test_freqblog_client_uses_top_five_artists_and_top_five_tracks(self):
        from easywrapper.audio_enrichment import FreqblogAudioClient

        events = [
            ListeningEvent("Artist A", "Album 1", "Song A1", datetime(2025, 1, 1, 21, 0)),
            ListeningEvent("Artist A", "Album 1", "Song A1", datetime(2025, 1, 1, 21, 5)),
            ListeningEvent("Artist A", "Album 1", "Song A2", datetime(2025, 1, 1, 21, 10)),
            ListeningEvent("Artist A", "Album 1", "Song A3", datetime(2025, 1, 1, 21, 15)),
            ListeningEvent("Artist A", "Album 1", "Song A4", datetime(2025, 1, 1, 21, 20)),
            ListeningEvent("Artist A", "Album 1", "Song A5", datetime(2025, 1, 1, 21, 25)),
            ListeningEvent("Artist A", "Album 1", "Song A6", datetime(2025, 1, 1, 21, 30)),
            ListeningEvent("Artist B", "Album 2", "Song B1", datetime(2025, 1, 2, 21, 0)),
            ListeningEvent("Artist B", "Album 2", "Song B2", datetime(2025, 1, 2, 21, 5)),
            ListeningEvent("Artist C", "Album 3", "Song C1", datetime(2025, 1, 3, 21, 0)),
            ListeningEvent("Artist C", "Album 3", "Song C2", datetime(2025, 1, 3, 21, 5)),
            ListeningEvent("Artist D", "Album 4", "Song D1", datetime(2025, 1, 4, 21, 0)),
            ListeningEvent("Artist E", "Album 5", "Song E1", datetime(2025, 1, 5, 21, 0)),
            ListeningEvent("Artist F", "Album 6", "Song F1", datetime(2025, 1, 6, 21, 0)),
            ListeningEvent("Artist G", "Album 7", "Song G1", datetime(2025, 1, 7, 21, 0)),
        ]

        client = FreqblogAudioClient(api_key="demo-key")
        calls = []

        class FakeResponse:
            def __init__(self, payload):
                self.status_code = 200
                self._payload = payload
            def json(self):
                return self._payload

        def fake_get(url, params=None, headers=None, timeout=None):
            calls.append((url, params, headers))
            track = params["track"] if params else ""
            artist = params["artist"] if params else ""
            return FakeResponse({
                "track_name": track,
                "artist_name": artist,
                "bpm": 110.0,
                "energy": 0.75,
                "danceability": 0.82,
                "valence": 0.64,
                "acousticness": 0.3,
                "speechiness": 0.2,
                "instrumentalness": 0.1,
            })

        with patch("easywrapper.audio_enrichment.requests.get", side_effect=fake_get):
            result = client.enrich_tracks(events)

        self.assertLessEqual(len(result), 25)
        self.assertGreaterEqual(len(calls), 5)
        self.assertLessEqual(len(calls), 25)
        artists_requested = {call[1]["artist"] for call in calls}
        self.assertIn("Artist A", artists_requested)
        self.assertNotIn("Artist G", artists_requested)

    def test_freqblog_audio_normalizer_handles_none_feature_fields(self):
        from easywrapper.audio_enrichment import _normalize_audio_features

        result = _normalize_audio_features(
            {
                "tempo": 110.0,
                "danceability": 0.82,
                "energy": 0.75,
                "valence": 0.64,
                "acousticness": 0.3,
                "speechiness": None,
                "instrumentalness": None,
            },
            "Artist A",
            "Song A1",
            "Album 1",
        )

        self.assertEqual(result["tempo"], 110.0)
        self.assertIsNone(result["speechiness"])
        self.assertIsNone(result["instrumentalness"])

    def test_effective_artists_uses_matching_log_and_exp_base(self):
        # 2 equally played artists: H_2 = 1.0, H_e = ln(2), Hill D_1 MUST equal 2.0 (NOT e^1 = 2.718).
        events = [
            ListeningEvent("Artist A", "Alb", "T1", datetime(2025, 1, 1, 12, 0)),
            ListeningEvent("Artist A", "Alb", "T2", datetime(2025, 1, 1, 13, 0)),
            ListeningEvent("Artist B", "Alb", "T3", datetime(2025, 1, 1, 14, 0)),
            ListeningEvent("Artist B", "Alb", "T4", datetime(2025, 1, 1, 15, 0)),
        ]
        summary = build_wrapped_summary(events)
        self.assertAlmostEqual(summary["effective_artists"], 2.0, places=3)
        self.assertLessEqual(summary["effective_artists"], summary["unique_artists"])
        self.assertAlmostEqual(summary["listening_diversity"], 1.0, places=3)

        # 4 equally played artists: D_1 must equal 4.0 (old buggy code produced e^2 = 7.4!).
        events4 = [
            ListeningEvent(f"Artist {i}", "Alb", f"T{i}", datetime(2025, 1, 1, 10 + i, 0))
            for i in range(4)
        ]
        summary4 = build_wrapped_summary(events4)
        self.assertAlmostEqual(summary4["effective_artists"], 4.0, places=3)

    def test_late_night_window_and_baseline_are_consistent(self):
        events = [
            ListeningEvent("A", "Alb", "T1", datetime(2025, 1, 1, 21, 30)),  # NOT in 22:00-05:00
            ListeningEvent("A", "Alb", "T2", datetime(2025, 1, 1, 22, 0)),   # IN
            ListeningEvent("A", "Alb", "T3", datetime(2025, 1, 2, 4, 59)),   # IN
            ListeningEvent("A", "Alb", "T4", datetime(2025, 1, 2, 5, 0)),    # NOT in
        ]
        summary = build_wrapped_summary(events)
        self.assertEqual(NIGHT_START_HOUR, 22)
        self.assertEqual(NIGHT_END_HOUR, 5)
        self.assertEqual(NIGHT_BASELINE_PCT, 29.2)
        self.assertEqual(summary["mood_profile"]["night_share"], 50.0)
        self.assertEqual(summary["analysis_categories"][0]["score"], 50.0)
        late_sig = next(s for s in summary["research_signals"] if "Late-night" in s["name"])
        self.assertEqual(late_sig["value"], 50.0)
        self.assertIn("29.2%", late_sig["baseline"])
        self.assertNotIn("20.8%", late_sig["scope"])

    def test_mood_profile_does_not_fabricate_audio_values_without_metadata(self):
        events = [
            ListeningEvent("A", "Alb", "T1", datetime(2025, 1, 1, 23, 0)),
            ListeningEvent("A", "Alb", "T2", datetime(2025, 1, 2, 23, 30)),
        ]
        summary = build_wrapped_summary(events)
        self.assertFalse(summary["mood_profile"]["available"])
        self.assertIsNone(summary["mood_profile"]["energy"])
        self.assertIsNone(summary["mood_profile"]["valence"])
        self.assertIsNone(summary["mood_profile"]["tempo"])
        self.assertIsNone(summary["mood_profile"]["acousticness"])
        self.assertIsNone(summary["audio_profile"]["energy"]["median"])
        self.assertNotIn("median energy is 0.", summary["listener_profile"]["summary"].lower())

    def test_audio_profile_uses_play_weighted_median_and_coverage(self):
        class FakeAudioClient:
            def enrich_tracks(self, events):
                return [
                    {"artist": "A", "track": "Hot", "energy": 0.9, "valence": 0.8, "tempo": 120.0},
                    {"artist": "B", "track": "Calm", "energy": 0.2, "valence": 0.3, "tempo": 80.0},
                ]

        events = [
            ListeningEvent("A", "Alb", "Hot", datetime(2025, 1, 1, 10, 0)),
            ListeningEvent("A", "Alb", "Hot", datetime(2025, 1, 1, 11, 0)),
            ListeningEvent("A", "Alb", "Hot", datetime(2025, 1, 1, 12, 0)),
            ListeningEvent("B", "Alb", "Calm", datetime(2025, 1, 1, 13, 0)),
            ListeningEvent("C", "Alb", "Missing", datetime(2025, 1, 1, 14, 0)),
        ]
        summary = build_wrapped_summary(events, audio_client=FakeAudioClient())
        energy = summary["audio_profile"]["energy"]
        # 3 plays at 0.9, 1 play at 0.2 -> weighted median is 0.9 (not unweighted 0.55)
        self.assertEqual(energy["median"], 0.9)
        self.assertEqual(energy["matched_plays"], 4)
        self.assertEqual(energy["total_plays"], 5)
        self.assertEqual(energy["coverage"], 0.8)
        self.assertEqual(energy["track_coverage"], 0.667)

    def test_load_listening_history_maps_reordered_header_columns(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "reordered.csv"
            csv_path.write_text(
                "timestamp,track_name,artist_name,album_name\n"
                "2025-01-01T21:00:00Z,Dreamer,Laufey,Bewitched\n"
                "2025-01-01T21:00:00Z,Dreamer,Laufey,Bewitched\n"
                "bad-ts,Lifetime,Faye Webster,Underdressed\n",
                encoding="utf-8",
            )
            result = load_listening_history_with_stats(csv_path, timezone_name="UTC")

        self.assertTrue(result.has_header)
        self.assertEqual(len(result.events), 1)
        self.assertEqual(result.events[0].artist, "Laufey")
        self.assertEqual(result.events[0].track, "Dreamer")
        self.assertEqual(result.duplicate_rows, 1)
        self.assertEqual(result.skipped_rows, 1)

    def test_load_listening_history_converts_aware_timestamps_and_rejects_bad_tz(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "tz.csv"
            csv_path.write_text(
                "artist,album,track,timestamp\n"
                "Laufey,Bewitched,Dreamer,2025-01-01T23:00:00+02:00\n",
                encoding="utf-8",
            )
            events = load_listening_history(csv_path, timezone_name="UTC")
            self.assertEqual(events[0].listened_at.tzinfo, timezone.utc)
            self.assertEqual(events[0].listened_at.hour, 21)

            with self.assertRaises(ValueError):
                load_listening_history(csv_path, timezone_name="Mars/Olympus_Mons")

    def test_familiarity_curve_includes_single_play_tracks(self):
        events = [
            ListeningEvent("A", "Alb", "Repeated", datetime(2025, 1, 1, 10, 0)),
            ListeningEvent("A", "Alb", "Repeated", datetime(2025, 1, 1, 11, 0)),
            ListeningEvent("B", "Alb", "Once1", datetime(2025, 1, 1, 12, 0)),
            ListeningEvent("C", "Alb", "Once2", datetime(2025, 1, 1, 13, 0)),
        ]
        summary = build_wrapped_summary(events)
        curve = {item["play_count"]: item["track_count"] for item in summary["familiarity_curve"]}
        self.assertEqual(curve, {1: 2, 2: 1})

    def test_time_analysis_zero_fills_24_hours_and_orders_weekdays(self):
        events = [
            ListeningEvent("A", "Alb", "T1", datetime(2025, 1, 6, 9, 0)),   # Monday
            ListeningEvent("A", "Alb", "T2", datetime(2025, 1, 12, 22, 0)), # Sunday
        ]
        summary = build_wrapped_summary(events)
        hourly = summary["time_analysis"]["hourly_distribution"]
        self.assertEqual(len(hourly), 24)
        self.assertEqual(hourly[9]["count"], 1)
        self.assertEqual(hourly[22]["count"], 1)
        self.assertEqual(hourly[0]["count"], 0)
        self.assertEqual(
            list(summary["time_analysis"]["day_of_week"].keys()),
            ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
        )

    def test_taste_drift_detail_flags_low_sample_and_gaps(self):
        events = [
            ListeningEvent("A", "Alb", "T1", datetime(2025, 1, 1, 10, 0)),
            ListeningEvent("B", "Alb", "T2", datetime(2025, 3, 1, 10, 0)),
        ]
        summary = build_wrapped_summary(events)
        self.assertEqual(len(summary["taste_drift_detail"]), 1)
        detail = summary["taste_drift_detail"][0]
        self.assertFalse(detail["contiguous"])
        self.assertTrue(detail["low_sample"])
        self.assertEqual(detail["jsd"], 1.0)

    def test_local_json_audio_client_does_not_use_artist_only_fallback(self):
        from easywrapper.audio_enrichment import LocalJsonAudioClient

        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "laufey.json").write_text(json.dumps({"bpm": 100.0, "energy": 0.5}), encoding="utf-8")
            client = LocalJsonAudioClient(data_dir=tmpdir)
            events = [
                ListeningEvent("Laufey", "Bewitched", "Dreamer", datetime(2025, 1, 1, 21, 0)),
            ]
            self.assertEqual(client.enrich_tracks(events), [])

    def test_spotify_client_stops_on_batch_403_and_extracts_release_date(self):
        from easywrapper.spotify_client import SpotifyAudioClient

        client = SpotifyAudioClient("client-id", "client-secret")
        client._token = "test-token"
        client.search_track = lambda artist, track: {
            "id": "tid1",
            "album": {"release_date": "2023-09-08"},
        }
        calls = []

        def fake_request(method, url, **kwargs):
            calls.append(url)
            class Resp:
                status_code = 403
                headers = {}
                def raise_for_status(self):
                    err = requests.HTTPError("403 Forbidden")
                    err.response = self
                    raise err
            return Resp()

        with patch("easywrapper.spotify_client.requests.request", side_effect=fake_request):
            self.assertEqual(client.get_audio_features_batch(["tid1", "tid2"]), {})
            self.assertEqual(len(calls), 1)

    def test_html_report_embeds_config_and_avoids_legacy_bugs(self):
        events = [
            ListeningEvent("Laufey", "Bewitched", "Dreamer", datetime(2025, 1, 1, 22, 0)),
            ListeningEvent("Faye Webster", "Underdressed", "Lifetime", datetime(2025, 2, 1, 10, 0)),
        ]
        summary = build_wrapped_summary(events)
        event_dicts = [
            {"artist": e.artist, "album": e.album, "track": e.track, "timestamp": e.listened_at.isoformat()}
            for e in events
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            out = generate_html_report(summary, event_dicts, Path(tmpdir) / "report.html", tz="UTC")
            html = out.read_text(encoding="utf-8")

        self.assertIn('"nightStart":22', html)
        self.assertIn('"nightBaseline":29.2', html)
        self.assertNotIn("sig.limit", html)
        self.assertNotIn("Spotify audio vibes", html)
        self.assertIn("24-hour listening distribution", html)
        self.assertIn("Day-of-week distribution", html)
        self.assertIn("Artist discovery by month", html)
        self.assertIn("Track replay distribution", html)
        self.assertIn("Month-to-month taste drift", html)

    def test_reminiscence_bump_uses_play_weighted_release_years(self):
        class FakeAudioClient:
            def enrich_tracks(self, events):
                return [
                    {"artist": "A", "track": "Old", "release_date": "1975-01-01", "energy": 0.5},
                    {"artist": "B", "track": "New", "release_date": "2024-06-01", "energy": 0.6},
                ]

        events = [
            ListeningEvent("A", "Alb", "Old", datetime(2025, 1, 1, 10, 0)),
            ListeningEvent("A", "Alb", "Old", datetime(2025, 1, 1, 11, 0)),
            ListeningEvent("A", "Alb", "Old", datetime(2025, 1, 1, 12, 0)),
            ListeningEvent("B", "Alb", "New", datetime(2025, 1, 1, 13, 0)),
        ]
        summary = build_wrapped_summary(events, audio_client=FakeAudioClient())
        bump = summary["reminiscence_bump"]
        self.assertTrue(bump["available"])
        self.assertEqual(bump["average_release_year"], 1987.2)
        self.assertEqual(bump["by_decade"], [{"decade": "1970s", "plays": 3}, {"decade": "2020s", "plays": 1}])


if __name__ == "__main__":
    unittest.main()
