"""ATS-friendly Word (.docx) renderer for resumes and cover letters."""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from cv_tailor.formatting import (
    SECTION_LABELS,
    display_url,
    format_date_range,
    format_iso_date,
    format_ym,
)
from cv_tailor.schema import CoverLetter, TailoredCV

NAVY = RGBColor(0x1B, 0x36, 0x5D)
SLATE_DARK = RGBColor(0x10, 0x2A, 0x43)
BODY_TEXT = RGBColor(0x1F, 0x29, 0x33)
MUTED = RGBColor(0x48, 0x65, 0x81)
FONT_NAME = "Liberation Sans"


def _set_paragraph_bottom_border(paragraph, *, color: str = "BCCCDC", size: str = "6") -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), size)
    bottom.set(qn("w:space"), "2")
    bottom.set(qn("w:color"), color)
    p_bdr.append(bottom)
    p_pr.append(p_bdr)


def _configure_document(
    doc: Document,
    *,
    margin_v: float = 0.48,
    margin_h: float = 0.55,
    base_size_pt: float = 9.2,
) -> float:
    """Configure US Letter margins and base Normal style; return usable content width in inches."""
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11.0)
    section.top_margin = Inches(margin_v)
    section.bottom_margin = Inches(margin_v)
    section.left_margin = Inches(margin_h)
    section.right_margin = Inches(margin_h)

    normal = doc.styles["Normal"]
    normal.font.name = FONT_NAME
    normal.font.size = Pt(base_size_pt)
    normal.font.color.rgb = BODY_TEXT
    return 8.5 - (2 * margin_h)


def _add_header_block(doc: Document, cv: TailoredCV) -> None:
    p_name = doc.add_paragraph()
    p_name.paragraph_format.space_before = Pt(0)
    p_name.paragraph_format.space_after = Pt(1.5)
    run_name = p_name.add_run(cv.contact.full_name)
    run_name.bold = True
    run_name.font.name = FONT_NAME
    run_name.font.size = Pt(17)
    run_name.font.color.rgb = NAVY

    p_head = doc.add_paragraph()
    p_head.paragraph_format.space_before = Pt(0)
    p_head.paragraph_format.space_after = Pt(2.5)
    run_head = p_head.add_run(cv.headline)
    run_head.bold = True
    run_head.font.name = FONT_NAME
    run_head.font.size = Pt(9.8)
    run_head.font.color.rgb = RGBColor(0x33, 0x4E, 0x68)

    primary_contact = [cv.contact.location, cv.contact.email, cv.contact.phone]
    link_parts = [display_url(url) for _label, url in cv.contact.links.as_ordered_pairs()]

    p_contact = doc.add_paragraph()
    p_contact.paragraph_format.space_before = Pt(0)
    p_contact.paragraph_format.space_after = Pt(1 if link_parts else 6)
    run_c = p_contact.add_run("  |  ".join(primary_contact))
    run_c.font.name = FONT_NAME
    run_c.font.size = Pt(8.4)
    run_c.font.color.rgb = MUTED

    if link_parts:
        p_links = doc.add_paragraph()
        p_links.paragraph_format.space_before = Pt(0)
        p_links.paragraph_format.space_after = Pt(6)
        run_l = p_links.add_run("  |  ".join(link_parts))
        run_l.font.name = FONT_NAME
        run_l.font.size = Pt(8.4)
        run_l.font.color.rgb = NAVY
        _set_paragraph_bottom_border(p_links, color="1B365D", size="10")
    else:
        _set_paragraph_bottom_border(p_contact, color="1B365D", size="10")


