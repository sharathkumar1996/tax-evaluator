"""How each submitted form was made: which program wrote the PDF, read from the save history that is stored with
every evaluation (integrity.fingerprints, kind 'history') - so it also covers mocks marked earlier.

  Normal save              the IRS's own form, saved in Acrobat Reader or a similar viewer
  Other PDF tool           Apple Preview, iLovePDF, PDFium and other programs that rewrite the file
  Script or code library   written by a programming library such as pypdf, pdf-lib or PyMuPDF
  No save date             the IRS's own form, but its last date is still the IRS's: a browser, or a script that keeps
                           the IRS's file details, writes the file like this - the file alone cannot tell which
  Program not recorded     the file names no program, or the return was marked before save history was kept

This says which program wrote the file, not who worked out the answers. It never changes a mark."""
import io
import re
from collections import Counter, defaultdict
from datetime import datetime

import pandas as pd

NORMAL, OTHER, SCRIPT = "Normal save", "Other PDF tool", "Script or code library"
NO_DATE, UNKNOWN = "No save date", "Program not recorded"
KINDS = [SCRIPT, OTHER, NO_DATE, UNKNOWN, NORMAL]                 # most unusual first: a return takes its files' first one
DEFAULT_KINDS = [SCRIPT]
OFF_ROSTER = "Not on roster"
NORMAL_PROGRAM = "IRS form, saved normally"
NO_DATE_PROGRAM = "Not shown (browser or script)"
IRS_DATE_DAYS = 45            # last saved this long before the return was marked: the date is the IRS's, not the learner's
NOTE = ("This shows which program wrote each PDF, not who worked out the answers. A code library is not proof of "
        "cheating: some free PDF websites and merge tools use one too. Answers worked out elsewhere and typed into "
        "Acrobat look like a normal save. 'No save date' means the file still carries only the IRS's own dates: many "
        "browsers save like that, and so can a script. Ask the learner how the file was prepared before any action.")

_IRS = "Designer 6.5 / Designer 6.5"                      # what the IRS's own fillable forms carry
_LIBRARIES = [("pypdf", "pypdf"), ("pdf-lib", "pdf-lib"), ("pymupdf", "PyMuPDF"), ("mupdf", "MuPDF"),
              ("reportlab", "ReportLab"), ("pikepdf", "pikepdf"), ("fpdf", "FPDF"), ("pdfrw", "pdfrw"),
              ("borb", "borb"), ("jspdf", "jsPDF"), ("pdfkit", "PDFKit")]
_TOOLS = [("ios version", "Apple iPhone / iPad"), ("quartz pdfcontext", "Apple Preview (Mac)"),
          ("ilovepdf", "iLovePDF"), ("smallpdf", "Smallpdf"), ("sejda", "Sejda"), ("libreoffice", "LibreOffice"),
          ("microsoft", "Microsoft Office / Print to PDF"), ("pdfium", "PDFium"), ("openpdf", "OpenPDF"),
          ("itext", "iText"), ("pdfbox", "PDFBox"), ("ghostscript", "Ghostscript"), ("foxit", "Foxit")]
_SAVE = re.compile(r"save \d+ on (.*?) with (.*?)(?=; save \d+ on |$)")

FILE_COLS = ["Student ID", "Name", "Batch", "Mock", "File", "How it was made", "Program", "Last saved"]
RETURN_COLS = ["Student ID", "Name", "Batch", "Mock", "Marks", "How it was made", "Program", "Files made this way",
               "Files"]
STUDENT_COLS = ["Student ID", "Name", "Batch", "How it was made", "Program", "Mocks", "Which mocks", "Files",
                "Average score %"]


def classify(software):
    """'pypdf' -> (SCRIPT, 'pypdf'); 'Designer 6.5 / Designer 6.5' -> (NORMAL, ...)."""
    s = str(software or "").strip()
    if not s or s == "unknown software":
        return UNKNOWN, "Program not recorded"
    if len(s) >= 3 and _IRS.startswith(s):                 # also when the stored text was cut short
        return NORMAL, NORMAL_PROGRAM
    low = s.lower()
    for key, name in _LIBRARIES:
        if key in low:
            return SCRIPT, name
    for key, name in _TOOLS:
        if key in low:
            return OTHER, name
    return OTHER, (re.sub(r"\s*/\s*Designer.*$", "", s) or s)[:60]


def read_history(detail):
    """One stored save-history line -> (file name, how, program, last saved)."""
    d = str(detail or "")
    m = re.search(r": (?=save \d+ on )", d)
    name, rest = (d[:m.start()], d[m.end():]) if m else (d, "")
    found = [(when, *classify(sw)) for when, sw in _SAVE.findall(rest)]
    if not found:
        return name, UNKNOWN, "Program not recorded", ""
    _, how, program = min(found, key=lambda x: KINDS.index(x[1]))
    when = found[-1][0]
    return name, how, program, "" if "no time stamp" in when else when


