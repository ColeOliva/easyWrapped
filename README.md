# easyWrapper

<img src="docs/dashboard-preview.svg" alt="easyWrapper dashboard preview" width="1200" />

A local, personal music-listening analytics project for CSV exports. It turns a raw listening history into an interactive dashboard, a PDF export, and a few transparent descriptive summaries without needing a notebook or an online service.

This is intentionally a local-first tool: you keep your own CSV and generated files on disk, and the project stays focused on honest descriptive stats rather than pseudo-scientific personality claims.

## What this project is

- a personal listening-history dashboard built from your own CSV export
- a small CLI for generating HTML and PDF reports from local data
- an analysis tool that emphasizes time, diversity, discovery, and repeat behavior
- a repo that avoids unsupported “melodic complexity” or personality-style labels

## What this project is not

- not a hosted app or SaaS product
- not a recommender system or a health/mood classifier
- not a claim that one person’s listening history says anything universal about them

## How to get your export

You can usually export a CSV from your music service or listening history provider in one of these ways:

- Spotify: Account > Data and privacy > Download your data
- Apple Music: use the export flow available through your account history or app data access
- Last.fm or other music services: export your scrobbles/history CSV
- If a service does not support direct CSV export, you may need to request a history export or use a personal local tool that exports your stream logs

The expected columns are usually one of these:

- `artist, album, track, timestamp`
- or a headered version with the same names (`artist`, `album`, `track`, `timestamp` / `listened_at`)

The app will skip malformed rows and duplicate entries, but it still helps to clean the export before running.

## Quick start

1. Clone the repo and create a virtual environment.

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate
```

2. Install the dependencies.

```bash
pip install -e .
```

3. Run the CLI on a sample CSV.

```bash
python main.py data/sample_listening_history.csv --html --open-browser
```

Generate the PDF version instead:

```bash
python main.py data/sample_listening_history.csv --output wrapped_report.pdf
```

Save the HTML report to a custom location and open it immediately:

```bash
python main.py data/sample_listening_history.csv --html --output reports/my_wrapped.html --open-browser
```

If your export timestamps are naive, set the timezone explicitly:

```bash
python main.py data/sample_listening_history.csv --timezone America/New_York --html
```

> The `--open-browser` flag resolves the generated report to an absolute file URI before launching your default browser, so relative output paths work reliably.

## Offline by default

The app is intentionally safe to run without live requests. It defaults to a local/offline flow unless you explicitly opt into an enrichment provider.

If you want to use private credentials, add them to a local `.env` file in the repo root and provide the provider explicitly.

### Spotify enrichment (optional and experimental)

Spotify audio enrichment is supported only as an optional personal workflow. It is not required for the default dashboard and it should only be used with your own app credentials and a clear understanding of Spotify's API policy.

Spotify restricted some audio-feature access for new apps in late 2024, so the Spotify path is best treated as a personal, optional enrichment path rather than a guaranteed feature. If the API fails, the project falls back to local/offline analysis without crashing.

## What the report includes

- total plays and unique artists
- top artists and top tracks
- listening diversity score (Shannon entropy of the artist distribution)
- discovery rate by month
- month-by-month trend data
- peak hour and late-night share windowed to a fixed local-time definition
- optional audio-feature cards when local metadata is available

## Stats with a defensible basis

This project aims for transparent math and clear limits instead of pseudo-scientific labels:

- Listening diversity: Shannon entropy over your artist distribution, normalized to a comparable scale
- Discovery rate: new artists vs repeat artists by month
- Time-of-day: timezone-aware calculations with explicit fixed windows
- Artist normalization: strips `feat.` and case differences so counts do not split the same artist across variants

## If you extend it

If you add more metrics, keep them descriptive and burdened with a short Methods and limits note. Good questions to ask before adding a headline are:

- What is the actual window and denominator?
- What is the sample size and coverage?
- Is this a within-person comparison, or a cross-person comparison?
- Does the number justify a claim, or is it just a descriptive summary?

Examples of grounded extensions include:

- release-year and reminiscence patterns when metadata is available
- month-to-month taste drift and familiarity curves
- discovery-vs-comfort ratios over time
- fixed-window comparisons between late-night and daytime listening

## Project structure

- `main.py` – CLI entry point
- `src/easywrapper/loader.py` – CSV parsing, deduping, timezone handling, summary stats
- `src/easywrapper/html_report.py` – browser-based dashboard and report writing
- `src/easywrapper/report_generator.py` – PDF report generation
- `src/easywrapper/audio_enrichment.py` – offline and optional enrichment adapters
- `src/easywrapper/spotify_client.py` – optional personal Spotify enrichment
- `src/easywrapper/models.py` – data model
- `data/sample_listening_history.csv` – tiny sample dataset for quick-start testing

## License

This project is licensed under the MIT License. See `LICENSE` for details.
