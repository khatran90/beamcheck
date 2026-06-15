"""
beamcheck_core.py
-----------------
Core logic for comparing a commented beam-schedule PDF (with Foxit/red
annotations) against an updated beam-schedule PDF, and stamping a combined
markup (diff + your comments) back onto the updated file.

All logic here is server-side (pypdf + pdfplumber) — it does NOT run in a
browser. Streamlit drives it from streamlit_app.py.

Design notes / assumptions (tuned to the TW-Asia beam schedule layout):
  * Each sheet has TWO side-by-side schedule tables. They are split at an
    x "gutter" auto-detected per file (fallback SPLIT_DEFAULT).
  * A beam row is any row whose leftmost token matches BEAM_MARK_RE.
  * "size" is the WxD token; "bars" are NHM tokens; we diff on size + bars.
  * Foxit markups live in the page /Annots as /FreeText (typed text) and
    /Square (red boxes). We read their text + position to attach each
    comment to the nearest beam row by vertical position within its column.

If you move to a different drawing template, the main things to re-tune are
BEAM_MARK_RE, SPLIT_DEFAULT, and the band logic in _row_to_fields().
"""

from __future__ import annotations
import re
import io
from dataclasses import dataclass, field
from typing import Optional

import pdfplumber
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    DictionaryObject, NameObject, NumberObject, FloatObject,
    TextStringObject, ArrayObject,
)

# --------------------------------------------------------------------------
# Tunables
# --------------------------------------------------------------------------
BEAM_MARK_RE = re.compile(r'(L1-B\d+[A-Za-z]?(-\d+)?|L1-TRB\d+(-\d+)?|SB\d+)')
SIZE_RE = re.compile(r'\d{2,4}x\d{2,4}')
BAR_RE = re.compile(r'\d+H\d+(\+\d+H\d+)*')
LINK_RE = re.compile(r'(\dH\d+-\d+|H\d+-\d+)')
SPLIT_DEFAULT = 1010.0          # x gutter between the two tables
ROW_TOL = 8                     # vertical tolerance (pt) when clustering rows
PAGE_HEIGHT_FALLBACK = 1684.0

# status -> RGB (0..1). Mirrors the colour key used in the markup.
STATUS_COLOR = {
    "verify":  (0.86, 0.10, 0.10),   # red  – needs checking / can't confirm
    "comment": (0.86, 0.10, 0.10),   # red  – one of your comments
    "partial": (0.90, 0.45, 0.00),   # orange – partially actioned
    "done":    (0.00, 0.55, 0.10),   # green – carried through
    "added":   (0.10, 0.35, 0.85),   # blue – new beam
    "deleted": (0.50, 0.50, 0.50),   # grey – removed beam
    "changed": (0.55, 0.35, 0.75),   # purple – size changed
}
STATUS_GLYPH = {
    "verify": "!", "comment": "!", "partial": "~", "done": "OK",
    "added": "+", "deleted": "-", "changed": "△",
}


# --------------------------------------------------------------------------
# Data structures
# --------------------------------------------------------------------------
@dataclass
class BeamRow:
    mark: str
    col: str            # 'L' or 'R'
    top: float          # y from page top
    size: str = ""
    bars: list = field(default_factory=list)
    links: list = field(default_factory=list)
    raw: list = field(default_factory=list)


@dataclass
class Annotation:
    subtype: str
    x0: float
    y0: float
    x1: float
    y1: float
    text: str = ""
    color: Optional[tuple] = None


# --------------------------------------------------------------------------
# Geometry helpers
# --------------------------------------------------------------------------
def detect_split(words, page_width: float) -> float:
    """Find the empty x-gutter between the two side-by-side tables."""
    if not words:
        return SPLIT_DEFAULT
    xs = sorted(w["x0"] for w in words)
    # look for the widest empty band in the middle third of the page
    lo, hi = page_width * 0.35, page_width * 0.65
    candidates = [x for x in xs if lo <= x <= hi]
    if not candidates:
        return SPLIT_DEFAULT
    # largest gap between consecutive tokens inside the middle band
    best_gap, best_mid = 0, SPLIT_DEFAULT
    prev = lo
    for x in candidates + [hi]:
        if x - prev > best_gap:
            best_gap, best_mid = x - prev, (x + prev) / 2
        prev = x
    return best_mid if best_gap > 40 else SPLIT_DEFAULT


