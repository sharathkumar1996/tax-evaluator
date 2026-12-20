"""False positives found on the real Mock 3 batch: IRS template IDs, unfilled blank forms, chance timestamps,
common/cascading mistakes. None of them may flag students; a genuinely shared file must."""
from integrity import IRS_FORM_IDS, analyse, fingerprints

EV = [{"student_id": s, "case_id": "M03", "name": s, "batch": "B1"} for s in [f"S{i:02d}" for i in range(40)]]


def fp(sid, kind, value, detail):
    return {"student_id": sid, "case_id": "M03", "kind": kind, "value": value, "detail": detail}


def saves(sids, when="2026-11-28T17:{m:02d}:00"):
    return [fp(s, "saved_at", when.format(m=i % 60), f"{s}/f1040.pdf") for i, s in enumerate(sids)]


def levels(res):
    return dict(zip(res["students"]["Student ID"], res["students"]["Integrity"]))


def test_irs_form_id_is_never_evidence():
    irs = sorted(IRS_FORM_IDS)[0]
    fps = saves(["S01", "S02"]) + [fp("S01", "xmp_instance", irs, "S01/f1040.pdf"),
                                   fp("S02", "xmp_instance", irs, "S02/f1040.pdf")]
    assert analyse(EV, fps, [])["pairs"].empty


def test_id_on_a_file_saved_far_from_the_mock_is_template():
    others = saves([f"S{i:02d}" for i in range(3, 30)])
    old = [fp("S01", "saved_at", "2026-01-02T13:24:31", "S01/f1040.pdf"),
           fp("S02", "saved_at", "2026-01-02T13:24:31", "S02/f1040.pdf")]
    fps = others + old + [fp("S01", "save_id", "abc123", "S01/f1040.pdf"), fp("S02", "save_id", "abc123", "S02/f1040.pdf")]
    assert analyse(EV, fps, [])["pairs"].empty


def test_id_shared_by_a_large_part_of_the_class_is_template():
    sids = [f"S{i:02d}" for i in range(20)]
    fps = saves(sids) + [fp(s, "xmp_instance", "uuid:shared", f"{s}/f1040.pdf") for s in sids]
    assert analyse(EV, fps, [])["pairs"].empty


def test_students_own_shared_save_id_is_evidence():
    fps = saves([f"S{i:02d}" for i in range(30)]) + [fp("S01", "save_id", "own-save", "S01/f1040.pdf"),
                                                    fp("S02", "save_id", "own-save", "S02/f1040.pdf")]
    res = analyse(EV, fps, [])
    assert levels(res)["S01"] == "Very likely copied" and levels(res)["S03"] == "No concerns"
    ev = res["evidence"]
    assert (ev["Signal"].str.contains("save ID")).any() and ev["What it means"].str.len().gt(20).all()


def test_identical_filled_file_is_evidence_with_hash_shown():
    fps = [fp("S01", "file", "8bd73be116e7902b" + "0" * 16, "S01/Form_1040.pdf (491,003 bytes)"),
           fp("S02", "file", "8bd73be116e7902b" + "0" * 16, "S02/Form_1040.pdf (491,003 bytes)"),
           fp("S01", "saved_at", "2026-11-28T17:46:31", "S01/Form_1040.pdf"),     # a student's save in the mock
           fp("S02", "saved_at", "2026-11-28T17:46:31", "S02/Form_1040.pdf")]
    res = analyse(EV, fps, [])
    assert res["pairs"].iloc[0]["Score"] == 100
    assert "SHA-256 starts 8bd73be116e7902b" in res["evidence"].iloc[0]["Value"]


def test_same_second_save_alone_is_not_likely():
    fps = saves(["S01", "S02"], when="2026-11-28T17:46:31") + [
        fp("S01", "meta", "m1", "S01/f1040.pdf: last saved"), fp("S02", "meta", "m1", "S02/f1040.pdf: last saved")]
    lv = levels(analyse(EV, fps, []))
    assert lv["S01"] in ("No concerns", "Review")


def test_shared_mistakes_alone_are_review_at_most_and_common_ones_ignored():
    mis = [{"student_id": s, "case_id": "M03", "form": "SCH D", "line": l, "student_value": v, "result": "Wrong",
            "needs_review": False} for s in ("S01", "S02") for l, v in (("9 (d)", 5600), ("9 (e)", 3400), ("9 (h)", 2200))]
    mis += [{"student_id": f"S{i:02d}", "case_id": "M03", "form": "1040", "line": "16", "student_value": 5492,
             "result": "Wrong", "needs_review": False} for i in range(10, 25)]
    res = analyse(EV, [], mis, evidence=["Some rare mistakes shared"])
    lv = levels(res)
    assert lv["S01"] == "Review" and lv["S10"] == "No concerns"


