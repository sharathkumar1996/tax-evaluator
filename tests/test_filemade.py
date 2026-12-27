"""How the file was made: programs read from the stored save history, the filters, and where it is reported."""
import io

import pandas as pd
import pytest
from openpyxl import load_workbook
from pypdf import PdfReader

import filemade as fm
from helpers import BLANK_1040, SAMPLE_TEXT, fill
from integrity import fingerprints
from readers import read_return

IRS = "Designer 6.5 / Designer 6.5"


def _h(sid, cid, detail):
    return {"student_id": sid, "case_id": cid, "kind": "history", "value": detail[:9], "detail": detail}


def _e(sid, cid, pct=0.9):
    return {"student_id": sid, "case_id": cid, "pct": pct, "evaluated_at": "t"}


ROSTER = [{"student_id": s, "name": f"Learner {s}", "batch": "Batch-1"} for s in ("A", "B", "C", "D")]
EVALS = [_e("A", "M01", 1.0), _e("A", "M02", 0.8), _e("B", "M01"), _e("C", "M01"), _e("D", "M01"), _e("X", "M01")]
FPS = [_h("A", "M01", "A_M01/1040.pdf: save 1 on (no time stamp) with pypdf"),
       _h("A", "M01", f"A_M01/SchC.pdf: save 4 on 26 Dec 2026 17:40:20 +05:30 with {IRS}"),
       _h("A", "M02", "1040.pdf: save 1 on (no time stamp) with pypdf"),
       _h("B", "M01", f"1040.pdf: save 3 on 26 Dec 2026 17:40:20 +05:30 with {IRS}; save 4 on 26 Dec 2026 17:41:20 "
                      "+05:30 with Designer 6"),                                   # stored text cut short
       _h("C", "M01", "1040.pdf: save 1 on 26 Dec 2026 10:00:00 +05:30 with iLovePDF"),
       _h("X", "M01", "1040.pdf: save 1 on (no time stamp) with pdf-lib (https://github.com/Hopding/pdf-lib) / Designer 6.5")]


@pytest.mark.parametrize("software,want", [
    ("pypdf", (fm.SCRIPT, "pypdf")), (IRS, (fm.NORMAL, fm.NORMAL_PROGRAM)), ("Designe", (fm.NORMAL, fm.NORMAL_PROGRAM)),
    ("macOS Version 26.6 (Build 25G72) Quartz PDFContext / Designer 6.5", (fm.OTHER, "Apple Preview (Mac)")),
    ("iOS Version 26.6 (Build 23G71) Quartz PDFContext / Designer 6.5", (fm.OTHER, "Apple iPhone / iPad")),
    ("iLovePDF", (fm.OTHER, "iLovePDF")), ("PDFium / PDFium", (fm.OTHER, "PDFium")),
    ("3.0.46 (5.1.32)  / Designer 6.5", (fm.OTHER, "3.0.46 (5.1.32)")),
    ("unknown software", (fm.UNKNOWN, "Program not recorded")), ("", (fm.UNKNOWN, "Program not recorded"))])
def test_programs(software, want):
    assert fm.classify(software) == want


def test_a_script_save_stays_visible_after_a_normal_save():
    got = fm.read_history(f"f.pdf: save 1 on (no time stamp) with pypdf; save 2 on 26 Dec 2026 18:00:00 +05:30 with {IRS}")
    assert got == ("f.pdf", fm.SCRIPT, "pypdf", "26 Dec 2026 18:00:00 +05:30")


def test_returns_and_filters():
    res = fm.analyse(EVALS, FPS, ROSTER)
    r = res["returns"].set_index(["Student ID", "Mock"])
    assert r["How it was made"].to_dict() == {("A", "M01"): fm.SCRIPT, ("B", "M01"): fm.NORMAL, ("C", "M01"): fm.OTHER,
                                              ("D", "M01"): fm.UNKNOWN, ("X", "M01"): fm.SCRIPT, ("A", "M02"): fm.SCRIPT}
    assert (r.loc[("A", "M01"), "Files made this way"], r.loc[("A", "M01"), "Files"]) == (1, 2)
    assert r.loc[("X", "M01"), "Batch"] == fm.OFF_ROSTER
    ids = lambda **k: list(fm.select(res, **k)["students"]["Student ID"])
    assert ids() == ["A", "X"] and ids(kinds=[fm.SCRIPT, fm.OTHER]) == ["A", "X", "C"]                                    # script first, most mocks first
    assert ids(kinds=[fm.SCRIPT], programs=["pypdf"]) == ["A"]
    assert ids(min_mocks=2) == ["A"]
    assert ids(kinds=[fm.UNKNOWN]) == ["D"] and ids(kinds=[]) == []
    assert "B" in ids(kinds=[fm.NORMAL])
    total = fm.counts(res).set_index("Batch").loc["All"]
    assert total["Returns"] == 6 == sum(total[k] for k in fm.KINDS)


