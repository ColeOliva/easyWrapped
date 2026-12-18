from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from .loader import (
    HOUR_BASELINE_PCT,
    LOW_COVERAGE_PCT,
    LOW_SAMPLE_MONTH_PLAYS,
    NIGHT_BASELINE_PCT,
    NIGHT_END_HOUR,
    NIGHT_START_HOUR,
    NIGHT_WINDOW_HOURS,
    REPLAY_MIN_PLAYS,
    WEEKDAY_BASELINE_PCT,
    _artist_key,
    _is_night_hour,
    _normalize_artist_name,
    _normalize_text,
    _resolve_timezone,
)


def _parse_timestamp(value, zone):
    """Parse an ISO-style timestamp. Returns None when it can't be read.

    Aware timestamps (with an offset or Z) are converted to `zone` when one is
    given. Naive timestamps are used exactly as written.
    """
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if zone is not None and dt.tzinfo is not None:
        dt = dt.astimezone(zone)
    return dt


def _aggregate_events(events: list[dict], zone) -> dict:
    """Collapse the raw play log into per-month counts.

    The page only ever needs aggregates, so individual play timestamps never
    reach the HTML file.
    """
    artist_ids: dict[str, int] = {}
    artist_variants: dict[str, Counter[str]] = defaultdict(Counter)
    track_ids: dict[tuple[int, str], int] = {}
    track_variants: dict[tuple[int, str], Counter[str]] = defaultdict(Counter)
    months: dict[str, dict] = {}
    skipped = 0

    for event in events:
        dt = _parse_timestamp(event.get("timestamp"), zone)
        if dt is None:
            skipped += 1
            continue

        artist_display = _normalize_artist_name(event.get("artist")) or "Unknown"
        track_display = _normalize_text(event.get("track")) or "Unknown"
        a_key = artist_display.casefold()
        t_norm = track_display.casefold()

        artist_id = artist_ids.setdefault(a_key, len(artist_ids))
        artist_variants[a_key][artist_display] += 1
        track_id = track_ids.setdefault((artist_id, t_norm), len(track_ids))
        track_variants[(artist_id, t_norm)][track_display] += 1

        key = f"{dt.year:04d}-{dt.month:02d}"
        bucket = months.get(key)
        if bucket is None:
            bucket = months[key] = {
                "plays": 0,
                "a": Counter(),
                "t": Counter(),
                "h": [0] * 24,
                "w": [0] * 7,
                "days": set(),
                "night_days": set(),
                "first": None,
                "last": None,
            }

        day = dt.date().isoformat()
        bucket["plays"] += 1
        bucket["a"][artist_id] += 1
        bucket["t"][track_id] += 1
        bucket["h"][dt.hour] += 1
        bucket["w"][dt.weekday()] += 1  # Monday = 0
        bucket["days"].add(day)
        if _is_night_hour(dt.hour):
            bucket["night_days"].add(day)
        if bucket["first"] is None or day < bucket["first"]:
            bucket["first"] = day
        if bucket["last"] is None or day > bucket["last"]:
            bucket["last"] = day

    ordered_artists = [
        artist_variants[a_key].most_common(1)[0][0]
        for a_key in sorted(artist_ids, key=artist_ids.get)
    ]
    ordered_tracks = [
        [a_id, track_variants[(a_id, t_norm)].most_common(1)[0][0]]
        for (a_id, t_norm) in sorted(track_ids, key=track_ids.get)
    ]

    serialised = {
        key: {
            "plays": b["plays"],
            "a": [[i, n] for i, n in b["a"].items()],
            "t": [[i, n] for i, n in b["t"].items()],
            "h": b["h"],
            "w": b["w"],
            "days": len(b["days"]),
            "nightDays": len(b["night_days"]),
            "first": b["first"],
            "last": b["last"],
        }
        for key, b in sorted(months.items())
    }

    return {
        "artists": ordered_artists,
        "tracks": ordered_tracks,
        "months": serialised,
        "first": min((b["first"] for b in serialised.values()), default=None),
        "last": max((b["last"] for b in serialised.values()), default=None),
        "skipped": skipped,
    }


def _normalize_audio_for_html(audio_features: list[dict]) -> list[dict]:
    """Attach normalized artist/track keys so JS matching handles feat./case variants."""
    normalized: list[dict] = []
    for item in audio_features:
        if not isinstance(item, dict):
            continue
        copy = dict(item)
        copy["_aKey"] = _artist_key(item.get("artist"))
        copy["_tKey"] = _normalize_text(item.get("track")).casefold()
        normalized.append(copy)
    return normalized


