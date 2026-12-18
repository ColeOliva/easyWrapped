from __future__ import annotations

import csv
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List
from zoneinfo import ZoneInfo

from .models import ListeningEvent

# Canonical fixed-window definitions shared across Python and HTML reports.
NIGHT_START_HOUR = 22
NIGHT_END_HOUR = 5
NIGHT_WINDOW_HOURS = (24 - NIGHT_START_HOUR + NIGHT_END_HOUR) % 24  # 7 hours: 22:00-04:59
NIGHT_BASELINE_PCT = round((NIGHT_WINDOW_HOURS / 24.0) * 100.0, 1)   # 29.2%
HOUR_BASELINE_PCT = round(100.0 / 24.0, 1)                           # 4.2%
WEEKDAY_BASELINE_PCT = round(100.0 / 7.0, 1)                         # 14.3%
REPLAY_MIN_PLAYS = 5
LOW_SAMPLE_MONTH_PLAYS = 20
LOW_COVERAGE_PCT = 25.0

WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

_HEADER_ALIASES: dict[str, set[str]] = {
    "artist": {"artist", "artist_name", "artistname", "master_metadata_album_artist_name"},
    "album": {"album", "album_name", "albumname", "master_metadata_album_album_name"},
    "track": {"track", "track_name", "trackname", "song", "title", "master_metadata_track_name"},
    "timestamp": {"timestamp", "listened_at", "played_at", "date", "time", "ts", "uts"},
}


@dataclass(frozen=True)
class LoadResult:
    events: list[ListeningEvent]
    skipped_rows: int = 0
    duplicate_rows: int = 0
    has_header: bool = False
    timezone_name: str | None = None


def _format_hour(hour: int) -> str:
    return f"{hour:02d}:00"


def _is_night_hour(hour: int) -> bool:
    if NIGHT_START_HOUR > NIGHT_END_HOUR:
        return hour >= NIGHT_START_HOUR or hour < NIGHT_END_HOUR
    return NIGHT_START_HOUR <= hour < NIGHT_END_HOUR


def _normalize_text(value: str | None) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _normalize_artist_name(artist: str | None) -> str:
    cleaned = _normalize_text(artist)
    if not cleaned:
        return ""
    cleaned = re.sub(r"\s+feat(?:uring)?\.?\s+.*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+&\s+", " and ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+\(.*?\)$", "", cleaned)
    return cleaned.strip()


def _artist_key(artist: str | None) -> str:
    return _normalize_artist_name(artist).casefold()


def _track_key(artist: str | None, track: str | None) -> tuple[str, str]:
    return (_artist_key(artist), _normalize_text(track).casefold())


def _canonical_display_names(events: List[ListeningEvent]) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
    """Map case-folded artist/track keys to their most common display spelling."""
    artist_variants: dict[str, Counter[str]] = defaultdict(Counter)
    track_variants: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for event in events:
        norm_artist = _normalize_artist_name(event.artist)
        norm_track = _normalize_text(event.track)
        if not norm_artist or not norm_track:
            continue
        a_key = norm_artist.casefold()
        t_key = (a_key, norm_track.casefold())
        artist_variants[a_key][norm_artist] += 1
        track_variants[t_key][norm_track] += 1

    artist_display = {key: counts.most_common(1)[0][0] for key, counts in artist_variants.items()}
    track_display = {key: counts.most_common(1)[0][0] for key, counts in track_variants.items()}
    return artist_display, track_display


def _day_part_for_hour(hour: int) -> str:
    if 5 <= hour < 12:
        return "Morning"
    if 12 <= hour < 17:
        return "Afternoon"
    if 17 <= hour < NIGHT_START_HOUR:
        return "Evening"
    return "Night"


def _resolve_timezone(timezone_name: str | None):
    if not timezone_name:
        return None
    if str(timezone_name).strip().upper() in {"UTC", "ETC/UTC", "Z", "GMT"}:
        return timezone.utc
    try:
        return ZoneInfo(timezone_name)
    except Exception as exc:
        raise ValueError(
            f"Unknown timezone {timezone_name!r}. Use an IANA name such as 'America/New_York' or 'UTC' "
            "(on Windows you may need: pip install tzdata)."
        ) from exc


def _parse_datetime(value: str | None, timezone_name: str | None = None, *, zone: ZoneInfo | None = None) -> datetime | None:
    if value is None:
        return None

    text = str(value).strip()
    if not text:
        return None

    if zone is None and timezone_name:
        zone = _resolve_timezone(timezone_name)

    parsed: datetime | None = None
    # Prefer ISO 8601 first so timezone offsets and Z are always parsed unambiguously.
    iso_candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(iso_candidate)
    except ValueError:
        parsed = None

    if parsed is None:
        formats = (
            "%d %b %Y, %H:%M",
            "%d %b %Y %H:%M",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y/%m/%d %H:%M:%S",
            "%Y/%m/%d %H:%M",
            "%m/%d/%Y %H:%M",
            "%d/%m/%Y %H:%M",
        )
        for fmt in formats:
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue

    if parsed is None:
        # Support Unix epoch seconds if an export uses integer timestamps (e.g. Last.fm uts).
        if re.fullmatch(r"\d{10}", text):
            parsed = datetime.fromtimestamp(int(text), tz=timezone.utc)
        else:
            return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=zone if zone is not None else timezone.utc)
    elif zone is not None:
        parsed = parsed.astimezone(zone)

    return parsed