def _own_date(how, program, when, marked):
    """A 'normal' file whose last save is the IRS's own (long before the mock) shows no save by the learner."""
    if how != NORMAL:
        return how, program
    try:
        gap = datetime.fromisoformat(str(marked)[:10]) - datetime.strptime(when[:11], "%d %b %Y")
    except ValueError:
        return how, program
    return (NO_DATE, NO_DATE_PROGRAM) if gap.days > IRS_DATE_DAYS else (how, program)


def analyse(evals, fps, roster=None):
    """evals: evaluations in scope; fps: their fingerprints; roster: [{student_id, name, batch}].
    -> {'files': one row per form, 'returns': one row per evaluated return}."""
    who = {str(s["student_id"]): s for s in roster or []}
    hist = defaultdict(list)
    for f in fps:
        if f["kind"] == "history":
            hist[(f["student_id"], f["case_id"])].append(read_history(f.get("detail")))
    frows, rrows = [], []
    for e in sorted(evals, key=lambda e: (str(e["case_id"]), str(e["student_id"]))):
        sid, cid = str(e["student_id"]), e["case_id"]
        s = who.get(sid)
        base = {"Student ID": sid, "Name": (s or e).get("name") or "", "Mock": cid,
                "Batch": (s.get("batch") or "Unassigned") if s else OFF_ROSTER}
        files = sorted(hist.get((sid, cid), []))
        files = [(n, *_own_date(h, p, w, e.get("evaluated_at")), w) for n, h, p, w in files]
        for name, how, prog, when in files:
            frows.append({**base, "File": name.split("/")[-1], "How it was made": how, "Program": prog,
                          "Last saved": when})
        how = min((f[1] for f in files), key=KINDS.index, default=UNKNOWN)
        same = [f for f in files if f[1] == how]
        rrows.append({**base, "Marks": None if e.get("pct") is None else round(float(e["pct"]) * 100, 1),
                      "How it was made": how, "Program": ", ".join(sorted({f[2] for f in same})) or UNKNOWN,
                      "Files made this way": len(same), "Files": len(files)})
    return {"files": pd.DataFrame(frows, columns=FILE_COLS), "returns": pd.DataFrame(rrows, columns=RETURN_COLS)}


def programs(res, kinds=None):
    f = res["files"]
    return sorted(set((f if kinds is None else f[f["How it was made"].isin(kinds)])["Program"]))


def select(res, kinds=None, programs=None, min_mocks=1):
    """The part of the result the filters ask for, plus the learner list (one row per learner)."""
    kinds = list(kinds) if kinds is not None else list(DEFAULT_KINDS)
    files, rets = res["files"], res["returns"]
    files = files[files["How it was made"].isin(kinds)]
    if programs:
        files = files[files["Program"].isin(programs)]
    marks = {(r["Student ID"], r["Mock"]): r for r in rets.to_dict("records")}
    rows = []
    for (sid, cid), g in files.groupby(["Student ID", "Mock"], sort=False):
        r = marks[(sid, cid)]
        rows.append({**{k: r[k] for k in ("Student ID", "Name", "Batch", "Mock", "Marks", "Files")},
                     "How it was made": min(g["How it was made"], key=KINDS.index),
                     "Program": ", ".join(sorted(set(g["Program"]))), "Files made this way": len(g)})
    if UNKNOWN in kinds and not programs:                  # returns with no save history at all
        rows += [r for r in rets.to_dict("records") if not r["Files"]]
    out = pd.DataFrame(rows, columns=RETURN_COLS)
    n = out.groupby("Student ID")["Mock"].nunique()
    keep = set(n[n >= int(min_mocks)].index)
    out = out[out["Student ID"].isin(keep)].sort_values(["Student ID", "Mock"]).reset_index(drop=True)
    files = files[files["Student ID"].isin(keep)].sort_values(["Student ID", "Mock", "File"]).reset_index(drop=True)
    srows = []
    for sid, g in out.groupby("Student ID", sort=False):
        progs = Counter(p for x in g["Program"] for p in x.split(", "))
        mk = g["Marks"].dropna()
        srows.append({"Student ID": sid, "Name": g["Name"].iloc[0], "Batch": g["Batch"].iloc[0],
                      "How it was made": min(g["How it was made"], key=KINDS.index),
                      "Program": ", ".join(p for p, _ in progs.most_common()), "Mocks": len(g),
                      "Which mocks": ", ".join(g["Mock"]), "Files": int(g["Files made this way"].sum()),
                      "Average score %": round(float(mk.mean()), 1) if len(mk) else None})
    studs = pd.DataFrame(srows, columns=STUDENT_COLS)
    if not studs.empty:
        studs = (studs.assign(_k=studs["How it was made"].map(KINDS.index))
                 .sort_values(["_k", "Mocks", "Files", "Student ID"], ascending=[True, False, False, True])
                 .drop(columns="_k").reset_index(drop=True))
    text = "Showing: " + ", ".join(k for k in KINDS if k in kinds)
    if programs:
        text += ". Programs: " + ", ".join(programs)
    if int(min_mocks) > 1:
        text += f". At least {int(min_mocks)} mock returns"
    return {"students": studs, "returns": out, "files": files, "filters": text + "."}


