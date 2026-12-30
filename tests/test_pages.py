"""Every page and section opens without an error in two cohorts that share batch names and mock returns, and each
cohort sees only its own learners."""
import io
from pathlib import Path

import pytest
from openpyxl import load_workbook

from db import DB
from grader_core import load_key

st_testing = pytest.importorskip("streamlit.testing.v1")
HERE = Path(__file__).resolve().parent
ROWS = [{"Step": 1, "Category": "Income", "Form": "1040", "Line": "1a", "Description": "Wages", "Correct Value": 48000,
         "Student Value": 47000, "Marks": 5, "Awarded": 0, "Result": "Wrong", "Feedback": "x", "Note": ""}]


def _m(p):
    return {"score": p * 10, "out_of": 10, "pct": p, "file_ready": False, "bottom_line": None, "errors": 1,
            "critical_errors": 0, "unexpected": 0, "needs_review": 0}


def _key(cid):
    wb = load_workbook(HERE.parent / "answer_key_template.xlsx")
    ws = wb["Answer Key"]
    ws["B2"], ws["B3"] = cid, f"Mock {cid}"
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


@pytest.fixture(scope="module")
def url(tmp_path_factory):
    path = tmp_path_factory.mktemp("pages") / "p.db"
    d = DB(f"sqlite:///{path}")
    d.ensure_cohort()
    for cid in ("M01", "M02"):
        kb = _key(cid)
        d.save_case(load_key(kb), kb, f"{cid}.xlsx", cohort="C1")
    d.upsert_students([(f"16400{i}", f"Learner {i}", f"Batch-{1 + i % 2}", f"l{i}@d.com") for i in range(6)],
                      cohort="C1")
    for i in range(6):
        d.save_evaluation(f"16400{i}", "M01", "f.pdf", _m(0.5 + i / 20), ROWS, "h", "t", on_time=i % 2 == 0,
                          cohort="C1")
    d.save_evaluation("999111", "M01", "f.pdf", _m(0.8), ROWS, "h", "t", on_time=True, cohort="C1")
    d.save_mcq([("164000", 1, 40)], "t", cohort="C1")
    d.save_attendance("2026-12-01", [{"student_id": "164000", "batch": "Batch-1", "status": "Present"}], "t",
                      cohort="C1")
    c2 = d.save_cohort({"name": "Cohort 2", "status": "Running"}, copy_from="C1")
    d.upsert_students([(f"17500{i}", f"New {i}", "Batch-1", "") for i in range(3)], cohort=c2)
    d.upsert_students([("164000", "Learner 0", "Batch-1", "l0@d.com")], cohort=c2)      # joins again, fresh
    d.close()
    return f"sqlite:///{path}"


def _run(url, page, cohort, **state):
    at = st_testing.AppTest.from_file(str(HERE / "page_harness.py"), default_timeout=120)
    at.secrets["database_url"] = url
    at.session_state["PAGE"], at.session_state["cohort"], at.session_state["admin_ok"] = page, cohort, True
    for k, v in state.items():
        at.session_state[k] = v
    at.run()
    assert not at.exception, f"{page} {state}: {at.exception[0].value}"
    return at


CASES = ([(p, {}) for p in ("cohorts", "evaluate", "learners", "progress", "submissions", "insights", "reports", "help")]
         + [("setup", {"set_sec": s}) for s in ("Batches", "Mock returns", "Attendance", "MCQ marks",
                                                 "Settings")]
         + [("insights", {"in_sec": "Integrity", "in_int": w}) for w in ("Script-filled forms", "Copying checks", "How the file was made")]
         + [("reports", {"rp_for": "Integrity", "int_what": w})
            for w in (["Script-filled forms (proof)"], ["Script-filled forms (proof)", "Copying checks"], ["Copying checks"], ["How the file was made"], ["Copying checks", "How the file was made"], [])]
         + [("reports", {"rp_for": "Deloitte", "dl_fm_pdf": x, "dl_fm_xls": x}) for x in (False, True)]
         + [("admin", {"ad_sec": s}) for s in ("Run history", "Change log", "Erase data")])


@pytest.mark.parametrize("cohort", ["C1", "C2"])
@pytest.mark.parametrize("page,state", CASES)
def test_every_page_opens(url, page, state, cohort):
    _run(url, page, cohort, **state)


def test_each_cohort_sees_only_its_learners(url):
    learners = lambda c: dict((m.label, m.value) for m in _run(url, "progress", c).metric)["Learners"]
    assert (learners("C1"), learners("C2")) == ("6", "4")
    grid = _run(url, "learners", "C2").data_editor[0].value
    assert list(grid.columns) == ["Student ID", "Name", "Email", "Batch"]          # the register, no performance
    assert sorted(grid["Student ID"]) == ["164000", "175000", "175001", "175002"]


def test_a_learner_who_joins_again_starts_fresh(url):
    """164000 is in both cohorts: Cohort 2 shows no results for them, Cohort 1 still has theirs."""
    d = DB(url)
    assert [e["case_id"] for e in d.evaluations("164000", cohort="C1")] == ["M01"]
    assert d.evaluations("164000", cohort="C2") == [] and d.mcq_scores("C2") == [] and d.attendance("C2") == []
    d.close()
    sub = dict((m.label, m.value) for m in _run(url, "submissions", "C2").metric)
    assert sub.get("Evaluated", "0") == "0"


def test_management_columns_can_be_chosen(url):
    at = _run(url, "reports", "C1", rp_for="Management")
    box = next(m for m in at.multiselect if m.label == "Columns to include")
    assert "M01 / 100" in box.options and box.value == box.options         # M02 has no results yet: not listed
    box.set_value(["M01 / 100"]).run()
    next(b for b in at.button if b.label == "Prepare results").click().run()
    assert not at.exception
    kept = at.session_state
    while hasattr(kept, "_state"):                        # AppTest wraps the session state
        kept = kept._state
    data = next(v for d in (kept._new_session_state, kept._old_state) for k, v in d.items()
                if str(k).startswith("file_res_"))
    ws = load_workbook(io.BytesIO(data))["Progress so far"]
    assert [c.value for c in ws[1]] == ["Student ID", "Name", "M01 / 100"]
    assert {r[0].value: r[2].value for r in ws.iter_rows(min_row=2)}["164001"] == 55