def _detect_header_mapping(row: list[str]) -> dict[str, int] | None:
    """Return column indices if row looks like a CSV header containing required fields."""
    normalized = [_normalize_text(cell).lower().replace(" ", "_") for cell in row]
    mapping: dict[str, int] = {}
    for canonical, aliases in _HEADER_ALIASES.items():
        for idx, col in enumerate(normalized):
            if col in aliases and canonical not in mapping:
                mapping[canonical] = idx
                break
    # Require at least artist, track, and timestamp columns to treat the row as a header.
    if {"artist", "track", "timestamp"}.issubset(mapping):
        return mapping
    return None


def _calculate_shannon_entropy_nats(counter: Counter) -> float:
    total = sum(count for count in counter.values() if count > 0)
    if total <= 0:
        return 0.0
    return -sum((count / total) * math.log(count / total) for count in counter.values() if count > 0)


def _calculate_effective_artists(artist_counter: Counter) -> float:
    """Hill number of order 1: D_1 = exp(H_e) = 2^(H_2)."""
    if not artist_counter:
        return 0.0
    total = sum(count for count in artist_counter.values() if count > 0)
    if total <= 0:
        return 0.0
    return math.exp(_calculate_shannon_entropy_nats(artist_counter))


def _calculate_listening_diversity(artist_counter: Counter) -> float:
    """Pielou's evenness: H / ln(S), normalized to [0, 1]."""
    non_zero = [count for count in artist_counter.values() if count > 0]
    if len(non_zero) <= 1:
        return 0.0
    entropy = _calculate_shannon_entropy_nats(artist_counter)
    max_entropy = math.log(len(non_zero))
    if max_entropy <= 0:
        return 0.0
    return round(entropy / max_entropy, 3)


def _month_index(month_key: str) -> int:
    year, month = month_key.split("-")
    return int(year) * 12 + (int(month) - 1)


def _build_discovery_by_month(events: List[ListeningEvent], artist_display: dict[str, str]) -> list[dict]:
    month_map: dict[str, Counter[str]] = defaultdict(Counter)
    for event in events:
        key = _artist_key(event.artist)
        if not key:
            continue
        month = event.listened_at.strftime("%Y-%m")
        month_map[month][key] += 1

    seen_artists: set[str] = set()
    results: list[dict] = []
    for month in sorted(month_map):
        month_counter = month_map[month]
        new_keys = {artist for artist in month_counter if artist not in seen_artists}
        repeat_keys = {artist for artist in month_counter if artist in seen_artists}
        new_plays = sum(month_counter[k] for k in new_keys)
        repeat_plays = sum(month_counter[k] for k in repeat_keys)
        total_plays = new_plays + repeat_plays
        seen_artists.update(new_keys)
        results.append({
            "month": month,
            "plays": total_plays,
            "new_artists": len(new_keys),
            "repeat_artists": len(repeat_keys),
            "new_artist_plays": new_plays,
            "repeat_artist_plays": repeat_plays,
            "discovery_play_share": round((new_plays / total_plays) * 100.0, 1) if total_plays else 0.0,
            "top_artists": [
                {"artist": artist_display.get(artist, artist), "plays": count}
                for artist, count in month_counter.most_common(5)
            ],
        })
    return results


def _jensen_shannon_divergence(left: Counter, right: Counter) -> float:
    """Base-2 Jensen-Shannon divergence, bounded in [0, 1]."""
    keys = set(left) | set(right)
    if not keys:
        return 0.0

    left_total = sum(left.values())
    right_total = sum(right.values())
    if left_total <= 0 or right_total <= 0:
        return 0.0

    jsd = 0.0
    for key in keys:
        p = left.get(key, 0) / left_total
        q = right.get(key, 0) / right_total
        m = 0.5 * (p + q)
        if p > 0 and m > 0:
            jsd += 0.5 * p * math.log2(p / m)
        if q > 0 and m > 0:
            jsd += 0.5 * q * math.log2(q / m)
    return round(min(max(jsd, 0.0), 1.0), 4)


def _build_taste_drift_detail(events: List[ListeningEvent]) -> list[dict]:
    month_artist_counts: dict[str, Counter[str]] = defaultdict(Counter)
    for event in events:
        key = _artist_key(event.artist)
        if not key:
            continue
        month = event.listened_at.strftime("%Y-%m")
        month_artist_counts[month][key] += 1

    months = sorted(month_artist_counts)
    if len(months) < 2:
        return []

    details: list[dict] = []
    for left_month, right_month in zip(months, months[1:]):
        left_counts = month_artist_counts[left_month]
        right_counts = month_artist_counts[right_month]
        left_plays = sum(left_counts.values())
        right_plays = sum(right_counts.values())
        month_gap = _month_index(right_month) - _month_index(left_month)
        details.append({
            "from_month": left_month,
            "to_month": right_month,
            "jsd": _jensen_shannon_divergence(left_counts, right_counts),
            "left_plays": left_plays,
            "right_plays": right_plays,
            "contiguous": month_gap == 1,
            "low_sample": left_plays < LOW_SAMPLE_MONTH_PLAYS or right_plays < LOW_SAMPLE_MONTH_PLAYS,
        })
    return details


