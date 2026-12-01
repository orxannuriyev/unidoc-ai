"""Document parsing: page/section fidelity, tables, languages, formats, robustness."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pymupdf
import pytest

from nexus.documents.parser import (
    DocumentParseError,
    extract_document,
    guess_doc_type,
    parse_document,
)
from nexus.documents.textnorm import detect_lang, fold

FIX = Path(__file__).parent / "fixtures" / "docs"


def _blocks(name: str):
    return extract_document(FIX / name, "src-test").blocks


# ---------------------------------------------------------------- PDF
def test_pdf_headings_pages_and_levels():
    doc = extract_document(FIX / "centrifugal_pump_P200_manual.pdf", "s1")
    assert doc.n_pages == 4
    assert doc.doc_type == "manual"
    assert doc.lang == "en"
    heads = [(b.text, b.page, b.level) for b in doc.blocks if b.kind == "heading"]
    texts = [h[0] for h in heads]
    assert "2 Technical Specifications" in texts
    assert "3.1 Bearing Temperature Monitoring" in texts
    by_text = {t: (p, lvl) for t, p, lvl in heads}
    assert by_text["2 Technical Specifications"][0] == 2
    assert by_text["4 Troubleshooting"][0] == 4
    # sub-section is deeper than its parent; title is the top level
    assert by_text["3.1 Bearing Temperature Monitoring"][1] > by_text["3 Lubrication and Bearings"][1]
    assert min(lvl for _, _, lvl in heads) == by_text["P200 Centrifugal Pump - Operating and Maintenance Manual"][1]


def test_pdf_tables_rendered_as_markdown_and_not_duplicated():
    doc = extract_document(FIX / "centrifugal_pump_P200_manual.pdf", "s1")
    tables = [b for b in doc.blocks if b.kind == "table"]
    assert {t.page for t in tables} == {2, 4}
    spec = next(t for t in tables if t.page == 2)
    assert spec.text.startswith("| Parameter | Value | Unit |")
    assert "| Maximum bearing temperature | 85 | °C |" in spec.text
    assert spec.rows and spec.rows[0] == ["Parameter", "Value", "Unit"]
    # table cell text must not also appear as a loose paragraph
    paras = " ".join(b.text for b in doc.blocks if b.kind == "paragraph")
    assert "Vibration trip limit" not in paras


def test_pdf_running_header_and_page_numbers_removed():
    doc = extract_document(FIX / "centrifugal_pump_P200_manual.pdf", "s1")
    all_text = "\n".join(b.text for b in doc.blocks)
    assert "Rev. 3" not in all_text
    assert "Page 2 of 4" not in all_text


def test_pdf_azerbaijani_text_and_hyphens_repaired():
    doc = extract_document(FIX / "kompressor_CMP07_insident_hesabati.pdf", "s2")
    assert doc.lang == "az"
    assert doc.doc_type == "incident_report"
    txt = "\n".join(b.text for b in doc.blocks)
    assert "ә" not in txt  # Cyrillic schwa from the PDF ToUnicode map is repaired to Latin ə
    assert "kök səbəbi" in txt
    assert "CMP-07" in txt  # hyphen (soft hyphen in the text layer) preserved
    table = next(b for b in doc.blocks if b.kind == "table")
    assert table.page == 2 and "06:10" in table.text


def test_pdf_metadata_title_used():
    doc = extract_document(FIX / "screw_compressor_C75_manual.pdf", "s3")
    assert doc.title == "C75 Rotary Screw Compressor - Service Manual"


def test_pdf_image_only_page_warns(tmp_path: Path):
    p = tmp_path / "scan.pdf"
    d = pymupdf.open()
    page = d.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 20), False)
    pix.clear_with(200)
    page.insert_image(pymupdf.Rect(50, 50, 300, 300), pixmap=pix)
    d.save(p)
    d.close()
    doc = extract_document(p, "scan")
    assert doc.blocks == []
    assert any("OCR" in w for w in doc.warnings)
    assert parse_document(p, "scan") == []


def test_pdf_generated_with_base_font(tmp_path: Path):
    """Independent of the fixtures: bold heading + body text + page break."""
    p = tmp_path / "t.pdf"
    d = pymupdf.open()
    pg = d.new_page()
    pg.insert_text((72, 80), "Safety Instructions", fontname="hebo", fontsize=18)
    pg.insert_text((72, 120), "Wear gloves when handling hot surfaces.", fontname="helv", fontsize=10)
    pg2 = d.new_page()
    pg2.insert_text((72, 80), "Cleaning", fontname="hebo", fontsize=18)
    pg2.insert_text((72, 120), "Clean the filter weekly with compressed air.", fontname="helv", fontsize=10)
    d.save(p)
    chunks = parse_document(p, "gen")
    assert [c.page for c in chunks] == [1, 2]
    assert chunks[0].section.endswith("Safety Instructions")
    assert chunks[1].section.endswith("Cleaning")
    assert "Clean the filter weekly" in chunks[1].text


def test_corrupt_pdf_raises(tmp_path: Path):
    p = tmp_path / "bad.pdf"
    p.write_bytes(b"%PDF-1.4 this is not really a pdf")
    with pytest.raises(DocumentParseError):
        extract_document(p, "bad")


# ---------------------------------------------------------------- DOCX
def test_docx_styles_headings_lists_tables():
    doc = extract_document(FIX / "maintenance_notes_PMP204.docx", "s4")
    assert doc.title == "Maintenance Notes - PMP-204 Cooling Water Pump"
    assert doc.doc_type == "maintenance_note"
    assert doc.n_pages is None
    kinds = [b.kind for b in doc.blocks]
    assert kinds.count("table") == 1 and "list" in kinds
    title = doc.blocks[0]
    assert title.kind == "heading" and title.level == 0
    h1 = [b for b in doc.blocks if b.kind == "heading" and b.level == 1]
    assert any("WO-1182" in b.text for b in h1)
    table = next(b for b in doc.blocks if b.kind == "table")
    assert "| 2024-04-02 | WO-1201 | Install seal kit SK-200 | 3.0 | 310 |" in table.text


def test_docx_refuses_dtd(tmp_path: Path):
    p = tmp_path / "evil.docx"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("word/document.xml", '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>')
    with pytest.raises(DocumentParseError):
        extract_document(p, "evil")


def test_docx_not_a_zip(tmp_path: Path):
    p = tmp_path / "x.docx"
    p.write_text("hello")
    with pytest.raises(DocumentParseError):
        extract_document(p, "x")


# ---------------------------------------------------------------- MD / TXT
def test_markdown_heading_hierarchy_and_table():
    doc = extract_document(FIX / "sop_lockout_tagout.md", "s5")
    assert doc.doc_type == "sop"
    heads = [(b.text, b.level) for b in doc.blocks if b.kind == "heading"]
    assert ("4.2 Release of stored energy and verification", 3) in heads
    table = next(b for b in doc.blocks if b.kind == "table")
    assert table.rows and table.rows[0] == ["Energy source", "Isolation device", "Verification"]
    assert len(table.rows) == 5


def test_txt_form_feed_pages_and_caps_headings():
    doc = extract_document(FIX / "novbe_jurnali_L2_mart.txt", "s6")
    assert doc.doc_type == "shift_log"
    assert doc.lang == "az"
    assert doc.n_pages == 2
    heads = [(b.text, b.page) for b in doc.blocks if b.kind == "heading"]
    assert ("13.03.2024 GÜNDÜZ NÖVBƏSİ", 2) in heads
    assert doc.blocks[0].level == 0  # first line = document title


def test_txt_numbered_list_not_heading(tmp_path: Path):
    p = tmp_path / "steps.txt"
    p.write_text("PROCEDURE\n\n1. Close the valve\n2. Open the drain\n3. Wait five minutes\n", encoding="utf-8")
    blocks = extract_document(p, "x").blocks
    assert [b.kind for b in blocks] == ["heading", "list"]


def test_unsupported_extension(tmp_path: Path):
    p = tmp_path / "a.xyz"
    p.write_text("x")
    with pytest.raises(DocumentParseError):
        extract_document(p, "a")


# ---------------------------------------------------------------- heuristics
@pytest.mark.parametrize("text,expected", [
    ("The pump must be stopped and the bearing temperature checked.", "en"),
    ("Nasosun podşipnik temperaturu yoxlanılmalı və qeydə alınmalıdır.", "az"),
    ("Kompressor dayandı və yağ soyuducusu təmizləndi. The root cause was a fouled oil cooler and the belt.", "mixed"),
    ("PMP-204 7.4 mm/s", "en"),
])
def test_detect_lang(text: str, expected: str):
    assert detect_lang(text) == expected


@pytest.mark.parametrize("title,fname,body,expected", [
    ("Incident report: fire in boiler room", "ir.pdf", "root cause analysis", "incident_report"),
    ("Növbə jurnalı", "log.txt", "gecə növbəsi", "shift_log"),
    ("Standard Operating Procedure for cleaning", "sop.md", "step 1", "sop"),
    ("Weekly newsletter", "news.md", "company picnic", "other"),
])
def test_guess_doc_type(title: str, fname: str, body: str, expected: str):
    assert guess_doc_type(title=title, filename=fname, text=body) == expected


def test_fold_is_length_preserving():
    s = "İnsident Hesabatı: MÜHƏRRİK ŞƏRTİ ÇƏKİ ĞĞ ı"
    assert len(fold(s)) == len(s)
    assert fold("Mühərrik") == "muherrik"
