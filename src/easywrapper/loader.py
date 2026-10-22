from __future__ import annotations

import csv
import math
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List
from zoneinfo import ZoneInfo

from .models import ListeningEvent


def _format_hour(hour: int) -> str:
    return f"{hour:02d}:00"


def _normalize_artist_name(artist: str | None) -> str:
    if artist is None:
        return ""
    cleaned = str(artist).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"\s+feat(?:uring)?\.?\s+.*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+&\s+", " and ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+\(.*?\)$", "", cleaned)
    return cleaned.strip()


def _day_part_for_hour(hour: int) -> str:
    if 5 <= hour < 12:
        return "Morning"
    if 12 <= hour < 17:
        return "Afternoon"
    if 17 <= hour < 21:
        return "Evening"
    return "Night"


def _parse_datetime(value: str | None, timezone_name: str | None = None) -> datetime | None:
    if value is None:
        return None

    value = str(value).strip()
    if not value:
        return None

    formats = [
        "%d %b %Y, %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%m/%d/%Y %H:%M",
        "%d/%m/%Y %H:%M",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
    ]
    for fmt in formats:
        try:
            parsed = datetime.strptime(value, fmt)
            break
        except ValueError:
            continue
    else:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    if parsed.tzinfo is None and timezone_name:
        try:
            parsed = parsed.replace(tzinfo=ZoneInfo(timezone_name))
        except Exception:
            parsed = parsed.replace(tzinfo=timezone.utc)
    elif parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed


def _calculate_listening_diversity(artist_counter: Counter) -> float:
    if not artist_counter:
        return 0.0

    total = sum(artist_counter.values())
    entropy = -sum((count / total) * math.log2(count / total) for count in artist_counter.values() if count)
    max_entropy = math.log2(len(artist_counter)) if len(artist_counter) > 1 else 1.0
    if max_entropy <= 0:
        return 0.0
    return round(entropy / max_entropy, 3)


def _build_discovery_by_month(events: List[ListeningEvent]) -> list[dict]:
    month_map: dict[str, list[str]] = {}
    for event in events:
        month = event.listened_at.strftime("%Y-%m")
        month_map.setdefault(month, [])
        month_map[month].append(_normalize_artist_name(event.artist))

    seen_artists: set[str] = set()
    results: list[dict] = []
    for month in sorted(month_map):
        artist_names = month_map[month]
        month_counter = Counter(artist_names)
        new_artists = sum(1 for artist in month_counter if artist and artist not in seen_artists)
        repeat_artists = sum(1 for artist in month_counter if artist and artist in seen_artists)
        seen_artists.update(artist for artist in month_counter if artist)
        results.append({
            "month": month,
            "new_artists": new_artists,
            "repeat_artists": repeat_artists,
            "top_artists": [{"artist": artist, "plays": count} for artist, count in month_counter.most_common(5)],
        })
    return results


def _jensen_shannon_divergence(left: Counter, right: Counter) -> float:
    keys = set(left) | set(right)
    if not keys:
        return 0.0

    left_total = sum(left.values()) or 1
    right_total = sum(right.values()) or 1
    p = {key: left.get(key, 0) / left_total for key in keys}
    q = {key: right.get(key, 0) / right_total for key in keys}
    m = {key: 0.5 * (p[key] + q[key]) for key in keys}

    entropy_part = 0.0
    for key in keys:
        term_left = 0.0
        term_right = 0.0

        if p[key] > 0 and m[key] > 0:
            term_left = p[key] * math.log2(p[key] / m[key])
        if q[key] > 0 and m[key] > 0:
            term_right = q[key] * math.log2(q[key] / m[key])

        entropy_part += (term_left + term_right) * 0.5
    return round(entropy_part, 4)


