"""Forms filled by a script: proof taken from inside the PDF, for a report that must never accuse an honest learner.

Every filled box in a PDF carries a small drawing of its text, written by the program that typed it. Acrobat, Chrome,
Firefox and Apple Preview each write it in their own way; pypdf - the Python library AI assistants
and scripts use to fill forms - writes it in a way none of them do. That drawing is the only proof used here.

  Filled by a script   at least MIN_BOXES boxes of the return were typed by pypdf, and in each counted file at least
                       MIN_SHARE of the boxes
  No finding           anything else: normal saves, browsers, Apple, unknown programs, scripts that hide it
  Not checked          marked before this check existed: add the files again under Insights -> Integrity

Not used, because honest learners can show it too: a score of 100, a fast upload, a missing save date, the IRS's hidden
ID left unchanged (some PDF websites keep it), a browser, or a program name. It says which tool filled the form, not who
worked out the answers. It never changes a mark."""
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from datetime import datetime

import pandas as pd

KIND = "typed_by"                                         # fingerprint kind
SCRIPT, CLEAR, UNCHECKED = "Filled by a script", "No finding", "Not checked"
FINDINGS = [SCRIPT, CLEAR, UNCHECKED]
MIN_BOXES, MIN_SHARE, MIN_FILE_BOXES = 10, 0.8, 3
PYPDF = "pypdf (script)"
OFF_ROSTER = "Not on roster"

RULE = ("The question paper told learners to fill the forms in Adobe Acrobat Reader, not in a web browser and not "
        "with Print to PDF.")
HOW = ("Every filled box in a PDF carries a small drawing of its text, written by the program that typed it. pypdf is a "
       "Python library used by scripts and AI assistants to fill forms. Its drawing has a layout that Adobe Acrobat, "
       "Chrome, Firefox and Apple Preview do not produce, so typing in any of them cannot create it.")
LIMITS = ("This proves which tool filled the form. It does not show which AI or script was used, who ran it, or who worked "
          "out the answers. Some scripts leave no such trace and are not listed: 'No finding' means nothing was proved. "
          "Marks are not changed.")
NOT_USED = ("Not treated as evidence, because honest learners can show the same: a score of 100, a fast upload, a file with "
            "no save date, a form saved in a browser or Apple Preview, an unknown program.")
ADOBE_SAMPLE = "/Tx BMC q 0 0 215.25 14.001 re W n BT /HelveticaLTStd-Bold 8 Tf 0 0 0.5 rg 0 1.824 Td (Olivia) Tj ET Q EMC"

_NUM = rb"-?\d+(?:\.\d+)?"
_PYPDF = re.compile(rb"q\n/Tx BMC \nq\n" + rb" ".join([_NUM] * 4) + rb" re\nW\nBT\n/\S+ " + _NUM + rb" Tf[^\n]*\n"
                    + _NUM + rb" " + _NUM + rb" Td\n.*\nET\nQ\nEMC\nQ\n", re.S)

EVIDENCE_COLS = ["Student ID", "Name", "Batch", "Mock", "File", "Boxes typed by pypdf", "Boxes filled", "Example box",
                 "What the box contains"]
RETURN_COLS = ["Student ID", "Name", "Batch", "Mock", "Marks", "Finding", "Files filled by script", "Files",
               "Boxes typed by pypdf", "Boxes filled"]


# ------------------------------------------------------------------ reading one file
def program_of(drawing):
    """Which program wrote a box's drawing. Only pypdf matters for a finding; the rest is for information."""
    if drawing is None:
        return "no drawing"
    if _PYPDF.fullmatch(drawing):
        return PYPDF
    for start, name in ((b"/Tx BMC \nq\n", "Adobe or similar"), (b"q\nQ\n/Tx BMC\nq", "Chrome or Edge"),
                        (b"/Tx BMC q BT", "Firefox"), (b"q Q q ", "Apple")):
        if drawing.startswith(start):
            return name
    return "other"


def boxes(data):
    """[(box name, program, drawing)] for every filled text box of a PDF, as it stands in the last save."""
    from pypdf import PdfReader
    out = []
    for page in PdfReader(io.BytesIO(data)).pages:
        for ref in page.get("/Annots") or []:
            a = ref.get_object()
            if a.get("/Subtype") != "/Widget":
                continue
            node, val, ft, name = a, None, None, ""
            while node is not None:                       # value, type and name may sit on a parent
                val = node.get("/V") if val is None else val
                ft = ft or node.get("/FT")
                name = name or str(node.get("/T") or "")
                node = node["/Parent"].get_object() if "/Parent" in node else None
            if ft != "/Tx" or val is None or not str(val).strip():
                continue
            try:
                drawing = a["/AP"]["/N"].get_object().get_data()
            except Exception:
                drawing = None
            out.append((re.sub(r"\[\d+\]$", "", name), program_of(drawing), drawing))
    return out


