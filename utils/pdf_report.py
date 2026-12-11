"""
Final Candidate Performance PDF Report
----------------------------------------
Generates a professional PDF summarizing: candidate info, resume
analysis, ATS score, skill gap, ranking, HR/technical questions,
voice-interview evaluation, recruiter notes, interview schedule and
final recommendation.
"""
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                 TableStyle, HRFlowable)
from reportlab.lib.enums import TA_LEFT, TA_CENTER
from xml.sax.saxutils import escape

NAVY = colors.HexColor("#131A3A")
INDIGO = colors.HexColor("#4C5FD5")
GOLD = colors.HexColor("#E4A93B")
LIGHT_GREY = colors.HexColor("#F3F4F8")
TEXT_GREY = colors.HexColor("#454B63")


def _styles():
    ss = getSampleStyleSheet()
    ss.add(ParagraphStyle(name="TitleBig", fontSize=22, leading=26, textColor=NAVY,
                           fontName="Helvetica-Bold", spaceAfter=4))
    ss.add(ParagraphStyle(name="SubTitle", fontSize=11, leading=14, textColor=TEXT_GREY,
                           fontName="Helvetica"))
    ss.add(ParagraphStyle(name="Section", fontSize=13, leading=16, textColor=INDIGO,
                           fontName="Helvetica-Bold", spaceBefore=16, spaceAfter=6))
    ss.add(ParagraphStyle(name="Body", fontSize=10, leading=15, textColor=TEXT_GREY,
                           fontName="Helvetica", alignment=TA_LEFT))
    ss.add(ParagraphStyle(name="ScoreNum", fontSize=34, leading=38, textColor=INDIGO,
                           fontName="Helvetica-Bold", alignment=TA_CENTER))
    ss.add(ParagraphStyle(name="ScoreLabel", fontSize=9, leading=11, textColor=TEXT_GREY,
                           fontName="Helvetica", alignment=TA_CENTER))
    return ss


def generate_report(filepath: str, data: dict):
    """
    data keys expected:
      candidate_name, email, phone, job_title, ats_score, semantic_score,
      keyword_score, experience_score, verdict, matched_skills,
      missing_skills, rank, total_candidates, summary, hr_questions,
      technical_questions, voice_eval (dict or None), interview_datetime,
      recommendation
    """
    styles = _styles()
    doc = SimpleDocTemplate(filepath, pagesize=A4,
                             topMargin=18 * mm, bottomMargin=16 * mm,
                             leftMargin=18 * mm, rightMargin=18 * mm)
    story = []

    story.append(Paragraph("Candidate Performance Report", styles["TitleBig"]))
    story.append(Paragraph(f"AI Smart Recruitment System &nbsp;|&nbsp; Position: {data.get('job_title', 'N/A')}",
                            styles["SubTitle"]))
    story.append(Spacer(1, 8))
    story.append(HRFlowable(width="100%", thickness=1, color=LIGHT_GREY))
    story.append(Spacer(1, 10))

    # Candidate info + score row
    score_available = data.get("verdict") != "No requirements specified"
    legacy_score = data.get("scoring_version", "legacy") == "legacy"
    score_value = str(data.get("ats_score", 0)) if score_available else "N/A"
    if data.get("rank") is None:
        if legacy_score and score_available:
            rank_summary = "Not ranked — previous scoring version"
        elif not score_available:
            rank_summary = "Not ranked — no job-related requirements specified"
        else:
            rank_summary = "Not ranked"
    else:
        rank_summary = (
            f"Rank #{data['rank']} of {data.get('total_candidates', '—')} candidates"
        )
    info_table = Table([
        [Paragraph(f"<b>{data.get('candidate_name','N/A')}</b>", styles["Body"]),
         Paragraph(score_value, styles["ScoreNum"])],
        [Paragraph(f"{data.get('email','—')}<br/>{data.get('phone','—')}", styles["Body"]),
         Paragraph(
             "LEGACY SCORE / 100" if legacy_score and score_available
             else "ATS SCORE / 100" if score_available else "NO SCORE",
             styles["ScoreLabel"],
         )],
        [Paragraph(f"{rank_summary}<br/>"
                    f"Verdict: <b>{data.get('verdict','—')}</b>", styles["Body"]), ""],
    ], colWidths=[120 * mm, 50 * mm])
    info_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("SPAN", (1, 1), (1, 2)),
        ("BACKGROUND", (1, 0), (1, 2), LIGHT_GREY),
        ("BOX", (1, 0), (1, 2), 0.5, LIGHT_GREY),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(info_table)

    # Sub-score breakdown
    story.append(Paragraph("Resume & ATS Analysis", styles["Section"]))
    sub_score_values = [
        f"{data['semantic_score']}%" if data.get("semantic_score") is not None else "N/A",
        f"{data['keyword_score']}%" if data.get("keyword_score") is not None else "N/A",
        f"{data['experience_score']}%" if data.get("experience_score") is not None else "N/A",
    ] if score_available else ["N/A", "N/A", "N/A"]
    sub_scores = Table([
        ["Qualification Context (Sentence-BERT)", "Keyword / Skill Match", "Experience Match"],
        sub_score_values,
    ], colWidths=[57 * mm, 57 * mm, 56 * mm])
    sub_scores.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("BACKGROUND", (0, 1), (-1, 1), LIGHT_GREY),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.white),
    ]))
    story.append(sub_scores)
    story.append(Spacer(1, 6))
    if legacy_score and score_available:
        scoring_note = (
            "This is a legacy score from an earlier scoring version and has not been "
            "recalculated. It is not comparable to current rankings."
        )
    elif score_available:
        weights = data.get("scoring_weights") or {}
        labels = [
            ("semantic", "qualification context"),
            ("skills", "required-skill overlap"),
            ("experience", "experience fit"),
        ]
        applied_weights = ", ".join(
            f"{label} {weights[key]:g}%" for key, label in labels if key in weights
        )
        scoring_note = (
            f"Applied scoring weights: {applied_weights}. Weights are normalized over "
            "criteria specified for the vacancy. Semantic comparison uses structured "
            "job-related skills and education, not raw resume text. HR makes final decisions."
        )
    else:
        scoring_note = (
            "No score or ranking was produced because this vacancy has no recognized "
            "job-related requirements. HR should review the application directly."
        )
    story.append(Paragraph(scoring_note, styles["Body"]))

    # Skill gap
    story.append(Paragraph("Skill Gap Analysis", styles["Section"]))
    matched = ", ".join(data.get("matched_skills", [])) or "None found"
    missing = ", ".join(data.get("missing_skills", [])) or "None — no gaps identified"
    if data.get("verdict") == "No requirements specified":
        matched = missing = "No job-related requirements specified"
    story.append(Paragraph(f"<b>Matched skills:</b> {matched}", styles["Body"]))
    story.append(Spacer(1, 4))
    story.append(Paragraph(f"<b>Missing / gap skills:</b> {missing}", styles["Body"]))

    # Summary
    story.append(Paragraph("AI Resume Summary", styles["Section"]))
    story.append(Paragraph(data.get("summary", "—"), styles["Body"]))

    # Interview questions
    story.append(Paragraph("AI-Generated HR Questions", styles["Section"]))
    for q in data.get("hr_questions", []):
        story.append(Paragraph(f"• {q}", styles["Body"]))

    story.append(Paragraph("AI-Generated Technical Questions", styles["Section"]))
    for q in data.get("technical_questions", []):
        story.append(Paragraph(f"• {q}", styles["Body"]))

    # Voice interview evaluation
    voice_eval = data.get("voice_eval")
    if voice_eval:
        story.append(Paragraph("Voice Mock Interview Evaluation", styles["Section"]))
        story.append(Paragraph(
            f"Questions answered: {voice_eval.get('answered', 0)} / {voice_eval.get('total', 0)} &nbsp;|&nbsp; "
            f"Avg. relevance score: {voice_eval.get('avg_score', 0)}%", styles["Body"]))

    # Schedule + recommendation
    story.append(Paragraph("Interview Schedule", styles["Section"]))
    story.append(Paragraph(data.get("interview_datetime", "Not yet scheduled"), styles["Body"]))

    story.append(Paragraph("Final Recommendation", styles["Section"]))
    story.append(Paragraph(f"<b>{data.get('recommendation', '—')}</b>", styles["Body"]))

    story.append(Spacer(1, 16))
    story.append(HRFlowable(width="100%", thickness=1, color=LIGHT_GREY))
    story.append(Spacer(1, 6))
    story.append(Paragraph("Generated by AI Smart Recruitment System — BERT & LLM powered.",
                            styles["ScoreLabel"]))

    doc.build(story)
    return filepath