def counts(res, by="Batch"):
    """Returns per way of saving, per batch or mock, with a total row. No learner names."""
    r = res["returns"]
    rows = []
    groups = [(k, g) for k, g in r.groupby(by)] if not r.empty else []
    for k, g in groups + ([("All", r)] if groups else []):
        c = g["How it was made"].value_counts()
        rows.append({by: k, "Returns": len(g), **{h: int(c.get(h, 0)) for h in KINDS}})
    return pd.DataFrame(rows, columns=[by, "Returns"] + KINDS)


def headline(res):
    """[(how, returns, learners)] over every return in scope."""
    r = res["returns"]
    return [(k, int((r["How it was made"] == k).sum()), int(r.loc[r["How it was made"] == k, "Student ID"].nunique()))
            for k in KINDS]


# ------------------------------------------------------------------ files
def pdf_section(res, sel, W):
    """The report body; also added to the integrity report when both are chosen."""
    from reportlab.lib.units import mm
    from reportlab.platypus import CondPageBreak, Paragraph, Spacer

    from pdf_common import H2, SM, _cards, _esc, _table
    out = [_cards([("Returns checked", f"{len(res['returns']):,}")] + [(k, f"{n:,}") for k, n, _ in headline(res)], W),
           Paragraph(_esc(NOTE), SM), Paragraph("Returns by batch", H2), _table(counts(res)), Spacer(1, 4),
           Paragraph(f"Learners matching the filter ({len(sel['students'])})", H2), Paragraph(_esc(sel["filters"]), SM)]
    st = sel["students"].copy()
    if not st.empty:
        st["Mocks"], st["Files"] = st["Mocks"].astype(str), st["Files"].astype(str)
        fixed = [20, 46, 26, 38, 40, 14, 0, 14, 20]
        fixed[6] = W / mm - sum(fixed)
        out.append(_table(st, [x * mm for x in fixed]))
    else:
        out.append(Paragraph("No returns match these filters.", SM))
    if not sel["returns"].empty:
        rt = sel["returns"].copy()
        rt["Files"] = [f"{a} of {b}" if b else "-" for a, b in zip(rt["Files made this way"], rt["Files"])]
        rt = rt.drop(columns=["Files made this way"])
        out += [CondPageBreak(45 * mm), Paragraph(f"Mock by mock ({len(rt)})", H2), _table(rt, [x * mm for x in (22, 52, 28, 26, 18, 44)]
                                                                   + [W - 210 * mm, 20 * mm])]
    return out


def report_pdf(institute, scope, res, sel):
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    from pdf_common import H1, SM, _esc, _footer
    buf, size, title = io.BytesIO(), landscape(A4), "How the files were made"
    doc = SimpleDocTemplate(buf, pagesize=size, leftMargin=14 * mm, rightMargin=14 * mm, topMargin=12 * mm,
                            bottomMargin=14 * mm, title=title, author=institute)
    s = [Paragraph(_esc(institute.upper()), SM), Paragraph(f"Mock returns - {title}", H1),
         Paragraph(_esc(scope), SM), Spacer(1, 6)] + pdf_section(res, sel, size[0] - 28 * mm)
    doc.build(s, onFirstPage=_footer(institute, title), onLaterPages=_footer(institute, title))
    return buf.getvalue()


def excel_sheets(res, sel):
    return [("File - learners", sel["students"]), ("File - mock by mock", sel["returns"]),
            ("File - every form", sel["files"]), ("File - by batch", counts(res)), ("File - by mock", counts(res, "Mock"))]


def report_excel(scope, res, sel):
    from roster_flag import excel_bytes
    info = pd.DataFrame([("Scope", scope), ("Filters", sel["filters"]), ("Returns checked", len(res["returns"]))]
                        + [(f"{k} (returns / learners)", f"{n} / {m}") for k, n, m in headline(res)]
                        + [("Note", NOTE), ("Generated", f"{datetime.now():%d %b %Y %H:%M}")],
                        columns=["Measure", "Value"])
    return excel_bytes([("Summary", info)] + [(n.replace("File - ", "").capitalize(), d)
                                              for n, d in excel_sheets(res, sel)])