def _cluster_rows(words, tol=ROW_TOL):
    """Group words into rows by their 'top' coordinate."""
    words = sorted(words, key=lambda w: w["top"])
    groups = {}
    for w in words:
        for k in list(groups):
            if abs(k - w["top"]) < tol:
                groups[k].append(w)
                break
        else:
            groups[w["top"]] = [w]
    return groups


# --------------------------------------------------------------------------
# Schedule extraction
# --------------------------------------------------------------------------
def extract_schedule(pdf_bytes: bytes) -> dict[str, BeamRow]:
    """Return {beam_mark: BeamRow} for the first page of a schedule PDF."""
    rows: dict[str, BeamRow] = {}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        pg = pdf.pages[0]
        W = pg.width
        words = pg.extract_words(use_text_flow=False)
        split = detect_split(words, W)
        for lo, hi, col in [(0, split, "L"), (split, W, "R")]:
            tw = [w for w in words if lo <= w["x0"] < hi]
            for top, g in _cluster_rows(tw).items():
                g.sort(key=lambda w: w["x0"])
                mark = next((w["text"] for w in g
                             if BEAM_MARK_RE.fullmatch(w["text"])), None)
                if not mark:
                    continue
                size = next((w["text"] for w in g
                             if SIZE_RE.match(w["text"])), "")
                bars = [w["text"] for w in g if BAR_RE.fullmatch(w["text"])]
                links = [w["text"] for w in g if LINK_RE.match(w["text"])]
                # keep first occurrence (avoid the bleed row capturing twice)
                if mark not in rows:
                    rows[mark] = BeamRow(mark, col, round(top, 1),
                                         size, bars, links,
                                         [w["text"] for w in g])
    return rows


# --------------------------------------------------------------------------
# Annotation extraction (your Foxit red markups)
# --------------------------------------------------------------------------
def extract_annotations(pdf_bytes: bytes) -> list[Annotation]:
    out: list[Annotation] = []
    reader = PdfReader(io.BytesIO(pdf_bytes))
    page = reader.pages[0]
    if "/Annots" not in page:
        return out
    for a in page["/Annots"]:
        o = a.get_object()
        rect = o.get("/Rect")
        if not rect:
            continue
        x0, y0, x1, y1 = [float(v) for v in rect]
        txt = o.get("/Contents")
        txt = str(txt).strip() if txt else ""
        c = o.get("/C")
        color = tuple(float(v) for v in c) if c else None
        out.append(Annotation(str(o.get("/Subtype")), x0, y0, x1, y1, txt, color))
    return out


def page_height(pdf_bytes: bytes) -> float:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    box = reader.pages[0].mediabox
    return float(box.height)


def is_instruction(text: str) -> bool:
    """Heuristic: a real typed comment vs an overwritten cell value."""
    if not text:
        return False
    if re.fullmatch(r'[0-9Hx+ ./A-Z"!-]{0,14}', text):
        return False
    return len(text.split()) >= 2


