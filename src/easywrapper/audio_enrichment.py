from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Iterable, Protocol

import requests

from .loader import _artist_key, _normalize_text


def load_project_env() -> None:
    """Load key=value pairs from .env into os.environ without overriding existing vars."""
    project_root = Path(__file__).resolve().parents[2]
    candidates = [project_root / ".env", Path.cwd() / ".env"]
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved in seen or not candidate.exists():
            continue
        seen.add(resolved)
        for raw_line in candidate.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = (part.strip() for part in line.split("=", 1))
            if key and key not in os.environ:
                os.environ[key] = value.strip().strip("\"'")


class AudioFeatureClient(Protocol):
    def enrich_tracks(self, events: Iterable) -> list[dict]:
        ...


def _coerce_float(value) -> float | None:
    """Convert numeric values to finite floats, preserving missing data as None."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _round_optional(value, digits: int) -> float | None:
    parsed = _coerce_float(value)
    return round(parsed, digits) if parsed is not None else None


def _normalize_audio_features(
    payload: dict,
    artist: str,
    track: str,
    album: str,
    *,
    fallback_release_date: str | None = None,
) -> dict:
    metrics = payload or {}
    tempo_raw = metrics.get("tempo") if metrics.get("tempo") is not None else metrics.get("bpm")
    return {
        "artist": artist,
        "track": track,
        "album": album,
        "tempo": _round_optional(tempo_raw, 2),
        "danceability": _round_optional(metrics.get("danceability"), 3),
        "energy": _round_optional(metrics.get("energy"), 3),
        "valence": _round_optional(metrics.get("valence"), 3),
        "acousticness": _round_optional(metrics.get("acousticness"), 3),
        "speechiness": _round_optional(metrics.get("speechiness"), 3),
        "instrumentalness": _round_optional(metrics.get("instrumentalness"), 3),
        "key": metrics.get("key") or metrics.get("musical_key"),
        "camelot": metrics.get("camelot") or metrics.get("camelot_code"),
        "release_date": metrics.get("release_date") or fallback_release_date,
    }


class JsonAudioFeatureClient:
    """Reads a local directory of saved JSON payloads keyed by artist/track name."""

    def __init__(self, data_dir: str | os.PathLike[str] | None = None):
        load_project_env()
        default_dir = Path.cwd() / "data" / "audio_features"
        self.data_dir = Path(data_dir or os.getenv("AUDIO_FEATURES_DIR") or default_dir)

    @staticmethod
    def _slugify(value: str) -> str:
        cleaned = value.lower().strip()
        cleaned = "".join(ch if ch.isalnum() else "_" for ch in cleaned)
        while "__" in cleaned:
            cleaned = cleaned.replace("__", "_")
        return cleaned.strip("_")

    def _candidate_paths(self, artist: str, track: str) -> list[Path]:
        artist_slug = self._slugify(artist)
        track_slug = self._slugify(track)
        # Never fall back to artist-only filenames, which would misattribute one track's
        # audio profile to every track by that artist.
        return [
            self.data_dir / f"{artist_slug}__{track_slug}.json",
            self.data_dir / f"{artist_slug}_{track_slug}.json",
            self.data_dir / f"{track_slug}.json",
        ]

    def _load_payload(self, artist: str, track: str) -> dict | None:
        if not self.data_dir.exists():
            return None
        for candidate in self._candidate_paths(artist, track):
            if not candidate.exists():
                continue
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            if isinstance(payload, dict):
                return payload
        return None

    def enrich_tracks(self, events: Iterable) -> list[dict]:
        enriched: list[dict] = []
        seen: set[tuple[str, str]] = set()
        for event in events:
            artist = _normalize_text(getattr(event, "artist", ""))
            track = _normalize_text(getattr(event, "track", ""))
            album = _normalize_text(getattr(event, "album", ""))
            if not artist or not track:
                continue

            pair_key = (_artist_key(artist), track.casefold())
            if pair_key in seen:
                continue
            seen.add(pair_key)

            payload = self._load_payload(artist, track)
            if not payload:
                continue

            enriched.append(_normalize_audio_features(payload, artist, track, album))
        return enriched


class LocalJsonAudioClient(JsonAudioFeatureClient):
    """Compatibility alias for the local/offline data path."""


class FreqblogAudioClient:
    """Minimal adapter for the Freqblog lookup endpoint used in local wrapped reports."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = "https://api.freqblog.com",
        top_artists: int = 5,
        tracks_per_artist: int = 5,
        max_tracks: int | None = None,
        debug: bool = False,
    ):
        load_project_env()
        self.api_key = api_key or os.getenv("FREQBLOG_API_KEY")
        self.base_url = base_url.rstrip("/")
        self.top_artists = max(1, int(top_artists))
        self.tracks_per_artist = max(1, int(tracks_per_artist))
        self.max_tracks = max(1, int(max_tracks)) if max_tracks is not None else self.top_artists * self.tracks_per_artist
        self.debug = bool(debug)

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["X-Api-Key"] = self.api_key
        return headers

    def _lookup_by_track(self, artist: str, track: str) -> dict | None:
        if not self.api_key or not artist or not track:
            if self.debug:
                print(
                    f"Freqblog lookup skipped: missing key or blank artist/track "
                    f"(artist={bool(artist)}, track={bool(track)}, key={bool(self.api_key)})"
                )
            return None

        params = {"track": track, "artist": artist}
        try:
            if self.debug:
                print(f"Freqblog lookup -> artist={artist} | track={track}")
            response = requests.get(f"{self.base_url}/lookup", params=params, headers=self._headers(), timeout=12)
        except (requests.RequestException, OSError, TimeoutError) as exc:
            if self.debug:
                print(f"Freqblog lookup failed for {artist} - {track}: {exc}")
            return None

        if response.status_code >= 400:
            if self.debug:
                print(f"Freqblog lookup returned status {response.status_code} for {artist} - {track}")
            return None

        try:
            payload = response.json()
        except ValueError:
            if self.debug:
                print(f"Freqblog lookup returned invalid JSON for {artist} - {track}")
            return None

        if not isinstance(payload, dict):
            if self.debug:
                print(f"Freqblog lookup returned non-dict payload for {artist} - {track}: {type(payload).__name__}")
            return None

        if self.debug:
            key_preview = list(payload.keys())[:8]
            print(f"Freqblog success for {artist} - {track}: status={response.status_code}, keys={key_preview}")
        return payload

    def enrich_tracks(self, events: Iterable) -> list[dict]:
        events = list(events)
        if not events:
            return []

        artist_counts: dict[str, int] = {}
        artist_track_counts: dict[str, dict[str, int]] = {}
        display_lookup: dict[tuple[str, str], tuple[str, str, str]] = {}

        for event in events:
            artist = _normalize_text(getattr(event, "artist", ""))
            track = _normalize_text(getattr(event, "track", ""))
            album = _normalize_text(getattr(event, "album", ""))
            if not artist or not track:
                continue

            a_key = _artist_key(artist)
            t_key = track.casefold()
            artist_counts[a_key] = artist_counts.get(a_key, 0) + 1
            artist_track_counts.setdefault(a_key, {})
            artist_track_counts[a_key][t_key] = artist_track_counts[a_key].get(t_key, 0) + 1
            display_lookup.setdefault((a_key, t_key), (artist, track, album or "Unknown"))

        prioritized_artists = [
            artist
            for artist, _ in sorted(artist_counts.items(), key=lambda item: (-item[1], item[0]))[: self.top_artists]
        ]

        prioritized_pairs: list[tuple[str, str]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for a_key in prioritized_artists:
            tracks = sorted(
                artist_track_counts.get(a_key, {}).items(),
                key=lambda item: (-item[1], item[0]),
            )[: self.tracks_per_artist]
            for t_key, _ in tracks:
                pair = (a_key, t_key)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                prioritized_pairs.append(pair)

        prioritized_pairs = prioritized_pairs[: self.max_tracks]

        enriched: list[dict] = []
        for a_key, t_key in prioritized_pairs:
            artist_name, track_name, album_name = display_lookup[(a_key, t_key)]
            payload = self._lookup_by_track(artist_name, track_name)
            if not payload:
                continue
            enriched.append(_normalize_audio_features(payload, artist_name, track_name, album_name))

        return enriched


def create_audio_client(provider: str | None = None, **kwargs) -> AudioFeatureClient | None:
    load_project_env()
    provider_name = (provider or os.getenv("AUDIO_PROVIDER") or "local").lower()

    if provider_name in {"none", "disabled"}:
        return None

    if provider_name in {"local", "json", "offline", "data"}:
        return LocalJsonAudioClient(data_dir=kwargs.get("data_dir") or os.getenv("AUDIO_FEATURES_DIR"))

    if provider_name in {"freqblog", "freqblog-music"}:
        return FreqblogAudioClient(
            api_key=kwargs.get("api_key"),
            base_url=kwargs.get("base_url", "https://api.freqblog.com"),
            top_artists=kwargs.get("top_artists", 5),
            tracks_per_artist=kwargs.get("tracks_per_artist", 5),
            max_tracks=kwargs.get("max_tracks"),
            debug=bool(kwargs.get("debug", False)),
        )

    if provider_name in {"spotify", "sp"}:
        from .spotify_client import SpotifyAudioClient

        return SpotifyAudioClient(
            client_id=kwargs.get("client_id"),
            client_secret=kwargs.get("client_secret"),
            max_tracks=kwargs.get("max_tracks"),
            top_artists=kwargs.get("top_artists", 10),
            tracks_per_artist=kwargs.get("tracks_per_artist", 5),
        )

    return LocalJsonAudioClient(data_dir=kwargs.get("data_dir") or os.getenv("AUDIO_FEATURES_DIR"))