def _build_taste_drift(events: List[ListeningEvent], drift_detail: list[dict] | None = None) -> float:
    details = drift_detail if drift_detail is not None else _build_taste_drift_detail(events)
    if not details:
        return 0.0
    return round(sum(item["jsd"] for item in details) / len(details), 3)


def _build_familiarity_curve(events: List[ListeningEvent]) -> list[dict]:
    """Full histogram of play counts per unique track, including single-play tracks."""
    track_counts = Counter(_track_key(event.artist, event.track) for event in events)
    if not track_counts:
        return []
    histogram = Counter(track_counts.values())
    return [
        {"play_count": play_count, "track_count": count}
        for play_count, count in sorted(histogram.items())
    ]


def _build_reminiscence_bump(events: List[ListeningEvent], audio_features: list[dict]) -> dict:
    track_counts = Counter(_track_key(event.artist, event.track) for event in events)
    year_weights: list[tuple[float, int]] = []
    decade_plays: Counter[str] = Counter()
    seen_tracks: set[tuple[str, str]] = set()

    for item in audio_features:
        if not isinstance(item, dict):
            continue
        value = item.get("release_date") or item.get("release_year")
        if value is None or value == "":
            continue
        try:
            year = int(str(value)[:4])
        except (TypeError, ValueError):
            continue
        if not (1900 <= year <= 2100):
            continue
        t_key = _track_key(item.get("artist"), item.get("track"))
        if t_key in seen_tracks:
            continue
        seen_tracks.add(t_key)
        weight = track_counts.get(t_key, 1) if events else 1
        year_weights.append((float(year), weight))
        decade_plays[f"{(year // 10) * 10}s"] += weight

    if not year_weights:
        return {"available": False, "message": "No release years were available in the enriched metadata."}

    total_weight = sum(w for _, w in year_weights)
    avg_year = sum(y * w for y, w in year_weights) / total_weight
    years = [int(y) for y, _ in year_weights]
    return {
        "available": True,
        "average_release_year": round(avg_year, 1),
        "median_release_year": round(_weighted_quantile(year_weights, 0.5), 1),
        "earliest_release_year": min(years),
        "latest_release_year": max(years),
        "sample_size": len(year_weights),
        "play_coverage": round(sum(w for _, w in year_weights) / max(len(events), 1), 3) if events else 0.0,
        "by_decade": [
            {"decade": decade, "plays": plays}
            for decade, plays in sorted(decade_plays.items())
        ],
        "message": "Play-weighted release-year summary from enriched metadata only; check coverage before interpreting.",
    }


def load_listening_history_with_stats(csv_path: str | Path, timezone_name: str | None = None) -> LoadResult:
    csv_path = Path(csv_path)
    zone = _resolve_timezone(timezone_name)
    events: List[ListeningEvent] = []
    seen_keys: set[tuple[str, str, str, str]] = set()
    skipped_rows = 0
    duplicate_rows = 0

    with csv_path.open("r", newline="", encoding="utf-8-sig") as handle:
        rows = [row for row in csv.reader(handle) if row and any(cell.strip() for cell in row)]

    if not rows:
        return LoadResult(events=[], timezone_name=timezone_name)

    header_map = _detect_header_mapping(rows[0])
    if header_map is not None:
        has_header = True
        data_rows = rows[1:]
        artist_idx = header_map["artist"]
        album_idx = header_map.get("album")
        track_idx = header_map["track"]
        timestamp_idx = header_map["timestamp"]
    else:
        has_header = False
        data_rows = rows
        artist_idx, album_idx, track_idx, timestamp_idx = 0, 1, 2, 3

    for row in data_rows:
        required_max = max(artist_idx, track_idx, timestamp_idx)
        if len(row) <= required_max:
            skipped_rows += 1
            continue

        artist = _normalize_artist_name(row[artist_idx])
        album = _normalize_text(row[album_idx]) if album_idx is not None and len(row) > album_idx else ""
        track = _normalize_text(row[track_idx])
        timestamp_value = row[timestamp_idx].strip()

        timestamp = _parse_datetime(timestamp_value, zone=zone)
        if not artist or not track or timestamp is None:
            skipped_rows += 1
            continue

        key = (artist.casefold(), track.casefold(), album.casefold(), timestamp.isoformat())
        if key in seen_keys:
            duplicate_rows += 1
            continue
        seen_keys.add(key)

        events.append(ListeningEvent(artist=artist, album=album, track=track, listened_at=timestamp))

    return LoadResult(
        events=events,
        skipped_rows=skipped_rows,
        duplicate_rows=duplicate_rows,
        has_header=has_header,
        timezone_name=timezone_name,
    )