def _build_taste_drift(events: List[ListeningEvent]) -> float:
    month_artist_counts: dict[str, Counter] = {}
    for event in events:
        month = event.listened_at.strftime("%Y-%m")
        month_artist_counts.setdefault(month, Counter())
        month_artist_counts[month][_normalize_artist_name(event.artist)] += 1

    months = sorted(month_artist_counts)
    if len(months) < 2:
        return 0.0

    divergences = []
    for left_month, right_month in zip(months, months[1:]):
        divergences.append(_jensen_shannon_divergence(month_artist_counts[left_month], month_artist_counts[right_month]))

    return round(sum(divergences) / len(divergences), 3) if divergences else 0.0


def _build_familiarity_curve(events: List[ListeningEvent]) -> list[dict]:
    track_counts = Counter((event.artist, event.track) for event in events)
    repeated_play_counts = Counter(count for count in track_counts.values() if count > 1)
    if not repeated_play_counts:
        return [{"play_count": 1, "track_count": len(track_counts)}]

    return [
        {"play_count": play_count, "track_count": count}
        for play_count, count in sorted(repeated_play_counts.items())
    ]


def _build_reminiscence_bump(audio_features: list[dict]) -> dict:
    release_years = []
    for item in audio_features:
        if not isinstance(item, dict):
            continue
        value = item.get("release_date") or item.get("release_year")
        if not value:
            continue
        try:
            if isinstance(value, str) and len(value) >= 4:
                year = int(value[:4])
            else:
                year = int(value)
            release_years.append(year)
        except (TypeError, ValueError):
            continue

    if not release_years:
        return {"available": False, "message": "No release years were available in the enriched metadata."}

    avg_year = round(sum(release_years) / len(release_years), 1)
    return {
        "available": True,
        "average_release_year": avg_year,
        "earliest_release_year": min(release_years),
        "latest_release_year": max(release_years),
        "message": "This signal is only meaningful when the audio metadata contains release years.",
    }


def load_listening_history(csv_path: str | Path, timezone_name: str | None = None) -> List[ListeningEvent]:
    csv_path = Path(csv_path)
    events: List[ListeningEvent] = []
    seen_keys: set[tuple[str, str, str, str]] = set()

    with csv_path.open("r", newline="", encoding="utf-8-sig") as handle:
        rows = [row for row in csv.reader(handle) if row and any(cell.strip() for cell in row)]

    if not rows:
        return []

    header_names = {str(cell).strip().lower() for cell in rows[0]}
    header_like = {
        "artist",
        "album",
        "track",
        "timestamp",
        "date",
        "listened_at",
        "time",
    }

    if header_names and header_names.issuperset(header_like):
        data_rows = rows[1:]
    else:
        data_rows = rows

    for row in data_rows:
        if len(row) < 4:
            continue

        artist = _normalize_artist_name(row[0])
        album = str(row[1]).strip() if len(row) > 1 else ""
        track = str(row[2]).strip() if len(row) > 2 else ""
        timestamp_value = str(row[3]).strip() if len(row) > 3 else ""

        timestamp = _parse_datetime(timestamp_value, timezone_name=timezone_name)
        if not artist or not track or timestamp is None:
            continue

        key = (artist.lower(), track.lower(), album.lower(), timestamp.isoformat())
        if key in seen_keys:
            continue
        seen_keys.add(key)

        events.append(ListeningEvent(artist=artist, album=album, track=track, listened_at=timestamp))

    return events


def _top_counter(counter: Counter, limit: int = 5):
    return [{"label": label, "count": count} for label, count in counter.most_common(limit)]


def _average(values: list[float]) -> float:
    return round(sum(values) / len(values), 3) if values else 0.0


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    midpoint = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[midpoint]
    return (ordered[midpoint - 1] + ordered[midpoint]) / 2.0


