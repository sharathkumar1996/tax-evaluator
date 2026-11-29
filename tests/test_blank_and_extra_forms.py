"""Empty multi-line boxes drawn with a non-breaking space read as blank; extra copies / unneeded forms are
listed but never deducted."""
import io

from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject, NameObject

from grader_core import AnswerKey, grade, summarise
from readers import read_return

FIX = "tests/fixtures/"


def _nbsp_in_multiline_boxes(path):
    w = PdfWriter(clone_from=path)
    for p in w.pages:
        for r in p.get("/Annots", []):
            a = r.get_object()
            if int(a.get("/Ff", 0)) & 4096:
                s = DecodedStreamObject()
                s.set_data(b"/Tx BMC BT /HelveticaLTStd-Bold 8 Tf 2 14 Td (\xa0) Tj ET EMC")
                s.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form"),
                          NameObject("/BBox"): ArrayObject([FloatObject(0)] * 4)})
                a[NameObject("/AP")] = DictionaryObject({NameObject("/N"): w._add_object(s)})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_box_showing_only_a_non_breaking_space_is_blank():
    ret = read_return([("f8949.pdf", _nbsp_in_multiline_boxes(FIX + "f8949_2025_blank.pdf"))])
    assert [f for f in ret.all_fields() if f["value"] not in ("", None, 0)] == []


def _key(steps, unexpected=1.0):
    from grader_core import load_key
    from make_keys import build
    p = "/tmp/_k.xlsx"
    build("T01", "t", 2025, steps, unexpected=unexpected, path=p)
    return load_key(open(p, "rb").read())


def _probe(blank):
    """Short field name of each numbered line on a blank form."""
    from pypdf import PdfReader
    from tests.helpers import _short, fill
    names = []
    for p in PdfReader(io.BytesIO(blank)).pages:
        for r in p.get("/Annots", []):
            a = r.get_object()
            ft = a.get("/FT") or (a["/Parent"].get_object().get("/FT") if a.get("/Parent") else None)
            if ft == "/Tx" and _short(a) not in names:
                names.append(_short(a))
    text = {n: str(10001 + i) for i, n in enumerate(names)}
    inv = {v: k for k, v in text.items()}
    got = read_return([("p.pdf", fill(blank, text=text))]).all_fields()
    return {f["line"]: inv[str(int(f["value"]))] for f in got if str(f["value"]).replace(".0", "") in inv}


def test_extra_copy_and_unneeded_form_are_listed_not_deducted():
    from tests.helpers import fill
    s2 = open(FIX + "f1040s2_2025_blank.pdf", "rb").read()
    se = open(FIX + "f1040sse_2026_blank.pdf", "rb").read()
    m2, mse = _probe(s2), _probe(se)
    ret = read_return([("a.pdf", fill(s2, text={m2["4"]: "2,444"})),
                       ("b.pdf", fill(s2, text={m2["4"]: "2,445", m2["21"]: "2,445"})),     # second copy
                       ("c.pdf", fill(se, text={mse["12"]: "2,444"}))])                     # form not in the key
    key = _key([(1, "Tax", "Schedule 2", "4", "SE tax", 2444, 10, 1, "")])
    rows = grade(ret, key)
    assert sum(r["Result"] == "Unexpected entry" for r in rows) == 0
    xtra = {r["Form"]: r for r in rows if r["Result"] == "Extra form"}
    assert set(xtra) == {"SCH 2 #2", "SCH SE"} and all(r["Awarded"] == 0 for r in xtra.values())
    assert summarise(rows)[1] == 10


def test_6251_is_not_read_as_schedule_1a_or_d():
    from grader_core import _identify

    class P:   # a page whose text mentions schedules mid-line, as Form 6251 does
        width, height = 600, 800
        def __init__(self, t): self.t = t
        def crop(self, box): return self
        def extract_text(self): return self.t
    assert _identify(P("Form 6251 (2025) Page 2\n13 Enter the amount from Schedule D (Form 1040), line 19"))[0] == "6251"
    assert _identify(P("2a If filing Schedule 1-A (Form 1040), enter line 38\nForm 6251"))[0] == "6251"
    assert _identify(P("SCHEDULE D\n(Form 1040)\nCapital Gains and Losses"))[0] == "SCH D"
