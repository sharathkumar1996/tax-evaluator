"""Script-filled forms: only a file that proves it is listed; everything an honest learner can produce is 'No finding'."""
import io
import json

import pandas as pd
import pytest
from openpyxl import load_workbook
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

import proof
from helpers import BLANK_1040, SAMPLE_TEXT, fill
from integrity import fingerprints
from readers import read_return

ROSTER = [{"student_id": s, "name": f"Learner {s}", "batch": "Batch-1"} for s in "ABCDE"]
# what each program really writes for one box (taken from submitted files and from tests with each program)
ACROBAT = b"/Tx BMC \nq\n0 0 215.25 14.001 re\nW\nn\nBT\n/HelveticaLTStd-Bold 8 Tf\n0 0 0.5 rg\n0 1.824 Td\n(Olivia) Tj\nET\nQ\nEMC\n"
ACROBAT_2 = (b"/Tx BMC \nq\n1 1 86 8.999 re\nW\nn\n0 g 0 G 0 J []0 d 1 w\nBT\n/HelveticaLTStd-Bold 8.00 Tf 0.000 0.000 0.502 rg"
             b"\n38.44 3.8995 Td\n(1/1) Tj\nET\nQ\nEMC\n")
CHROME = b"q\nQ\n/Tx BMC\nq\nBT\n0 0 0.502 rg\n1 4.064488 Td\n/HelveticaLTStd-Bold 8 Tf\n(Olivia) Tj\nET\nQ\nEMC\n"
FIREFOX = b"/Tx BMC q BT /HelveticaLTStd-Bold 8.00 Tf 0.000 0.000 0.502 rg 1 0 0 1 2 4.11 Tm (Olivia) Tj ET Q EMC"
APPLE = b"q Q q 0 0 88 10.999 re W n /CS1 cs 0.004 0.079 0.5020000 sc q 1 0 0 -1 -36 698 cm BT (x) Tj ET Q Q"
MUPDF = b"/Tx BMC\nq\n1 w\n1 1 213.25 12.000977 re\nW\nn\nBT\n0 0 .502 rg\n2 4.600488 Td\n/Helv 8 Tf\n(Olivia) Tj\nET\nQ\nEMC\n"
PYPDF_NEW = b"q\n/Tx BMC \nq\n2 0 211.25 14.001 re\nW\nBT\n/HelveticaLTStd-Bold 8.0 Tf 0 0 0.502 rg\n2 3.152 Td\n(Olivia) Tj\nET\nQ\nEMC\nQ\n"
PYPDF_OLD = (b"q\n/Tx BMC \nq\n1 1 214.25 13.000999999999976 re\nW\nBT\n/HelveticaLTStd-Bold 8.0 Tf 0.000 0.000 0.502 rg\n"
             b"2 5.000999999999976 Td\n(Daniel) Tj\nET\nQ\nEMC\nQ\n")


@pytest.mark.parametrize("drawing", [ACROBAT, ACROBAT_2, CHROME, FIREFOX, APPLE, MUPDF, None, b""])
def test_honest_programs_are_never_called_a_script(drawing):
    assert proof.program_of(drawing) != proof.PYPDF


@pytest.mark.parametrize("drawing", [PYPDF_NEW, PYPDF_OLD])
def test_pypdf_is_recognised(drawing):
    assert proof.program_of(drawing) == proof.PYPDF


def scripted(text=SAMPLE_TEXT):
    """A return filled the way a script does it, by pypdf itself."""
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(BLANK_1040.read_bytes())))
    for page in w.pages:
        names = [str(a.get_object().get("/T", "")) for a in page.get("/Annots") or []]
        vals = {n: str(text[n.split("[")[0]]) for n in names if n.split("[")[0] in text}
        if vals:
            w.update_page_form_field_values(page, vals, auto_regenerate=False)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def typed(drawing, data=None, only=None):
    """The same return with each filled box drawn by another program; only: how many boxes to redraw."""
    w, n = PdfWriter(clone_from=PdfReader(io.BytesIO(data or scripted()))), 0
    for page in w.pages:
        for ref in page.get("/Annots") or []:
            a = ref.get_object()
            if a.get("/FT") == "/Tx" and str(a.get("/V") or "").strip() and "/AP" in a and (only is None or n < only):
                s = DecodedStreamObject()
                s.set_data(drawing)
                a["/AP"][NameObject("/N")] = w._add_object(s)
                n += 1
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def find(data, sid="A"):
    files = [(f"{sid}_M01/1040.pdf", data)]
    fps = [{"student_id": sid, "case_id": "M01", "kind": k, "value": v, "detail": d}
           for k, v, d in fingerprints(files, read_return(files))]
    return proof.analyse([{"student_id": sid, "case_id": "M01", "pct": 1.0}], fps, ROSTER)


def test_a_scripted_return_is_proved_with_evidence():
    res = find(scripted())
    r = res["returns"].iloc[0]
    assert r["Finding"] == proof.SCRIPT and r["Boxes typed by pypdf"] == r["Boxes filled"] >= proof.MIN_BOXES
    ev = res["evidence"].iloc[0]
    assert ev["File"] == "1040.pdf" and ev["What the box contains"].startswith("q /Tx BMC q")