def _ev_marks(scores):
    return [{"student_id": s, "case_id": "M03", "name": s, "batch": "B1" if s < "S30" else "B2",
             "score": scores.get(s, 100.0), "out_of": 100.0} for s in [f"S{i:02d}" for i in range(40)]]


def _mis(sid, items):
    return [{"student_id": sid, "case_id": "M03", "form": f, "line": l, "student_value": v, "result": "Wrong",
             "needs_review": False} for f, l, v in items]


RARE = [("SCH 1", "3", 17000), ("SCH 1", "15", 1201), ("SCH 2", "4", 2402)]


def test_every_mistake_identical_with_same_marks_is_strongest():
    ev = _ev_marks({"S01": 88.0, "S02": 88.0})
    res = analyse(ev, [], _mis("S01", RARE) + _mis("S02", RARE))
    p = res["pairs"].iloc[0]
    assert p["Level"] == "Very likely copied" and "both scored 88/100" in p["Evidence"]
    assert (res["evidence"]["Note"].str.contains("made by 2 of 40")).any()


def test_every_mistake_identical_different_marks_is_likely():
    ev = _ev_marks({"S01": 88.0, "S02": 87.0})
    p = analyse(ev, [], _mis("S01", RARE) + _mis("S02", RARE))["pairs"].iloc[0]
    assert p["Level"] == "Likely copied"


def test_partly_different_mistakes_not_flagged_by_default():
    ev = _ev_marks({})
    res = analyse(ev, [], _mis("S01", RARE) + _mis("S02", RARE[:2] + [("1040", "16", 5492)]))
    assert res["pairs"].empty


def test_common_mistake_set_is_not_evidence():
    ev = _ev_marks({})
    common = [("1040", "16", 5492), ("1040", "24", 7936)]
    res = analyse(ev, [], [m for i in range(1, 16) for m in _mis(f"S{i:02d}", common)])
    assert res["pairs"].empty


def test_filters_min_level_same_batch_and_min_mistakes():
    ev = _ev_marks({"S01": 88.0, "S02": 88.0, "S03": 70.0, "S35": 70.0})
    other = [("SCH C", "1", 18000), ("SCH C", "31", 15700)]
    mis = _mis("S01", RARE) + _mis("S02", RARE) + _mis("S03", other) + _mis("S35", other)
    assert len(analyse(ev, [], mis)["pairs"]) == 2                                    # S01-S02 and S03-S35
    assert len(analyse(ev, [], mis, same_batch=True)["pairs"]) == 1                   # S35 is in B2
    assert len(analyse(ev, [], mis, min_mistakes=3)["pairs"]) == 1
    assert len(analyse(ev, [], mis, evidence=["Identical file"])["pairs"]) == 0
    assert "Same batch only" in analyse(ev, [], mis, same_batch=True)["filters"]


def test_unfilled_blank_form_gives_no_file_fingerprint():
    blank = open("tests/fixtures/f8949_2025_blank.pdf", "rb").read()

    class R:
        format_name = "IRS fillable forms"
    kinds = {k for k, _, _ in fingerprints([("f8949.pdf", blank)], R())}
    assert "file" not in kinds and "xmp_instance" not in kinds and "save_id" not in kinds


def test_same_file_answers_not_counted_again():
    h = "ab" * 16
    fps = [fp("S01", "file", h, "S01/f1040.pdf (1 bytes)"), fp("S02", "file", h, "S02/f1040.pdf (1 bytes)"),
           fp("S01", "all_entries", "e", "110 boxes"), fp("S02", "all_entries", "e", "110 boxes")]
    fps += saves(["S01", "S02"], when="2026-11-28T17:46:31")
    mis = [{"student_id": s, "case_id": "M03", "form": "SCH 1", "line": "3", "student_value": 17000, "result": "Wrong",
            "needs_review": False} for s in ("S01", "S02")]
    res = analyse(EV, fps, mis)
    p = res["pairs"].iloc[0]
    assert p["Score"] == 100 and "not counted again" in p["Evidence"] and "Every box" not in p["Evidence"]
    assert "share 1 identical wrong entry" in p["Evidence"]
    assert set(res["evidence"]["Signal"]) >= {"Exactly the same PDF file", "Same answers"}
    assert "Same wrong entry" not in set(res["evidence"]["Signal"])