def records(files):
    """Fingerprint rows [(KIND, value, detail)] for one return's files, to be stored with its evaluation."""
    out = []
    for name, data in files:
        try:
            bx = boxes(data)
        except Exception:
            continue
        n = Counter(p for _, p, _ in bx)
        rec = {"f": name.split("/")[-1][-60:], "n": len(bx), "p": n[PYPDF], "by": n.most_common(1)[0][0] if bx else ""}
        ex = next(((b, d) for b, p, d in bx if p == PYPDF), None)
        if ex:
            rec["b"] = ex[0][:20]
            rec["s"] = " ".join(ex[1].decode("latin-1").split())[:110]
        text = json.dumps(rec, ensure_ascii=False)
        while len(text) > 295 and (rec.get("s") or rec["f"]):      # the database keeps 300 characters
            k = "s" if rec.get("s") else "f"
            rec[k] = rec[k][:-10]
            text = json.dumps(rec, ensure_ascii=False)
        out.append((KIND, hashlib.md5(name.encode()).hexdigest(), text))
    return out


# ------------------------------------------------------------------ findings
def _counted(r):
    return r["p"] >= MIN_FILE_BOXES and r["p"] >= MIN_SHARE * r["n"]


def analyse(evals, fps, roster=None):
    """-> {'returns': one row per evaluated return, 'evidence': one row per script-filled file}"""
    who = {str(s["student_id"]): s for s in roster or []}
    recs = defaultdict(list)
    for f in fps:
        if f["kind"] == KIND:
            try:
                recs[(str(f["student_id"]), f["case_id"])].append(json.loads(f["detail"]))
            except (TypeError, ValueError):
                continue
    rrows, erows = [], []
    for e in sorted(evals, key=lambda e: (str(e["case_id"]), str(e["student_id"]))):
        sid, s = str(e["student_id"]), who.get(str(e["student_id"]))
        rs = recs.get((sid, e["case_id"]))
        hit = [r for r in rs or [] if _counted(r)]
        if sum(r["p"] for r in hit) < MIN_BOXES:
            hit = []
        base = {"Student ID": sid, "Name": (s or e).get("name") or "", "Mock": e["case_id"],
                "Batch": (s.get("batch") or "Unassigned") if s else OFF_ROSTER}
        rrows.append({**base, "Marks": None if e.get("pct") is None else round(float(e["pct"]) * 100, 1),
                      "Finding": SCRIPT if hit else CLEAR if rs else UNCHECKED, "Files filled by script": len(hit),
                      "Files": len(rs or []), "Boxes typed by pypdf": sum(r["p"] for r in hit),
                      "Boxes filled": sum(r["n"] for r in rs or [])})
        for r in sorted(hit, key=lambda r: r["f"]):
            erows.append({**base, "File": r["f"], "Boxes typed by pypdf": r["p"], "Boxes filled": r["n"],
                          "Example box": r.get("b", ""), "What the box contains": r.get("s", "")})
    return {"returns": pd.DataFrame(rrows, columns=RETURN_COLS), "evidence": pd.DataFrame(erows, columns=EVIDENCE_COLS)}


def proved(res):
    r = res["returns"]
    return r[r["Finding"] == SCRIPT].reset_index(drop=True)


def headline(res):
    return [(k, int((res["returns"]["Finding"] == k).sum())) for k in FINDINGS]


def counts(res, by="Mock"):
    """Returns per finding, per mock or batch, with a total row. No learner names."""
    r, rows = res["returns"], []
    for k, g in ([(k, g) for k, g in r.groupby(by)] + [("All", r)]) if not r.empty else []:
        rows.append({by: k, "Returns": len(g), **{f: int((g["Finding"] == f).sum()) for f in FINDINGS}})
    return pd.DataFrame(rows, columns=[by, "Returns"] + FINDINGS)


