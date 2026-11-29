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
           fp("S02", "file", "8bd73be116e7902b" + "0" * 16, "S02/Form_1040.pdf (491,003 bytes)")]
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
    res = analyse(EV, [], mis)
    lv = levels(res)
    assert lv["S01"] == "Review" and lv["S10"] == "No concerns"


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
    mis = [{"student_id": s, "case_id": "M03", "form": "SCH 1", "line": "3", "student_value": 17000, "result": "Wrong",
            "needs_review": False} for s in ("S01", "S02")]
    res = analyse(EV, fps, mis)
    p = res["pairs"].iloc[0]
    assert p["Score"] == 100 and "identical wrong" not in p["Evidence"] and "Every box" not in p["Evidence"]
    assert "the 1 wrong entry are identical too" in p["Evidence"] or "1 wrong entry" in p["Evidence"]
    assert set(res["evidence"]["Signal"]) >= {"Exactly the same PDF file", "Same answers"}
    assert "Same wrong entry" not in set(res["evidence"]["Signal"])