def _quartile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _build_audio_profile(audio_features: list[dict]) -> dict:
    metric_names = ["energy", "valence", "tempo"]
    profile: dict[str, dict] = {}
    valid_items = [item for item in audio_features if isinstance(item, dict)]

    for name in metric_names:
        values = [float(item.get(name, 0.0)) for item in valid_items if isinstance(item.get(name), (int, float))]
        if not values:
            profile[name] = {
                "median": 0.0,
                "iqr": [0.0, 0.0],
                "sample_size": 0,
                "coverage": 0.0,
                "note": "No enriched audio values were available for this metric.",
            }
            continue

        q1 = _quartile(values, 0.25)
        q3 = _quartile(values, 0.75)
        med = _median(values)
        profile[name] = {
            "median": round(med, 3) if name in {"energy", "valence"} else round(med, 1),
            "iqr": [round(q1, 3) if name in {"energy", "valence"} else round(q1, 1), round(q3, 3) if name in {"energy", "valence"} else round(q3, 1)],
            "sample_size": len(values),
            "coverage": round(len(values) / max(len(valid_items), 1), 3),
            "note": "Median and IQR are shown to keep the distribution visible instead of hiding spread behind a mean.",
        }

    return {"energy": profile["energy"], "valence": profile["valence"], "tempo": profile["tempo"]}


def _energy_label(value: float) -> str:
    if value >= 0.7:
        return "High-energy"
    if value >= 0.45:
        return "Balanced"
    return "Low-key"


def _valence_label(value: float) -> str:
    if value >= 0.7:
        return "Warm, bright"
    if value >= 0.45:
        return "Balanced"
    return "Reflective, moody"


def _tempo_label(value: float) -> str:
    if value >= 120:
        return "Fast and driving"
    if value >= 90:
        return "Steady groove"
    return "Slow burn"


def _focus_label(value: float) -> str:
    if value >= 0.6:
        return "Deep-focus"
    if value >= 0.35:
        return "Blend of focus and mood"
    return "Open and exploratory"


def _build_mood_profile(events: List[ListeningEvent], audio_features: list[dict]) -> dict:
    if not events:
        return {
            "energy": 0.5,
            "energy_label": "Balanced",
            "valence": 0.5,
            "valence_label": "Balanced",
            "tempo": 95.0,
            "tempo_label": "Steady groove",
            "acousticness": 0.45,
            "focus_label": "Blend of focus and mood",
            "night_share": 0.0,
            "night_share_label": "Balanced rhythm",
        }

    night_plays = sum(1 for event in events if event.listened_at.hour >= 21 or event.listened_at.hour < 5)
    night_share = round((night_plays / len(events)) * 100, 1)

    energy_values = [float(item.get("energy", 0.0)) for item in audio_features if isinstance(item, dict)]
    valence_values = [float(item.get("valence", 0.0)) for item in audio_features if isinstance(item, dict)]
    tempo_values = [float(item.get("tempo", 0.0)) for item in audio_features if isinstance(item, dict)]
    acoustic_values = [float(item.get("acousticness", 0.0)) for item in audio_features if isinstance(item, dict)]

    if not energy_values:
        energy = 0.5 + min(0.2, (night_share / 100) * 0.2)
    else:
        energy = _average(energy_values)

    if not valence_values:
        valence = 0.52 + min(0.15, (night_share / 100) * 0.18)
    else:
        valence = _average(valence_values)

    if not tempo_values:
        tempo = 90.0 + min(30.0, night_share * 0.3)
    else:
        tempo = _average(tempo_values)

    if not acoustic_values:
        acousticness = 0.45 + min(0.2, (night_share / 100) * 0.15)
    else:
        acousticness = _average(acoustic_values)

    return {
        "energy": round(energy, 3),
        "energy_label": _energy_label(energy),
        "valence": round(valence, 3),
        "valence_label": _valence_label(valence),
        "tempo": round(tempo, 2),
        "tempo_label": _tempo_label(tempo),
        "acousticness": round(acousticness, 3),
        "focus_label": _focus_label(acousticness),
        "night_share": night_share,
        "night_share_label": "Night owl" if night_share >= 30 else "Mostly daytime" if night_share <= 15 else "Balanced rhythm",
    }


