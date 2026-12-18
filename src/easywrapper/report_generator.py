from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.shapes import Drawing, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def _safe_value(value) -> str:
    if value is None or value == "":
        return "N/A"
    return str(value)


def _safe_xml(value) -> str:
    return xml_escape(_safe_value(value))


def _build_header(summary: dict) -> list:
    total_tracks = summary.get("total_tracks", 0)
    unique_artists = summary.get("unique_artists", 0)
    effective_artists = summary.get("effective_artists")
    top_artist = (summary.get("top_artists") or [{}])[0].get("artist", "N/A")
    most_active_day = summary.get("most_active_day") or "N/A"

    artist_label = (
        f"{unique_artists} (effective D₁: {effective_artists:.1f})"
        if isinstance(effective_artists, (int, float))
        else str(unique_artists)
    )
    return [
        [
            ("Total plays", str(total_tracks)),
            ("Unique artists", artist_label),
        ],
        [
            ("Top artist", _safe_value(top_artist)),
            ("Most active day", _safe_value(most_active_day)),
        ],
    ]


def _make_table(rows: list[list[str]], col_widths: list[float]) -> Table:
    table = Table(rows, colWidths=col_widths, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#059669")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#E5E7EB")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9FAFB")]),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return table


def _vector_bar_chart(
    title: str,
    labels: list[str],
    values: list[float],
    bar_color: str = "#059669",
    width: float = 520,
    height: float = 175,
) -> Drawing:
    """Native ReportLab vector bar chart — crisp output with no matplotlib dependency."""
    drawing = Drawing(width, height)
    drawing.add(
        String(
            width / 2,
            height - 14,
            title,
            textAnchor="middle",
            fontName="Helvetica-Bold",
            fontSize=10,
            fillColor=colors.HexColor("#111827"),
        )
    )

    chart = VerticalBarChart()
    chart.x = 36
    chart.y = 30
    chart.width = width - 48
    chart.height = height - 56
    chart.data = [[float(v) for v in values]]
    chart.strokeColor = None
    chart.valueAxis.valueMin = 0
    chart.valueAxis.valueMax = max(max(values, default=1), 1) * 1.15
    chart.valueAxis.labels.fontSize = 7
    chart.valueAxis.strokeColor = colors.HexColor("#D1D5DB")
    chart.categoryAxis.categoryNames = labels
    chart.categoryAxis.labels.fontSize = 6.5 if len(labels) > 12 else 7.5
    chart.categoryAxis.labels.angle = 35 if len(labels) > 10 else 0
    chart.categoryAxis.labels.boxAnchor = "ne" if len(labels) > 10 else "n"
    chart.categoryAxis.strokeColor = colors.HexColor("#D1D5DB")
    chart.bars[0].fillColor = colors.HexColor(bar_color)
    chart.bars[0].strokeColor = None
    chart.barSpacing = 1
    drawing.add(chart)
    return drawing


def generate_report(summary: dict, output_path: str | Path) -> Path:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "WrappedTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=22,
        leading=26,
        textColor=colors.HexColor("#111827"),
        spaceAfter=6,
    )
    subtitle_style = ParagraphStyle(
        "WrappedSubtitle",
        parent=styles["BodyText"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#6B7280"),
        spaceAfter=14,
    )
    section_style = ParagraphStyle(
        "Section",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=13,
        leading=16,
        textColor=colors.HexColor("#111827"),
        spaceBefore=12,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "BodySmall",
        parent=styles["BodyText"],
        fontName="Helvetica",
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor("#374151"),
    )

    first_seen = summary.get("listening_window", {}).get("first") or "N/A"
    last_seen = summary.get("listening_window", {}).get("last") or "N/A"
    time_analysis = summary.get("time_analysis") or {}
    monthly_trend = summary.get("monthly_trend") or []
    research_signals = summary.get("research_signals") or []

    story = []
    story.append(Paragraph("YOUR WRAPPED", title_style))
    story.append(Paragraph(f"Listening range: {_safe_xml(first_seen)} to {_safe_xml(last_seen)}", subtitle_style))

    for row in _build_header(summary):
        card = Table(
            [
                [
                    Paragraph(f"<b>{_safe_xml(label)}</b><br/>{_safe_xml(value)}", styles["BodyText"])
                    for label, value in row
                ]
            ],
            colWidths=[3.6 * inch, 3.6 * inch],
        )
        card.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F3F4F6")),
                    ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#D1D5DB")),
                    ("PADDING", (0, 0), (-1, -1), 8),
                ]
            )
        )
        story.append(card)
        story.append(Spacer(1, 6))

    listener_profile = summary.get("listener_profile") or {}
    if listener_profile.get("summary"):
        story.append(Paragraph("SUMMARY", section_style))
        story.append(Paragraph(_safe_xml(listener_profile["summary"]), body_style))

    if research_signals:
        story.append(Paragraph("METRICS, BASELINES &amp; LIMITS", section_style))
        signal_rows = [["Metric", "Value", "Baseline", "Method & limits"]]
        for sig in research_signals:
            value_text = sig.get("display_value") if sig.get("display_value") is not None else _safe_value(sig.get("value"))
            method_scope = " ".join(part for part in (sig.get("method", ""), sig.get("scope", "")) if part)
            signal_rows.append([
                Paragraph(_safe_xml(sig.get("name", "")), body_style),
                Paragraph(_safe_xml(value_text), body_style),
                Paragraph(_safe_xml(sig.get("baseline", "N/A")), body_style),
                Paragraph(_safe_xml(method_scope), body_style),
            ])
        story.append(_make_table(signal_rows, [1.4 * inch, 1.3 * inch, 1.2 * inch, 3.3 * inch]))

    if time_analysis:
        story.append(Paragraph("LISTENING PATTERNS", section_style))
        peak_hour = time_analysis.get("peak_hour") or "N/A"
        peak_hour_count = time_analysis.get("peak_hour_count", 0)
        day_part = time_analysis.get("day_part") or "N/A"
        avg_per_day = time_analysis.get("avg_tracks_per_day", 0)
        avg_per_active = time_analysis.get("avg_tracks_per_active_day", avg_per_day)
        hourly_distribution = time_analysis.get("hourly_distribution") or []
        weekday_distribution = time_analysis.get("day_of_week") or {}

        insight_rows = [
            ["Metric", "Value"],
            ["Peak hour", f"{peak_hour} ({peak_hour_count} plays)"],
            ["Peak day part", day_part],
            ["Avg plays / calendar day", str(avg_per_day)],
            ["Avg plays / active day", str(avg_per_active)],
        ]
        story.append(_make_table(insight_rows, [2.4 * inch, 4.8 * inch]))
        story.append(Spacer(1, 8))

        if hourly_distribution:
            # Show all 24 hours rather than truncating to the first 12 entries.
            hour_labels = [str(entry.get("hour", ""))[:2] for entry in hourly_distribution]
            hour_values = [float(entry.get("count", 0)) for entry in hourly_distribution]
            story.append(_vector_bar_chart("Hourly listening distribution (24-hour clock)", hour_labels, hour_values, bar_color="#3B82F6"))
            story.append(Spacer(1, 8))

        if weekday_distribution:
            day_labels = [day[:3] for day in weekday_distribution.keys()]
            day_values = [float(plays) for plays in weekday_distribution.values()]
            story.append(_vector_bar_chart("Listening by day of week", day_labels, day_values, bar_color="#6366F1"))
            story.append(Spacer(1, 8))

    if monthly_trend:
        story.append(Paragraph("MONTHLY TREND", section_style))
        trend_slice = monthly_trend[-12:]
        trend_labels = [entry.get("month", "") for entry in trend_slice]
        trend_values = [float(entry.get("plays", 0)) for entry in trend_slice]
        story.append(_vector_bar_chart("Monthly plays (last 12 active months)", trend_labels, trend_values, bar_color="#059669"))
        story.append(Spacer(1, 8))

    story.append(Paragraph("TOP ARTISTS", section_style))
    artist_rows = [["Rank", "Artist", "Plays"]]
    for index, artist in enumerate(summary.get("top_artists", [])[:10], start=1):
        artist_rows.append([str(index), _safe_value(artist.get("artist")), str(artist.get("plays", 0))])
    story.append(_make_table(artist_rows, [0.7 * inch, 5.2 * inch, 1.3 * inch]))

    story.append(Paragraph("TOP TRACKS", section_style))
    track_rows = [["Artist", "Track", "Plays"]]
    for track in summary.get("top_tracks", [])[:10]:
        track_rows.append([_safe_value(track.get("artist")), _safe_value(track.get("track")), str(track.get("plays", 0))])
    story.append(_make_table(track_rows, [2.7 * inch, 3.3 * inch, 1.2 * inch]))

    audio_features = summary.get("audio_features") or []
    if audio_features:
        story.append(Paragraph("AUDIO FEATURES (MATCHED TRACKS)", section_style))
        feature_rows = [["Artist", "Track", "Tempo", "Energy", "Dance", "Valence"]]
        for feature in audio_features[:10]:
            feature_rows.append(
                [
                    _safe_value(feature.get("artist")),
                    _safe_value(feature.get("track")),
                    _safe_value(feature.get("tempo")),
                    _safe_value(feature.get("energy")),
                    _safe_value(feature.get("danceability")),
                    _safe_value(feature.get("valence")),
                ]
            )
        story.append(_make_table(feature_rows, [1.8 * inch, 2.2 * inch, 0.8 * inch, 0.8 * inch, 0.8 * inch, 0.8 * inch]))

    story.append(Spacer(1, 12))
    story.append(Paragraph("METHODS &amp; LIMITS", section_style))
    story.append(
        Paragraph(
            "All metrics are descriptive summaries of a single personal listening export. "
            "Late-night share uses the fixed 22:00–05:00 window (7 of 24 hours; uniform baseline 29.2%). "
            "Effective artists uses the Hill number of order 1, exp(H) = 2^(H₂). "
            "Missing audio features are left blank/N/A rather than estimated or coerced to 0.",
            body_style,
        )
    )

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=36,
    )
    doc.build(story)
    return output_path