def load_listening_history(csv_path: str | Path, timezone_name: str | None = None) -> List[ListeningEvent]:
    return load_listening_history_with_stats(csv_path, timezone_name=timezone_name).events


def _weighted_quantile(pairs: list[tuple[float, float]], q: float) -> float:
    """Exact play-level Type-7 quantile computed in O(k log k) without expanding ties."""
    valid = [(float(v), float(w)) for v, w in pairs if w > 0 and math.isfinite(v) and math.isfinite(w)]
    if not valid:
        return 0.0
    valid.sort(key=lambda pair: pair[0])
    total = sum(w for _, w in valid)
    if len(valid) == 1 or total <= 1.0:
        return valid[0][0]

    def _value_at(index: int) -> float:
        acc = 0.0
        for val, weight in valid:
            acc += weight
            if index < acc:
                return val
        return valid[-1][0]

    pos = (total - 1.0) * q
    lower = int(math.floor(pos))
    upper = int(math.ceil(pos))
    v_lo = _value_at(lower)
    if lower == upper:
        return v_lo
    v_hi = _value_at(upper)
    return v_lo + (pos - lower) * (v_hi - v_lo)


def _numeric_feature_value(item: dict, name: str) -> float | None:
    raw = item.get(name)
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    if name == "tempo" and value <= 0:
        return None
    if name in {"energy", "valence", "acousticness", "danceability", "speechiness", "instrumentalness"}:
        if not (0.0 <= value <= 1.0):
            return None
    return value


def _build_audio_profile(events: List[ListeningEvent], audio_features: list[dict]) -> dict:
    metric_names = ("energy", "valence", "tempo", "acousticness")
    track_counts = Counter(_track_key(event.artist, event.track) for event in events)
    total_plays = len(events)
    total_unique_tracks = len(track_counts)

    # Deduplicate audio metadata by normalized (artist, track) key.
    feature_by_track: dict[tuple[str, str], dict] = {}
    for item in audio_features:
        if not isinstance(item, dict):
            continue
        t_key = _track_key(item.get("artist"), item.get("track"))
        if t_key not in feature_by_track:
            feature_by_track[t_key] = item

    profile: dict[str, dict] = {}
    for name in metric_names:
        pairs: list[tuple[float, float]] = []
        if events:
            for t_key, plays in track_counts.items():
                item = feature_by_track.get(t_key)
                if item is None:
                    continue
                value = _numeric_feature_value(item, name)
                if value is not None:
                    pairs.append((value, float(plays)))
        else:
            for item in feature_by_track.values():
                value = _numeric_feature_value(item, name)
                if value is not None:
                    pairs.append((value, 1.0))

        digits = 1 if name == "tempo" else 3
        if not pairs:
            profile[name] = {
                "available": False,
                "median": None,
                "iqr": None,
                "sample_size": 0,
                "matched_plays": 0,
                "total_plays": total_plays,
                "coverage": 0.0,
                "track_coverage": 0.0,
                "note": "No enriched audio values were available for this metric.",
            }
            continue

        matched_plays = int(sum(w for _, w in pairs))
        q1 = _weighted_quantile(pairs, 0.25)
        med = _weighted_quantile(pairs, 0.50)
        q3 = _weighted_quantile(pairs, 0.75)
        play_cov = round(matched_plays / total_plays, 3) if total_plays else 0.0
        track_cov = round(len(pairs) / total_unique_tracks, 3) if total_unique_tracks else 0.0

        profile[name] = {
            "available": True,
            "median": round(med, digits),
            "iqr": [round(q1, digits), round(q3, digits)],
            "sample_size": len(pairs),
            "matched_plays": matched_plays,
            "total_plays": total_plays,
            "coverage": play_cov,
            "track_coverage": track_cov,
            "note": "Play-weighted median and IQR (Q1–Q3). Coverage is matched plays divided by total plays in the window.",
        }

    return profile


def _energy_label(value: float | None) -> str:
    if value is None:
        return "Unavailable"
    if value >= 0.7:
        return "High-energy"
    if value >= 0.4:
        return "Mid-energy"
    return "Low-key"


def _valence_label(value: float | None) -> str:
    if value is None:
        return "Unavailable"
    if value >= 0.65:
        return "Bright"
    if value >= 0.35:
        return "Mixed"
    return "Dark, moody"


def _tempo_label(value: float | None) -> str:
    if value is None:
        return "Unavailable"
    if value >= 120:
        return "Fast"
    if value >= 90:
        return "Steady"
    return "Slow"


def _acoustic_label(value: float | None) -> str:
    if value is None:
        return "Unavailable"
    if value >= 0.6:
        return "Mostly acoustic"
    if value >= 0.3:
        return "Mixed acoustic / produced"
    return "Mostly electronic / produced"