@pytest.mark.parametrize("drawing", [ACROBAT, ACROBAT_2, CHROME, FIREFOX, APPLE, MUPDF])
def test_a_perfect_return_typed_by_hand_has_no_finding(drawing):
    res = find(typed(drawing))                   # score 100, IRS dates and IDs unchanged: still nothing proved
    assert list(res["returns"]["Finding"]) == [proof.CLEAR] and res["evidence"].empty


def test_mostly_hand_typed_return_has_no_finding():
    n = find(scripted())["returns"].iloc[0]["Boxes filled"]
    assert find(typed(ACROBAT, only=int(n * 0.5)))["returns"].iloc[0]["Finding"] == proof.CLEAR


def test_values_without_a_drawing_have_no_finding():
    assert find(fill(BLANK_1040.read_bytes(), SAMPLE_TEXT))["returns"].iloc[0]["Finding"] == proof.CLEAR


def test_a_few_boxes_are_not_enough():
    few = dict(list(SAMPLE_TEXT.items())[:4])
    assert find(scripted(few))["returns"].iloc[0]["Finding"] == proof.CLEAR


def test_returns_marked_earlier_are_not_checked():
    res = proof.analyse([{"student_id": "A", "case_id": "M01", "pct": 1.0}],
                        [{"student_id": "A", "case_id": "M01", "kind": "history", "value": "x", "detail": "y"}], ROSTER)
    assert list(res["returns"]["Finding"]) == [proof.UNCHECKED]


def _mixed():
    a, b = find(scripted(), "A"), find(typed(ACROBAT), "B")
    return {k: pd.concat([a[k], b[k]], ignore_index=True) for k in a}


def _text(pdf):
    return " ".join(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages).split())


def test_reports_name_only_the_proved():
    res = _mixed()
    t = _text(proof.report_pdf("Simandhar Education", "Batch-1", res))
    assert "Learner A" in t and "Learner B" not in t and "Adobe Acrobat" in t
    wb = load_workbook(io.BytesIO(proof.report_excel("Batch-1", res)))
    assert [r[0].value for r in wb["Script-filled returns"].iter_rows(min_row=2)] == ["A"]
    assert proof.by_score(res).iloc[0].to_dict() == {"Score": "100", "Returns checked": 2, proof.SCRIPT: 1, proof.CLEAR: 1}
    empty = proof.analyse([], [], [])
    assert proof.report_pdf("S", "x", empty)[:4] == b"%PDF" and proof.report_excel("x", empty)


def test_in_the_deloitte_reports_only_when_chosen():
    from attendance import deloitte_workbook, tracker
    from deloitte_pdf import deloitte_report_pdf, programme_data
    from finalscore import DEFAULTS, SO_FAR, final_scores
    evs = [{"student_id": s, "case_id": "M01", "pct": 1.0, "on_time": True, "name": "", "batch": "Batch-1",
            "evaluated_at": "t"} for s in "AB"]
    studs, fc = [dict(s) for s in ROSTER], ["M01"]
    track = tracker(studs, [], evs, [], fc, pd.DataFrame(), final_scores(studs, evs, [], fc, DEFAULTS, view=SO_FAR), DEFAULTS)
    pdata, res = programme_data(track, studs, evs, [], fc, {}, DEFAULTS), _mixed()
    off, on = _text(deloitte_report_pdf(pdata, DEFAULTS)), _text(deloitte_report_pdf(pdata, DEFAULTS, file_made=res))
    assert "filled by a script" not in off and "filled by a script" in on and "Learner A" not in on
    names = lambda **k: load_workbook(io.BytesIO(deloitte_workbook(track, pd.DataFrame(), **k))).sheetnames
    assert "Script evidence" not in names() and "Script evidence" in names(extra=proof.sheets(res))


def test_checking_a_marked_mock_keeps_its_marks(tmp_path):
    from db import DB
    d = DB(f"sqlite:///{tmp_path}/x.db")
    d.ensure_cohort()
    m = {"score": 9, "out_of": 10, "pct": 0.9, "file_ready": False, "bottom_line": None, "errors": 1,
         "critical_errors": 0, "unexpected": 0, "needs_review": 0}
    d.save_evaluation("A", "M01", "f.pdf", m, [], "h", "t", on_time=True, cohort="C1", fingerprints=[("file", "v", "d")])
    before = d.evaluations(cohort="C1")
    for _ in range(2):                                                        # running it again does not add rows
        d.replace_fingerprints("A", "M01", proof.KIND, proof.records([("a.pdf", scripted())]), "C1")
    assert d.evaluations(cohort="C1") == before
    assert sorted(f["kind"] for f in d.fingerprints(["M01"], cohort="C1")) == ["file", proof.KIND]
    got = d.fingerprints(["M01"], cohort="C1", kind=proof.KIND)
    assert len(got) == 1 and json.loads(got[0]["detail"])["p"] >= proof.MIN_BOXES
    d.close()


def test_a_long_file_name_still_fits_the_database():
    (_, _, d), = proof.records([("\u0c36" * 200 + '"' * 80 + ".pdf", scripted())])
    assert len(d) <= 300 and json.loads(d)["p"] >= proof.MIN_BOXES
