"""Class attendance from the daily 80% report, and the learner tracker / Deloitte report built on it.
All names and emails here are made up; the layout copies the real daily report."""
import io
from datetime import date

import openpyxl
import pandas as pd

from attendance import (ABSENT, BELOW, FLAG_ALL, FLAG_IMPROPER, FLAG_LOW_ATT, FLAG_LOW_PERF, FLAG_MCQ, FLAG_MOCK,
                        PRESENT, alias_key, batch_key, batch_overview, class_summary, deloitte_workbook, find_date,
                        flag_list, match_rows, read_report, session_records, tracker)
from finalscore import SO_FAR, final_scores, load_settings

HEAD = ["S.No", "Batch", "Participant Name", "Deloitte Email ID", "Time in Session", "% of Session", "First Join",
        "Last Leave", "Times Joined", "Total Time in Meeting", "Remarks"]


def daily_report(day="18 Nov 2026", present=(), below=()):
    """A workbook laid out like Simandhar's daily 'Attendance-80pct' report."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["Deloitte | Form 1040 Training: Attendance Report (80% Rule)"])
    ws.append([f"Session date: {day}. Teams attendance exports matched to the attendance form."])
    for title, people, pct in (("80% Attendance", present, 0.97), ("Below 80%", below, 0.31)):
        s = wb.create_sheet(title)
        s.append(HEAD)
        for i, (b, n, e) in enumerate(people, 1):
            s.append([i, b, n, e, 0.16, pct, 46344.37, 46344.54, 1, 0.16, "Matched to form by name"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


ROSTER = [{"student_id": "164001", "name": "Ravi Kumar M", "batch": "Batch-1", "email": "ravim.ext@deloitte.com"},
          {"student_id": "164002", "name": "Asha K S", "batch": "Batch-1", "email": ""},
          {"student_id": "164003", "name": "Meena Rao", "batch": "Batch-1", "email": ""},
          {"student_id": "164004", "name": "Kiran P", "batch": "Batch-2", "email": "kiranp.ext@deloitte.com"},
          {"student_id": "164005", "name": "Zoya Ali", "batch": "Batch-2", "email": ""}]

REPORT = daily_report(present=[("Batch 1", "Ravi Kumar", "ravim.ext@deloitte.com"),       # by email
                               ("Batch 1", "k s asha", "asha.ks.ext@deloitte.com"),        # by name, any order
                               ("Batch 2", "Kiran P", "kiranp.ext@deloitte.com")],
                      below=[("Batch 2", "ZOYA ALI", ""),                                  # by name, no email
                             ("Batch 1", "Guest Trainer", "guest@simandhar.com")])         # not a learner


def test_reads_the_daily_report_and_its_date():
    d, rows = read_report(REPORT, "Deloitte-Form1040-Attendance-80pct-18Nov.xlsx")
    assert d == date(2026, 11, 18) and len(rows) == 5
    assert [r["status"] for r in rows].count(PRESENT) == 3 and rows[0]["pct"] == 97
    assert find_date("Deloitte-Form1040-Attendance-80pct-16Nov.xlsx", year=2026) == date(2026, 11, 16)
    assert find_date("Form 1040 Training conducted on 12th November 2026") == date(2026, 11, 12)
    assert batch_key("Batch 1") == batch_key("Batch-1") == batch_key("batch1")


def test_matches_by_email_then_name_and_marks_the_rest_absent():
    d, rows = read_report(REPORT, "x.xlsx")
    m = match_rows(rows, ROSTER)
    how = {r["name"]: (r["student_id"], r["matched_by"]) for r in m}
    assert how["Ravi Kumar"] == ("164001", "email") and how["k s asha"] == ("164002", "name")
    assert how["ZOYA ALI"] == ("164005", "name") and how["Guest Trainer"] == ("", "")
    recs, unmatched = session_records(d, m, ROSTER)
    st = {r["student_id"]: r["status"] for r in recs}
    assert st == {"164001": PRESENT, "164002": PRESENT, "164004": PRESENT, "164005": BELOW, "164003": ABSENT}
    assert [u["name"] for u in unmatched] == ["Guest Trainer"]


def test_a_manual_link_is_remembered():
    d, rows = read_report(REPORT, "x.xlsx")
    guest = next(r for r in rows if r["name"] == "Guest Trainer")
    m = match_rows(rows, ROSTER, aliases={alias_key(guest): "164003"})
    assert next(r for r in m if r["name"] == "Guest Trainer")["matched_by"] == "linked by hand"


def test_only_batches_in_the_report_get_absent_marks():
    one_batch = daily_report(present=[("Batch 2", "Kiran P", "kiranp.ext@deloitte.com")])
    d, rows = read_report(one_batch, "x.xlsx")
    recs, _ = session_records(d, match_rows(rows, ROSTER), ROSTER)
    assert {r["student_id"] for r in recs} == {"164004", "164005"}         # batch 1 had no class in this file


def _track():
    cfg = load_settings({})
    studs = [dict(s) for s in ROSTER]
    att = []
    for day, present, below in (("18 Nov", REPORT, None), ("19 Nov", daily_report(
            "19 Nov 2026", present=[("Batch 1", "Ravi Kumar", "ravim.ext@deloitte.com"),
                                    ("Batch 2", "Kiran P", "kiranp.ext@deloitte.com")]), None)):
        d, rows = read_report(present, "x.xlsx")
        att += session_records(d, match_rows(rows, studs), studs)[0]
    evs = [{"student_id": "164001", "case_id": "M01", "pct": 0.95, "on_time": 1},
           {"student_id": "164004", "case_id": "M01", "pct": 0.30, "on_time": 1}]
    mcq = [{"student_id": "164001", "test_no": 1, "marks": 45}, {"student_id": "164004", "test_no": 1, "marks": 40}]
    improper = pd.DataFrame([{"Student ID": "164002", "Name": "Asha K S", "Batch": "Batch-1", "Case": "M01",
                              "Problem": "Could not be evaluated", "Details": "Failed - unreadable", "File": "a.pdf",
                              "When": ""}])
    scores = final_scores(studs, evs, mcq, ["M01"], cfg, view=SO_FAR)
    return tracker(studs, att, evs, mcq, ["M01"], improper, scores, cfg), att, studs


def test_tracker_brings_classes_mocks_and_mcqs_together():
    t, att, studs = _track()
    r = t.set_index("Student ID")
    assert (r.loc["164001", "Classes held"], r.loc["164001", "Present (80%+)"], r.loc["164001", "Flags"]) == (2, 2, "")
    assert r.loc["164002", "Improper submissions"] == 1 and FLAG_IMPROPER in r.loc["164002", "Flags"]
    assert FLAG_MOCK not in r.loc["164002", "Flags"]                      # submitted (improperly), so not 'missing'
    assert FLAG_LOW_ATT in r.loc["164002", "Flags"] and r.loc["164002", "Attendance %"] == 50
    assert FLAG_ALL in r.loc["164003", "Flags"]                           # no class, no mock, no MCQ
    assert r.loc["164005", "Below 80%"] == 1 and r.loc["164005", "Attendance %"] == 0
    assert FLAG_MCQ in r.loc["164005", "Flags"] and FLAG_MOCK in r.loc["164005", "Flags"]
    assert FLAG_LOW_PERF in r.loc["164004", "Flags"]                      # 30% on the mock
    assert r.loc["164001", "Class 2026-11-18"] == PRESENT
    ov = batch_overview(t).set_index("Batch")
    assert ov.loc["All batches", "Learners"] == 5 and ov.loc["All batches", FLAG_ALL] == 1
    cs = class_summary(att, studs)
    assert cs[(cs["Date"] == "2026-11-18") & (cs["Batch"] == "Batch-1")]["Attendance %"].iloc[0] == 66.7
    assert list(flag_list(t, FLAG_IMPROPER)["Student ID"]) == ["164002"]


def test_deloitte_workbook_has_a_sheet_per_concern_and_shades_improper_submissions():
    t, att, studs = _track()
    wb = openpyxl.load_workbook(io.BytesIO(deloitte_workbook(t, class_summary(att, studs))))
    assert wb.sheetnames == ["Summary", "All learners", FLAG_LOW_ATT, FLAG_MOCK, FLAG_IMPROPER, FLAG_MCQ,
                             FLAG_LOW_PERF, FLAG_ALL, "Class-wise"]
    ws = wb["All learners"]
    assert "Simandhar" in ws["A1"].value and ws["A4"].value == "Student ID"
    shaded = {row[0].value for row in ws.iter_rows(min_row=5) if row[0].fill.fgColor.rgb.endswith("F7ECEF")}
    assert shaded == {"164002"}


def test_a_compiled_sheet_with_a_date_column_gives_one_class_per_date():
    from attendance import read_reports
    notes = pd.DataFrame({"Notes": ["Upload the Attendance sheet (Date, Batch, Student ID, Name, Email, Status)"]})
    att = pd.DataFrame({"Date": ["2026-11-12", "2026-11-12", "2026-11-16"], "Batch": ["Batch 1"] * 3,
                        "Student ID": ["", "", ""], "Name": ["Ravi Kumar", "Asha K S", "Ravi Kumar"],
                        "Email": ["ravim.ext@deloitte.com", "", "ravim.ext@deloitte.com"],
                        "Status": [PRESENT, ABSENT, BELOW], "% of Session": [97.0, None, 40.0]})
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        notes.to_excel(xw, "Notes", index=False)                      # a note mentioning the headers is skipped
        att.to_excel(xw, "Attendance", index=False)
    res = read_reports(buf.getvalue(), "compiled.xlsx")
    assert [(d, [r["status"] for r in rows]) for d, rows in res] == [
        (date(2026, 11, 12), [PRESENT, ABSENT]), (date(2026, 11, 16), [BELOW])]
    recs, _ = session_records(res[0][0], match_rows(res[0][1], ROSTER), ROSTER)
    assert {r["student_id"]: r["status"] for r in recs if r["batch"] == "Batch-1"}["164001"] == PRESENT
    assert len(read_reports(REPORT, "daily.xlsx")) == 1                # the daily report still works


def test_readiness_groups_learners_by_concerns():
    from attendance import ATTENTION, ON_TRACK, URGENT, readiness
    assert readiness("") == ON_TRACK
    assert readiness(FLAG_MCQ) == ATTENTION
    assert readiness(f"{FLAG_MCQ}, {FLAG_LOW_PERF}") == URGENT
    assert readiness(FLAG_ALL) == URGENT
    t, _, _ = _track()
    r = t.set_index("Student ID")
    assert r.loc["164001", "Readiness"] == ON_TRACK and r.loc["164003", "Readiness"] == URGENT


def test_programme_report_for_deloitte_has_the_big_picture_and_no_integrity():
    import io as _io

    from pypdf import PdfReader

    from deloitte_pdf import deloitte_report_pdf, programme_data
    t, att, studs = _track()
    cfg = load_settings({})
    evs = [dict(e, batch=b) for e in [{"student_id": "164001", "case_id": "M01", "pct": 0.95, "on_time": 1},
                                      {"student_id": "164004", "case_id": "M01", "pct": 0.30, "on_time": 1}]
           for b in [next(s["batch"] for s in studs if s["student_id"] == e["student_id"])]]
    mcq = [{"student_id": "164001", "test_no": 1, "marks": 45}, {"student_id": "164004", "test_no": 1, "marks": 40}]
    data = programme_data(t, studs, evs, mcq, ["M01"], {"M01": {"title": "Mock 1"}}, cfg, class_summary(att, studs))
    allb = data["batches"].set_index("Batch").loc["All batches"]
    assert allb["Learners"] == 5 and allb["On track"] + allb["Needs attention"] + allb["Needs urgent attention"] == 5
    assert "Integrity flags" not in data["batches"].columns
    text = "".join(p.extract_text() for p in PdfReader(_io.BytesIO(deloitte_report_pdf(data, cfg))).pages)
    assert "Programme Progress Report" in text and "Needs urgent attention" in text
    assert "164003" not in text and "Where we need" not in text   # big picture only: no names, no asks
    assert "integrity" not in text.lower() and "copied" not in text.lower() and "At risk" not in text


# ------------------------------------------------------------------ attendees who are not on the roster
from attendance import outside_records, outside_summary, report_batches  # noqa: E402


def _row(name, email, batch, status="Present", sid=""):
    return {"name": name, "email": email, "batch": batch, "status": status, "pct": 90.0, "student_id": sid}


def test_unmatched_attendees_become_outside_records_with_report_id():
    roster = [{"student_id": "164001", "name": "Asha Rao", "batch": "Batch-1", "email": "asha.ext@deloitte.com"}]
    rows = [_row("Asha Rao", "asha.ext@deloitte.com", "Batch 1"),
            _row("Guest One", "guest1.ext@deloitte.com", "Batch 1", sid="164999"),
            _row("Guest One", "guest1.ext@deloitte.com", "Batch 1", status="Below 80%"),   # joined twice
            _row("No Mail", "", "Batch 1", status="Below 80%")]
    recs, unmatched = session_records("2026-12-01", match_rows(rows, roster), roster)
    assert [r["student_id"] for r in recs] == ["164001"]            # roster records untouched
    out = {r["person_key"]: r for r in outside_records("2026-12-01", unmatched)}
    assert set(out) == {"guest1.ext@deloitte.com", "name:mail no"}
    g = out["guest1.ext@deloitte.com"]
    assert g["status"] == "Present" and g["report_id"] == "164999" and g["batch"] == "Batch 1"
    assert report_batches(rows) == ["Batch 1"]


def test_outside_summary_links_counts_and_classes_held():
    roster_att = [{"session_date": d, "student_id": "164001", "batch": "Batch-1", "status": "Present"}
                  for d in ("2026-11-28", "2026-11-29", "2026-12-01")]
    o = [{"session_date": "2026-11-29", "person_key": "g@x.com", "batch": "Batch 1", "status": "Present",
          "source_name": "Guest", "source_email": "g@x.com", "report_id": ""},
         {"session_date": "2026-12-01", "person_key": "g@x.com", "batch": "Batch 1", "status": "Below 80%",
          "source_name": "Guest", "source_email": "g@x.com", "report_id": ""},
         {"session_date": "2026-12-01", "person_key": "h@x.com", "batch": "Batch 1", "status": "Present",
          "source_name": "Hari", "source_email": "h@x.com", "report_id": ""},
         {"session_date": "2026-12-01", "person_key": "r@x.com", "batch": "Batch 1", "status": "Present",
          "source_name": "On Roster Now", "source_email": "r@x.com", "report_id": "164001"}]
    by_id, unlinked = outside_summary(o, {"g@x.com": "164777"}, roster_att, ["164001"])
    assert set(by_id) == {"164777"}                                  # the roster learner's row is not counted
    g = by_id["164777"]
    assert (g["Classes attended"], g["Left early"], g["Classes held"], g["Attendance %"]) == (1, 1, 3, 33.3)
    assert [u["Email"] for u in unlinked] == ["h@x.com"] and unlinked[0]["Classes attended"] == 1


def test_outside_learners_are_rated_like_roster_learners():
    from attendance import UNKNOWN_BATCH, outside_learners, tracker
    from finalscore import SO_FAR, final_scores, load_settings
    cfg = load_settings({})
    roster = [{"student_id": "164001", "name": "Asha", "batch": "Batch-1", "email": "a@x.com"}]
    roster_att = [{"session_date": d, "student_id": "164001", "batch": "Batch-1", "status": "Present"}
                  for d in ("2026-11-28", "2026-11-29", "2026-12-01")]
    o_att = [{"session_date": "2026-11-29", "person_key": "g@x.com", "batch": "Batch 1", "status": "Present",
              "source_name": "Guest", "source_email": "g@x.com", "report_id": ""},
             {"session_date": "2026-12-01", "person_key": "g@x.com", "batch": "Batch 1", "status": "Below 80%",
              "source_name": "Guest", "source_email": "g@x.com", "report_id": ""}]
    studs, recs = outside_learners(["164777", "164888", "164001"], {"164888": "Noclass"}, o_att,
                                   {"g@x.com": "164777"}, roster)
    by = {s["student_id"]: s for s in studs}
    assert set(by) == {"164777", "164888"}                         # roster learner left out
    assert by["164777"]["batch"] == "Batch-1" and by["164777"]["name"] == "Guest"   # roster's batch name
    assert by["164888"]["batch"] == UNKNOWN_BATCH
    evs = [{"student_id": "164001", "case_id": "M01", "pct": .9, "on_time": 1},
           {"student_id": "164001", "case_id": "M02", "pct": .9, "on_time": 1},
           {"student_id": "164777", "case_id": "M01", "pct": .8, "on_time": 1},
           {"student_id": "164888", "case_id": "M02", "pct": .7, "on_time": 0}]
    mcq = [{"student_id": "164001", "test_no": 1, "marks": 40}, {"student_id": "164888", "test_no": 1, "marks": 30}]
    fc = ["M01", "M02"]
    due = {UNKNOWN_BATCH: (["M01", "M02"], [1])}
    allst = [dict(s) for s in roster] + studs
    sc = final_scores(allst, evs, mcq, fc, cfg, view=SO_FAR, due_override=due)
    t = tracker(allst, roster_att + recs, evs, mcq, fc, None, sc, cfg, due_override=due).set_index("Student ID")
    g, n = t.loc["164777"], t.loc["164888"]
    assert (g["Classes held"], g["Present (80%+)"], g["Below 80%"], g["Attendance %"]) == (3, 1, 1, 33.3)
    assert (g["Mocks due"], g["Mocks evaluated"], g["MCQ tests held"], g["MCQ tests taken"]) == (2, 1, 1, 0)
    assert "Missed mock returns" in g["Flags"] and "Missed MCQ tests" in g["Flags"]
    assert (n["Classes held"], n["Mocks due"], n["Mocks evaluated"], n["MCQ tests taken"]) == (0, 2, 1, 1)
    assert pd.isna(n["Attendance %"])