def _to_script_json(data: dict) -> str:
    """JSON that is safe to place inside a <script> element."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return text.replace("</", "<\\/").replace("<!--", "<\\u0021--")


def generate_html_report(
    summary: dict,
    events: list[dict],
    output_path: str | Path,
    *,
    tz: str | None = None,
    duplicates_removed: int = 0,
    skipped_in_loader: int = 0,
) -> Path:
    """Write the interactive HTML report.

    tz: optional IANA timezone name, e.g. "America/Los_Angeles". Timestamps that
    carry an offset (or Z) are converted to it. Timestamps without an offset are
    assumed to already be local and are used as written.
    """
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    zone = _resolve_timezone(tz) if tz else None

    summary = summary or {}
    data = _aggregate_events(events, zone)
    data["tz"] = tz
    data["duplicatesRemoved"] = int(duplicates_removed or 0)
    data["skipped"] = int(data["skipped"]) + int(skipped_in_loader or 0)
    data["audio_features"] = _normalize_audio_for_html(list(summary.get("audio_features") or []))
    data["config"] = {
        "nightStart": NIGHT_START_HOUR,
        "nightEnd": NIGHT_END_HOUR,
        "nightHours": NIGHT_WINDOW_HOURS,
        "nightBaseline": NIGHT_BASELINE_PCT,
        "hourBaseline": HOUR_BASELINE_PCT,
        "weekdayBaseline": WEEKDAY_BASELINE_PCT,
        "replayMin": REPLAY_MIN_PLAYS,
        "lowSampleMonth": LOW_SAMPLE_MONTH_PLAYS,
        "lowCoverage": LOW_COVERAGE_PCT,
    }

    html = HTML_TEMPLATE.replace("__DATA_JSON__", _to_script_json(data), 1)
    output_path.write_text(html, encoding="utf-8")
    return output_path


HTML_TEMPLATE = r"""<!doctype html>
<html lang='en'>
  <head>
    <meta charset='utf-8'>
    <meta name='viewport' content='width=device-width, initial-scale=1'>
    <title>easyWrapper — Listening Report</title>
    <style>
      :root {
        --bg: #f4f7fb;
        --panel: #ffffff;
        --panel-alt: #f9fafb;
        --text: #111827;
        --muted: #6b7280;
        --border: #e5e7eb;
        --accent: #059669;
        --accent-bright: #34d399;
        --accent-soft: #d1fae5;
        --secondary: #3b82f6;
        --secondary-soft: #dbeafe;
        --warn: #b45309;
        --warn-soft: #fef3c7;
        --night-shade: rgba(30, 41, 59, 0.08);
        --shadow: 0 2px 10px rgba(17,24,39,0.06);
      }
      * { box-sizing: border-box; }
      body {
        margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, Arial, sans-serif;
        background: var(--bg); color: var(--text);
      }
      .wrap { max-width: 1200px; margin: 0 auto; padding: 28px 20px 56px; }
      .hero {
        background: linear-gradient(135deg, #0f172a, #1e293b);
        color: white; border-radius: 22px; padding: 28px; box-shadow: var(--shadow);
      }
      .hero h1 { margin: 0 0 8px; font-size: 38px; letter-spacing: 0.02em; }
      .hero p { margin: 0; color: #cbd5e1; line-height: 1.5; }
      .hero .meta-pills { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
      .pill {
        background: rgba(255,255,255,0.12); color: #e2e8f0;
        border-radius: 999px; padding: 4px 10px; font-size: 12px;
      }
      .filters {
        display: flex; flex-wrap: wrap; gap: 14px; align-items: end;
        margin: 22px 0; background: var(--panel); padding: 16px 18px;
        border-radius: 16px; box-shadow: var(--shadow);
      }
      .field { display: flex; flex-direction: column; gap: 5px; font-size: 12px; color: var(--muted); font-weight: 600; }
      .field select {
        border: 1px solid #d1d5db; border-radius: 10px; padding: 9px 12px;
        font-size: 14px; background: white; color: var(--text);
      }
      button {
        background: var(--accent); border: none; color: white; border-radius: 10px;
        padding: 10px 16px; font-weight: 700; cursor: pointer;
      }
      button:hover { background: #047857; }
      button.ghost { background: var(--panel-alt); color: var(--text); border: 1px solid #d1d5db; }
      button.ghost:hover { background: #e5e7eb; }
      button:focus-visible, tr[data-kind]:focus-visible, select:focus-visible {
        outline: 3px solid #2563eb; outline-offset: 2px;
      }
      .narrative-card {
        display: grid; grid-template-columns: 1.45fr 0.95fr; gap: 18px;
        background: linear-gradient(135deg, #ecfdf5, #eff6ff);
        border: 1px solid #d1fae5; border-radius: 20px; padding: 22px;
        box-shadow: var(--shadow); margin-top: 20px;
      }
      .eyebrow { text-transform: uppercase; letter-spacing: 0.08em; font-size: 11px; color: var(--muted); font-weight: 700; }
      .narrative-card h2 { margin: 6px 0 10px; font-size: 26px; line-height: 1.25; }
      .narrative-card p { color: #374151; margin: 0; line-height: 1.6; }
      .mood-box {
        background: rgba(255,255,255,0.82); border-radius: 16px; padding: 16px;
        line-height: 1.65; font-size: 14px; border: 1px solid rgba(255,255,255,0.9);
      }
      .mood-box h3 { margin: 0 0 10px; font-size: 15px; }
      .chip-row { display: flex; flex-wrap: wrap; gap: 7px; margin-top: 12px; }
      .chip {
        background: rgba(5,150,105,0.12); color: #065f46;
        border-radius: 999px; padding: 5px 10px; font-size: 12px; font-weight: 600;
      }
      .chip.warn { background: var(--warn-soft); color: var(--warn); }
      .stats {
        display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
        gap: 14px; margin: 20px 0;
      }
      .stat-card { background: var(--panel); border-radius: 16px; padding: 16px 18px; box-shadow: var(--shadow); }
      .stat-card .label { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.07em; font-weight: 700; }
      .stat-card .value { font-size: 26px; font-weight: 800; margin-top: 6px; overflow-wrap: anywhere; }
      .stat-card .sub { font-size: 12px; color: var(--muted); margin-top: 4px; }
      .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 16px; margin-top: 16px; }
      .grid.full { grid-template-columns: 1fr; }
      .chart-panel, .table-panel, .insights {
        background: var(--panel); border-radius: 16px; padding: 18px;
        box-shadow: var(--shadow); overflow: hidden;
      }
      .table-panel { overflow-x: auto; }
      .chart-panel h3, .table-panel h3, .insights h3 { margin: 0 0 8px; font-size: 16px; }
      .chart-note { margin: 8px 0 0; font-size: 12px; color: var(--muted); line-height: 1.45; }
      .legend { display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 6px; font-size: 12px; color: var(--muted); }
      .legend-item { display: inline-flex; align-items: center; gap: 5px; }
      .swatch { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
      .swatch.dashed { width: 14px; height: 0; border-top: 2px dashed #ef4444; border-radius: 0; }
      table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
      th, td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; overflow-wrap: anywhere; }
      th { background: #f3f4f6; color: #4b5563; font-weight: 700; font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; }
      td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
      tr[data-kind] { cursor: pointer; }
      tr[data-kind]:hover td { background: var(--panel-alt); }
      .empty-chart {
        background: var(--panel-alt); border: 1px dashed #d1d5db; border-radius: 12px;
        padding: 20px; color: var(--muted); text-align: center; font-size: 13px;
      }
      .compact-metric { display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr)); gap: 10px; margin-top: 10px; }
      .compact-metric .metric { background: var(--panel-alt); border-radius: 12px; padding: 10px 12px; }
      .compact-metric .metric strong { display: block; font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
      .compact-metric .metric span { display: block; margin-top: 4px; font-weight: 700; font-size: 14px; overflow-wrap: anywhere; }
      .notes {
        margin-top: 20px; background: var(--panel); border-radius: 16px;
        padding: 16px 18px; box-shadow: var(--shadow); font-size: 13.5px; line-height: 1.6; color: #374151;
      }
      .notes summary { cursor: pointer; font-weight: 700; color: var(--text); }
      .notes ul { padding-left: 18px; margin: 10px 0 0; }
      .notes li { margin-bottom: 6px; }
      .modal { display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.55); z-index: 50; }
      .modal.open { display: flex; align-items: center; justify-content: center; }
      .modal-card {
        background: white; width: min(560px, 92vw); max-height: 85vh; overflow-y: auto;
        border-radius: 18px; padding: 22px; box-shadow: var(--shadow);
      }
      .modal-card h2 { margin-top: 0; padding-right: 28px; overflow-wrap: anywhere; }
      .close-btn { float: right; background: none; color: var(--text); font-size: 22px; border: none; padding: 2px 8px; }
      @media (max-width: 820px) {
        .grid, .narrative-card { grid-template-columns: 1fr; }
        .hero h1 { font-size: 28px; }
      }
    </style>
  </head>
  <body>
    <div class='wrap'>
      <div class='hero'>
        <h1>YOUR WRAPPED</h1>
        <p id='rangeLabel'>Loading listening range…</p>
        <div class='meta-pills' id='metaPills'></div>
      </div>

      <div class='narrative-card'>
        <div>
          <div class='eyebrow'>Descriptive summary</div>
          <h2 id='listenerHeadline'>Loading summary…</h2>
          <p id='listenerNarrative'>Counting plays.</p>
        </div>
        <div class='mood-box'>
          <h3>Window &amp; audio profile</h3>
          <div id='moodSummary'></div>
        </div>
      </div>

      <div class='filters'>
        <div class='field'>
          <label for='startMonth'>Start month</label>
          <select id='startMonth'></select>
        </div>
        <div class='field'>
          <label for='endMonth'>End month</label>
          <select id='endMonth'></select>
        </div>
        <div class='field'>
          <label for='topN'>Top results</label>
          <select id='topN'>
            <option value='5'>5</option>
            <option value='10' selected>10</option>
            <option value='15'>15</option>
          </select>
        </div>
        <button id='applyFilters'>Update report</button>
        <button id='resetFilters' class='ghost'>Full range</button>
      </div>

      <div class='stats' id='statsGrid'></div>

      <div class='grid'>
        <div id='monthChart'></div>
        <div id='insightsPanel'></div>
      </div>

      <div class='grid'>
        <div id='hourlyChart'></div>
        <div id='weekdayChart'></div>
      </div>

      <div class='grid'>
        <div id='discoveryChart'></div>
        <div id='familiarityChart'></div>
      </div>

      <div class='grid'>
        <div id='driftChart'></div>
        <div id='releaseChart'></div>
      </div>

      <div class='grid full'>
        <div id='researchSignals'></div>
      </div>

      <div class='grid full'>
        <div id='audioVibes'></div>
      </div>

      <div class='grid'>
        <div id='artistTable'></div>
        <div id='trackTable'></div>
      </div>

      <details class='notes' id='methodNotes'></details>
    </div>

    <div id='detailModal' class='modal' role='dialog' aria-modal='true' aria-labelledby='modalTitle'>
      <div class='modal-card'>
        <button class='close-btn' id='closeModal' aria-label='Close'>×</button>
        <h2 id='modalTitle'>Details</h2>
        <div id='modalBody'></div>
      </div>
    </div>

    <script>
      const DATA = __DATA_JSON__;
      const CFG = DATA.config || {
        nightStart: 22,
        nightEnd: 5,
        nightHours: 7,
        nightBaseline: (7 / 24) * 100,
        hourBaseline: 100 / 24,
        weekdayBaseline: 100 / 7,
        replayMin: 5,
        lowSampleMonth: 20,
        lowCoverage: 25
      };

      const MONTH_NAMES = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
      const WEEKDAYS = ['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
      const WEEKDAY_SHORT = ['Mon','Tue','Wed','Thu','Fri','Sat','Sun'];
      const NIGHT_START = CFG.nightStart;
      const NIGHT_END = CFG.nightEnd;
      const NIGHT_HOURS = CFG.nightHours;
      const NIGHT_BASELINE = CFG.nightBaseline;
      const HOUR_BASELINE = CFG.hourBaseline;
      const WEEKDAY_BASELINE = CFG.weekdayBaseline;
      const REPLAY_MIN = CFG.replayMin;
      const LOW_SAMPLE_MONTH = CFG.lowSampleMonth;
      const LOW_COVERAGE = CFG.lowCoverage;
      const MAX_TOP = 15;

      const artistNames = DATA.artists;
      const trackInfo = DATA.tracks;   // [artistId, trackName]
      const dataKeys = Object.keys(DATA.months).sort();
      const firstKey = dataKeys[0];
      const lastKey = dataKeys[dataKeys.length - 1];

      const startSel = document.getElementById('startMonth');
      const endSel = document.getElementById('endMonth');
      const modal = document.getElementById('detailModal');
      const modalTitle = document.getElementById('modalTitle');
      const modalBody = document.getElementById('modalBody');
      const panelIds = [
        'moodSummary', 'statsGrid', 'monthChart', 'insightsPanel',
        'hourlyChart', 'weekdayChart', 'discoveryChart', 'familiarityChart',
        'driftChart', 'releaseChart', 'researchSignals', 'audioVibes',
        'artistTable', 'trackTable'
      ];
      const state = { agg: null };

      const esc = value => String(value).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
      const fmt = n => Number(n).toLocaleString('en-US');
      const pct = (n, digits = 1) => `${Number(n).toFixed(digits)}%`;
      const pad2 = n => String(n).padStart(2, '0');
      const num = (v, digits = 2) => (v === null || v === undefined || v === '' || !Number.isFinite(Number(v))) ? 'N/A' : Number(v).toFixed(digits);
      const isNightHour = h => (NIGHT_START > NIGHT_END) ? (h >= NIGHT_START || h < NIGHT_END) : (h >= NIGHT_START && h < NIGHT_END);

      function monthIndex(key) { const [y, m] = key.split('-').map(Number); return y * 12 + (m - 1); }
      function indexToKey(i) { return `${Math.floor(i / 12)}-${pad2((i % 12) + 1)}`; }
      function monthLabel(key) { const [y, m] = key.split('-').map(Number); return `${MONTH_NAMES[m - 1]} '${String(y).slice(2)}`; }
      function formatDate(iso) {
        return new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' }).format(new Date(`${iso}T00:00:00Z`));
      }
      function isPartial(key) {
        if (!DATA.first || !DATA.last) return false;
        const [y, m] = key.split('-').map(Number);
        const daysInMonth = new Date(Date.UTC(y, m, 0)).getUTCDate();
        if (key === firstKey && Number(DATA.first.slice(8, 10)) > 1) return true;
        if (key === lastKey && Number(DATA.last.slice(8, 10)) < daysInMonth) return true;
        return false;
      }

      // Match audio features by normalized artist/track keys (falls back to lowercase raw strings).
      const audioByName = new Map();
      for (const f of (DATA.audio_features || [])) {
        const aKey = f._aKey || String(f.artist || '').toLowerCase();
        const tKey = f._tKey || String(f.track || '').toLowerCase();
        if (!audioByName.has(`${aKey}\u0001${tKey}`)) {
          audioByName.set(`${aKey}\u0001${tKey}`, f);
        }
      }
      const trackAudio = new Map();
      trackInfo.forEach(([artistId, name], id) => {
        const f = audioByName.get(`${artistNames[artistId].toLowerCase()}\u0001${name.toLowerCase()}`);
        if (f) trackAudio.set(id, f);
      });

      function populateMonths() {
        if (!dataKeys.length) return;
        const options = [];
        for (let i = monthIndex(firstKey); i <= monthIndex(lastKey); i++) {
          const key = indexToKey(i);
          options.push(`<option value="${key}">${key}</option>`);
        }
        startSel.innerHTML = options.join('');
        endSel.innerHTML = options.join('');
        startSel.value = firstKey;
        endSel.value = lastKey;
      }

      function aggregate(startKey, endKey) {
        const agg = {
          months: [],
          plays: 0,
          artists: new Map(),
          tracks: new Map(),
          hours: Array(24).fill(0),
          weekdays: Array(7).fill(0),
          activeDays: 0,
          nightDays: 0,
          first: null,
          last: null,
          discovery: [],
          drift: []
        };
        const seenArtists = new Set();
        let prevMonth = null;

        for (let i = monthIndex(startKey); i <= monthIndex(endKey); i++) {
          const key = indexToKey(i);
          const m = DATA.months[key];
          agg.months.push({ key, plays: m ? m.plays : 0 });
          if (!m) continue;

          agg.plays += m.plays;
          agg.activeDays += m.days;
          agg.nightDays += (m.nightDays || 0);
          m.a.forEach(([id, n]) => agg.artists.set(id, (agg.artists.get(id) || 0) + n));
          m.t.forEach(([id, n]) => agg.tracks.set(id, (agg.tracks.get(id) || 0) + n));
          m.h.forEach((n, h) => { agg.hours[h] += n; });
          m.w.forEach((n, d) => { agg.weekdays[d] += n; });
          if (!agg.first || m.first < agg.first) agg.first = m.first;
          if (!agg.last || m.last > agg.last) agg.last = m.last;

          // Monthly discovery vs repeat artists (relative to start of selected range)
          let newArtists = 0, repeatArtists = 0, newPlays = 0, repeatPlays = 0;
          for (const [id, n] of m.a) {
            if (seenArtists.has(id)) {
              repeatArtists += 1;
              repeatPlays += n;
            } else {
              newArtists += 1;
              newPlays += n;
            }
          }
          for (const [id] of m.a) seenArtists.add(id);
          agg.discovery.push({
            key,
            newArtists,
            repeatArtists,
            newPlays,
            repeatPlays,
            plays: m.plays
          });

          // Month-to-month Jensen-Shannon divergence (base-2, bounded in [0, 1])
          if (prevMonth) {
            const jsd = jensenShannon(prevMonth.aMap, m.a);
            const contiguous = (monthIndex(key) - monthIndex(prevMonth.key)) === 1;
            const lowSample = prevMonth.plays < LOW_SAMPLE_MONTH || m.plays < LOW_SAMPLE_MONTH;
            agg.drift.push({
              from: prevMonth.key,
              to: key,
              jsd,
              leftPlays: prevMonth.plays,
              rightPlays: m.plays,
              contiguous,
              lowSample
            });
          }
          prevMonth = { key, plays: m.plays, aMap: new Map(m.a) };
        }
        return agg;
      }

      function jensenShannon(mapA, pairsB) {
        const mapB = new Map(pairsB);
        const totalA = [...mapA.values()].reduce((s, v) => s + v, 0);
        const totalB = pairsB.reduce((s, [, v]) => s + v, 0);
        if (!totalA || !totalB) return 0;
        const keys = new Set([...mapA.keys(), ...mapB.keys()]);
        let jsd = 0;
        for (const k of keys) {
          const p = (mapA.get(k) || 0) / totalA;
          const q = (mapB.get(k) || 0) / totalB;
          const m = 0.5 * (p + q);
          if (p > 0 && m > 0) jsd += 0.5 * p * Math.log2(p / m);
          if (q > 0 && m > 0) jsd += 0.5 * q * Math.log2(q / m);
        }
        return Math.min(Math.max(jsd, 0), 1);
      }

      // Exact play-level Type-7 quantile computed in O(k log k) without expanding ties.
      // Matches loader.py:_weighted_quantile exactly.
      function weightedQuantile(pairs, q) {
        const valid = pairs.filter(([v, w]) => Number.isFinite(v) && Number.isFinite(w) && w > 0);
        if (!valid.length) return null;
        valid.sort((a, b) => a[0] - b[0]);
        const total = valid.reduce((sum, [, w]) => sum + w, 0);
        if (valid.length === 1 || total <= 1) return valid[0][0];
        const valueAt = idx => {
          let acc = 0;
          for (const [val, w] of valid) {
            acc += w;
            if (idx < acc) return val;
          }
          return valid[valid.length - 1][0];
        };
        const pos = (total - 1) * q;
        const lower = Math.floor(pos);
        const upper = Math.ceil(pos);
        const vLo = valueAt(lower);
        if (lower === upper) return vLo;
        return vLo + (pos - lower) * (valueAt(upper) - vLo);
      }

      function usableFeature(f, key) {
        const raw = f[key];
        if (raw === null || raw === undefined || raw === '' || typeof raw === 'boolean') return false;
        const v = Number(raw);
        if (!Number.isFinite(v)) return false;
        if (key === 'tempo') return v > 0;
        return v >= 0 && v <= 1;
      }

      function audioStats(agg) {
        const matched = [];
        let coveredPlays = 0;
        const decades = new Map();
        let releaseCoveredPlays = 0;
        let releaseYears = [];

        for (const [id, plays] of agg.tracks) {
          const f = trackAudio.get(id);
          if (!f) continue;
          if (['energy', 'valence', 'tempo', 'acousticness'].some(k => usableFeature(f, k))) {
            matched.push({ id, plays, f });
            coveredPlays += plays;
          }
          const rd = f.release_date || f.release_year;
          if (rd) {
            const yr = Number(String(rd).slice(0, 4));
            if (Number.isInteger(yr) && yr >= 1900 && yr <= 2100) {
              const dec = `${Math.floor(yr / 10) * 10}s`;
              decades.set(dec, (decades.get(dec) || 0) + plays);
              releaseCoveredPlays += plays;
              releaseYears.push([yr, plays]);
            }
          }
        }
        const stat = key => {
          const pairs = matched.filter(({ f }) => usableFeature(f, key)).map(({ f, plays }) => [Number(f[key]), plays]);
          if (!pairs.length) return null;
          const mPlays = pairs.reduce((s, [, w]) => s + w, 0);
          return {
            median: weightedQuantile(pairs, 0.5),
            q1: weightedQuantile(pairs, 0.25),
            q3: weightedQuantile(pairs, 0.75),
            tracks: pairs.length,
            playCoverage: agg.plays ? (mPlays / agg.plays) * 100 : 0
          };
        };
        return {
          tracks: matched.length,
          totalTracks: agg.tracks.size,
          coverage: agg.plays ? (coveredPlays / agg.plays) * 100 : 0,
          trackCoverage: agg.tracks.size ? (matched.length / agg.tracks.size) * 100 : 0,
          energy: stat('energy'),
          valence: stat('valence'),
          tempo: stat('tempo'),
          acousticness: stat('acousticness'),
          decades: [...decades.entries()].sort((a, b) => a[0].localeCompare(b[0])),
          releaseMedianYear: releaseYears.length ? weightedQuantile(releaseYears, 0.5) : null,
          releaseCoverage: agg.plays ? (releaseCoveredPlays / agg.plays) * 100 : 0,
          matched
        };
      }

      const energyLabel = e => e >= 0.7 ? 'High-energy' : e >= 0.4 ? 'Mid-energy' : 'Low-key';
      const valenceLabel = v => v >= 0.65 ? 'Bright' : v >= 0.35 ? 'Mixed' : 'Dark, moody';
      const tempoLabel = t => t >= 120 ? 'Fast' : t >= 90 ? 'Steady' : 'Slow';

      function buildSummary(agg) {
        const total = agg.plays;
        const topArtists = [...agg.artists].sort((a, b) => b[1] - a[1]).slice(0, MAX_TOP)
          .map(([id, plays]) => ({ id, artist: artistNames[id], plays }));
        const topTracks = [...agg.tracks].sort((a, b) => b[1] - a[1]).slice(0, MAX_TOP)
          .map(([id, plays]) => ({ id, artist: artistNames[trackInfo[id][0]], track: trackInfo[id][1], plays }));

        let peakHour = 0;
        agg.hours.forEach((n, h) => { if (n > agg.hours[peakHour]) peakHour = h; });
        const peakCount = agg.hours[peakHour];
        const peakLabel = `${pad2(peakHour)}:00`;
        const peakShare = (peakCount / total) * 100;

        const night = agg.hours.reduce((sum, n, h) => (isNightHour(h) ? sum + n : sum), 0);
        const nightShare = (night / total) * 100;
        const nightDiff = nightShare - NIGHT_BASELINE;

        let busiest = 0;
        agg.weekdays.forEach((n, d) => { if (n > agg.weekdays[busiest]) busiest = d; });

        const counts = [...agg.artists.values()].sort((a, b) => b - a);
        const entropy = -counts.reduce((sum, c) => { const p = c / total; return sum + p * Math.log(p); }, 0);
        const effectiveArtists = Math.exp(entropy);
        const evenness = counts.length > 1 ? entropy / Math.log(counts.length) : 0;
        const top5Share = (counts.slice(0, 5).reduce((sum, c) => sum + c, 0) / total) * 100;

        const uniqueTracks = agg.tracks.size;
        const replayRate = Math.max(0, 1 - uniqueTracks / total) * 100;
        let heavy = 0;
        for (const n of agg.tracks.values()) if (n >= REPLAY_MIN) heavy += n;
        const heavyShare = (heavy / total) * 100;

        // Familiarity histogram buckets (explicitly includes 1-play tracks).
        const bins = [
          { label: '1 play', test: n => n === 1, tracks: 0, plays: 0 },
          { label: '2 plays', test: n => n === 2, tracks: 0, plays: 0 },
          { label: '3–4', test: n => n >= 3 && n <= 4, tracks: 0, plays: 0 },
          { label: '5–9', test: n => n >= 5 && n <= 9, tracks: 0, plays: 0 },
          { label: '10+', test: n => n >= 10, tracks: 0, plays: 0 }
        ];
        for (const n of agg.tracks.values()) {
          const b = bins.find(bin => bin.test(n));
          if (b) { b.tracks += 1; b.plays += n; }
        }

        const dayMs = 86400000;
        const calendarDays = Math.round((Date.parse(`${agg.last}T00:00:00Z`) - Date.parse(`${agg.first}T00:00:00Z`)) / dayMs) + 1;
        const avgDrift = agg.drift.length ? agg.drift.reduce((s, d) => s + d.jsd, 0) / agg.drift.length : null;
        const nightDayShare = agg.activeDays ? (agg.nightDays / agg.activeDays) * 100 : 0;

        const signals = [
          {
            name: 'Peak-hour concentration',
            value: `${pct(peakShare)} at ${peakLabel}`,
            baseline: `${pct(HOUR_BASELINE)} (uniform 1/24)`,
            note: 'Descriptive only; shifts if timestamps use a different timezone.'
          },
          {
            name: `Late-night share (${pad2(NIGHT_START)}:00–${pad2(NIGHT_END)}:00)`,
            value: `${pct(nightShare)} (${nightDiff >= 0 ? '+' : ''}${nightDiff.toFixed(1)} pp)`,
            baseline: `${pct(NIGHT_BASELINE)} (uniform ${NIGHT_HOURS}/24)`,
            note: `Active on ${fmt(agg.nightDays)}/${fmt(agg.activeDays)} days (${pct(nightDayShare)}). Plays cluster in sessions, so day-level counts help check robustness.`
          },
          {
            name: 'Effective artists (Hill D₁)',
            value: `${effectiveArtists.toFixed(1)} of ${fmt(agg.artists.size)}`,
            baseline: `Evenness ${evenness.toFixed(2)} (0–1)`,
            note: 'exp(H) = 2^(H₂), Hill number of order 1 (Hill, 1973). Grows with total plays, so compare similar-sized windows.'
          },
          {
            name: 'Top-5 artist concentration',
            value: `${pct(top5Share)} of plays`,
            baseline: 'Context-dependent',
            note: 'Concentration measure, not a judgment of taste breadth.'
          },
          {
            name: 'Replay & heavy-replay share',
            value: `${pct(replayRate)} repeat / ${pct(heavyShare)} at ${REPLAY_MIN}+`,
            baseline: 'Grows with window length',
            note: `Replay rate is 1 − (unique tracks / plays). The ${REPLAY_MIN}+ threshold is an arbitrary convention.`
          }
        ];

        if (avgDrift !== null) {
          const lowCount = agg.drift.filter(d => d.lowSample).length;
          signals.push({
            name: 'Mean monthly taste drift (JSD)',
            value: `${avgDrift.toFixed(3)} (scale 0–1)`,
            baseline: '0 = identical, 1 = disjoint',
            note: `Base-2 Jensen–Shannon divergence across ${agg.drift.length} month transition(s).${lowCount ? ` ${lowCount} transition(s) involve a month with <${LOW_SAMPLE_MONTH} plays, which inflates JSD.` : ''}`
          });
        }

        return {
          total, uniqueTracks, topArtists, topTracks, peakLabel, peakCount, peakShare,
          nightShare, nightDiff, nightDays: agg.nightDays, nightDayShare,
          uniqueArtists: agg.artists.size,
          busiestDay: WEEKDAYS[busiest],
          effectiveArtists, evenness, top5Share, replayRate, heavyShare,
          familiarityBins: bins,
          first: agg.first, last: agg.last, calendarDays,
          activeDays: agg.activeDays,
          avgPerDay: total / calendarDays,
          avgPerActiveDay: total / Math.max(agg.activeDays, 1),
          audio: audioStats(agg),
          signals,
          avgDrift
        };
      }

      function buildNarrative(s) {
        const top = s.topArtists[0];
        const headline = `${top.artist} led this window with ${pct((top.plays / s.total) * 100)} of plays.`;
        const parts = [
          `Across ${fmt(s.total)} plays (${fmt(s.uniqueTracks)} unique tracks, ${fmt(s.uniqueArtists)} artists) from ${formatDate(s.first)} to ${formatDate(s.last)}, the effective artist count (Hill D₁) is ${s.effectiveArtists.toFixed(1)} with Pielou evenness ${s.evenness.toFixed(2)}.`,
          `The busiest hour was ${s.peakLabel} (${pct(s.peakShare)} vs ${pct(HOUR_BASELINE)} uniform baseline).`,
          `${pct(s.nightShare)} of plays fell between ${pad2(NIGHT_START)}:00 and ${pad2(NIGHT_END)}:00 (${s.nightDiff >= 0 ? '+' : ''}${s.nightDiff.toFixed(1)} pp vs the ${pct(NIGHT_BASELINE)} ${NIGHT_HOURS}-hour uniform baseline), occurring on ${fmt(s.nightDays)} of ${fmt(s.activeDays)} active days.`
        ];
        const a = s.audio;
        if (a.energy && a.valence) {
          parts.push(`Enriched audio metadata covers ${pct(a.coverage, 0)} of plays (${fmt(a.tracks)}/${fmt(a.totalTracks)} unique tracks), with play-weighted median energy ${a.energy.median.toFixed(2)} and valence ${a.valence.median.toFixed(2)}.`);
        } else {
          parts.push('No audio metadata matched this range, so energy and valence are omitted rather than estimated.');
        }
        return { headline, narrative: parts.join(' ') };
      }

      function renderTable(title, rows, columns, rowAttrs) {
        if (!rows.length) return `<div class='table-panel'><h3>${esc(title)}</h3><p>No data available.</p></div>`;
        const head = columns.map(c => `<th${c.num ? " class='num'" : ''}>${esc(c.label)}</th>`).join('');
        const body = rows.map((row, i) => `<tr ${rowAttrs ? rowAttrs(row) : ''}>${columns.map(c => `<td${c.num ? " class='num'" : ''}>${esc(c.get(row, i))}</td>`).join('')}</tr>`).join('');
        return `<div class='table-panel'><h3>${esc(title)}</h3><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
      }

      function renderBarChart(title, labels, values, color, options = {}) {
        if (!labels.length) return `<div class='empty-chart'><strong>${esc(title)}</strong><p>No data in this range.</p></div>`;
        const {
          partial = [],
          baseline = null,
          baselineLabel = '',
          unit = ' plays',
          shadeIndices = [],
          note = '',
          maxVal = null,
          valueFormatter = fmt
        } = options;
        const W = 560, H = 228, left = 38, right = 12, top = 16, base = 186, chartH = base - top;
        const n = labels.length;
        const step = (W - left - right) / n;
        const bw = Math.max(3, step * 0.72);
        const rawMax = maxVal !== null ? maxVal : Math.max(...values, baseline || 0, 1);
        const max = Math.max(rawMax, 1e-9);
        const every = n > 16 ? Math.ceil(n / 12) : 1;
        const showValues = n <= 12;

        let shades = '';
        shadeIndices.forEach(idx => {
          const sx = left + idx * step;
          shades += `<rect x='${sx.toFixed(1)}' y='${top}' width='${step.toFixed(1)}' height='${chartH}' fill='var(--night-shade)'/>`;
        });

        let bars = '';
        values.forEach((v, i) => {
          const h = v ? Math.max(2, (v / max) * chartH) : 0;
          const x = left + i * step + (step - bw) / 2;
          const lbl = labels[i] + (partial[i] ? '*' : '');
          const fill = typeof color === 'function' ? color(i, v) : color;
          bars += `<g><title>${esc(lbl)}: ${esc(valueFormatter(v))}${esc(unit)}</title><rect x='${x.toFixed(1)}' y='${(base - h).toFixed(1)}' width='${bw.toFixed(1)}' height='${h.toFixed(1)}' rx='3' fill='${fill}'/>`;
          if (showValues && v) bars += `<text x='${(x + bw / 2).toFixed(1)}' y='${(base - h - 5).toFixed(1)}' text-anchor='middle' font-size='9' fill='#111827'>${esc(valueFormatter(v))}</text>`;
          if (i % every === 0) bars += `<text x='${(x + bw / 2).toFixed(1)}' y='${H - 18}' text-anchor='middle' font-size='9' fill='#374151'>${esc(lbl)}</text>`;
          bars += '</g>';
        });

        let refLine = '';
        if (baseline !== null && baseline <= max) {
          const by = base - (baseline / max) * chartH;
          refLine = `<line x1='${left}' y1='${by.toFixed(1)}' x2='${W - right}' y2='${by.toFixed(1)}' stroke='#ef4444' stroke-width='1.4' stroke-dasharray='4 3'/>`;
          if (baselineLabel) {
            refLine += `<text x='${W - right - 2}' y='${Math.max(top + 10, by - 4).toFixed(1)}' text-anchor='end' font-size='9' fill='#b91c1c'>${esc(baselineLabel)}</text>`;
          }
        }

        const axisMaxLabel = `<text x='${left - 5}' y='${top + 7}' text-anchor='end' font-size='9' fill='#6b7280'>${esc(valueFormatter(max))}</text>`;
        const axisZeroLabel = `<text x='${left - 5}' y='${base + 3}' text-anchor='end' font-size='9' fill='#6b7280'>0</text>`;
        const partialNote = partial.some(Boolean) ? '* Edge of export (may be incomplete month). ' : '';
        const foot = (partialNote + note).trim();
        return `<div class='chart-panel'><h3>${esc(title)}</h3><svg viewBox='0 0 ${W} ${H}' width='100%' height='228' role='img' aria-label='${esc(title)}'>${shades}<line x1='${left}' y1='${base}' x2='${W - right}' y2='${base}' stroke='#d1d5db'/>${axisMaxLabel}${axisZeroLabel}${bars}${refLine}</svg>${foot ? `<p class='chart-note'>${esc(foot)}</p>` : ''}</div>`;
      }

      function renderStackedDiscoveryChart(discovery) {
        if (!discovery.length) return `<div class='empty-chart'><strong>Artist discovery by month</strong><p>No data in this range.</p></div>`;
        const W = 560, H = 228, left = 38, right = 12, top = 16, base = 186, chartH = base - top;
        const n = discovery.length;
        const step = (W - left - right) / n;
        const bw = Math.max(4, step * 0.72);
        const max = Math.max(...discovery.map(d => d.newArtists + d.repeatArtists), 1);
        const every = n > 12 ? Math.ceil(n / 12) : 1;

        let bars = '';
        discovery.forEach((d, i) => {
          const total = d.newArtists + d.repeatArtists;
          const repH = d.repeatArtists ? (d.repeatArtists / max) * chartH : 0;
          const newH = d.newArtists ? (d.newArtists / max) * chartH : 0;
          const x = left + i * step + (step - bw) / 2;
          const lbl = monthLabel(d.key);
          const shareNew = d.plays ? (d.newPlays / d.plays) * 100 : 0;
          bars += `<g><title>${esc(lbl)}: ${d.newArtists} new (${pct(shareNew, 0)} of plays), ${d.repeatArtists} returning</title>`;
          if (repH) bars += `<rect x='${x.toFixed(1)}' y='${(base - repH).toFixed(1)}' width='${bw.toFixed(1)}' height='${repH.toFixed(1)}' fill='#94a3b8'/>`;
          if (newH) bars += `<rect x='${x.toFixed(1)}' y='${(base - repH - newH).toFixed(1)}' width='${bw.toFixed(1)}' height='${newH.toFixed(1)}' rx='2' fill='#059669'/>`;
          if (i % every === 0) bars += `<text x='${(x + bw / 2).toFixed(1)}' y='${H - 18}' text-anchor='middle' font-size='9' fill='#374151'>${esc(lbl)}</text>`;
          bars += '</g>';
        });
        const legend = `<div class='legend'><span class='legend-item'><span class='swatch' style='background:#059669'></span>New in range</span><span class='legend-item'><span class='swatch' style='background:#94a3b8'></span>Returning</span></div>`;
        return `<div class='chart-panel'><h3>Artist discovery by month</h3>${legend}<svg viewBox='0 0 ${W} ${H}' width='100%' height='228' role='img' aria-label='Artist discovery by month'><line x1='${left}' y1='${base}' x2='${W - right}' y2='${base}' stroke='#d1d5db'/><text x='${left - 5}' y='${top + 7}' text-anchor='end' font-size='9' fill='#6b7280'>${fmt(max)}</text><text x='${left - 5}' y='${base + 3}' text-anchor='end' font-size='9' fill='#6b7280'>0</text>${bars}</svg><p class='chart-note'>First month of any selected range always shows 100% new artists because no prior months are included.</p></div>`;
      }

      function renderHero(s, startKey, endKey) {
        document.getElementById('rangeLabel').textContent =
          `${formatDate(s.first)} to ${formatDate(s.last)} (${startKey} to ${endKey}) — ${fmt(s.total)} plays across ${fmt(s.uniqueArtists)} unique artists.`;
        const pills = [
          DATA.tz ? `Timezone: ${DATA.tz}` : 'Timezone: as written in CSV',
          `Late-night window: ${pad2(NIGHT_START)}:00–${pad2(NIGHT_END)}:00`,
        ];
        if (DATA.skipped) pills.push(`${fmt(DATA.skipped)} malformed row(s) skipped`);
        if (DATA.duplicatesRemoved) pills.push(`${fmt(DATA.duplicatesRemoved)} duplicate(s) removed`);
        document.getElementById('metaPills').innerHTML = pills.map(p => `<span class='pill'>${esc(p)}</span>`).join('');
      }

      function renderNarrative(s) {
        const { headline, narrative } = buildNarrative(s);
        document.getElementById('listenerHeadline').textContent = headline;
        document.getElementById('listenerNarrative').textContent = narrative;

        const a = s.audio;
        const row = (label, stat, labelFn, digits, unit) => stat
          ? `<div><strong>${label}:</strong> ${labelFn(stat.median)} (median ${stat.median.toFixed(digits)}${unit}, IQR ${stat.q1.toFixed(digits)}–${stat.q3.toFixed(digits)})</div>`
          : `<div><strong>${label}:</strong> unavailable</div>`;
        const lowCov = a.tracks > 0 && a.coverage < LOW_COVERAGE;
        const chips = [
          { text: `Late-night ${pct(s.nightShare)} (baseline ${pct(NIGHT_BASELINE)})`, cls: '' },
          { text: `Night active ${s.nightDays}/${s.activeDays} days`, cls: '' },
          { text: `Peak ${s.peakLabel}: ${pct(s.peakShare)}`, cls: '' },
          { text: `Hill D₁: ${s.effectiveArtists.toFixed(1)}`, cls: '' }
        ];
        if (lowCov) chips.push({ text: `Low audio coverage (${pct(a.coverage, 0)})`, cls: 'warn' });

        document.getElementById('moodSummary').innerHTML = `
          ${row('Energy', a.energy, energyLabel, 2, '')}
          ${row('Valence', a.valence, valenceLabel, 2, '')}
          ${row('Tempo', a.tempo, tempoLabel, 0, ' BPM')}
          <div><strong>Audio coverage:</strong> ${a.tracks ? `${fmt(a.tracks)}/${fmt(a.totalTracks)} tracks (${pct(a.coverage, 0)} of plays)` : 'none matched — values omitted'}</div>
          <div class='chip-row'>${chips.map(c => `<span class='chip ${c.cls}'>${esc(c.text)}</span>`).join('')}</div>
        `;
      }

      function renderStats(s) {
        const top = s.topTracks[0];
        const cards = [
          ['Total plays', fmt(s.total), `${fmt(s.uniqueTracks)} unique tracks`],
          ['Unique artists', fmt(s.uniqueArtists), `Effective (D₁): ${s.effectiveArtists.toFixed(1)}`],
          ['Top artist', s.topArtists[0].artist, `${pct((s.topArtists[0].plays / s.total) * 100)} of plays`],
          ['Plays / day', s.avgPerDay.toFixed(1), `${s.avgPerActiveDay.toFixed(1)} / active day`],
          ['Peak hour', s.peakLabel, `${pct(s.peakShare)} (uniform ${pct(HOUR_BASELINE)})`],
          ['Replay rate', pct(s.replayRate), `${pct(s.heavyShare)} at ${REPLAY_MIN}+ plays`]
        ];
        document.getElementById('statsGrid').innerHTML = cards
          .map(([label, value, sub]) => `<div class='stat-card'><div class='label'>${esc(label)}</div><div class='value'>${esc(value)}</div><div class='sub'>${esc(sub)}</div></div>`).join('');
      }

      function renderMonthChart(agg) {
        const labels = agg.months.map(m => monthLabel(m.key));
        const values = agg.months.map(m => m.plays);
        const partial = agg.months.map(m => isPartial(m.key));
        const mean = values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
        document.getElementById('monthChart').innerHTML = renderBarChart(
          'Monthly plays',
          labels,
          values,
          '#059669',
          {
            partial,
            baseline: mean,
            baselineLabel: mean !== null ? `avg ${mean.toFixed(1)}` : '',
            note: 'Empty months within the selected range are shown as 0 to preserve time spacing.'
          }
        );
      }

      function renderInsights(s) {
        const topTrack = s.topTracks[0];
        const metrics = [
          ['Listening window', `${formatDate(s.first)} to ${formatDate(s.last)}`],
          ['Active days', `${fmt(s.activeDays)} of ${fmt(s.calendarDays)} calendar`],
          ['Late-night days', `${fmt(s.nightDays)} of ${fmt(s.activeDays)} active (${pct(s.nightDayShare)})`],
          ['Busiest weekday', s.busiestDay],
          ['Top-5 artist share', pct(s.top5Share)],
          ['Pielou evenness', `${s.evenness.toFixed(3)} (0–1)`],
          ['Top track', `${topTrack.track} (${fmt(topTrack.plays)})`],
          ['Taste drift (JSD)', s.avgDrift !== null ? `${s.avgDrift.toFixed(3)} (mean)` : 'Need 2+ months']
        ];
        document.getElementById('insightsPanel').innerHTML = `
          <div class='insights'>
            <h3>Window facts</h3>
            <div class='compact-metric'>${metrics.map(([label, value]) => `<div class='metric'><strong>${esc(label)}</strong><span>${esc(value)}</span></div>`).join('')}</div>
          </div>`;
      }

      function renderHourlyChart(agg) {
        const total = agg.plays || 1;
        const labels = Array.from({ length: 24 }, (_, h) => `${pad2(h)}`);
        const shares = agg.hours.map(n => (n / total) * 100);
        const nightIndices = Array.from({ length: 24 }, (_, h) => h).filter(isNightHour);
        document.getElementById('hourlyChart').innerHTML = renderBarChart(
          '24-hour listening distribution (% of plays)',
          labels,
          shares,
          i => isNightHour(i) ? '#1e293b' : '#3b82f6',
          {
            baseline: HOUR_BASELINE,
            baselineLabel: `uniform ${pct(HOUR_BASELINE)}`,
            shadeIndices: nightIndices,
            unit: '%',
            valueFormatter: v => Number(v).toFixed(1),
            note: `Shaded area marks the fixed ${pad2(NIGHT_START)}:00–${pad2(NIGHT_END)}:00 window (${NIGHT_HOURS}/24 = ${pct(NIGHT_BASELINE)} if uniform).`
          }
        );
      }

      function renderWeekdayChart(agg) {
        const total = agg.plays || 1;
        const shares = agg.weekdays.map(n => (n / total) * 100);
        document.getElementById('weekdayChart').innerHTML = renderBarChart(
          'Day-of-week distribution (% of plays)',
          WEEKDAY_SHORT,
          shares,
          '#6366f1',
          {
            baseline: WEEKDAY_BASELINE,
            baselineLabel: `uniform ${pct(WEEKDAY_BASELINE)}`,
            unit: '%',
            valueFormatter: v => Number(v).toFixed(1),
            note: 'Ordered Monday–Sunday so calendar rhythm stays clear.'
          }
        );
      }

      function renderFamiliarityChart(s) {
        const labels = s.familiarityBins.map(b => b.label);
        const tracks = s.familiarityBins.map(b => b.tracks);
        document.getElementById('familiarityChart').innerHTML = renderBarChart(
          'Track replay distribution (unique tracks)',
          labels,
          tracks,
          '#0ea5e9',
          {
            unit: ' tracks',
            note: 'Includes single-play tracks so the true long tail stays visible.'
          }
        );
      }

      function renderDriftChart(agg) {
        const container = document.getElementById('driftChart');
        if (!agg.drift.length) {
          container.innerHTML = `<div class='empty-chart'><strong>Month-to-month taste drift (JSD)</strong><p>Needs at least 2 active months in the selected range.</p></div>`;
          return;
        }
        const labels = agg.drift.map(d => `${monthLabel(d.from)}→${monthLabel(d.to)}`);
        const values = agg.drift.map(d => d.jsd);
        const lowCount = agg.drift.filter(d => d.lowSample).length;
        const gapCount = agg.drift.filter(d => !d.contiguous).length;
        const notes = ['0 = identical artist mix, 1 = no shared artists (base-2 JSD).'];
        if (lowCount) notes.push(`Amber bars mark transitions where a month has <${LOW_SAMPLE_MONTH} plays (small samples inflate JSD).`);
        if (gapCount) notes.push(`${gapCount} transition(s) skip empty months.`);
        container.innerHTML = renderBarChart(
          'Month-to-month taste drift (JSD)',
          labels,
          values,
          i => agg.drift[i].lowSample ? '#f59e0b' : '#059669',
          {
            maxVal: 1.0,
            unit: ' JSD',
            valueFormatter: v => Number(v).toFixed(2),
            note: notes.join(' ')
          }
        );
      }

      function renderReleaseChart(s) {
        const container = document.getElementById('releaseChart');
        const a = s.audio;
        if (!a.decades.length) {
          container.innerHTML = `<div class='empty-chart'><strong>Release decades (play-weighted)</strong><p>No release-year metadata matched tracks in this range.</p></div>`;
          return;
        }
        container.innerHTML = renderBarChart(
          'Release decades (play-weighted)',
          a.decades.map(([d]) => d),
          a.decades.map(([, p]) => p),
          '#8b5cf6',
          {
            note: `Covers ${pct(a.releaseCoverage, 0)} of plays; play-weighted median release year: ${Math.round(a.releaseMedianYear)}.`
          }
        );
      }

      function renderResearchSignals(s) {
        const rows = s.signals.map(sig => `
          <tr>
            <th>${esc(sig.name)}</th>
            <td>${esc(sig.value)}</td>
            <td>${esc(sig.baseline)}</td>
            <td>${esc(sig.note)}</td>
          </tr>`).join('');
        document.getElementById('researchSignals').innerHTML =
          `<div class='table-panel'><h3>Metrics, baselines &amp; limits</h3><table><thead><tr><th>Metric</th><th>Value</th><th>Baseline</th><th>Method &amp; limits</th></tr></thead><tbody>${rows}</tbody></table></div>`;
      }

      function renderAudioVibes(s) {
        const a = s.audio;
        const container = document.getElementById('audioVibes');
        if (!a.matched.length) {
          container.innerHTML = `<div class='table-panel'><h3>Audio features</h3><p>No enriched audio metadata matched tracks in this range. Run with <code>--enrich</code> and a local JSON directory (or an optional API provider) to populate this table.</p></div>`;
          return;
        }
        const rows = [...a.matched].sort((x, y) => y.plays - x.plays).slice(0, 10);
        const table = renderTable('Audio features (most played matched tracks)', rows, [
          { label: 'Artist', get: r => artistNames[trackInfo[r.id][0]] },
          { label: 'Track', get: r => trackInfo[r.id][1] },
          { label: 'Plays', get: r => fmt(r.plays), num: true },
          { label: 'Tempo', get: r => num(r.f.tempo, 0), num: true },
          { label: 'Energy', get: r => num(r.f.energy), num: true },
          { label: 'Danceability', get: r => num(r.f.danceability), num: true },
          { label: 'Valence', get: r => num(r.f.valence), num: true },
          { label: 'Acousticness', get: r => num(r.f.acousticness), num: true }
        ]);
        const warn = a.coverage < LOW_COVERAGE ? ' Low coverage — treat audio medians as a rough guide only.' : '';
        container.innerHTML = table.replace(/<\/div>$/, `<p class='chart-note'>Matched ${fmt(a.tracks)} of ${fmt(a.totalTracks)} unique tracks (${pct(a.trackCoverage, 0)}), representing ${pct(a.coverage, 0)} of plays. Missing fields display as N/A rather than 0.${warn}</p></div>`);
      }

      function renderTables(s, topN) {
        document.getElementById('artistTable').innerHTML = renderTable('Top artists (click for detail)', s.topArtists.slice(0, topN), [
          { label: '#', get: (r, i) => i + 1, num: true },
          { label: 'Artist', get: r => r.artist },
          { label: 'Plays', get: r => fmt(r.plays), num: true },
          { label: 'Share', get: r => pct((r.plays / s.total) * 100), num: true }
        ], r => `data-kind='artist' data-id='${r.id}' tabindex='0'`);
        document.getElementById('trackTable').innerHTML = renderTable('Top tracks (click for detail)', s.topTracks.slice(0, topN), [
          { label: 'Artist', get: r => r.artist },
          { label: 'Track', get: r => r.track },
          { label: 'Plays', get: r => fmt(r.plays), num: true }
        ], r => `data-kind='track' data-id='${r.id}' tabindex='0'`);
      }

      function renderMethods() {
        document.getElementById('methodNotes').innerHTML = `
          <summary>Methods and limits</summary>
          <ul>
            <li><strong>Late-night window:</strong> Fixed at ${pad2(NIGHT_START)}:00–${pad2(NIGHT_END)}:00 local time (${NIGHT_HOURS} of 24 hours). Under uniform listening, the expected share is ${pct(NIGHT_BASELINE)}. Day-level counts are also shown because plays cluster in listening sessions.</li>
            <li><strong>Timezones:</strong> Timestamps are ${DATA.tz ? `converted to <code>${esc(DATA.tz)}</code>` : 'used as written in the CSV with no timezone conversion'}. Changing the timezone shifts hour-of-day and weekday statistics.</li>
            <li><strong>Diversity &amp; evenness:</strong> Effective artists is the Hill number of order 1, exp(H) = 2^(H₂), using matching log/exponential bases (Hill, 1973). Pielou evenness is H / ln(S). Both depend on sample size.</li>
            <li><strong>Taste drift:</strong> Base-2 Jensen–Shannon divergence (bounded 0–1) between consecutive active months' artist distributions. Small monthly play counts (&lt;${LOW_SAMPLE_MONTH}) bias JSD upward.</li>
            <li><strong>Audio metadata:</strong> Medians and IQRs are exact play-weighted Type-7 quantiles over matched plays. Missing audio fields stay omitted (N/A) instead of being coerced to 0 or estimated from time of day.</li>
            <li><strong>Scope:</strong> Descriptive statistics from one person's export. They are not personality labels, mood diagnoses, or population generalizations.</li>
          </ul>`;
      }

      function renderEmpty(message, hint) {
        panelIds.forEach(id => { document.getElementById(id).innerHTML = ''; });
        document.getElementById('metaPills').innerHTML = '';
        document.getElementById('rangeLabel').textContent = message;
        document.getElementById('listenerHeadline').textContent = message;
        document.getElementById('listenerNarrative').textContent = hint;
      }

      function updateReport() {
        if (!dataKeys.length) {
          renderEmpty('No listens found.', 'Check that your CSV has readable timestamps, then regenerate the report.');
          return;
        }
        let startKey = startSel.value;
        let endKey = endSel.value;
        if (monthIndex(startKey) > monthIndex(endKey)) {
          [startKey, endKey] = [endKey, startKey];
          startSel.value = startKey;
          endSel.value = endKey;
        }
        const topN = Number(document.getElementById('topN').value || 10);
        const agg = aggregate(startKey, endKey);
        state.agg = agg;
        if (!agg.plays) {
          renderEmpty('No listens in this range.', 'Pick a different start or end month.');
          return;
        }
        const s = buildSummary(agg);
        renderHero(s, startKey, endKey);
        renderNarrative(s);
        renderStats(s);
        renderMonthChart(agg);
        renderInsights(s);
        renderHourlyChart(agg);
        renderWeekdayChart(agg);
        renderStackedDiscoveryChartHTML(agg);
        renderFamiliarityChart(s);
        renderDriftChart(agg);
        renderReleaseChart(s);
        renderResearchSignals(s);
        renderAudioVibes(s);
        renderTables(s, topN);
      }

      function renderStackedDiscoveryChartHTML(agg) {
        document.getElementById('discoveryChart').innerHTML = renderStackedDiscoveryChart(agg.discovery);
      }

      function openDetail(kind, id) {
        const agg = state.agg;
        if (!agg || !agg.plays) return;
        const isArtist = kind === 'artist';
        const plays = (isArtist ? agg.artists : agg.tracks).get(id) || 0;
        const title = isArtist ? artistNames[id] : `${artistNames[trackInfo[id][0]]} — ${trackInfo[id][1]}`;
        const series = agg.months.map(m => {
          const month = DATA.months[m.key];
          if (!month) return 0;
          const hit = (isArtist ? month.a : month.t).find(pair => pair[0] === id);
          return hit ? hit[1] : 0;
        });
        const chart = renderBarChart('Plays per month', agg.months.map(m => monthLabel(m.key)), series, '#059669', { partial: agg.months.map(m => isPartial(m.key)) });

        let extra = '';
        if (isArtist) {
          const tracks = [...agg.tracks].filter(([j]) => trackInfo[j][0] === id).sort((a, b) => b[1] - a[1]).slice(0, 5);
          if (tracks.length) extra = `<h3>Top tracks in this range</h3><ol>${tracks.map(([j, n]) => `<li>${esc(trackInfo[j][1])} (${fmt(n)})</li>`).join('')}</ol>`;
        } else {
          const f = trackAudio.get(id);
          extra = f
            ? `<p>Tempo ${esc(num(f.tempo, 0))} BPM · Energy ${esc(num(f.energy))} · Danceability ${esc(num(f.danceability))} · Valence ${esc(num(f.valence))} · Acousticness ${esc(num(f.acousticness))}${f.release_date ? ` · Released ${esc(f.release_date)}` : ''}.</p>`
            : '<p>No matched audio metadata for this track.</p>';
        }

        modalTitle.textContent = title;
        modalBody.innerHTML = `<p><strong>Plays in this range:</strong> ${fmt(plays)} (${pct((plays / agg.plays) * 100)} of all plays)</p>${chart}${extra}`;
        modal.classList.add('open');
      }

      function handleRowActivate(event) {
        const row = event.target.closest('tr[data-kind]');
        if (!row) return;
        openDetail(row.dataset.kind, Number(row.dataset.id));
      }

      document.addEventListener('click', handleRowActivate);
      document.addEventListener('keydown', event => {
        if (event.key === 'Enter') handleRowActivate(event);
        if (event.key === 'Escape') modal.classList.remove('open');
      });
      document.getElementById('applyFilters').addEventListener('click', updateReport);
      document.getElementById('resetFilters').addEventListener('click', () => {
        if (!dataKeys.length) return;
        startSel.value = firstKey;
        endSel.value = lastKey;
        updateReport();
      });
      document.getElementById('closeModal').addEventListener('click', () => modal.classList.remove('open'));
      modal.addEventListener('click', event => { if (event.target === modal) modal.classList.remove('open'); });

      populateMonths();
      renderMethods();
      updateReport();
    </script>
  </body>
</html>
"""