def _build_mood_profile(events: List[ListeningEvent], audio_profile: dict) -> dict:
    if not events:
        return {
            "available": False,
            "energy": None,
            "energy_label": "Unavailable",
            "valence": None,
            "valence_label": "Unavailable",
            "tempo": None,
            "tempo_label": "Unavailable",
            "acousticness": None,
            "focus_label": "Unavailable",
            "night_share": 0.0,
            "night_baseline": NIGHT_BASELINE_PCT,
            "night_share_label": "No data",
        }

    night_plays = sum(1 for event in events if _is_night_hour(event.listened_at.hour))
    night_share = round((night_plays / len(events)) * 100.0, 1)

    energy = audio_profile["energy"]["median"]
    valence = audio_profile["valence"]["median"]
    tempo = audio_profile["tempo"]["median"]
    acousticness = audio_profile["acousticness"]["median"]
    has_audio = any(v is not None for v in (energy, valence, tempo, acousticness))

    diff = night_share - NIGHT_BASELINE_PCT
    if diff >= 10.0:
        night_label = "Above uniform baseline"
    elif diff <= -10.0:
        night_label = "Below uniform baseline"
    else:
        night_label = "Near uniform baseline"

    return {
        "available": has_audio,
        "energy": energy,
        "energy_label": _energy_label(energy),
        "valence": valence,
        "valence_label": _valence_label(valence),
        "tempo": tempo,
        "tempo_label": _tempo_label(tempo),
        "acousticness": acousticness,
        "focus_label": _acoustic_label(acousticness),
        "night_share": night_share,
        "night_baseline": NIGHT_BASELINE_PCT,
        "night_share_label": night_label,
    }


def _compute_core_metrics(events: List[ListeningEvent]) -> dict:
    total_plays = len(events)
    artist_counter = Counter(_artist_key(event.artist) for event in events if _artist_key(event.artist))
    track_counter = Counter(_track_key(event.artist, event.track) for event in events if _artist_key(event.artist) and _normalize_text(event.track))
    hour_counter = Counter(event.listened_at.hour for event in events)
    active_days = {event.listened_at.date().isoformat() for event in events}
    night_days = {event.listened_at.date().isoformat() for event in events if _is_night_hour(event.listened_at.hour)}

    unique_artists = len(artist_counter)
    unique_tracks = len(track_counter)
    replay_rate = max(0.0, 1.0 - (unique_tracks / max(total_plays, 1))) * 100.0
    heavy_replay_plays = sum(count for count in track_counter.values() if count >= REPLAY_MIN_PLAYS)
    heavy_replay_share = (heavy_replay_plays / max(total_plays, 1)) * 100.0
    top_5_share = sum(count for _, count in artist_counter.most_common(5)) / max(total_plays, 1) * 100.0

    night_plays = sum(1 for event in events if _is_night_hour(event.listened_at.hour))
    night_share = (night_plays / max(total_plays, 1)) * 100.0

    peak_hour, peak_count = max(hour_counter.items(), key=lambda item: (item[1], -item[0])) if hour_counter else (0, 0)
    peak_hour_share = (peak_count / max(total_plays, 1)) * 100.0

    effective_artists = _calculate_effective_artists(artist_counter)
    evenness = _calculate_listening_diversity(artist_counter)

    return {
        "total_plays": total_plays,
        "unique_artists": unique_artists,
        "unique_tracks": unique_tracks,
        "artist_counter": artist_counter,
        "track_counter": track_counter,
        "hour_counter": hour_counter,
        "active_days": len(active_days),
        "night_active_days": len(night_days),
        "night_day_share": (len(night_days) / max(len(active_days), 1)) * 100.0,
        "replay_rate": replay_rate,
        "heavy_replay_share": heavy_replay_share,
        "top_5_share": top_5_share,
        "night_plays": night_plays,
        "night_share": night_share,
        "peak_hour": peak_hour,
        "peak_count": peak_count,
        "peak_hour_share": peak_hour_share,
        "effective_artists": effective_artists,
        "evenness": evenness,
    }


def _build_analysis_categories(metrics: dict) -> list[dict]:
    if not metrics or metrics["total_plays"] == 0:
        return []

    night_share = metrics["night_share"]
    peak_hour_share = metrics["peak_hour_share"]
    replay_rate = metrics["replay_rate"]
    top_5_share = metrics["top_5_share"]
    effective_artists = metrics["effective_artists"]
    unique_artists = metrics["unique_artists"]

    return [
        {
            "name": "Late-night share",
            "score": round(night_share, 1),
            "description": (
                f"{night_share:.1f}% of plays fall in the fixed {NIGHT_START_HOUR:02d}:00–{NIGHT_END_HOUR:02d}:00 local-time window "
                f"(uniform {NIGHT_WINDOW_HOURS}-hour baseline: {NIGHT_BASELINE_PCT:.1f}%)."
            ),
        },
        {
            "name": "Peak-hour share",
            "score": round(peak_hour_share, 1),
            "description": (
                f"The strongest hour ({_format_hour(metrics['peak_hour'])}) accounts for {peak_hour_share:.1f}% of plays "
                f"(uniform 1-hour baseline: {HOUR_BASELINE_PCT:.1f}%)."
            ),
        },
        {
            "name": "Replay rate",
            "score": round(replay_rate, 1),
            "description": f"{replay_rate:.1f}% of plays are repeat listens rather than first plays of unique tracks in this window.",
        },
        {
            "name": "Top-5 artist share",
            "score": round(top_5_share, 1),
            "description": f"The top five artists account for {top_5_share:.1f}% of total plays.",
        },
        {
            "name": "Artist diversity",
            "score": round(effective_artists, 1),
            "description": (
                f"Effective number of artists (Hill number D₁ = exp(H) = 2^(H₂)): {effective_artists:.1f} "
                f"across {unique_artists} unique artists (Pielou evenness: {metrics['evenness']:.3f})."
            ),
        },
    ]


