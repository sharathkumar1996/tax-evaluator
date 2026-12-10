"""Cohorts: several intakes in one database, each with its own batches, mock-return plan, settings and results."""
import sqlite3

import pytest

import db as dbmod
from db import DB, DEFAULT_COHORT

M = {"score": 5, "out_of": 10, "pct": 0.5, "file_ready": False, "bottom_line": None, "errors": 1,
     "critical_errors": 0, "unexpected": 0, "needs_review": 0}
ROWS = [{"Step": 1, "Category": "Income", "Form": "1040", "Line": "1a", "Description": "Wages", "Correct Value": 100,
         "Student Value": 90, "Marks": 5, "Awarded": 0, "Result": "Wrong", "Feedback": "", "Note": ""}]


class _Key:
    def __init__(self, cid):
        self.case_id, self.title, self.tax_year, self.total, self.steps = cid, "Case " + cid, 2025, 10.0, [1]


@pytest.fixture
def db(tmp_path):
    d = DB(f"sqlite:///{tmp_path / 't.db'}")
    d.ensure_cohort()
    yield d
    d.close()


def test_existing_data_becomes_cohort_1(tmp_path):
    """A database from before cohorts: roster, keys, settings and trainers all land in Cohort 1."""
    path = tmp_path / "old.db"
    d = DB(f"sqlite:///{path}")
    con = sqlite3.connect(path)                     # roll back to version 7 and add data the old way
    con.execute("DELETE FROM schema_version WHERE version = 8")
    for t in ("cohorts", "batches", "cohort_cases", "cohort_settings"):
        con.execute(f"DELETE FROM {t}")
    con.execute("INSERT INTO students (student_id, name, batch) VALUES ('S1', 'Asha', 'Batch-1'), "
                "('S2', 'Ben', 'Batch-2')")
    con.execute("INSERT INTO cases (case_id, title, in_final) VALUES ('M01', 'Mock 1', 1), ('P01', 'Practice', 0)")
    con.execute("INSERT INTO evaluations (student_id, case_id, score) VALUES ('S1', 'M01', 7)")
    con.execute("INSERT INTO settings (name, value) VALUES ('pass_mark', '65'), ('institute', 'Simandhar'), "
                "('batch_trainers', '{\"Batch-1\": {\"trainer\": \"Ravi\", \"email\": \"r@x\"}}')")
    con.commit()
    con.close()
    d.close()
    d = DB(f"sqlite:///{path}")
    assert [c["cohort_id"] for c in d.cohorts()] == [DEFAULT_COHORT]
    assert {s["student_id"] for s in d.students(DEFAULT_COHORT)} == {"S1", "S2"}
    assert {b["name"]: b["trainer"] for b in d.batches_of(DEFAULT_COHORT)} == {"Batch-1": "Ravi", "Batch-2": ""}
    assert d.final_cases(DEFAULT_COHORT) == ["M01"]
    assert d.cohort_settings(DEFAULT_COHORT) == {"pass_mark": "65"}          # institute stays app-wide
    assert d.evaluations()[0]["cohort_id"] == DEFAULT_COHORT
    d.close()


def test_two_cohorts_with_the_same_batch_names_stay_apart(db):
    db.upsert_students([("S1", "Asha", "Batch-1", "a@x.com")], cohort="C1")
    c2 = db.save_cohort({"name": "Cohort 2", "status": "Running"}, by="me", copy_from="C1")
    assert c2 == "C2"
    db.upsert_students([("T1", "Tara", "Batch-1", "t@x.com")], cohort=c2)
    assert [s["student_id"] for s in db.students("C1")] == ["S1"]
    assert [s["student_id"] for s in db.students("C2")] == ["T1"]
    rec = lambda sid: {"student_id": sid, "batch": "Batch-1", "status": "Present"}
    db.save_attendance("2026-12-01", [rec("S1")], "me", cohort="C1")
    db.save_attendance("2026-12-01", [rec("T1")], "me", cohort="C2")        # same date, same batch name
    assert {a["student_id"] for a in db.attendance()} == {"S1", "T1"}       # cohort 1's day is not replaced
    db.rename_batch("C2", "Batch-1", "Batch-A", by="me")
    assert db.student("S1")["batch"] == "Batch-1" and db.student("T1")["batch"] == "Batch-A"
    assert [b["name"] for b in db.batches_of("C2")] == ["Batch-A"]
    db.erase_batch("Batch-1", cohort="C2")                                  # nothing of that name in cohort 2
    assert db.student("S1") is not None
    with pytest.raises(ValueError):
        db.save_cohort({"name": "cohort 2"})                                # names are unique