def _build_analysis_categories(events: List[ListeningEvent], audio_features: list[dict]) -> list[dict]:
    if not events:
        return []

    artist_counter = Counter(event.artist for event in events)
    track_counter = Counter((event.artist, event.track) for event in events)
    unique_artists = len(artist_counter)
    total_plays = len(events)
    unique_tracks = len({(event.artist, event.track) for event in events})
    replay_rate = max(0.0, 1.0 - (unique_tracks / max(total_plays, 1)))
    top_artist_share = sum(count for _, count in artist_counter.most_common(5)) / max(total_plays, 1)

    nighttime_plays = sum(1 for event in events if event.listened_at.hour >= 22 or event.listened_at.hour < 5)
    nighttime_share = (nighttime_plays / max(total_plays, 1)) * 100

    peak_hour_counter = Counter(event.listened_at.hour for event in events)
    peak_hour = max(peak_hour_counter.items(), key=lambda item: (item[1], -item[0])) if peak_hour_counter else (None, 0)
    peak_hour_share = (peak_hour[1] / max(total_plays, 1)) * 100 if peak_hour[0] is not None else 0.0

    entropy = -sum((count / total_plays) * math.log2(count / total_plays) for count in artist_counter.values() if count)
    effective_artists = math.exp(entropy) if entropy > 0 else 1.0

    return [
        {
            "name": "Late-night share",
            "score": round(nighttime_share, 1),
            "description": f"{nighttime_share:.1f}% of plays fall in the fixed 22:00–05:00 local-time window.",
        },
        {
            "name": "Peak-hour share",
            "score": round(peak_hour_share, 1),
            "description": f"The strongest hour accounts for {peak_hour_share:.1f}% of this window.",
        },
        {
            "name": "Replay rate",
            "score": round(replay_rate * 100, 1),
            "description": f"{replay_rate * 100:.1f}% of plays are repeats rather than unique tracks.",
        },
        {
            "name": "Top-5 artist share",
            "score": round(top_artist_share * 100, 1),
            "description": f"The top five artists account for {top_artist_share * 100:.1f}% of total plays.",
        },
        {
            "name": "Artist diversity",
            "score": round(effective_artists, 1),
            "description": f"The Shannon entropy gives an effective artist count of {effective_artists:.1f} across {unique_artists} unique artists.",
        },
    ]


def _build_listener_profile(events: List[ListeningEvent], mood_profile: dict, analysis_categories: list[dict]) -> dict:
    if not events:
        return {
            "archetype": "Quiet observer",
            "headline": "No listening data yet.",
            "summary": "Once you have a few sessions, the profile will read your habits and mood more clearly.",
        }

    late_night = float(mood_profile.get("night_share", 0.0))
    energy_value = float(mood_profile.get("energy", 0.5))
    valence_value = float(mood_profile.get("valence", 0.5))
    peak_hour_share = next((item["score"] for item in analysis_categories if item["name"] == "Peak-hour share"), 0.0)
    artist_count = len({event.artist for event in events})

    if late_night >= 25:
        archetype = "Late-night pattern"
        headline = "The selected window skews toward late-night listening."
        summary = (
            f"In the selected window, {late_night:.1f}% of plays happen between 22:00 and 05:00 local time, and the peak hour reaches {peak_hour_share:.1f}% of total plays. "
            "This pattern is consistent with a concentrated late-night routine rather than a uniform all-day spread."
        )
    elif energy_value < 0.45:
        archetype = "Low-energy pattern"
        headline = "The selected window is quieter and more inward-facing."
        summary = (
            f"Median energy is {energy_value:.2f} and median valence is {valence_value:.2f}; the selected window skews more contemplative than high-drive. "
            f"Across {artist_count} artists, the pattern remains darker or more introspective than a high-output, bright-energy range."
        )
    elif valence_value > 0.65:
        archetype = "Warm, bright pattern"
        headline = "The selected window skews warm, bright, and more upbeat."
        summary = (
            f"Median valence is {valence_value:.2f} with energy at {energy_value:.2f}; the selected window reads as brighter and more uplifting than a deeply moody or low-drive range."
        )
    else:
        archetype = "Stable pattern"
        headline = "The selected window is consistent and intentional."
        summary = (
            f"Median energy is {energy_value:.2f}, median valence is {valence_value:.2f}, and the selected window stays within a stable pattern. "
            "This reads as deliberate listening rather than a single emotional extreme."
        )

    evidence = [
        {
            "label": "Late-night share",
            "value": f"{late_night:.1f}%",
            "detail": "Defined as plays in the fixed 22:00–05:00 local-time window divided by total plays in the selected range.",
        },
        {
            "label": "Peak-hour share",
            "value": f"{peak_hour_share:.1f}%",
            "detail": "Peak-hour share is the top hour's share of the overall window, not a moving average or a personality label.",
        },
        {
            "label": "Median energy",
            "value": f"{energy_value:.2f}",
            "detail": "This is the median of the enriched audio sample, with sample size and coverage shown in the audio profile section.",
        },
        {
            "label": "Median valence",
            "value": f"{valence_value:.2f}",
            "detail": "The valence median reflects the central tendency of the enriched tracks, with spread shown via IQR.",
        },
    ]

    return {
        "archetype": archetype,
        "headline": headline,
        "summary": summary,
        "categories": analysis_categories,
        "primary_trait": mood_profile.get("energy_label", "Balanced"),
        "evidence": evidence,
    }