def test_identical_set_of_common_cascade_mistakes_is_chance():
    """Real case: skipping QBI changes 9 lines; 7-16 of 75 students did it, two matched exactly by chance."""
    ev = _ev_marks({"S01": 85.0, "S02": 85.0})
    cascade = [("1040", l, v) for l, v in (("13a", 0), ("14", 15750), ("15", 49328), ("16", 5492), ("37", 3760))]
    mis = _mis("S01", cascade) + _mis("S02", cascade)
    mis += [m for i in range(3, 12) for m in _mis(f"S{i:02d}", cascade + [("1040", "38", i)])]
    assert analyse(ev, [], mis)["pairs"].empty


# ---- identical content without a student's save (filled in a browser: same values -> same bytes)
IRS_DAY = "2025-11-03T17:36:50"          # the IRS's own date: the student's program recorded no save


def _same_schedule_b(extra=()):
    h = "cd" * 16
    fps = [fp("S01", "file", h, "S01/Schedule B.pdf (148,288 bytes)"), fp("S02", "file", h, "S02/Schedule B.pdf (148,288 bytes)"),
           fp("S01", "saved_at", IRS_DAY, "S01/Schedule B.pdf"), fp("S02", "saved_at", IRS_DAY, "S02/Schedule B.pdf")]
    return fps + saves([f"S{i:02d}" for i in range(3, 30)]) + list(extra)


def test_identical_correct_file_without_student_save_is_only_review():
    res = analyse(EV, _same_schedule_b(), [])
    p = res["pairs"].iloc[0]
    assert p["Level"] == "Review" and p["Score"] == 30 and "check by hand" in p["Evidence"]
    assert "no save made by a student" in " ".join(res["evidence"]["What it means"])


def test_identical_file_without_student_save_but_shared_mistakes_still_flags():
    mis = [{"student_id": s, "case_id": "M03", "form": "SCH B", "line": l, "student_value": v, "result": "Wrong",
            "needs_review": False} for s in ("S01", "S02") for l, v in (("1", 999), ("4", 1234), ("5", 77))]
    p = analyse(EV, _same_schedule_b(), mis)["pairs"].iloc[0]
    # 50 for the same content + 'every mistake identical and the same marks' (95) - the answers now count
    assert p["Level"] == "Very likely copied" and "share 3 wrong entries" in p["Evidence"]


def test_saved_over_file_needs_a_student_save_in_the_matched_version():
    h = "ef" * 16
    base = saves([f"S{i:02d}" for i in range(3, 30)])
    old_fmt = [fp("S01", "filled", h, "S01/f1040sb.pdf (save 1 of 1)"),
               fp("S02", "filled", h, "S02/Schedule B.pdf (save 1 of 2)"),
               fp("S01", "history", "x", "S01/f1040sb.pdf: save 1 on 03 Nov 2025 17:36:50 +00:00 with Designer 6.5"),
               fp("S02", "history", "y", "S02/Schedule B.pdf: save 1 on 03 Nov 2025 17:36:50 +00:00 with Designer 6.5; "
                                         "save 2 on 28 Nov 2026 17:13:54 +00:00 with Designer 6.5")]
    p = analyse(EV, base + old_fmt, [])["pairs"].iloc[0]
    assert p["Level"] == "Review" and "saved over" in p["Evidence"]
    new_fmt = [fp("S01", "filled", h, "S01/f1040sb.pdf (save 2 of 2; saved 2026-11-28T17:40:00)"),
               fp("S02", "filled", h, "S02/Schedule B.pdf (save 2 of 3; saved 2026-11-28T17:40:00)")]
    p = analyse(EV, base + new_fmt, [])["pairs"].iloc[0]
    assert p["Level"] == "Very likely copied" and p["Score"] == 100


def test_marks_shown_in_pairs_groups_and_students():
    ev = [dict(e, score=80.0 if e["student_id"] in ("S01", "S02") else 70.0, out_of=100.0) for e in EV]
    fps = [fp("S01", "file", "ab" * 16, "S01/f1040.pdf (1 bytes)"), fp("S02", "file", "ab" * 16, "S02/f1040.pdf (1 bytes)")]
    res = analyse(ev, fps + saves(["S01", "S02"]), [])
    p = res["pairs"].iloc[0]
    assert (p["Marks A"], p["Marks B"]) == ("80/100", "80/100")
    assert res["groups"].iloc[0]["Marks"] == "S01: 80/100, S02: 80/100"
    st = res["students"].set_index("Student ID")
    assert st.loc["S01", "Marks"] == "M03: 80/100" and st.loc["S05", "Marks"] == ""