def map_comments_to_beams(commented_pdf: bytes,
                          updated_rows: dict[str, BeamRow]) -> list[dict]:
    """
    Attach each instruction-type annotation in the commented PDF to the
    nearest beam (by column + vertical position) in the *commented* file,
    then resolve that mark in the updated file if it still exists.
    """
    anns = extract_annotations(commented_pdf)
    H = page_height(commented_pdf)
    base_rows = extract_schedule(commented_pdf)

    # build per-column sorted list of (top_from_top, mark)
    cols = {"L": [], "R": []}
    for r in base_rows.values():
        cols[r.col].append((r.top, r.mark))
    for c in cols:
        cols[c].sort()

    # rough split for annotation x (annot uses bottom-left origin; convert)
    results = []
    with pdfplumber.open(io.BytesIO(commented_pdf)) as pdf:
        W = pdf.pages[0].width
    split = SPLIT_DEFAULT if W is None else W / 2

    for ann in anns:
        if ann.subtype != "/FreeText" or not is_instruction(ann.text):
            continue
        ann_top = H - ann.y1          # convert to from-top
        col = "L" if ann.x0 < split else "R"
        candidates = cols[col]
        if not candidates:
            continue
        # nearest beam row by vertical distance
        mark = min(candidates, key=lambda tm: abs(tm[0] - ann_top))[1]
        results.append({
            "mark": mark,
            "text": ann.text,
            "still_exists": mark in updated_rows,
        })
    return results


# --------------------------------------------------------------------------
# Diff
# --------------------------------------------------------------------------
def diff_schedules(base: dict[str, BeamRow],
                   updated: dict[str, BeamRow]) -> dict:
    base_marks, upd_marks = set(base), set(updated)
    added = sorted(upd_marks - base_marks)
    deleted = sorted(base_marks - upd_marks)
    changed = []
    for m in sorted(base_marks & upd_marks):
        b, u = base[m], updated[m]
        diffs = {}
        if b.size != u.size:
            diffs["size"] = (b.size, u.size)
        if b.bars != u.bars:
            diffs["bars"] = (" ".join(b.bars), " ".join(u.bars))
        if diffs:
            changed.append({"mark": m, "diffs": diffs})
    return {"added": added, "deleted": deleted, "changed": changed}


# --------------------------------------------------------------------------
# Markup stamping
# --------------------------------------------------------------------------
def _freetext(x, top, w, h, text, status, H):
    r, g, b = STATUS_COLOR[status]
    y = H - top - h
    return DictionaryObject({
        NameObject("/Type"): NameObject("/Annot"),
        NameObject("/Subtype"): NameObject("/FreeText"),
        NameObject("/Rect"): ArrayObject([FloatObject(x), FloatObject(y),
                                          FloatObject(x + w), FloatObject(y + h)]),
        NameObject("/Contents"): TextStringObject(text),
        NameObject("/DA"): TextStringObject(f"/Helv 8 Tf {r:.2f} {g:.2f} {b:.2f} rg"),
        NameObject("/C"): ArrayObject([FloatObject(1), FloatObject(1), FloatObject(0.86)]),
        NameObject("/BS"): DictionaryObject({NameObject("/W"): NumberObject(1),
                                             NameObject("/S"): NameObject("/S")}),
    })


def _square(x, top, w, h, status, H):
    r, g, b = STATUS_COLOR[status]
    y = H - top - h
    return DictionaryObject({
        NameObject("/Type"): NameObject("/Annot"),
        NameObject("/Subtype"): NameObject("/Square"),
        NameObject("/Rect"): ArrayObject([FloatObject(x), FloatObject(y),
                                          FloatObject(x + w), FloatObject(y + h)]),
        NameObject("/C"): ArrayObject([FloatObject(r), FloatObject(g), FloatObject(b)]),
        NameObject("/BS"): DictionaryObject({NameObject("/W"): NumberObject(2),
                                             NameObject("/S"): NameObject("/S")}),
    })