def by_score(res):
    """Is a perfect score a sign of a script? Checked returns per score band."""
    r = res["returns"]
    r = r[(r["Finding"] != UNCHECKED) & r["Marks"].notna()]
    rows = []
    for name, m in (("100", r["Marks"] >= 100), ("90 to 99.9", (r["Marks"] >= 90) & (r["Marks"] < 100)),
                    ("Below 90", r["Marks"] < 90)):
        n, h = int(m.sum()), int((m & (r["Finding"] == SCRIPT)).sum())
        rows.append({"Score": name, "Returns checked": n, SCRIPT: h, CLEAR: n - h})
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ files
def report_pdf(institute, scope, res):
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm
    from reportlab.platypus import CondPageBreak, Paragraph, SimpleDocTemplate, Spacer

    from pdf_common import B, H1, H2, SM, _cards, _esc, _footer, _table
    buf, size, title = io.BytesIO(), landscape(A4), "Forms filled by a script - evidence report"
    doc = SimpleDocTemplate(buf, pagesize=size, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm,
                            bottomMargin=14 * mm, title=title, author=institute)
    W, hit, p = size[0] - 28 * mm, proved(res), lambda t, s=B: Paragraph(_esc(t), s)
    out = [p(institute.upper(), SM), Paragraph(title, H1), p(scope, SM), Spacer(1, 6),
           _cards([("Returns", f"{len(res['returns']):,}")] + [(k, f"{n:,}") for k, n in headline(res)], W),
           Paragraph("The rule and the proof", H2), p(RULE), Spacer(1, 3), p(HOW),
           Paragraph(f"Returns filled by a script ({len(hit)})", H2)]
    if hit.empty:
        out.append(p("No return in this selection is proved to be filled by a script."))
    else:
        t = hit.copy()
        t["Forms"] = [f"{a} of {b}" for a, b in zip(t["Files filled by script"], t["Files"])]
        t["Boxes typed by pypdf"] = [f"{a} of {b}" for a, b in zip(t["Boxes typed by pypdf"], t["Boxes filled"])]
        t["Marks"] = [("-" if pd.isna(m) else f"{m:g}") for m in t["Marks"]]
        out.append(_table(t[["Student ID", "Name", "Batch", "Mock", "Marks", "Forms", "Boxes typed by pypdf"]],
                          [x * mm for x in (26, 72, 36, 30, 22, 28)] + [W - 214 * mm]))
    if int((res["returns"]["Finding"] != UNCHECKED).sum()):
        out += [CondPageBreak(45 * mm), Paragraph("Findings by score", H2),
                _table(by_score(res).astype(str), [40 * mm] * 4)]
    out += [CondPageBreak(40 * mm), Paragraph("What this does and does not show", H2), p(LIMITS), Spacer(1, 3), p(NOT_USED)]
    if not hit.empty:
        out += [CondPageBreak(60 * mm), Paragraph("Evidence, form by form", H2),
                p(f"For comparison, the same kind of box typed in Adobe Acrobat contains: {ADOBE_SAMPLE}", SM), Spacer(1, 3)]
        for (sid, cid), g in res["evidence"].groupby(["Student ID", "Mock"], sort=False):
            g = g.copy()
            g["Boxes typed by pypdf"] = [f"{a} of {b}" for a, b in zip(g["Boxes typed by pypdf"], g["Boxes filled"])]
            out += [CondPageBreak(40 * mm), p(f"{g['Name'].iloc[0]} ({sid}) - {cid}"), Spacer(1, 2),
                    _table(g[["File", "Boxes typed by pypdf", "Example box", "What the box contains"]],
                           [66 * mm, 28 * mm, 24 * mm, W - 118 * mm]), Spacer(1, 6)]
    out += [CondPageBreak(30 * mm), Paragraph("How a return is counted", H2),
            p(f"A form counts only if pypdf typed at least {MIN_FILE_BOXES} boxes and {MIN_SHARE:.0%} of all its filled "
              f"boxes. A return is listed only if those forms hold at least {MIN_BOXES} such boxes together.", SM)]
    doc.build(out, onFirstPage=_footer(institute, title), onLaterPages=_footer(institute, title))
    return buf.getvalue()


def sheets(res):
    return [("Script-filled returns", proved(res)), ("Script evidence", res["evidence"])]


def report_excel(scope, res):
    from roster_flag import excel_bytes
    info = pd.DataFrame([("Scope", scope), ("Returns", len(res["returns"]))] + headline(res)
                        + [("Rule", RULE), ("Proof", HOW), ("Limits", LIMITS), ("Not used", NOT_USED),
                           ("Generated", f"{datetime.now():%d %b %Y %H:%M}")], columns=["Measure", "Value"])
    return excel_bytes([("Summary", info)] + sheets(res) + [("By score", by_score(res)), ("By mock", counts(res)),
                                                           ("By batch", counts(res, "Batch"))])
