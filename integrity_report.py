"""Integrity (copying) report: PDF for management and an Excel workbook with all the evidence."""
import io
from datetime import datetime

import pandas as pd
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.platypus import CondPageBreak, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer

from integrity import LEVELS, SAME_CONTENT_POINTS, SAME_CONTENT_WRONG_POINTS, SIGNALS, WRONG_MAX
from pdf_common import H1, H2, SM, B, _cards, _esc, _footer, _table

CAUTION = ("Each flagged pair has an evidence page at the end of this report: what is identical, in which files, "
           "and why it cannot happen by chance. Before any action, open both returns, check the evidence and hear "
           "the students. Values every student gets from the IRS's own blank forms, mistakes many students make, "
           "and saves at the same moment in a lab are not counted as evidence.")
VERIFY = ("How to check an identical file yourself: download both students' files and, in Windows, open Command "
          "Prompt and run  certutil -hashfile \"<file>\" SHA256  for each. Identical files give the same code (its "
          "first characters are shown in the evidence). Opening both PDFs side by side shows the same entries.")


def _evidence_pages(res, W):
    """One evidence block per flagged pair: what matched, in which files, and what it means."""
    pairs, ev = res["pairs"], res.get("evidence")
    if pairs.empty or ev is None or ev.empty:
        return []
    group_of = {}
    for _, g in res["groups"].iterrows():
        for sid in str(g["Student IDs"]).split(", "):
            group_of[(g["Case"], sid)] = g["Group"]
    out = [PageBreak(), Paragraph("Evidence for each flagged pair", H2), Paragraph(_esc(VERIFY), SM), Spacer(1, 4)]
    for _, r in pairs.iterrows():
        rows = ev[(ev["Case"] == r["Case"]) & (ev["Student A"] == r["Student A"]) & (ev["Student B"] == r["Student B"])]
        g = group_of.get((r["Case"], r["Student A"]), "")
        head = (f"{r['Level']} ({r['Score']}) - {r['Case']}{' - group ' + g if g else ''}: "
                f"{r['Name A'] or ''} ({r['Student A']}, {r['Batch A'] or 'no batch'}, marks {r.get('Marks A', '-')})  and  "
                f"{r['Name B'] or ''} ({r['Student B']}, {r['Batch B'] or 'no batch'}, marks {r.get('Marks B', '-')})")
        main = rows[rows["Signal"] != "Save history"].copy()
        main["Points"] = [f"{p:g}" if isinstance(p, (int, float)) and p == p else "" for p in main["Points"]]
        wrong = main["Signal"] == "Same wrong entry"
        if wrong.any():                      # the points belong to all shared mistakes together
            first = main.index[wrong][0]
            main.loc[wrong, "Points"] = ""
            main.loc[first, "Points"] = f"{float(rows.loc[first, 'Points']):g} for all {int(wrong.sum())}"
        tbl = main.assign(**{"Matched": main["Value"].where(main["Value"].astype(str) != "", main["Note"])})
        tbl = tbl.assign(**{"Matched": [f"{m} ({n})" if n and n not in str(m) else m
                                        for m, n in zip(tbl["Matched"], tbl["Note"])]})
        show = tbl[["Signal", "Points", "Matched", "Student A evidence", "Student B evidence"]].rename(columns={
            "Signal": "Evidence", "Matched": "What matched", "Student A evidence": f"{r['Student A']} - file / entry",
            "Student B evidence": f"{r['Student B']} - file / entry"})
        means = [f"<b>{_esc(sig)}</b>: {_esc(why)}" for sig, why in
                 main.drop_duplicates("What it means")[["Signal", "What it means"]].itertuples(index=False) if why]
        hist = rows[rows["Signal"] == "Save history"]
        block = [CondPageBreak(60 * mm), Paragraph(_esc(head), B),
                 _table(show, [44 * mm, 14 * mm, 52 * mm, (W - 110 * mm) / 2, (W - 110 * mm) / 2])]
        block += [Paragraph(m, SM) for m in means]
        if not hist.empty:
            ha = [h for h in hist["Student A evidence"] if h][:7]
            hb = [h for h in hist["Student B evidence"] if h][:7]
            import pandas as _pd
            ht = _pd.DataFrame({f"{r['Student A']} - save history": ha + [""] * (max(len(ha), len(hb)) - len(ha)),
                                f"{r['Student B']} - save history": hb + [""] * (max(len(ha), len(hb)) - len(hb))})
            block += [Spacer(1, 2), _table(ht, [W / 2, W / 2]),
                      Paragraph(_esc("Save history: when and with which program each file was last saved. A date long "
                                     "before the mock (e.g. Dec 2025 / Jan 2026) is the IRS's own date: the student's "
                                     "PDF program did not record a save of its own."), SM)]
        out += [KeepTogether(block[:3]), *block[3:], Spacer(1, 8)]
    return out


def _counts(res):
    st = res["students"]
    n = len(st)
    c = {lv: int((st["Integrity"] == lv).sum()) if n else 0 for _, lv in LEVELS}
    return n, c