def _build_research_signals(metrics: dict) -> list[dict]:
    if not metrics or metrics["total_plays"] == 0:
        return []

    night_diff = metrics["night_share"] - NIGHT_BASELINE_PCT
    return [
        {
            "name": "Peak-hour share",
            "value": round(metrics["peak_hour_share"], 1),
            "display_value": f"{metrics['peak_hour_share']:.1f}% at {_format_hour(metrics['peak_hour'])}",
            "baseline": f"{HOUR_BASELINE_PCT:.1f}% (uniform 1/24)",
            "method": "Top hour plays divided by total plays in the selected window.",
            "scope": "Window- and timezone-specific; descriptive only, not a personality label.",
        },
        {
            "name": "Late-night share",
            "value": round(metrics["night_share"], 1),
            "display_value": f"{metrics['night_share']:.1f}% ({night_diff:+.1f} pp vs baseline)",
            "baseline": f"{NIGHT_BASELINE_PCT:.1f}% (uniform {NIGHT_WINDOW_HOURS}/24)",
            "method": f"Plays in {NIGHT_START_HOUR:02d}:00–{NIGHT_END_HOUR:02d}:00 divided by total plays. Active on {metrics['night_active_days']}/{metrics['active_days']} days ({metrics['night_day_share']:.1f}%).",
            "scope": "Compare against the 7-hour uniform baseline (29.2%). Plays cluster in sessions, so day-level counts help check robustness.",
        },
        {
            "name": "Replay rate",
            "value": round(metrics["replay_rate"], 1),
            "display_value": f"{metrics['replay_rate']:.1f}% (heavy {REPLAY_MIN_PLAYS}+: {metrics['heavy_replay_share']:.1f}%)",
            "baseline": "N/A (depends on window length)",
            "method": "1 - (unique tracks / total plays). Heavy replay is share of plays on tracks heard 5+ times.",
            "scope": "Rises with window length; compare windows of similar size.",
        },
        {
            "name": "Top-5 artist share",
            "value": round(metrics["top_5_share"], 1),
            "display_value": f"{metrics['top_5_share']:.1f}%",
            "baseline": "N/A (concentration measure)",
            "method": "Plays for the five most-played artists divided by total plays.",
            "scope": "Measures concentration, not quality or breadth of taste.",
        },
        {
            "name": "Effective artists (Hill D₁)",
            "value": round(metrics["effective_artists"], 1),
            "display_value": f"{metrics['effective_artists']:.1f} of {metrics['unique_artists']} (evenness {metrics['evenness']:.2f})",
            "baseline": f"Range: 1 to {metrics['unique_artists']} unique",
            "method": "exp(H) = 2^(H₂) using matching log/exponential bases (Hill, 1973); evenness is H / ln(S).",
            "scope": "Grows with listening volume; compare windows of similar total plays.",
        },
    ]