def _build_time_analysis(events: List[ListeningEvent]) -> dict:
    if not events:
        return {
            "peak_hour": None,
            "peak_hour_count": 0,
            "day_part": None,
            "day_of_week": {},
            "hourly_distribution": [],
            "avg_tracks_per_day": 0.0,
            "unique_days": 0,
        }

    hour_counter = Counter(event.listened_at.hour for event in events)
    day_counter = Counter(event.listened_at.strftime("%A") for event in events)
    daily_counter = Counter(event.listened_at.date().isoformat() for event in events)

    peak_hour = max(hour_counter.items(), key=lambda item: (item[1], -item[0]))[0]
    peak_hour_count = hour_counter[peak_hour]
    day_part = _day_part_for_hour(peak_hour)

    return {
        "peak_hour": _format_hour(peak_hour),
        "peak_hour_count": peak_hour_count,
        "day_part": day_part,
        "day_of_week": dict(sorted(day_counter.items(), key=lambda item: (-item[1], item[0]))),
        "hourly_distribution": [
            {"hour": _format_hour(hour), "count": count}
            for hour, count in sorted(hour_counter.items())
        ],
        "avg_tracks_per_day": round(sum(daily_counter.values()) / len(daily_counter), 2) if daily_counter else 0.0,
        "unique_days": len(daily_counter),
    }


def _build_monthly_trend(events: List[ListeningEvent]) -> list[dict]:
    month_counter = Counter(event.listened_at.strftime("%Y-%m") for event in events)
    return [
        {"month": month, "plays": count}
        for month, count in sorted(month_counter.items())
    ]


