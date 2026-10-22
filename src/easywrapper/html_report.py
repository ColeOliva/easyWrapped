from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except ImportError:  # Python < 3.9
    ZoneInfo = None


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

    The page only ever needs counts, so individual play timestamps never reach
    the HTML file.
    """
    artist_ids: dict[str, int] = {}
    track_ids: dict[tuple[int, str], int] = {}
    months: dict[str, dict] = {}
    skipped = 0

    for event in events:
        dt = _parse_timestamp(event.get("timestamp"), zone)
        if dt is None:
            skipped += 1
            continue

        artist = str(event.get("artist") or "").strip() or "Unknown"
        track = str(event.get("track") or "").strip() or "Unknown"
        artist_id = artist_ids.setdefault(artist, len(artist_ids))
        track_id = track_ids.setdefault((artist_id, track), len(track_ids))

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
        if bucket["first"] is None or day < bucket["first"]:
            bucket["first"] = day
        if bucket["last"] is None or day > bucket["last"]:
            bucket["last"] = day

    serialised = {
        key: {
            "plays": b["plays"],
            "a": [[i, n] for i, n in b["a"].items()],
            "t": [[i, n] for i, n in b["t"].items()],
            "h": b["h"],
            "w": b["w"],
            "days": len(b["days"]),
            "first": b["first"],
            "last": b["last"],
        }
        for key, b in sorted(months.items())
    }

    return {
        "artists": sorted(artist_ids, key=artist_ids.get),
        "tracks": [[a, name] for (a, name) in sorted(track_ids, key=track_ids.get)],
        "months": serialised,
        "first": min((b["first"] for b in serialised.values()), default=None),
        "last": max((b["last"] for b in serialised.values()), default=None),
        "skipped": skipped,
    }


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
) -> Path:
    """Write the interactive report.

    tz: optional IANA timezone name, e.g. "America/Los_Angeles". Timestamps that
    carry an offset (or Z) are converted to it. Timestamps without an offset are
    assumed to already be local and are used as written.
    """
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    zone = None
    if tz:
        if ZoneInfo is None:
            raise RuntimeError("Timezone conversion needs Python 3.9 or newer.")
        try:
            zone = ZoneInfo(tz)
        except Exception as exc:
            raise ValueError(
                f"Unknown timezone {tz!r}. Use an IANA name such as 'America/Los_Angeles' "
                "(on Windows you may also need: pip install tzdata)."
            ) from exc

    summary = summary or {}
    data = _aggregate_events(events, zone)
    data["tz"] = tz
    data["audio_features"] = list(summary.get("audio_features") or [])
    data["research_signals"] = list(summary.get("research_signals") or [])

    html = HTML_TEMPLATE.replace("__DATA_JSON__", _to_script_json(data), 1)
    output_path.write_text(html, encoding="utf-8")
    return output_path


HTML_TEMPLATE = r"""<!doctype html>
<html lang='en'>
  <head>
    <meta charset='utf-8'>
    <meta name='viewport' content='width=device-width, initial-scale=1'>
    <title>Your Wrapped</title>
    <style>
      :root {
        --bg: #f4f7fb;
        --panel: #ffffff;
        --panel-alt: #f9fafb;
        --text: #111827;
        --muted: #6b7280;
        --accent: #1DB954;
        --accent-soft: #d9f7e7;
        --shadow: rgba(17,24,39,0.08);
      }
      * { box-sizing: border-box; }
      body {
        margin: 0; font-family: Arial, sans-serif; background: var(--bg); color: var(--text);
      }
      .wrap { max-width: 1180px; margin: 0 auto; padding: 28px 20px 50px; }
      .hero { background: linear-gradient(135deg, #0f172a, #1f2937); color: white; border-radius: 24px; padding: 28px; box-shadow: var(--shadow); }
      .hero h1 { margin: 0 0 10px; font-size: 42px; letter-spacing: 0.04em; }
      .hero p { margin: 0; color: #dbeafe; }
      .filters { display: flex; flex-wrap: wrap; gap: 14px; align-items: end; margin: 24px 0; background: var(--panel); padding: 18px; border-radius: 18px; box-shadow: var(--shadow); }
      .field { display: flex; flex-direction: column; gap: 6px; font-size: 13px; color: var(--muted); }
      .field input, .field select { border: 1px solid #d1d5db; border-radius: 10px; padding: 10px 12px; font-size: 14px; background: white; }
      button { background: var(--accent); border: none; color: white; border-radius: 10px; padding: 10px 16px; font-weight: 700; cursor: pointer; }
      button:focus-visible, tr[data-kind]:focus-visible, select:focus-visible { outline: 3px solid #2563eb; outline-offset: 2px; }
      .narrative-card { display: grid; grid-template-columns: 1.4fr 0.9fr; gap: 18px; background: linear-gradient(135deg, #ecfdf5, #e0f2fe); border-radius: 22px; padding: 22px; box-shadow: var(--shadow); margin-top: 22px; }
      .eyebrow { text-transform: uppercase; letter-spacing: 0.1em; font-size: 11px; color: var(--muted); }
      .narrative-card h2 { margin: 8px 0 10px; font-size: 28px; }
      .narrative-card p { color: #374151; margin: 0; line-height: 1.6; }
      .mood-box { background: rgba(255,255,255,0.7); border-radius: 18px; padding: 16px; line-height: 1.6; font-size: 14px; }
      .mood-box h3 { margin: 0 0 12px; }
      .chip-row { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
      .chip { background: rgba(29,185,84,0.12); color: #065f46; border-radius: 999px; padding: 6px 10px; font-size: 12px; font-weight: 700; }
      .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 16px; margin: 22px 0; }
      .stat-card { background: var(--panel); border-radius: 18px; padding: 18px; box-shadow: var(--shadow); }
      .stat-card .label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.08em; }
      .stat-card .value { font-size: 30px; font-weight: 800; margin-top: 8px; overflow-wrap: anywhere; }
      .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; margin-top: 18px; }
      .chart-panel, .table-panel, .insights { background: var(--panel); border-radius: 18px; padding: 16px; box-shadow: var(--shadow); overflow: hidden; }
      .table-panel { overflow-x: auto; }
      .chart-panel h3, .table-panel h3, .insights h3 { margin-top: 0; margin-bottom: 10px; }
      .chart-note { margin: 6px 0 0; font-size: 12px; color: var(--muted); }
      table { width: 100%; border-collapse: collapse; font-size: 14px; }
      th, td { padding: 8px 10px; border-bottom: 1px solid #e5e7eb; text-align: left; vertical-align: top; overflow-wrap: anywhere; }
      th { background: #f3f4f6; color: var(--muted); }
      tr[data-kind] { cursor: pointer; }
      tr[data-kind]:hover td { background: var(--panel-alt); }
      .empty-chart { background: var(--panel-alt); border: 1px dashed #d1d5db; border-radius: 12px; padding: 24px; color: var(--muted); text-align: center; }
      .compact-metric { display: grid; grid-template-columns: repeat(auto-fit, minmax(115px, 1fr)); gap: 8px; margin-top: 12px; }
      .compact-metric .metric { background: var(--panel-alt); border-radius: 12px; padding: 10px 12px; }
      .compact-metric .metric strong { display: block; font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
      .compact-metric .metric span { display: block; margin-top: 4px; font-weight: 700; overflow-wrap: anywhere; }
      .notes { margin-top: 22px; background: var(--panel); border-radius: 18px; padding: 16px 18px; box-shadow: var(--shadow); font-size: 14px; line-height: 1.6; color: #374151; }
      .notes summary { cursor: pointer; font-weight: 700; color: var(--text); }
      .notes ul { padding-left: 18px; margin: 10px 0 0; }
      .modal { display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.55); z-index: 50; }
      .modal.open { display: flex; align-items: center; justify-content: center; }
      .modal-card { background: white; width: min(520px, 90vw); max-height: 85vh; overflow-y: auto; border-radius: 18px; padding: 20px; box-shadow: var(--shadow); }
      .modal-card h2 { margin-top: 0; overflow-wrap: anywhere; }
      .close-btn { float: right; background: none; color: var(--text); font-size: 22px; border: none; }
      @media (max-width: 800px) { .grid, .narrative-card { grid-template-columns: 1fr; } .hero h1 { font-size: 30px; } }
    </style>
  </head>
  <body>
    <div class='wrap'>
      <div class='hero'>
        <h1>YOUR WRAPPED</h1>
        <p id='rangeLabel'>Loading listening range…</p>
      </div>

      <div class='narrative-card'>
        <div>
          <div class='eyebrow'>Your listening summary</div>
          <h2 id='listenerHeadline'>Loading your summary…</h2>
          <p id='listenerNarrative'>Counting plays.</p>
        </div>
        <div class='mood-box'>
          <h3>Sound profile</h3>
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
            <option value='10'>10</option>
            <option value='15'>15</option>
          </select>
        </div>
        <button id='applyFilters'>Update report</button>
      </div>

      <div class='stats' id='statsGrid'></div>

      <div class='grid'>
        <div id='monthChart'></div>
        <div id='insightsPanel'></div>
      </div>

      <div class='grid' style='margin-top: 18px;'>
        <div id='researchSignals'></div>
        <div id='audioVibes'></div>
      </div>

      <div class='grid' style='margin-top: 18px;'>
        <div id='artistTable'></div>
        <div id='trackTable'></div>
      </div>

      <details class='notes' id='methodNotes'></details>
    </div>

    <div id='detailModal' class='modal'>
      <div class='modal-card'>
        <button class='close-btn' id='closeModal' aria-label='Close'>×</button>
        <h2 id='modalTitle'>Details</h2>
        <div id='modalBody'></div>
      </div>
    </div>

    <script>
      const DATA = __DATA_JSON__;

      const MONTH_NAMES = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
      const WEEKDAYS = ['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
      const NIGHT_START = 21;   // late-night window: 21:00 up to (not including) 05:00
      const NIGHT_END = 5;
      const NIGHT_BASELINE = ((24 - NIGHT_START + NIGHT_END) / 24) * 100;  // share if listening were uniform
      const HOUR_BASELINE = 100 / 24;
      const REPLAY_MIN = 5;     // a track counts as "heavy replay" at this many plays in the range
      const LOW_COVERAGE = 25;  // warn when audio data covers less than this % of plays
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
      const panelIds = ['moodSummary', 'statsGrid', 'monthChart', 'insightsPanel', 'researchSignals', 'audioVibes', 'artistTable', 'trackTable'];
      const state = { agg: null };

      const esc = value => String(value).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
      const fmt = n => Number(n).toLocaleString('en-US');
      const pct = (n, digits = 1) => `${Number(n).toFixed(digits)}%`;
      const pad2 = n => String(n).padStart(2, '0');
      const num = (v, digits = 2) => (v === null || v === undefined || v === '' || !Number.isFinite(Number(v))) ? 'N/A' : Number(v).toFixed(digits);

      function monthIndex(key) { const [y, m] = key.split('-').map(Number); return y * 12 + (m - 1); }
      function indexToKey(i) { return `${Math.floor(i / 12)}-${pad2((i % 12) + 1)}`; }
      function monthLabel(key) { const [y, m] = key.split('-').map(Number); return `${MONTH_NAMES[m - 1]} '${String(y).slice(2)}`; }
      function formatDate(iso) {
        return new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' }).format(new Date(`${iso}T00:00:00Z`));
      }
      function isPartial(key) {
        const [y, m] = key.split('-').map(Number);
        const daysInMonth = new Date(Date.UTC(y, m, 0)).getUTCDate();
        if (key === firstKey && Number(DATA.first.slice(8, 10)) > 1) return true;
        if (key === lastKey && Number(DATA.last.slice(8, 10)) < daysInMonth) return true;
        return false;
      }

      // Audio features, matched to tracks in the play log by lowercase artist and track name.
      const audioByName = new Map();
      for (const f of (DATA.audio_features || [])) {
        audioByName.set(`${String(f.artist || '').toLowerCase()}\u0001${String(f.track || '').toLowerCase()}`, f);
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

      // Merge the per-month counts for the selected range.
      function aggregate(startKey, endKey) {
        const agg = { months: [], plays: 0, artists: new Map(), tracks: new Map(), hours: Array(24).fill(0), weekdays: Array(7).fill(0), activeDays: 0, first: null, last: null };
        for (let i = monthIndex(startKey); i <= monthIndex(endKey); i++) {
          const key = indexToKey(i);
          const m = DATA.months[key];
          agg.months.push({ key, plays: m ? m.plays : 0 });
          if (!m) continue;
          agg.plays += m.plays;
          agg.activeDays += m.days;
          m.a.forEach(([id, n]) => agg.artists.set(id, (agg.artists.get(id) || 0) + n));
          m.t.forEach(([id, n]) => agg.tracks.set(id, (agg.tracks.get(id) || 0) + n));
          m.h.forEach((n, h) => { agg.hours[h] += n; });
          m.w.forEach((n, d) => { agg.weekdays[d] += n; });
          if (!agg.first || m.first < agg.first) agg.first = m.first;
          if (!agg.last || m.last > agg.last) agg.last = m.last;
        }
        return agg;
      }

      // pairs: [value, weight]. Returns the smallest value whose cumulative weight reaches q.
      function weightedQuantile(pairs, q) {
        if (!pairs.length) return null;
        const sorted = [...pairs].sort((a, b) => a[0] - b[0]);
        const total = sorted.reduce((sum, p) => sum + p[1], 0);
        let acc = 0;
        for (const [value, weight] of sorted) {
          acc += weight;
          if (acc >= q * total) return value;
        }
        return sorted[sorted.length - 1][0];
      }

      function audioStats(agg) {
        const usable = (f, key) => f[key] !== null && f[key] !== undefined && f[key] !== '' && Number.isFinite(Number(f[key])) && !(key === 'tempo' && Number(f[key]) <= 0);
        const matched = [];
        let covered = 0;
        for (const [id, plays] of agg.tracks) {
          const f = trackAudio.get(id);
          if (f && ['energy', 'valence', 'tempo'].some(key => usable(f, key))) { matched.push({ id, plays, f }); covered += plays; }
        }
        const stat = key => {
          const pairs = matched.filter(({ f }) => usable(f, key)).map(({ f, plays }) => [Number(f[key]), plays]);
          if (!pairs.length) return null;
          return { median: weightedQuantile(pairs, 0.5), q1: weightedQuantile(pairs, 0.25), q3: weightedQuantile(pairs, 0.75) };
        };
        return {
          tracks: matched.length,
          coverage: agg.plays ? (covered / agg.plays) * 100 : 0,
          energy: stat('energy'),
          valence: stat('valence'),
          tempo: stat('tempo'),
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

        const night = agg.hours.reduce((sum, n, h) => (h >= NIGHT_START || h < NIGHT_END ? sum + n : sum), 0);
        const nightShare = (night / total) * 100;

        let busiest = 0;
        agg.weekdays.forEach((n, d) => { if (n > agg.weekdays[busiest]) busiest = d; });

        const counts = [...agg.artists.values()].sort((a, b) => b - a);
        const entropy = -counts.reduce((sum, c) => { const p = c / total; return sum + p * Math.log(p); }, 0);
        const effectiveArtists = Math.exp(entropy);
        const top5Share = (counts.slice(0, 5).reduce((sum, c) => sum + c, 0) / total) * 100;

        let heavy = 0;
        for (const n of agg.tracks.values()) if (n >= REPLAY_MIN) heavy += n;
        const heavyShare = (heavy / total) * 100;

        const dayMs = 86400000;
        const calendarDays = Math.round((Date.parse(`${agg.last}T00:00:00Z`) - Date.parse(`${agg.first}T00:00:00Z`)) / dayMs) + 1;

        const nightDiff = nightShare - NIGHT_BASELINE;
        const signals = [
          {
            name: 'Peak-hour concentration',
            value: `${pct(peakShare)} of plays at ${peakLabel}`,
            note: `Evenly spread listening would put ${pct(HOUR_BASELINE)} in each hour. Descriptive only, and it shifts if timestamps are in a different timezone.`
          },
          {
            name: `Late-night share (${pad2(NIGHT_START)}:00 to ${pad2(NIGHT_END)}:00)`,
            value: `${pct(nightShare)} (evenly spread: ${pct(NIGHT_BASELINE)}, ${nightDiff >= 0 ? '+' : ''}${nightDiff.toFixed(1)} points)`,
            note: 'Compare against the even-spread baseline, not zero. Real sleep schedules lower it. A skew is not evidence of any particular mood or habit.'
          },
          {
            name: 'Effective number of artists',
            value: `${effectiveArtists.toFixed(0)} (top 5 artists: ${pct(top5Share)} of plays)`,
            note: 'exp(Shannon entropy), a Hill number of order 1 (Hill, 1973). It grows with listening volume, so compare windows of similar size.'
          },
          {
            name: 'Heavy-replay share',
            value: `${pct(heavyShare)} of plays are tracks heard ${REPLAY_MIN}+ times`,
            note: 'The threshold is a choice, not a standard. Useful for comparing your own windows, not for comparing people.'
          }
        ];

        return {
          total, topArtists, topTracks, peakLabel, peakCount, peakShare, nightShare, nightDiff,
          uniqueArtists: agg.artists.size,
          busiestDay: WEEKDAYS[busiest],
          effectiveArtists, top5Share, heavyShare,
          first: agg.first, last: agg.last, calendarDays,
          activeDays: agg.activeDays,
          avgPerDay: total / calendarDays,
          audio: audioStats(agg),
          signals
        };
      }

      function buildNarrative(s) {
        const top = s.topArtists[0];
        const headline = `${top.artist} led your listening with ${pct((top.plays / s.total) * 100)} of plays.`;
        const parts = [
          `You played ${fmt(s.total)} tracks across ${fmt(s.uniqueArtists)} artists between ${formatDate(s.first)} and ${formatDate(s.last)}.`,
          `Your busiest hour was ${s.peakLabel}, with ${pct(s.peakShare)} of plays (evenly spread listening would give ${pct(HOUR_BASELINE)}).`,
          `${pct(s.nightShare)} of plays fall between ${pad2(NIGHT_START)}:00 and ${pad2(NIGHT_END)}:00, against ${pct(NIGHT_BASELINE)} if listening were evenly spread.`
        ];
        const a = s.audio;
        if (a.energy && a.valence) {
          parts.push(`Audio data covers ${pct(a.coverage, 0)} of your plays, with median energy ${a.energy.median.toFixed(2)} and median valence ${a.valence.median.toFixed(2)}.`);
        } else {
          parts.push('No cached audio data matched this range, so there is no energy or valence estimate.');
        }
        return { headline, narrative: parts.join(' ') };
      }

      function renderTable(title, rows, columns, rowAttrs) {
        if (!rows.length) return `<div class='table-panel'><h3>${esc(title)}</h3><p>No data available.</p></div>`;
        const head = columns.map(c => `<th>${esc(c.label)}</th>`).join('');
        const body = rows.map((row, i) => `<tr ${rowAttrs ? rowAttrs(row) : ''}>${columns.map(c => `<td>${esc(c.get(row, i))}</td>`).join('')}</tr>`).join('');
        return `<div class='table-panel'><h3>${esc(title)}</h3><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
      }

      function renderBarChart(title, labels, values, color, partial = []) {
        if (!labels.length) return `<div class='empty-chart'><strong>${esc(title)}</strong><p>No data in this range.</p></div>`;
        const W = 540, H = 220, left = 30, right = 10, base = 185, chartH = 140;
        const n = labels.length;
        const step = (W - left - right) / n;
        const bw = Math.max(2, step * 0.72);
        const max = Math.max(...values, 1);
        const every = Math.ceil(n / 12);
        const showValues = n <= 12;
        let bars = '';
        values.forEach((v, i) => {
          const h = v ? Math.max(2, (v / max) * chartH) : 0;
          const x = left + i * step + (step - bw) / 2;
          const label = labels[i] + (partial[i] ? '*' : '');
          bars += `<g><title>${esc(label)}: ${fmt(v)} plays</title><rect x='${x.toFixed(1)}' y='${(base - h).toFixed(1)}' width='${bw.toFixed(1)}' height='${h.toFixed(1)}' rx='3' fill='${color}'/>`;
          if (showValues && v) bars += `<text x='${(x + bw / 2).toFixed(1)}' y='${(base - h - 5).toFixed(1)}' text-anchor='middle' font-size='9' fill='#111827'>${fmt(v)}</text>`;
          if (i % every === 0) bars += `<text x='${(x + bw / 2).toFixed(1)}' y='${H - 10}' text-anchor='middle' font-size='9' fill='#374151'>${esc(label)}</text>`;
          bars += '</g>';
        });
        const note = partial.some(Boolean) ? `<p class='chart-note'>* Edge of the export. This month may be incomplete.</p>` : '';
        return `<div class='chart-panel'><h3>${esc(title)}</h3><svg viewBox='0 0 ${W} ${H}' width='100%' height='220' role='img' aria-label='${esc(title)}'><line x1='${left}' y1='${base}' x2='${W - right}' y2='${base}' stroke='#D1D5DB'/>${bars}</svg>${note}</div>`;
      }

      function renderHero(s, startKey, endKey) {
        const tzNote = DATA.tz ? `Times in ${DATA.tz}.` : 'Times as written in your export.';
        const skipped = DATA.skipped ? ` ${fmt(DATA.skipped)} rows skipped because the timestamp could not be read.` : '';
        document.getElementById('rangeLabel').textContent =
          `${startKey} to ${endKey}: ${fmt(s.total)} listens. Top artist: ${s.topArtists[0].artist}. ${tzNote}${skipped}`;
      }

      function renderNarrative(s) {
        const { headline, narrative } = buildNarrative(s);
        document.getElementById('listenerHeadline').textContent = headline;
        document.getElementById('listenerNarrative').textContent = narrative;

        const a = s.audio;
        const row = (label, stat, labelFn, digits, unit) => stat
          ? `<div><strong>${label}:</strong> ${labelFn(stat.median)} (median ${stat.median.toFixed(digits)}${unit}, middle half ${stat.q1.toFixed(digits)} to ${stat.q3.toFixed(digits)})</div>`
          : `<div><strong>${label}:</strong> no data</div>`;
        const lowNote = a.tracks && a.coverage < LOW_COVERAGE ? ' (low coverage, treat as a rough guide)' : '';
        const chips = [
          { text: `Late-night ${pct(s.nightShare)} (even spread ${pct(NIGHT_BASELINE)})`, title: `Plays between ${pad2(NIGHT_START)}:00 and ${pad2(NIGHT_END)}:00` },
          { text: `Peak hour ${pct(s.peakShare)} (even spread ${pct(HOUR_BASELINE)})`, title: `Share of plays in ${s.peakLabel}` },
          { text: `Heavy replay ${pct(s.heavyShare)}`, title: `Share of plays on tracks heard ${REPLAY_MIN}+ times in this range` },
          { text: `Effective artists ${Math.round(s.effectiveArtists)}`, title: 'exp(Shannon entropy) of artist play counts' }
        ].map(c => `<span class='chip' title='${esc(c.title)}'>${esc(c.text)}</span>`).join('');

        document.getElementById('moodSummary').innerHTML = `
          ${row('Energy', a.energy, energyLabel, 2, '')}
          ${row('Valence', a.valence, valenceLabel, 2, '')}
          ${row('Tempo', a.tempo, tempoLabel, 0, ' BPM')}
          <div><strong>Audio coverage:</strong> ${a.tracks ? `${fmt(a.tracks)} tracks, ${pct(a.coverage, 0)} of plays${lowNote}` : 'no matching tracks in the audio cache'}</div>
          <div class='chip-row'>${chips}</div>
        `;
      }

      function renderStats(s) {
        const top = s.topTracks[0];
        const cards = [
          ['Total listens', fmt(s.total)],
          ['Unique artists', fmt(s.uniqueArtists)],
          ['Top artist', s.topArtists[0].artist],
          ['Avg per day', s.avgPerDay.toFixed(1)],
          ['Peak hour', s.peakLabel],
          ['Top track', `${top.track}, ${top.artist}`]
        ];
        document.getElementById('statsGrid').innerHTML = cards
          .map(([label, value]) => `<div class='stat-card'><div class='label'>${esc(label)}</div><div class='value'>${esc(value)}</div></div>`).join('');
      }

      function renderMonthChart(agg) {
        const labels = agg.months.map(m => monthLabel(m.key));
        const values = agg.months.map(m => m.plays);
        const partial = agg.months.map(m => isPartial(m.key));
        document.getElementById('monthChart').innerHTML = renderBarChart('Monthly trend', labels, values, '#34D399', partial);
      }

      function renderInsights(s) {
        const topArtist = s.topArtists[0];
        const topTrack = s.topTracks[0];
        const metrics = [
          ['Peak hour', `${s.peakLabel} (${fmt(s.peakCount)} plays, ${pct(s.peakShare)})`],
          ['Avg per day', `${s.avgPerDay.toFixed(1)} over ${fmt(s.calendarDays)} days`],
          ['Active days', `${fmt(s.activeDays)} of ${fmt(s.calendarDays)}`],
          ['Busiest weekday', s.busiestDay],
          ['Top artist', `${topArtist.artist} (${fmt(topArtist.plays)})`],
          ['Top track', `${topTrack.track} (${fmt(topTrack.plays)})`],
          ['Listening window', `${formatDate(s.first)} to ${formatDate(s.last)}`],
          ['Top-artist share', pct((topArtist.plays / s.total) * 100)]
        ];
        document.getElementById('insightsPanel').innerHTML = `
          <div class='insights'>
            <h3>Quick facts</h3>
            <div class='compact-metric'>${metrics.map(([label, value]) => `<div class='metric'><strong>${esc(label)}</strong><span>${esc(value)}</span></div>`).join('')}</div>
          </div>`;
      }

      function renderResearchSignals(s) {
        const extra = (DATA.research_signals || []).map(sig => ({
          name: `${sig.name} (full export)`,
          value: typeof sig.value === 'number' ? Number(sig.value).toFixed(3) : String(sig.value),
          note: sig.limit || ''
        }));
        const rows = [...s.signals, ...extra].map(sig => `
          <tr><th>${esc(sig.name)}</th><td>${esc(sig.value)}</td><td>${esc(sig.note)}</td></tr>`).join('');
        document.getElementById('researchSignals').innerHTML =
          `<div class='table-panel'><h3>Research signals</h3><table><thead><tr><th>Metric</th><th>Value</th><th>Limits</th></tr></thead><tbody>${rows}</tbody></table></div>`;
      }

      function renderAudioVibes(s) {
        const a = s.audio;
        const container = document.getElementById('audioVibes');
        if (!a.matched.length) {
          container.innerHTML = `<div class='table-panel'><h3>Spotify audio vibes</h3><p>No cached audio data matched the tracks in this range. Add audio-feature JSON to the data folder, or pick a range that includes tracks you have already fetched.</p></div>`;
          return;
        }
        const rows = [...a.matched].sort((x, y) => y.plays - x.plays).slice(0, 5);
        const table = renderTable('Spotify audio vibes (most played matches)', rows, [
          { label: 'Artist', get: r => artistNames[trackInfo[r.id][0]] },
          { label: 'Track', get: r => trackInfo[r.id][1] },
          { label: 'Plays', get: r => fmt(r.plays) },
          { label: 'Tempo', get: r => num(r.f.tempo, 0) },
          { label: 'Energy', get: r => num(r.f.energy) },
          { label: 'Danceability', get: r => num(r.f.danceability) },
          { label: 'Valence', get: r => num(r.f.valence) }
        ]);
        container.innerHTML = table.replace(/<\/div>$/, `<p class='chart-note'>${fmt(a.tracks)} matched tracks, ${pct(a.coverage, 0)} of plays. Sound profile medians are weighted by plays.</p></div>`);
      }

      function renderTables(s, topN) {
        document.getElementById('artistTable').innerHTML = renderTable('Top artists', s.topArtists.slice(0, topN), [
          { label: 'Rank', get: (r, i) => i + 1 },
          { label: 'Artist', get: r => r.artist },
          { label: 'Plays', get: r => fmt(r.plays) }
        ], r => `data-kind='artist' data-id='${r.id}' tabindex='0'`);
        document.getElementById('trackTable').innerHTML = renderTable('Top tracks', s.topTracks.slice(0, topN), [
          { label: 'Artist', get: r => r.artist },
          { label: 'Track', get: r => r.track },
          { label: 'Plays', get: r => fmt(r.plays) }
        ], r => `data-kind='track' data-id='${r.id}' tabindex='0'`);
      }

      function renderMethods() {
        document.getElementById('methodNotes').innerHTML = `
          <summary>Methods and limits</summary>
          <ul>
            <li>Late-night means plays between ${pad2(NIGHT_START)}:00 and ${pad2(NIGHT_END)}:00 (${24 - NIGHT_START + NIGHT_END} of 24 hours), so evenly spread listening would give ${pct(NIGHT_BASELINE)}. Compare against that baseline, not zero.</li>
            <li>Hours come from timestamps ${DATA.tz ? `converted to ${esc(DATA.tz)}` : 'as written in your export, with no timezone conversion'}.</li>
            <li>Effective number of artists is exp(Shannon entropy), a Hill number of order 1 (Hill, 1973). It rises with listening volume.</li>
            <li>Heavy replay is the share of plays on tracks heard ${REPLAY_MIN} or more times in the selected range. The threshold is a choice, not a standard.</li>
            <li>Audio medians are weighted by plays and cover only tracks found in the local audio cache. The labels use informal conventions (energy: low under 0.4, high from 0.7; valence: dark under 0.35, bright from 0.65), not official thresholds.</li>
            <li>Population-scale streaming data show time-of-day patterns in what people play (Park et al., 2019, Nature Human Behaviour). This report describes your own listening and does not infer mood, personality, or health.</li>
            <li>These are descriptive statistics from one person's history. They carry no confidence intervals and do not generalize to other people.</li>
          </ul>`;
      }

      function renderEmpty(message, hint) {
        panelIds.forEach(id => { document.getElementById(id).innerHTML = ''; });
        document.getElementById('rangeLabel').textContent = message;
        document.getElementById('listenerHeadline').textContent = message;
        document.getElementById('listenerNarrative').textContent = hint;
      }

      function updateReport() {
        if (!dataKeys.length) {
          renderEmpty('No listens found.', 'Check that your CSV has readable timestamps, then run the report again.');
          return;
        }
        let startKey = startSel.value;
        let endKey = endSel.value;
        if (monthIndex(startKey) > monthIndex(endKey)) {
          [startKey, endKey] = [endKey, startKey];
          startSel.value = startKey;
          endSel.value = endKey;
        }
        const topN = Number(document.getElementById('topN').value || 5);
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
        renderResearchSignals(s);
        renderAudioVibes(s);
        renderTables(s, topN);
      }

      function openDetail(kind, id) {
        const agg = state.agg;
        if (!agg || !agg.plays) return;
        const isArtist = kind === 'artist';
        const plays = (isArtist ? agg.artists : agg.tracks).get(id) || 0;
        const title = isArtist ? artistNames[id] : `${artistNames[trackInfo[id][0]]}, ${trackInfo[id][1]}`;
        const series = agg.months.map(m => {
          const month = DATA.months[m.key];
          if (!month) return 0;
          const hit = (isArtist ? month.a : month.t).find(pair => pair[0] === id);
          return hit ? hit[1] : 0;
        });
        const chart = renderBarChart('Plays per month', agg.months.map(m => monthLabel(m.key)), series, '#34D399', agg.months.map(m => isPartial(m.key)));

        let extra = '';
        if (isArtist) {
          const tracks = [...agg.tracks].filter(([j]) => trackInfo[j][0] === id).sort((a, b) => b[1] - a[1]).slice(0, 5);
          if (tracks.length) extra = `<h3>Top tracks in this range</h3><ol>${tracks.map(([j, n]) => `<li>${esc(trackInfo[j][1])} (${fmt(n)})</li>`).join('')}</ol>`;
        } else {
          const f = trackAudio.get(id);
          extra = f
            ? `<p>Tempo ${esc(num(f.tempo, 0))} BPM, energy ${esc(num(f.energy))}, danceability ${esc(num(f.danceability))}, valence ${esc(num(f.valence))}.</p>`
            : '<p>No cached audio data for this track.</p>';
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
      document.getElementById('closeModal').addEventListener('click', () => modal.classList.remove('open'));
      modal.addEventListener('click', event => { if (event.target === modal) modal.classList.remove('open'); });

      populateMonths();
      renderMethods();
      updateReport();
    </script>
  </body>
</html>
"""