def _build_listener_profile(events: List[ListeningEvent], mood_profile: dict, analysis_categories: list[dict], metrics: dict | None = None, audio_profile: dict | None = None) -> dict:
    if not events or not metrics:
        return {
            "archetype": "No data",
            "headline": "No listening data yet.",
            "summary": "Once you load a listening history CSV, the summary will describe your selected window.",
            "categories": [],
            "primary_trait": "Unavailable",
            "evidence": [],
        }

    late_night = metrics["night_share"]
    night_diff = late_night - NIGHT_BASELINE_PCT
    peak_hour_share = metrics["peak_hour_share"]
    artist_count = metrics["unique_artists"]
    energy_value = mood_profile.get("energy")
    valence_value = mood_profile.get("valence")
    energy_cov = ((audio_profile or {}).get("energy") or {}).get("coverage", 0.0) * 100.0
    valence_cov = ((audio_profile or {}).get("valence") or {}).get("coverage", 0.0) * 100.0

    if late_night >= NIGHT_BASELINE_PCT + 10.0:
        archetype = "Late-night pattern"
        headline = "The selected window skews toward late-night listening."
        summary = (
            f"In the selected window, {late_night:.1f}% of plays happen between {NIGHT_START_HOUR:02d}:00 and {NIGHT_END_HOUR:02d}:00 local time "
            f"({night_diff:+.1f} percentage points vs the {NIGHT_BASELINE_PCT:.1f}% uniform baseline), across {metrics['night_active_days']} of {metrics['active_days']} active days. "
            f"Peak hour ({_format_hour(metrics['peak_hour'])}) accounts for {peak_hour_share:.1f}% of total plays."
        )
    elif energy_value is not None and energy_value < 0.4:
        archetype = "Low-energy pattern"
        headline = "Enriched tracks in the selected window skew lower in energy."
        summary = (
            f"Across {artist_count} artists in the selected window, play-weighted median energy is {energy_value:.2f} "
            f"({energy_cov:.0f}% play coverage)"
            + (f" and median valence is {valence_value:.2f} ({valence_cov:.0f}% coverage)." if valence_value is not None else ".")
        )
    elif valence_value is not None and valence_value >= 0.65:
        archetype = "Bright-valence pattern"
        headline = "Enriched tracks in the selected window skew higher in valence."
        summary = (
            f"Across {artist_count} artists in the selected window, play-weighted median valence is {valence_value:.2f} "
            f"({valence_cov:.0f}% play coverage)"
            + (f" with median energy {energy_value:.2f} ({energy_cov:.0f}% coverage)." if energy_value is not None else ".")
        )
    else:
        archetype = "Balanced pattern"
        headline = "The selected window shows no extreme time-of-day skew."
        audio_clause = (
            f" Play-weighted median energy is {energy_value:.2f} ({energy_cov:.0f}% coverage)"
            + (f" and median valence is {valence_value:.2f} ({valence_cov:.0f}% coverage)." if valence_value is not None else ".")
            if energy_value is not None
            else " No enriched audio metadata matched this window, so no energy or valence estimate is reported."
        )
        summary = (
            f"In the selected window, {late_night:.1f}% of plays fall in {NIGHT_START_HOUR:02d}:00–{NIGHT_END_HOUR:02d}:00 "
            f"(vs {NIGHT_BASELINE_PCT:.1f}% uniform baseline), with {metrics['effective_artists']:.1f} effective artists across {artist_count} unique artists.{audio_clause}"
        )

    evidence = [
        {
            "label": "Late-night share",
            "value": f"{late_night:.1f}%",
            "detail": f"Plays in {NIGHT_START_HOUR:02d}:00–{NIGHT_END_HOUR:02d}:00 divided by total plays (uniform 7-hour baseline: {NIGHT_BASELINE_PCT:.1f}%).",
        },
        {
            "label": "Peak-hour share",
            "value": f"{peak_hour_share:.1f}%",
            "detail": f"Plays at {_format_hour(metrics['peak_hour'])} divided by total plays (uniform 1-hour baseline: {HOUR_BASELINE_PCT:.1f}%).",
        },
        {
            "label": "Median energy",
            "value": f"{energy_value:.2f}" if energy_value is not None else "N/A",
            "detail": (
                f"Play-weighted median across {energy_cov:.0f}% of plays."
                if energy_value is not None
                else "No matching audio metadata; value is intentionally omitted rather than estimated."
            ),
        },
        {
            "label": "Median valence",
            "value": f"{valence_value:.2f}" if valence_value is not None else "N/A",
            "detail": (
                f"Play-weighted median across {valence_cov:.0f}% of plays."
                if valence_value is not None
                else "No matching audio metadata; value is intentionally omitted rather than estimated."
            ),
        },
    ]

    return {
        "archetype": archetype,
        "headline": headline,
        "summary": summary,
        "categories": analysis_categories,
        "primary_trait": mood_profile.get("energy_label", "Unavailable") if mood_profile.get("available") else "Time-based",
        "evidence": evidence,
    }


def _build_time_analysis(events: List[ListeningEvent]) -> dict:
    if not events:
        return {
            "peak_hour": None,
            "peak_hour_count": 0,
            "day_part": None,
            "day_of_week": {day: 0 for day in WEEKDAY_NAMES},
            "hourly_distribution": [{"hour": _format_hour(h), "count": 0} for h in range(24)],
            "avg_tracks_per_day": 0.0,
            "avg_tracks_per_active_day": 0.0,
            "unique_days": 0,
            "calendar_days": 0,
            "late_night_window": f"{NIGHT_START_HOUR:02d}:00-{NIGHT_END_HOUR:02d}:00",
            "late_night_baseline_pct": NIGHT_BASELINE_PCT,
        }

    hour_counter = Counter(event.listened_at.hour for event in events)
    weekday_counter = Counter(event.listened_at.weekday() for event in events)
    daily_counter = Counter(event.listened_at.date().isoformat() for event in events)

    dates = [event.listened_at.date() for event in events]
    calendar_days = (max(dates) - min(dates)).days + 1
    peak_hour = max(hour_counter.items(), key=lambda item: (item[1], -item[0]))[0]
    peak_hour_count = hour_counter[peak_hour]

    return {
        "peak_hour": _format_hour(peak_hour),
        "peak_hour_count": peak_hour_count,
        "day_part": _day_part_for_hour(peak_hour),
        "day_of_week": {WEEKDAY_NAMES[idx]: weekday_counter.get(idx, 0) for idx in range(7)},
        "hourly_distribution": [
            {"hour": _format_hour(hour), "count": hour_counter.get(hour, 0)}
            for hour in range(24)
        ],
        "avg_tracks_per_day": round(len(events) / calendar_days, 2),
        "avg_tracks_per_active_day": round(sum(daily_counter.values()) / len(daily_counter), 2),
        "unique_days": len(daily_counter),
        "calendar_days": calendar_days,
        "late_night_window": f"{NIGHT_START_HOUR:02d}:00-{NIGHT_END_HOUR:02d}:00",
        "late_night_baseline_pct": NIGHT_BASELINE_PCT,
    }