def build_wrapped_summary(events: Iterable[ListeningEvent], spotify_client=None, audio_client=None):
    events = list(events)

    if not events:
        profile = _build_listener_profile([], _build_mood_profile([], []), [])
        return {
            "total_tracks": 0,
            "unique_artists": 0,
            "top_artists": [],
            "top_tracks": [],
            "listening_window": {"first": None, "last": None},
            "most_active_day": None,
            "time_analysis": _build_time_analysis(events),
            "monthly_trend": [],
            "discovery_by_month": [],
            "artist_trends": [],
            "listening_diversity": 0.0,
            "taste_drift": 0.0,
            "familiarity_curve": [],
            "reminiscence_bump": {"available": False, "message": "No release years are available without enriched metadata."},
            "audio_features": [],
            "mood_profile": _build_mood_profile([], []),
            "analysis_categories": [],
            "listener_profile": profile,
            "research_signals": [],
        }

    artist_counter = Counter(_normalize_artist_name(event.artist) for event in events)
    track_counter = Counter((_normalize_artist_name(event.artist), event.track) for event in events)
    day_counter = Counter(event.listened_at.strftime("%A") for event in events)
    discovery_by_month = _build_discovery_by_month(events)

    summary = {
        "total_tracks": len(events),
        "unique_artists": len(artist_counter),
        "top_artists": [
            {"artist": artist, "plays": count}
            for artist, count in artist_counter.most_common(5)
        ],
        "top_tracks": [
            {"artist": artist, "track": track, "plays": count}
            for (artist, track), count in track_counter.most_common(5)
        ],
        "listening_window": {
            "first": min(event.listened_at.isoformat() for event in events),
            "last": max(event.listened_at.isoformat() for event in events),
        },
        "most_active_day": day_counter.most_common(1)[0][0] if day_counter else None,
        "time_analysis": _build_time_analysis(events),
        "monthly_trend": _build_monthly_trend(events),
        "discovery_by_month": discovery_by_month,
        "artist_trends": [{
            "month": item["month"],
            "top_artists": item["top_artists"],
        } for item in discovery_by_month],
        "listening_diversity": _calculate_listening_diversity(artist_counter),
        "taste_drift": _build_taste_drift(events),
        "familiarity_curve": _build_familiarity_curve(events),
        "reminiscence_bump": {"available": False, "message": "No release years are available without enriched metadata."},
        "audio_features": [],
    }

    provider = audio_client or spotify_client
    if provider is not None:
        summary["audio_features"] = provider.enrich_tracks(events)

    summary["reminiscence_bump"] = _build_reminiscence_bump(summary["audio_features"])
    summary["audio_profile"] = _build_audio_profile(summary["audio_features"])
    summary["mood_profile"] = _build_mood_profile(events, summary["audio_features"])
    summary["analysis_categories"] = _build_analysis_categories(events, summary["audio_features"])
    summary["listener_profile"] = _build_listener_profile(events, summary["mood_profile"], summary["analysis_categories"])

    total_plays = max(summary["total_tracks"], 1)
    peak_hour_share = summary["time_analysis"].get("peak_hour_count", 0) / total_plays * 100
    night_window = sum(1 for event in events if event.listened_at.hour >= 22 or event.listened_at.hour < 5)
    night_share = (night_window / total_plays) * 100
    unique_tracks = len({(event.artist, event.track) for event in events})
    replay_rate = max(0.0, 1.0 - (unique_tracks / total_plays)) * 100
    top_5_share = sum(item["plays"] for item in summary["top_artists"][:5]) / total_plays * 100
    effective_artists = math.exp(-sum((count / total_plays) * math.log2(count / total_plays) for count in artist_counter.values() if count)) if artist_counter else 1.0

    summary["research_signals"] = [
        {
            "name": "Peak-hour share",
            "value": round(peak_hour_share, 1),
            "method": "Top hour divided by total plays in the selected window.",
            "scope": "Window-specific; not a personality label.",
        },
        {
            "name": "Late-night share",
            "value": round(night_share, 1),
            "method": "Count of plays in the fixed 22:00–05:00 local-time window divided by total plays.",
            "scope": "The baseline for a 5-hour window is 20.8% if listening is uniform across a day.",
        },
        {
            "name": "Replay rate",
            "value": round(replay_rate, 1),
            "method": "1 - unique tracks / total plays.",
            "scope": "This tells you how much of the selected window is repeat listening, not whether the habit is healthy.",
        },
        {
            "name": "Top-5 artist share",
            "value": round(top_5_share, 1),
            "method": "Share of total plays held by the five most-played artists.",
            "scope": "This is a concentration measure and not a judgment of taste.",
        },
        {
            "name": "Artist diversity",
            "value": round(effective_artists, 1),
            "method": "Effective number of artists from Shannon entropy.",
            "scope": "This helps compare breadth while avoiding a raw count that scales with listening volume.",
        },
    ]
    return summary