def test_a_real_file_written_by_pypdf():
    from pypdf import PdfWriter
    w, b = PdfWriter(), io.BytesIO()
    w.append(PdfReader(io.BytesIO(fill(BLANK_1040.read_bytes(), SAMPLE_TEXT))))
    w.write(b)
    pdf = b.getvalue()
    files = [("S1_M01_1040.pdf", pdf)]
    fps = [{"student_id": "A", "case_id": "M01", "kind": k, "detail": d, "value": v}
           for k, v, d in fingerprints(files, read_return(files))]
    res = fm.analyse([_e("A", "M01")], fps, ROSTER)
    assert res["returns"].iloc[0]["Program"] == PdfReader(io.BytesIO(pdf)).metadata["/Producer"] == "pypdf"


def test_a_script_that_keeps_the_irs_details_is_not_called_a_normal_save():
    pdf = fill(BLANK_1040.read_bytes(), SAMPLE_TEXT)                      # pypdf, but the file still says Designer
    files = [("S1_M01_1040.pdf", pdf)]
    fps = [{"student_id": "A", "case_id": "M01", "kind": k, "detail": d, "value": v}
           for k, v, d in fingerprints(files, read_return(files))]
    res = fm.analyse([dict(_e("A", "M01"), evaluated_at="2026-12-26 10:00:00")], fps, ROSTER)
    assert res["returns"].iloc[0]["How it was made"] == fm.NO_DATE
    assert fm._own_date(fm.NORMAL, "p", "25 Dec 2026 10:00:00 +05:30", "2026-12-26 10:00:00") == (fm.NORMAL, "p")


def _text(pdf):
    return " ".join(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages).split())


def test_reports():
    res = fm.analyse(EVALS, FPS, ROSTER)
    sel = fm.select(res)
    t = _text(fm.report_pdf("Simandhar Education", "Batch-1", res, sel))
    assert "How the files were made" in t and "pypdf" in t and "copied" not in t
    wb = load_workbook(io.BytesIO(fm.report_excel("Batch-1", res, sel)))
    assert wb.sheetnames == ["Summary", "Learners", "Mock by mock", "Every form", "By batch", "By mock"]
    nothing = fm.select(res, kinds=[])
    assert fm.report_pdf("S", "x", res, nothing)[:4] == b"%PDF" and fm.report_excel("x", res, nothing)
    empty = fm.analyse([], [], [])
    assert fm.report_pdf("S", "x", empty, fm.select(empty))[:4] == b"%PDF"


def test_in_the_integrity_report_only_when_chosen():
    from integrity import analyse
    from integrity_report import integrity_excel, integrity_pdf
    integ = analyse(EVALS, FPS, [], ROSTER)
    res = fm.analyse(EVALS, FPS, ROSTER)
    both = (res, fm.select(res))
    assert "How the files were made" not in _text(integrity_pdf("S", "x", integ))
    assert "How the files were made" in _text(integrity_pdf("S", "x", integ, both))
    names = lambda *a: load_workbook(io.BytesIO(integrity_excel("x", integ, *a))).sheetnames
    assert not any(n.startswith("File - ") for n in names()) and "File - learners" in names(both)


def test_in_the_deloitte_reports_only_when_chosen():
    from attendance import deloitte_workbook, tracker
    from deloitte_pdf import deloitte_report_pdf, programme_data
    from finalscore import DEFAULTS, SO_FAR, final_scores
    studs = [dict(s) for s in ROSTER]
    evs = [dict(e, on_time=True, name="", batch="Batch-1") for e in EVALS if e["student_id"] != "X"]
    fc, imp = ["M01", "M02"], pd.DataFrame()
    scores = final_scores(studs, evs, [], fc, DEFAULTS, view=SO_FAR)
    track = tracker(studs, [], evs, [], fc, imp, scores, DEFAULTS)
    pdata = programme_data(track, studs, evs, [], fc, {}, DEFAULTS)
    res = fm.analyse(evs, FPS, ROSTER)
    off, on = _text(deloitte_report_pdf(pdata, DEFAULTS)), _text(deloitte_report_pdf(pdata, DEFAULTS, file_made=res))
    assert "submitted files were made" not in off and "submitted files were made" in on
    assert "Learner A" not in on and "pypdf" not in on                              # numbers only
    sheets = fm.excel_sheets(res, fm.select(res, [fm.SCRIPT]))[:2]
    names = lambda **k: load_workbook(io.BytesIO(deloitte_workbook(track, pd.DataFrame(), **k))).sheetnames
    assert "File - learners" not in names() and "File - learners" in names(extra=sheets)