def test_mock_return_plan_and_settings_per_cohort(db):
    db.save_case(_Key("M01"), b"k1", "k1.xlsx", cohort="C1")
    db.save_case(_Key("M02"), b"k2", "k2.xlsx", cohort="C1")
    db.save_cohort_settings("C1", {"pass_mark": 70, "outside_links": "{}"})
    db.set_final_cases(["M01"], cohort="C1")
    c2 = db.save_cohort({"name": "Cohort 2"}, copy_from="C1")
    assert db.final_cases(c2) == ["M01"]                                     # plan copied, incl. final flags
    assert db.cohort_settings(c2) == {"pass_mark": "70"}                    # rules copied, people links not
    db.unlink_case(c2, "M01")
    db.set_final_cases(["M02"], cohort=c2)
    assert db.final_cases(c2) == ["M02"] and db.final_cases("C1") == ["M01"]
    db.link_cases(c2, ["M01"])                                              # back on the plan, counts by default
    assert db.final_cases(c2) == ["M01", "M02"]
    db.erase_case("M02")
    assert [k["case_id"] for k in db.cohort_cases(c2)] == ["M01"]


def test_record_level_edits_are_logged(db):
    db.upsert_students([("S1", "Asha", "Batch-1"), ("S2", "Ben", "Batch-1")], cohort="C1")
    db.save_evaluation("S9", "M01", "f.pdf", M, ROWS, "h", "me", on_time=True, cohort="C1")   # wrong ID
    db.reassign_evaluation("S9", "M01", "S1", by="me", cohort="C1")
    assert [(e["student_id"], e["on_time"]) for e in db.evaluations()] == [("S1", 1)]
    assert [m["student_id"] for m in db.mistakes()] == ["S1"]
    db.save_evaluation("S2", "M01", "f.pdf", M, ROWS, "h", "me", cohort="C1")
    with pytest.raises(ValueError):
        db.reassign_evaluation("S2", "M01", "S1")                           # S1 already has M01
    db.update_student("S2", "Ben K", "Batch-2", "ben@x.com", by="me")
    assert db.student("S2")["batch"] == "Batch-2" and "Batch-2" in [b["name"] for b in db.batches_of("C1")]
    with pytest.raises(ValueError):
        db.delete_batch("C1", "Batch-2")                                    # still has a learner
    db.change_student_id("S2", "s22", by="me")
    assert db.student("S22")["name"] == "Ben K" and {e["student_id"] for e in db.evaluations()} == {"S1", "S22"}
    db.save_mcq([("S1", 1, 40), ("S1", 2, 45)], "me", cohort="C1")
    db.save_mcq([("S1", 2, None)], "me")                                   # blank = delete
    assert [(m["test_no"], m["marks"]) for m in db.mcq_scores()] == [(1, 40)]
    db.set_attendance([("2026-12-01", "S1", "Present")], "me", cohort="C1")
    db.set_attendance([("2026-12-01", "S1", None)], "me", cohort="C1")
    assert db.attendance() == []
    acts = [(c["entity"], c["action"]) for c in db.changes("C1")]
    assert ("Result", "moved to") in acts and ("Learner", "Student ID changed") in acts


def test_moving_learners_and_deleting_a_cohort(db):
    db.upsert_students([("S1", "Asha", "Batch-1"), ("S2", "Ben", "Batch-1")], cohort="C1")
    c2 = db.save_cohort({"name": "Cohort 2"})
    db.save_evaluation("S2", "M01", "f.pdf", M, ROWS, "h", "me", cohort="C1")
    db.move_students(["S2"], c2, "Batch-1", by="me")
    assert db.student("S2")["cohort_id"] == c2 and db.evaluations("S2")[0]["cohort_id"] == c2
    db.save_evaluation("X1", "M01", "f.pdf", M, ROWS, "h", "me", cohort=c2)  # not on any roster
    db.delete_cohort(c2, by="me")
    assert db.student("S2") is None and {e["student_id"] for e in db.evaluations()} == set()
    assert [c["cohort_id"] for c in db.cohorts()] == ["C1"] and db.student("S1") is not None
    with pytest.raises(ValueError):
        db.delete_cohort("C1")                                              # the last one stays
    db.erase_all()
    db.ensure_cohort()
    assert [c["cohort_id"] for c in db.cohorts()] == ["C1"]