def _build_monthly_trend(events: List[ListeningEvent]) -> list[dict]:
    month_counter = Counter(event.listened_at.strftime("%Y-%m") for event in events)
    return [
        {"month": month, "plays": count}
        for month, count in sorted(month_counter.items())
    ]


def build_wrapped_summary(events: Iterable[ListeningEvent], spotify_client=None, audio_client=None):
    events = list(events)
    constants = {
        "night_start_hour": NIGHT_START_HOUR,
        "night_end_hour": NIGHT_END_HOUR,
        "night_window_hours": NIGHT_WINDOW_HOURS,
        "night_baseline_pct": NIGHT_BASELINE_PCT,
        "hour_baseline_pct": HOUR_BASELINE_PCT,
        "weekday_baseline_pct": WEEKDAY_BASELINE_PCT,
        "replay_min_plays": REPLAY_MIN_PLAYS,
        "low_sample_month_plays": LOW_SAMPLE_MONTH_PLAYS,
        "low_coverage_pct": LOW_COVERAGE_PCT,
    }

    if not events:
        empty_audio = _build_audio_profile([], [])
        empty_mood = _build_mood_profile([], empty_audio)
        return {
            "total_tracks": 0,
            "unique_artists": 0,
            "unique_tracks": 0,
            "effective_artists": 0.0,
            "top_artists": [],
            "top_tracks": [],
            "listening_window": {"first": None, "last": None},
            "most_active_day": None,
            "time_analysis": _build_time_analysis([]),
            "monthly_trend": [],
            "discovery_by_month": [],
            "artist_trends": [],
            "listening_diversity": 0.0,
            "taste_drift": 0.0,
            "taste_drift_detail": [],
            "familiarity_curve": [],
            "reminiscence_bump": {"available": False, "message": "No release years are available without enriched metadata."},
            "audio_features": [],
            "audio_profile": empty_audio,
            "mood_profile": empty_mood,
            "analysis_categories": [],
            "listener_profile": _build_listener_profile([], empty_mood, []),
            "research_signals": [],
            "constants": constants,
        }

    artist_display, track_display = _canonical_display_names(events)
    metrics = _compute_core_metrics(events)
    artist_counter = metrics["artist_counter"]
    track_counter = metrics["track_counter"]
    weekday_counter = Counter(event.listened_at.weekday() for event in events)
    busiest_weekday = WEEKDAY_NAMES[max(weekday_counter.items(), key=lambda item: (item[1], -item[0]))[0]]

    discovery_by_month = _build_discovery_by_month(events, artist_display)
    taste_drift_detail = _build_taste_drift_detail(events)

    provider = audio_client or spotify_client
    audio_features = provider.enrich_tracks(events) if provider is not None else []

    audio_profile = _build_audio_profile(events, audio_features)
    mood_profile = _build_mood_profile(events, audio_profile)
    analysis_categories = _build_analysis_categories(metrics)
    listener_profile = _build_listener_profile(events, mood_profile, analysis_categories, metrics, audio_profile)
    research_signals = _build_research_signals(metrics)

    return {
        "total_tracks": metrics["total_plays"],
        "unique_artists": metrics["unique_artists"],
        "unique_tracks": metrics["unique_tracks"],
        "effective_artists": round(metrics["effective_artists"], 2),
        "top_artists": [
            {"artist": artist_display.get(key, key), "plays": count}
            for key, count in artist_counter.most_common(10)
        ],
        "top_tracks": [
            {
                "artist": artist_display.get(t_key[0], t_key[0]),
                "track": track_display.get(t_key, t_key[1]),
                "plays": count,
            }
            for t_key, count in track_counter.most_common(10)
        ],
        "listening_window": {
            "first": min(event.listened_at for event in events).isoformat(),
            "last": max(event.listened_at for event in events).isoformat(),
        },
        "most_active_day": busiest_weekday,
        "time_analysis": _build_time_analysis(events),
        "monthly_trend": _build_monthly_trend(events),
        "discovery_by_month": discovery_by_month,
        "artist_trends": [
            {"month": item["month"], "top_artists": item["top_artists"]}
            for item in discovery_by_month
        ],
        "listening_diversity": metrics["evenness"],
        "taste_drift": _build_taste_drift(events, taste_drift_detail),
        "taste_drift_detail": taste_drift_detail,
        "familiarity_curve": _build_familiarity_curve(events),
        "reminiscence_bump": _build_reminiscence_bump(events, audio_features),
        "audio_features": audio_features,
        "audio_profile": audio_profile,
        "mood_profile": mood_profile,
        "analysis_categories": analysis_categories,
        "listener_profile": listener_profile,
        "research_signals": research_signals,
        "constants": constants,
    }