def integrity_pdf(institute, scope, res, file_made=None):
    """file_made: (result, selection) of filemade, to add 'How the files were made'."""
    buf = io.BytesIO()
    size = landscape(A4)
    doc = SimpleDocTemplate(buf, pagesize=size, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm,
                            bottomMargin=14 * mm, title="Integrity report")
    W = size[0] - 28 * mm
    n, c = _counts(res)
    s = [Paragraph(_esc(institute.upper()), SM), Paragraph("Practical Tax Return Training - Integrity Report", H1),
         Paragraph(_esc(scope), SM), Paragraph(_esc(res.get("filters", "")), SM), Spacer(1, 6),
         _cards([("Students checked", f"{n:,}"), ("Very likely copied", str(c["Very likely copied"])),
                 ("Likely copied", str(c["Likely copied"])), ("Review", str(c["Review"])),
                 ("Groups", str(len(res["groups"]))), ("Built on trainer's file", str(len(res["trainer"])))], W),
         Paragraph(_esc(CAUTION), SM)]
    s += [Paragraph("By batch", H2), _table(res["batches"])]
    if not res["trainer"].empty:
        s += [Paragraph("Returns built on the trainer's correct-return file", H2), _table(res["trainer"])]
    s += [Paragraph("Groups of linked students (likely or stronger), with each student's marks on the mock", H2),
          _table(res["groups"], [13 * mm, 15 * mm, 15 * mm, 34 * mm, 62 * mm, W - 179 * mm, 20 * mm, 20 * mm]
                 if not res["groups"].empty else None)]
    pairs = res["pairs"]
    s += [PageBreak(), Paragraph(f"Flagged pairs ({len(pairs)})", H2)]
    if not pairs.empty:
        show = pairs[["Level", "Score", "Case", "Student A", "Name A", "Marks A", "Student B", "Name B", "Marks B",
                      "Evidence"]]
        s.append(_table(show, [24 * mm, 12 * mm, 18 * mm, 16 * mm, 28 * mm, 14 * mm, 16 * mm, 28 * mm, 14 * mm,
                               W - 170 * mm]))
    else:
        s.append(Paragraph("No pairs of returns share suspicious evidence.", B))
    flagged = res["students"][res["students"]["Integrity"] != "No concerns"] if not res["students"].empty else res["students"]
    s += [Paragraph(f"Students with concerns ({len(flagged)})", H2),
          _table(flagged.drop(columns=["Returns"]) if not flagged.empty else flagged)]
    if not res["id_checks"].empty:
        s += [Paragraph("Student ID checks", H2), _table(res["id_checks"])]
    if file_made:
        from filemade import pdf_section
        s += [PageBreak(), Paragraph("How the files were made", H1)] + pdf_section(*file_made, W) + [PageBreak()]
    s += [Paragraph("How the score is made", H2),
          Paragraph(_esc("Each piece of evidence adds points (capped at 100): " +
                         "; ".join(f"{t} ({p})" for k, (p, t) in SIGNALS.items() if k != "same_content") +
                         f". An identical or saved-over file counts in full only if it carries a save a student made "
                         f"during the mock; if it carries only the IRS's own dates (typically filled in a browser, "
                         f"which can write the same bytes for the same typed values) it counts {SAME_CONTENT_POINTS} "
                         f"('review' - check by hand), or {SAME_CONTENT_WRONG_POINTS} if the two returns also share "
                         f"wrong entries, with the answer evidence added on top" +
                         f"; some rare wrong answers shared (up to {WRONG_MAX:g}, only mistakes made by very few "
                         "students); saved within 2 minutes of each other (10). 'Every mistake identical' means the "
                         "two returns have exactly the same set of wrong entries (and the set is rare in the class). "
                         "90+ = very likely copied, 60+ = likely, 30+ = review. Not evidence: IDs and time stamps "
                         "that come from the IRS's blank forms, files saved far from the mock date, an unfilled "
                         "blank form, and mistakes many students make."), SM)]
    s += _evidence_pages(res, W)
    doc.build(s, onFirstPage=_footer(institute, "Integrity report"), onLaterPages=_footer(institute, "Integrity report"))
    return buf.getvalue()


def integrity_excel(scope, res, file_made=None):
    buf = io.BytesIO()
    n, c = _counts(res)
    summary = pd.DataFrame([("Scope", scope), ("Filters", res.get("filters", "")), ("Students checked", n),
                            ("Very likely copied", c["Very likely copied"]), ("Likely copied", c["Likely copied"]),
                            ("Review", c["Review"]), ("Groups of linked students", len(res["groups"])),
                            ("Built on trainer's file", len(res["trainer"])), ("Note", CAUTION),
                            ("Generated", f"{datetime.now():%d %b %Y %H:%M}")], columns=["Measure", "Value"])
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        summary.to_excel(xw, sheet_name="Summary", index=False)
        for name, key in [("By batch", "batches"), ("Students", "students"), ("Flagged pairs", "pairs"),
                          ("Evidence", "evidence"), ("Groups", "groups"), ("Trainer file", "trainer"),
                          ("ID checks", "id_checks")]:
            df = res.get(key, pd.DataFrame())
            (df if not df.empty else pd.DataFrame({"Note": ["Nothing found"]})).to_excel(xw, sheet_name=name, index=False)
        if file_made:
            from filemade import excel_sheets
            for name, df in excel_sheets(*file_made):
                (df if not df.empty else pd.DataFrame({"Note": ["Nothing found"]})).to_excel(xw, sheet_name=name,
                                                                                          index=False)
        for ws in xw.book.worksheets:
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width = min(
                    80, max(10, max(len(str(cell.value or "")) for cell in col[:200]) + 2))
            ws.freeze_panes = "A2"
    return buf.getvalue()