def generate_recruitment_report(filepath: str, job_title: str, applications: list):
    styles = _styles()
    doc = SimpleDocTemplate(filepath, pagesize=A4,
                             topMargin=18 * mm, bottomMargin=16 * mm,
                             leftMargin=18 * mm, rightMargin=18 * mm)
    story = [
        Paragraph("Recruitment Summary Report", styles["TitleBig"]),
        Paragraph(f"Position: {job_title}", styles["SubTitle"]),
        Spacer(1, 10),
    ]

    counts = {}
    for application in applications:
        counts[application.status] = counts.get(application.status, 0) + 1
    status_summary = ", ".join(
        f"{status}: {count}" for status, count in sorted(counts.items())
    ) or "No applications"
    story.append(Paragraph(f"Total applications: {len(applications)}", styles["Body"]))
    story.append(Paragraph(f"Pipeline status: {status_summary}", styles["Body"]))
    story.append(Spacer(1, 12))

    rows = [["Rank", "Candidate", "Email", "ATS Score", "Status", "Interview"]]
    ranked_applications = sorted(
        (
            item for item in applications
            if item.verdict != "No requirements specified"
            and item.scoring_version != "legacy"
        ),
        key=lambda item: item.ats_score,
        reverse=True,
    )
    legacy_applications = [
        item for item in applications if item.scoring_version == "legacy"
    ]
    unranked_applications = [
        item for item in applications if item.verdict == "No requirements specified"
    ]
    rank_by_id = {application.id: rank for rank, application in enumerate(ranked_applications, start=1)}
    if legacy_applications:
        story.append(Paragraph(
            "Legacy scores are shown for reference and excluded from current rankings.",
            styles["Body"],
        ))
        story.append(Spacer(1, 6))
    for application in ranked_applications + legacy_applications + unranked_applications:
        is_current_score = (
            application.verdict != "No requirements specified"
            and application.scoring_version != "legacy"
        )
        score_label = (
            f"{application.ats_score:.1f}" if is_current_score
            else f"Legacy: {application.ats_score:.1f}" if application.scoring_version == "legacy"
            else "N/A"
        )
        rows.append([
            str(rank_by_id.get(application.id, "N/A")),
            Paragraph(escape(application.candidate.name or "Candidate"), styles["Body"]),
            Paragraph(escape(application.candidate.email or "—"), styles["Body"]),
            score_label,
            Paragraph(escape(application.status or "Submitted"), styles["Body"]),
            Paragraph(escape(application.interview_datetime or "Not scheduled"), styles["Body"]),
        ])

    table = Table(rows, repeatRows=1, colWidths=[12 * mm, 34 * mm, 43 * mm, 20 * mm, 27 * mm, 34 * mm])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT_GREY]),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D7D9E2")),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(table)
    doc.build(story)
    return filepath