def build_markup(updated_pdf: bytes,
                 updated_rows: dict[str, BeamRow],
                 diff: dict,
                 comments: list[dict]) -> bytes:
    """Stamp diff + comments onto the updated PDF; return new PDF bytes."""
    H = page_height(updated_pdf)
    cmap = {}
    for c in comments:
        cmap.setdefault(c["mark"], []).append(c["text"])

    annots = []
    added = set(diff["added"])
    changed = {d["mark"]: d["diffs"] for d in diff["changed"]}

    for mark, row in updated_rows.items():
        top, col = row.top, row.col
        cx = 905 if col == "L" else 1885
        bx = 100 if col == "L" else 1070
        parts, status = [], None

        if mark in added:
            status = "added"
            parts.append("ADDED (not in commented sheet)")
        elif mark in changed:
            status = "changed"
            if "size" in changed[mark]:
                a, b = changed[mark]["size"]
                parts.append(f"size {a}->{b}")
            if "bars" in changed[mark]:
                parts.append("bars changed")

        if mark in cmap:
            status = "comment"
            parts.append("YOUR CMT: " + " / ".join(cmap[mark]))

        if not parts:
            continue

        g = STATUS_GLYPH[status]
        annots.append(_square(bx - 4, top - 3, 78, 20, status, H))
        txt = f"{g} [{mark}] " + " | ".join(parts)
        h = 18 + 12 * (len(txt) // 60)
        annots.append(_freetext(cx, top - 4, 470, max(20, h), txt, status, H))

    # deleted banner
    if diff["deleted"]:
        dl = ", ".join(diff["deleted"])
        annots.append(_freetext(905, 40, 470, 60,
                      f"- DELETED since markup: {dl}. Confirm intentional, not dropped.",
                      "deleted", H))

    reader = PdfReader(io.BytesIO(updated_pdf))
    writer = PdfWriter()
    writer.append(reader)
    page = writer.pages[0]
    arr = ArrayObject(annots)
    if "/Annots" in page:
        page[NameObject("/Annots")].extend(arr)
    else:
        page[NameObject("/Annots")] = arr
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


# --------------------------------------------------------------------------
# Excel
# --------------------------------------------------------------------------
def build_excel(diff: dict, comments: list[dict],
                base: dict[str, BeamRow],
                updated: dict[str, BeamRow]) -> bytes:
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Beam Diff"
    headers = ["Beam Mark", "Status", "Old Size", "New Size",
               "Detail", "Your Comment"]
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="404040")

    cmap = {}
    for c in comments:
        cmap.setdefault(c["mark"], []).append(c["text"])

    fills = {
        "ADDED": "DDEBF7", "DELETED": "D9D9D9",
        "CHANGED": "E6D9F2", "COMMENT": "FCE4D6",
    }

    def row(mark, status, old, new, detail):
        ws.append([mark, status, old, new, detail,
                   " / ".join(cmap.get(mark, []))])
        if status in fills:
            for c in ws[ws.max_row]:
                c.fill = PatternFill("solid", fgColor=fills[status])

    for m in diff["added"]:
        row(m, "ADDED", "", updated[m].size, "new beam")
    for m in diff["deleted"]:
        row(m, "DELETED", base[m].size, "", "removed")
    for d in diff["changed"]:
        m = d["mark"]
        old = d["diffs"].get("size", ("", ""))[0]
        new = d["diffs"].get("size", ("", ""))[1]
        detail = "; ".join(f"{k}: {v[0]}->{v[1]}" for k, v in d["diffs"].items())
        row(m, "CHANGED", old or base[m].size, new or updated[m].size, detail)
    # comments on otherwise-unchanged beams
    handled = set(diff["added"]) | set(diff["deleted"]) | {d["mark"] for d in diff["changed"]}
    for m in cmap:
        if m not in handled:
            row(m, "COMMENT", base.get(m, BeamRow("", "", 0)).size,
                updated.get(m, BeamRow("", "", 0)).size, "comment only")

    for col, width in zip("ABCDEF", [14, 10, 12, 12, 34, 60]):
        ws.column_dimensions[col].width = width

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# --------------------------------------------------------------------------
# Top-level convenience
# --------------------------------------------------------------------------
def run_check(commented_pdf: bytes, updated_pdf: bytes) -> dict:
    base = extract_schedule(commented_pdf)
    updated = extract_schedule(updated_pdf)
    diff = diff_schedules(base, updated)
    comments = map_comments_to_beams(commented_pdf, updated)
    marked_pdf = build_markup(updated_pdf, updated, diff, comments)
    excel = build_excel(diff, comments, base, updated)
    return {
        "base": base, "updated": updated, "diff": diff,
        "comments": comments, "marked_pdf": marked_pdf, "excel": excel,
    }