def _add_section_heading(doc: Document, title: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    run = p.add_run(title.upper())
    run.bold = True
    run.font.name = FONT_NAME
    run.font.size = Pt(9.5)
    run.font.color.rgb = NAVY
    _set_paragraph_bottom_border(p, color="BCCCDC", size="4")


def _add_right_tab_row(
    doc: Document,
    content_width_in: float,
    *,
    left_bold: str,
    left_regular: str = "",
    right_text: str,
    italic_left: bool = False,
    font_size_pt: float = 9.2,
    space_before_pt: float = 3.5,
    space_after_pt: float = 0.5,
    left_color: RGBColor = SLATE_DARK,
) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(space_before_pt)
    p.paragraph_format.space_after = Pt(space_after_pt)
    p.paragraph_format.keep_with_next = True
    p.paragraph_format.tab_stops.add_tab_stop(Inches(content_width_in), WD_TAB_ALIGNMENT.RIGHT)

    if left_bold:
        r_bold = p.add_run(left_bold)
        r_bold.bold = not italic_left
        r_bold.italic = italic_left
        r_bold.font.name = FONT_NAME
        r_bold.font.size = Pt(font_size_pt)
        r_bold.font.color.rgb = left_color

    if left_regular:
        r_reg = p.add_run(left_regular)
        r_reg.font.name = FONT_NAME
        r_reg.font.size = Pt(font_size_pt)
        r_reg.font.color.rgb = RGBColor(0x33, 0x4E, 0x68)

    r_tab = p.add_run(f"\t{right_text}")
    r_tab.font.name = FONT_NAME
    r_tab.font.size = Pt(8.5)
    r_tab.font.color.rgb = MUTED


def _add_bullet(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Inches(0.22)
    p.paragraph_format.first_line_indent = Inches(-0.14)
    p.paragraph_format.space_before = Pt(0.5)
    p.paragraph_format.space_after = Pt(1.5)
    p.paragraph_format.line_spacing = 1.12
    r_mark = p.add_run("•  ")
    r_mark.font.name = FONT_NAME
    r_mark.font.size = Pt(8.8)
    r_mark.font.color.rgb = NAVY

    r_txt = p.add_run(text)
    r_txt.font.name = FONT_NAME
    r_txt.font.size = Pt(8.9)
    r_txt.font.color.rgb = BODY_TEXT


def render_resume_docx(cv: TailoredCV, output_docx: Path) -> Path:
    """Generate an ATS-safe, table-free .docx resume from TailoredCV."""
    output_docx.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    width_in = _configure_document(doc, margin_v=0.45, margin_h=0.52, base_size_pt=9.0)
    lang = cv.meta.language
    labels = SECTION_LABELS[lang]

    _add_header_block(doc, cv)

    # Summary
    _add_section_heading(doc, labels["summary"])
    p_sum = doc.add_paragraph()
    p_sum.paragraph_format.space_before = Pt(0)
    p_sum.paragraph_format.space_after = Pt(2)
    p_sum.paragraph_format.line_spacing = 1.14
    r_sum = p_sum.add_run(cv.summary)
    r_sum.font.name = FONT_NAME
    r_sum.font.size = Pt(9.0)
    r_sum.font.color.rgb = RGBColor(0x24, 0x3B, 0x53)

    def _render_skills_section() -> None:
        _add_section_heading(doc, labels["skills"])
        for group in cv.skills:
            p_sk = doc.add_paragraph()
            p_sk.paragraph_format.space_before = Pt(0.5)
            p_sk.paragraph_format.space_after = Pt(1.5)
            p_sk.paragraph_format.line_spacing = 1.12
            r_cat = p_sk.add_run(f"{group.category}: ")
            r_cat.bold = True
            r_cat.font.name = FONT_NAME
            r_cat.font.size = Pt(8.8)
            r_cat.font.color.rgb = SLATE_DARK
            r_items = p_sk.add_run(", ".join(group.items))
            r_items.font.name = FONT_NAME
            r_items.font.size = Pt(8.8)
            r_items.font.color.rgb = BODY_TEXT

    def _render_experience_section() -> None:
        _add_section_heading(doc, labels["experience"])
        for idx, exp in enumerate(cv.experience):
            _add_right_tab_row(
                doc,
                width_in,
                left_bold=exp.title,
                left_regular=f" — {exp.company}",
                right_text=format_date_range(exp.start_date, exp.end_date, lang),
                space_before_pt=1.0 if idx == 0 else 4.5,
                space_after_pt=0.5,
            )
            _add_right_tab_row(
                doc,
                width_in,
                left_bold=exp.project or "",
                right_text=exp.location,
                italic_left=True,
                font_size_pt=8.5,
                space_before_pt=0.0,
                space_after_pt=1.5,
                left_color=MUTED,
            )
            for bullet in exp.bullets:
                _add_bullet(doc, bullet.text)

    if cv.section_order == "experience_first":
        _render_experience_section()
        _render_skills_section()
    else:
        _render_skills_section()
        _render_experience_section()

    # Selected Projects (optional)
    if cv.projects:
        _add_section_heading(doc, labels["projects"])
        for idx, proj in enumerate(cv.projects):
            _add_right_tab_row(
                doc,
                width_in,
                left_bold=proj.name,
                left_regular=f" — {proj.role}",
                right_text=format_date_range(proj.start_date, proj.end_date, lang),
                space_before_pt=1.0 if idx == 0 else 4.0,
                space_after_pt=1.5,
            )
            for bullet in proj.bullets:
                _add_bullet(doc, bullet.text)

    # Education
    _add_section_heading(doc, labels["education"])
    for idx, edu in enumerate(cv.education):
        _add_right_tab_row(
            doc,
            width_in,
            left_bold=edu.degree,
            right_text=format_date_range(edu.start_date, edu.end_date, lang),
            space_before_pt=1.0 if idx == 0 else 3.5,
            space_after_pt=0.5,
        )
        sub_left = f"{edu.institution} · {edu.status}" if edu.status else edu.institution
        _add_right_tab_row(
            doc,
            width_in,
            left_bold="",
            left_regular=sub_left,
            right_text=edu.location,
            font_size_pt=8.5,
            space_before_pt=0.0,
            space_after_pt=1.5,
            left_color=MUTED,
        )

    # Certifications
    if cv.certifications:
        _add_section_heading(doc, labels["certifications"])
        for cert in cv.certifications:
            _add_right_tab_row(
                doc,
                width_in,
                left_bold=cert.name,
                left_regular=f" — {cert.issuer}",
                right_text=format_ym(cert.date, lang),
                font_size_pt=8.8,
                space_before_pt=0.5,
                space_after_pt=1.2,
            )

    # Languages
    if cv.languages:
        _add_section_heading(doc, labels["languages"])
        p_lang = doc.add_paragraph()
        p_lang.paragraph_format.space_before = Pt(0.5)
        p_lang.paragraph_format.space_after = Pt(0)
        for idx, item in enumerate(cv.languages):
            if idx > 0:
                r_sep = p_lang.add_run("   |   ")
                r_sep.font.name = FONT_NAME
                r_sep.font.size = Pt(8.8)
                r_sep.font.color.rgb = MUTED
            r_n = p_lang.add_run(f"{item.name}: ")
            r_n.bold = True
            r_n.font.name = FONT_NAME
            r_n.font.size = Pt(8.8)
            r_n.font.color.rgb = SLATE_DARK
            r_l = p_lang.add_run(item.level)
            r_l.font.name = FONT_NAME
            r_l.font.size = Pt(8.8)
            r_l.font.color.rgb = BODY_TEXT

    doc.save(str(output_docx))
    return output_docx


def render_cover_letter_docx(cv: TailoredCV, letter: CoverLetter, output_docx: Path) -> Path:
    """Generate a cohesive, ATS-safe .docx cover letter matching the resume header."""
    output_docx.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    _configure_document(doc, margin_v=0.65, margin_h=0.75, base_size_pt=10.0)
    lang = letter.meta.language

    _add_header_block(doc, cv)

    p_date = doc.add_paragraph()
    p_date.paragraph_format.space_before = Pt(8)
    p_date.paragraph_format.space_after = Pt(10)
    r_date = p_date.add_run(format_iso_date(letter.meta.date, lang))
    r_date.font.name = FONT_NAME
    r_date.font.size = Pt(9.8)
    r_date.font.color.rgb = MUTED

    p_rec = doc.add_paragraph()
    p_rec.paragraph_format.space_before = Pt(0)
    p_rec.paragraph_format.space_after = Pt(12)
    p_rec.paragraph_format.line_spacing = 1.25
    r_r1 = p_rec.add_run(f"{letter.recipient}\n")
    r_r1.bold = True
    r_r1.font.name = FONT_NAME
    r_r1.font.size = Pt(9.8)
    r_r1.font.color.rgb = SLATE_DARK
    r_r2 = p_rec.add_run(f"{letter.meta.company}\n{letter.meta.role_title}")
    r_r2.font.name = FONT_NAME
    r_r2.font.size = Pt(9.8)
    r_r2.font.color.rgb = RGBColor(0x33, 0x4E, 0x68)

    p_sal = doc.add_paragraph()
    p_sal.paragraph_format.space_before = Pt(0)
    p_sal.paragraph_format.space_after = Pt(10)
    r_sal = p_sal.add_run(letter.salutation)
    r_sal.bold = True
    r_sal.font.name = FONT_NAME
    r_sal.font.size = Pt(10.0)
    r_sal.font.color.rgb = SLATE_DARK

    for text in [letter.opening, *letter.body_paragraphs, letter.closing]:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(10)
        p.paragraph_format.line_spacing = 1.35
        run = p.add_run(text)
        run.font.name = FONT_NAME
        run.font.size = Pt(10.0)
        run.font.color.rgb = BODY_TEXT

    p_sign = doc.add_paragraph()
    p_sign.paragraph_format.space_before = Pt(10)
    p_sign.paragraph_format.space_after = Pt(6)
    r_so = p_sign.add_run(letter.sign_off)
    r_so.font.name = FONT_NAME
    r_so.font.size = Pt(10.0)
    r_so.font.color.rgb = BODY_TEXT

    p_sig_name = doc.add_paragraph()
    p_sig_name.paragraph_format.space_before = Pt(4)
    p_sig_name.paragraph_format.space_after = Pt(0)
    r_sn = p_sig_name.add_run(cv.contact.full_name)
    r_sn.bold = True
    r_sn.font.name = FONT_NAME
    r_sn.font.size = Pt(10.5)
    r_sn.font.color.rgb = NAVY

    doc.save(str(output_docx))
    return output_docx
