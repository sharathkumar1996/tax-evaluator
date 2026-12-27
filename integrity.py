"""
integrity.py - checks for copying and other academic dishonesty.

Two halves:

1. ``fingerprints(files, ret)`` runs when a return is evaluated and records small, anonymous
   "fingerprints" of it (hashes, PDF properties, typing habits). Nothing else of the file is kept.

2. ``analyse(...)`` compares every pair of returns of the same case (across all batches) and
   explains, in plain words, what links them.

Evidence used (strongest first)
-------------------------------
File evidence - survives renaming the file and changing the student ID:
  * file        exactly the same PDF bytes
  * filled      one file contains the other's filled-in work: PDF viewers usually save changes by
                appending to the file, so a file saved over another student's file still carries
                that student's version inside it
  * save_id / xmp_instance
                the internal ID a PDF viewer writes when it saves; only used when the viewer
                changed it after the blank form was downloaded
  * doc_id      the original document ID of a printed PDF (only in returns marked before
                printed PDFs were refused)
  * meta        identical created + saved time stamps (to the second) and software
  * author      the computer user name in the file properties (printed PDFs, as above)
  * saved_at    saved within 2 minutes of each other (weak - could be the same lab session)
Answer evidence:
  * shared wrong answers: the same WRONG value on the same line. Weighted by rarity: a mistake
    many students make is a common misconception, not evidence; the same unusual figure is.
  * all_entries every box identical, including how numbers and names were typed
  * style_zero  typed "0" in exactly the same set of boxes (others leave them blank)
  * style_text  identical text entries, including capitalisation and spacing
Trainer evidence:
  * a student file built on the trainer's own correct return ("file" / "filled" match)

Template guard: values that every downloaded blank form carries (the IRS's own author, dates,
document IDs) are not evidence. They are ignored when the trainer's file has the same value, when
more than a third of the case's returns share them, or (save IDs) when the viewer never changed them.
"""
import hashlib
import io
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import pandas as pd
from pypdf import PdfReader

TRAINER = "#TRAINER"

LEVELS = [(90, "Very likely copied"), (60, "Likely copied"), (30, "Review")]
SIGNALS = {   # kind: (points, plain-language evidence)
    "file": (100, "Exactly the same PDF file"),
    "filled": (100, "One file contains the other's filled-in work (saved over another student's file)"),
    "save_id": (90, "Same PDF save ID - the same saved copy of the form"),
    "xmp_instance": (90, "Same PDF save ID (XMP) - the same saved copy of the form"),
    "doc_id": (60, "Same original PDF document ID - printed from the same file"),
    "xmp_document": (60, "Same original PDF document ID (XMP)"),
    # Supporting signals: they happen by chance too (two of 75 students save in the same second about
    # 20 times in one mock; two fully correct returns typed the same way are identical), so on their own
    # they never reach 'Likely copied'.
    "meta": (15, "Saved in the same second with the same software"),
    "all_entries": (30, "Every box identical, including how numbers and names were typed"),
    "author": (25, "Same computer user name in the file properties"),
    "style_zero": (15, "Typed 0 in exactly the same boxes that others leave blank"),
    "style_text": (15, "Identical text entries, including capitalisation and spacing"),
    "same_mistakes_marks": (95, "Every mistake identical and the same marks"),
    "same_mistakes": (65, "Every mistake identical"),
    # An identical (or saved-over) file whose shared content carries no save made by a student during the mock:
    # a browser can write the same bytes for the same typed values, so on its own it only asks for a review.
    "same_content": (30, "Same file contents, but no student save recorded in them"),
}
SAME_CONTENT_POINTS = 30         # same content, no student save, no shared wrong entries: 'Review'
SAME_CONTENT_WRONG_POINTS = 50   # ... and the two returns share wrong entries: answer evidence is added on top
# Evidence a user can switch on/off when making the report (label -> kinds)
EVIDENCE_TYPES = {
    "Identical file": ("file", "same_content"),
    "File saved over another student's work": ("filled", "same_content"),
    "Same save ID (the student's own save)": ("save_id", "xmp_instance", "doc_id", "xmp_document"),
    "Every mistake identical + same marks": ("same_mistakes_marks",),
    "Every mistake identical": ("same_mistakes",),
    "Some rare mistakes shared": ("wrong",),
    "Saved in the same second / within 2 minutes": ("meta", "close_save"),
    "Typing style (zeros, text, every box)": ("style_zero", "style_text", "all_entries"),
    "Same computer user name (printed PDFs)": ("author",),
}
DEFAULT_EVIDENCE = ["Identical file", "File saved over another student's work", "Same save ID (the student's own save)",
                    "Every mistake identical + same marks", "Every mistake identical"]
MIN_LEVEL = {"Review": 30, "Likely copied": 60, "Very likely copied": 90}
FILE_KINDS = {"file", "filled", "save_id", "xmp_instance", "doc_id", "xmp_document", "meta", "author"}
ANSWER_KINDS = ("wrong", "all_entries", "style_zero", "style_text", "same_mistakes", "same_mistakes_marks")   # follow automatically from a shared file
TRAINER_KINDS = {"file", "filled"}              # content proof only; the rest may be template values
TRAINER_TEXT = {"file": "Exactly the trainer's correct-return PDF",
                "filled": "Built on the trainer's filled-in correct return"}
WHY = {   # what each signal means, for the evidence pages
    "file": "The two PDFs are byte-for-byte identical, and the file carries a save made by a student during the "
            "mock. Forms filled in and saved separately never are: every save writes its own time stamp and ID. "
            "Check it yourself: in Windows run  certutil -hashfile \"<file>\" SHA256  on "
            "both files - the codes start with the same characters shown here.",
    "filled": "One student's file contains, inside its own save history, a save that is byte-identical to the other "
              "student's filled-in form, and that form carries a save made by a student during the mock: the file "
              "was opened from the other student's copy and saved again.",
    "same_content": "The file contents are identical, but they carry no save made by a student during the mock (only "
                    "the IRS's own dates): the form was probably filled in a browser, which can write exactly the same "
                    "bytes when two students type exactly the same values. So the match alone does not prove the file "
                    "was shared. It counts as strong evidence only together with shared wrong entries; with fully "
                    "correct entries it is listed for review - open both files and check by hand.",
    "save_id": "The internal save ID a PDF program writes each time it saves a file is the same in both files, and "
               "the IRS blank form does not carry it - so both files come from the same saved copy.",
    "xmp_instance": "The save ID (XMP) a PDF program writes each time it saves is the same in both files, and the "
                    "IRS blank form does not carry it - so both files come from the same saved copy.",
    "doc_id": "Same original document ID: printed from the same file.",
    "xmp_document": "Same original document ID (XMP): printed from the same file.",
    "meta": "Both files record the same 'last saved' second, with the same software (the IRS's own time stamps "
            "are excluded). Supporting only: in a lab two students save in the same second by chance.",
    "author": "Same computer user name in the file properties.",
    "all_entries": "Every filled-in box is identical, including how numbers and names were typed (commas, spaces, "
                   "capitals). Supporting only: two fully correct returns typed the same way are identical too.",
    "style_zero": "Both typed 0 in exactly the same set of boxes that other students leave blank (supporting only).",
    "style_text": "Every text entry is typed identically, including capitals and spacing (supporting only).",
    "wrong": "The same wrong figure on the same line. Only mistakes that few students made count: a mistake many "
             "students make is a shared misunderstanding, not copying. Supporting evidence only.",
    "close_save": "Saved within two minutes of each other (weak: could be the same lab session).",
}
WRONG_MAX = 45          # shared mistakes alone: 'Review' at most (one wrong choice often changes several lines)
CLOSE_SAVE_SECONDS = 120
EXAM_WINDOW_DAYS = 10
# IDs inside the official IRS blank forms (every save the IRS made before publishing). They are the same
# for every student who downloaded the form, so they are never evidence. Others are caught because many
# students share them.
IRS_FORM_IDS = frozenset({
    '\x02Fÿ¢\x15º‹¿ﬂäì‚Y¢Ö¬',
    '\x04{Á¢IQåŽGL½èÞ†3Ž',
    '\x0bò\x06÷¶t×C·Û⁄¯¿YÕ}',
    '1655bc95a73a69fab9f3580d40d5e165',
    '23f8746fa1485145b420bf447f79fe58',
    '247fa8a56fc5af4e81a335ae131fce3e',
    '36bf0a770194f541925db78c162d57d5',
    '5a3c7fb4a95ccb4e83c90d431edc1244',
    '82ad8b807465b835a50b68c364d3d4d0',
    '97bc889ff9857a47be11159ce5fc13d1',
    'O¬\x0cÀ/}nAıí‘ž\x03EÁø',
    'WÄ(ô\x08\x02KE‘:Fÿ››n¯',
    'bcba441c8f92de00c119d86eb7db5749',
    'c60fa414e87e004293d9b70f680683b1',
    'ec0f08c426880642a8443d2ee22bf000',
    'lS¤Ö˛ŁﬁKŁž¬YÜÌe¡',
    'rL\x13a†Ú=Nj±ˇÌA\x17¯ê',
    'uuid:0e4574f5-20ad-4e04-8c2c-41912987547a',
    'uuid:137713b3-5416-401b-a32e-188461033172',
    'uuid:19af69d4-541b-4298-b6d9-63d824c24ac5',
    'uuid:2d749f9b-53fc-4806-bd57-347c614a679f',
    'uuid:3da10ad4-2614-4fa7-9009-7b30d918d7c2',
    'uuid:4429780b-5740-4b85-b1be-2be9151547f5',
    'uuid:44cf028c-0ea8-4bcf-9b97-33733f72152d',
    'uuid:46ec58a3-99f5-42a8-9f8b-e4389b4f5703',
    'uuid:4bd5552a-2cbf-48b3-9471-5b5a2d650364',
    'uuid:504c0f41-6681-47d8-8442-4ca75dbf1211',
    'uuid:5565cb9c-8459-4164-87bd-6fa59434c64f',
    'uuid:58d84ff4-4b68-4223-805b-2569024e55dd',
    'uuid:5b58291d-62ad-45cf-83a4-3066638d6944',
    'uuid:5d7e41a4-07e2-4272-8dda-3c6beae7320d',
    'uuid:5dd069c2-101d-48ed-bb8b-6a746f9e37e0',
    'uuid:5f776250-30ae-4048-a30a-0100639f18ab',
    'uuid:6ca12f82-3ac3-4dc1-a536-0177490500d5',
    'uuid:701c78f8-562d-49a1-b6be-1eeb0603674f',
    'uuid:916b484c-8d03-4362-8e6b-263c5c32c6e0',
    'uuid:b3b0dbb9-af19-43e9-8dfa-ae78356bbbda',
    'uuid:c14eb7e9-2a79-4c7c-b104-663dd29c84ec',
    'uuid:c90df09e-7e50-4325-8ac3-8ac3ad164760',
    'uuid:d5dd4611-950e-4f09-bad5-a7eb4e87d297',
    'uuid:ec138c3f-ba6f-4ac2-a022-b0d9539348eb',
    'zßƒÇÑˆ›J©^¢Åé\x02$±',
    '¨‰\x10‚´ﬁJú÷ðœ¦ï\x14×k',
    '«‘˙¶Óûò@ºUÑ/\rÿßﬁ',
    '²\x0cÑôcO"ýkà$ü$]ŽK',
    'Ì\x17‹|łàû‰\x0cüˆV#éò[',
    'å˘\x15ÉÔ5´E−\x0cj\x14–ÿ\x08ÿ',
    'ö2Erà›e@£ıëf\x106æ£',
    'üłÊß µ³E¥−ôŽvÂÔù',
    'ŁVŽ>5Ìˆ][æL—§0&[',
    'œ—\x10\t¾C\x0cKıˇt\n"½îø',
    'ƒÍ0ö6»üAŁÓ·\x0cPÅˇﬂ',
    'ˆÄ(¿¶70A‘\x08—ä FÆ0',
    '˚ª¢ž‡Š¾‰·\x100û;á\x14¥',
    '˜$CÁõ…˙L™°esq\tô™',
    '‚ÊîoÑ‚k@š\x02°J%ˆ\x03S',
    '“½·% ß©C¿8ÓRà0÷Ü'
})   # a file's IDs / time stamps are the student's only if it was saved around the mock
CLOSE_SAVE_POINTS = 10


def _marks(e):
    """The student's marks on the return, e.g. '80/100' ('-' if not marked)."""
    sc, of = (e or {}).get("score"), (e or {}).get("out_of")
    if sc is None:
        return "-"
    return f"{float(sc):g}/{float(of):g}" if of else f"{float(sc):g}"


def level(score):
    for cut, name in LEVELS:
        if score >= cut:
            return name
    return ""


def _h(b):
    if isinstance(b, str):
        b = b.encode("utf-8", "replace")
    return hashlib.sha256(b).hexdigest()[:32]


def _hexid(v):
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.hex()
    try:
        return bytes(v, "latin-1").hex()
    except Exception:
        return str(v)


def _pdf_date(s):
    """'D:20260102072431-06'00'' -> aware datetime (UTC) or None."""
    m = re.match(r"D?:?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([Z+\-])?(\d{2})?'?(\d{2})?", str(s or ""))
    if not m:
        return None
    y, mo, d, hh, mi, ss_ = (int(x) if x else dflt for x, dflt in zip(m.groups()[:6], (0, 1, 1, 0, 0, 0)))
    try:
        dt = datetime(y, mo, d, hh, mi, ss_)
    except ValueError:
        return None
    sign, oh, om = m.group(7), int(m.group(8) or 0), int(m.group(9) or 0)
    off = timedelta(hours=oh, minutes=om)
    if sign == "+":
        dt -= off
    elif sign == "-":
        dt += off
    return dt.replace(tzinfo=timezone.utc)


def _ids(rd):
    out = {}
    try:
        tid = rd.trailer.get("/ID")
        if tid and len(tid) == 2:
            out["doc_id"], out["save_id"] = _hexid(tid[0]), _hexid(tid[1])
    except Exception:
        pass
    try:
        x = rd.xmp_metadata
        if x is not None:
            out["xmp_document"] = str(x.xmpmm_document_id or "")
            out["xmp_instance"] = str(x.xmpmm_instance_id or "")
    except Exception:
        pass
    return {k: v for k, v in out.items() if v}


def _filled(rd, max_pages=12):
    from irs_reader import _widgets
    try:
        for pg in rd.pages[:max_pages]:
            for w in _widgets(pg):
                if w.value not in ("", None, False):
                    return True
    except Exception:
        return False
    return False


def _revisions(data, limit=20):
    """Byte offsets just after each '%%EOF' (each save of an incrementally saved PDF)."""
    ends = [m.end() for m in re.finditer(rb"%%EOF", data)]
    return ends[-limit:]


def _meta(rd):
    """(key, created, modified, software) from a PDF's document properties."""
    try:
        info = {k: str(v) for k, v in (rd.metadata or {}).items()}
    except Exception:
        info = {}
    created, modified = info.get("/CreationDate", ""), info.get("/ModDate", "")
    software = (info.get("/Producer", "") + " / " + info.get("/Creator", "")).strip(" /")
    return f"{created}|{modified}|{software}", created, modified, software


def _when(pdf_date):
    dt = _pdf_date(pdf_date) if pdf_date else None
    if not dt:
        return pdf_date or ""
    return dt.strftime("%d %b %Y %H:%M:%S") + (f" {dt.strftime('%z')[:3]}:{dt.strftime('%z')[3:]}" if dt.tzinfo else "")


# ------------------------------------------------------------------ 1. fingerprints of one return
def fingerprints(files, ret=None):
    """files: [(name, bytes)] of one return; ret: the reader's result. Returns [(kind, value, detail)]."""
    out = []
    fillable = getattr(ret, "format_name", "") == "IRS fillable forms"
    for name, data in files:
        try:
            rd = PdfReader(io.BytesIO(data))
        except Exception:
            out.append(("file", _h(data), f"{name} ({len(data):,} bytes)"))
            continue
        ends = _revisions(data)
        whole = data.rstrip()
        # Every save inside the file. Saves made while the form is still blank belong to whoever published
        # it (the IRS saves its own forms several times before release): their IDs, time stamps and bytes
        # are the same for every student who downloaded the form, so they are never evidence.
        template_ids, template_meta, history, any_filled = set(), set(), [], not fillable
        for i, end in enumerate(ends):
            part = data[:end]
            try:
                prd = rd if part == whole else PdfReader(io.BytesIO(part))
            except Exception:
                continue
            pmeta = _meta(prd)
            if fillable and not _filled(prd):
                template_ids |= set(_ids(prd).items())
                template_meta.add(pmeta[0])
                continue
            any_filled = True
            if fillable:
                pdt = _pdf_date(pmeta[2])
                out.append(("filled", _h(part), f"{name} (save {i + 1} of {len(ends)}"
                                                 f"{'; saved ' + pdt.strftime('%Y-%m-%dT%H:%M:%S') if pdt else ''})"))
            history.append(f"save {i + 1} on {_when(pmeta[2]) or '(no time stamp)'} with {pmeta[3] or 'unknown software'}")
        if any_filled:                       # an unfilled blank form is the same for everyone
            out.append(("file", _h(data), f"{name} ({len(data):,} bytes)"))
        for k, v in _ids(rd).items():
            if fillable and (k not in ("save_id", "xmp_instance") or (k, v) in template_ids):
                continue                     # IDs the IRS file already had are not the student's
            out.append((k, v, name))
        mkey, created, modified, software = _meta(rd)
        if modified and modified != created and mkey not in template_meta:
            out.append(("meta", _h(mkey), f"{name}: last saved {_when(modified)} with {software}"[:200]))
            dt = _pdf_date(modified)
            if dt:
                out.append(("saved_at", dt.strftime("%Y-%m-%dT%H:%M:%S"), name))
        if history:
            out.append(("history", _h(name + "|" + "|".join(history)),
                        (f"{name}: " + "; ".join(history[-3:]))[:300]))
        try:
            author = str((rd.metadata or {}).get("/Author", "")).strip()
        except Exception:
            author = ""
        if author and not fillable:
            out.append(("author", author[:120], f"{name}: author '{author[:60]}'"))
    if fillable and hasattr(ret, "copies"):
        out += _style(ret)
        from proof import records                 # which program typed each box (proof.py)
        out += records(files)
    # one row per (kind, value)
    seen, uniq = set(), []
    for k, v, d in out:
        if (k, v) not in seen:
            seen.add((k, v))
            uniq.append((k, v, d))
    return uniq


def _style(ret):
    zeros, texts, entries = [], [], []
    for (form, inst), copy in sorted(ret.copies.items()):
        fname = form if inst == 1 else f"{form} #{inst}"
        for tpl, wmap in zip(copy.templates, copy.widgets):
            for w in wmap.values():
                if w.kind == "check":
                    if w.value:
                        entries.append(f"{fname}|{w.short}|{w.state}=X")
                    continue
                raw = w.value or ""
                if raw == "":
                    continue
                entries.append(f"{fname}|{w.short}={raw}")
                if re.fullmatch(r"\$?\s*0+(\.0+)?", raw.strip()):
                    zeros.append(f"{fname}|{tpl.lines.get(w.key) or w.short}")
                elif re.search(r"[A-Za-z]", raw):
                    texts.append(f"{fname}|{w.short}={raw}")
    out = []
    if zeros:
        out.append(("style_zero", _h("\n".join(sorted(zeros))), f"0 typed in {len(zeros)} box(es)"))
    if texts:
        out.append(("style_text", _h("\n".join(sorted(texts))), f"{len(texts)} text entries"))
    if len(entries) >= 5:
        out.append(("all_entries", _h("\n".join(sorted(entries))), f"{len(entries)} filled-in boxes"))
    return out


# ------------------------------------------------------------------ 2. comparing returns
def _blank(v):
    return v is None or str(v).strip() in ("", "0", "0.0", "Unchecked", "Not found", "None")


def analyse(evals, fps, mistakes, roster=None, evidence=None, min_level="Review", same_batch=False,
            min_mistakes=2):
    """
    evals:    [{student_id, case_id, name, batch, ...}] - the evaluations in scope
    fps:      [{student_id, case_id, kind, value, detail}] - fingerprints (may include TRAINER rows)
    mistakes: [{student_id, case_id, form, line, student_value, result, needs_review}]
    roster:   [{student_id, name, batch}] (optional, for ID checks)
    evidence: labels of EVIDENCE_TYPES to use (default DEFAULT_EVIDENCE); min_level: lowest level shown;
    same_batch: only pairs within one batch; min_mistakes: fewest mistakes for 'every mistake identical'.
    Returns a dict of DataFrames: pairs, trainer, groups, students, batches, id_checks.
    """
    ev = {(e["student_id"], e["case_id"]): e for e in evals}
    by_case = defaultdict(set)
    for sid, cid in ev:
        by_case[cid].add(sid)
    pair_pts = defaultdict(lambda: defaultdict(float))      # (case, a, b) -> kind -> points
    pair_txt = defaultdict(dict)                             # (case, a, b) -> kind -> evidence text
    trainer_hits = defaultdict(dict)                         # (case, sid) -> kind -> text
    pair_ev = defaultdict(list)                              # (case, a, b) -> evidence rows
    history = defaultdict(list)                              # (case, sid) -> save-history lines

    # ---- fingerprints
    groups = defaultdict(lambda: defaultdict(set))           # (case, kind, value) -> students; details
    details = {}
    trainer_vals = defaultdict(set)                          # case -> {(kind, value)}
    times = defaultdict(list)                                # case -> [(time, sid)]
    for f in fps:
        cid, sid, kind, val = f["case_id"], f["student_id"], f["kind"], f["value"]
        if sid == TRAINER:
            trainer_vals[cid].add((kind, val))
            continue
        if (sid, cid) not in ev:
            continue
        if kind == "history":
            history[(cid, sid)].append(f.get("detail") or "")
            continue
        if kind == "saved_at":
            try:
                times[cid].append((datetime.fromisoformat(val), sid))
            except ValueError:
                pass
            continue
        groups[(cid, kind, val)]["s"].add(sid)
        details[(cid, kind, val, sid)] = f.get("detail") or ""
    # ---- the mock's own dates: most files are saved on the day of the mock. A file whose last save is far
    # from that (e.g. the IRS's release date, because the student's PDF program never updated it) still
    # carries the IRS's IDs and time stamps, which are the same for everyone: not evidence.
    file_time = {}
    for f in fps:
        if f["kind"] == "saved_at" and f["student_id"] != TRAINER:
            try:
                file_time[(f["case_id"], f["student_id"], f.get("detail") or "")] = datetime.fromisoformat(f["value"])
            except ValueError:
                pass
    centre = {}
    for cid in {c for c, _, _ in file_time}:
        ts = sorted(t for (c, _, _), t in file_time.items() if c == cid)
        centre[cid] = ts[len(ts) // 2]

    def in_window(cid, t):
        return cid in centre and abs((t - centre[cid]).total_seconds()) <= EXAM_WINDOW_DAYS * 86400

    def own_save(cid, sid, detail):
        fname = (detail or "").split(": last saved")[0].split(": saved ")[0]
        t = file_time.get((cid, sid, fname))
        return t is not None and in_window(cid, t)
    times = {cid: [(t, sid) for t, sid in lst if in_window(cid, t)] for cid, lst in times.items()}

    def content_saved(cid, sid, kind, detail):
        """Does this shared content (an identical file, or a save inside one) carry a save the student made
        during the mock? Without one, the bytes may simply be the same values typed into the same blank form."""
        detail = detail or ""
        if kind == "file":
            return own_save(cid, sid, re.sub(r" \([\d,]+ bytes\)$", "", detail))
        m = re.search(r"saved (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", detail)
        if m:
            return in_window(cid, datetime.fromisoformat(m.group(1)))
        m = re.match(r"(.*) \(save (\d+) of \d+\)$", detail)      # older fingerprints: use the save history
        if not m:
            return False
        name, no = m.group(1), m.group(2)
        for h in history.get((cid, sid), []):
            if not h.startswith(name + ": "):
                continue
            t = re.search(rf"save {no} on (\d\d \w{{3}} \d{{4}} \d\d:\d\d:\d\d)", h)
            if t:
                return in_window(cid, datetime.strptime(t.group(1), "%d %b %Y %H:%M:%S"))
        return False
    pair_proof = defaultdict(set)                            # (case, a, b) -> {'file'/'filled' proven by a save}
    for (cid, kind, val), g in groups.items():
        n = len(by_case[cid])
        if kind in FILE_KINDS and kind not in ("file", "filled") and (val in IRS_FORM_IDS or len(g["s"]) > max(6, n * 0.05)):
            continue                                   # the blank form's own IDs / time stamps
        if kind in ("save_id", "xmp_instance", "doc_id", "xmp_document", "meta"):
            g["s"] = {sid for sid in g["s"] if own_save(cid, sid, details.get((cid, kind, val, sid)))}
        studs = sorted(g["s"])
        n = len(by_case[cid])
        if (kind, val) in trainer_vals[cid]:
            if kind in TRAINER_KINDS:
                for s in studs:
                    trainer_hits[(cid, s)][kind] = TRAINER_TEXT[kind]
            continue                                          # template value or trainer leak: not pair evidence
        if len(studs) < 2 or kind not in SIGNALS:
            continue
        if kind in FILE_KINDS:
            common_cut = max(6, n * 0.05)      # copying passes a file to a few people, not to a fifth of a class
        else:
            common_cut = max(3, n / 3)
        if len(studs) > common_cut:
            continue                           # shared by too many: the blank form's own values / a normal habit
        pts, text = SIGNALS[kind]
        for i, a in enumerate(studs):
            for b in studs[i + 1:]:
                k = (cid, a, b)
                pair_pts[k][kind] = pts
                pair_txt[k][kind] = text
                proven_v = kind in ("file", "filled") and any(
                    content_saved(cid, s, kind, details.get((cid, kind, val, s))) for s in (a, b))
                if proven_v:
                    pair_proof[k].add(kind)
                if kind == "file":
                    shown_v = f"Identical file - SHA-256 starts {val[:16]}"
                elif kind in ("save_id", "xmp_instance", "doc_id", "xmp_document"):
                    shown_v = f"ID {str(val)[-16:]}"
                else:
                    shown_v = ""
                pair_ev[k].append({"kind": kind, "Signal": text, "Points": pts, "Value": shown_v,
                                   "Student A": details.get((cid, kind, val, a), ""),
                                   "Student B": details.get((cid, kind, val, b), ""),
                                   "Note": "" if kind not in ("file", "filled") or proven_v else
                                   "no student save in this file - supporting only"})
    # ---- saved close together
    for cid, lst in times.items():
        lst.sort()
        for i, (t, a) in enumerate(lst):
            near = [(u, b) for u, b in lst if b != a and 0 <= (u - t).total_seconds() <= CLOSE_SAVE_SECONDS]
            if len({b for _, b in near}) > 3:                  # a whole lab saving at once is normal
                continue
            for u, b in near:
                x, y = sorted((a, b))
                k = (cid, x, y)
                if "close_save" not in pair_pts[k]:
                    pair_pts[k]["close_save"] = CLOSE_SAVE_POINTS
                    pair_txt[k]["close_save"] = f"Saved within {int(abs((u - t).total_seconds()))} seconds of each other"
                    ta, tb = (t, u) if a == x else (u, t)
                    pair_ev[k].append({"kind": "close_save", "Signal": pair_txt[k]["close_save"],
                                       "Points": CLOSE_SAVE_POINTS, "Value": "",
                                       "Student A": f"saved {ta:%d %b %Y %H:%M:%S}",
                                       "Student B": f"saved {tb:%d %b %Y %H:%M:%S}"})
    # ---- shared wrong answers (rarity weighted)
    wrong = defaultdict(set)
    shown = {}
    for m in mistakes:
        if (m["student_id"], m["case_id"]) not in ev or m.get("needs_review"):
            continue
        if m["result"] not in ("Wrong", "Unexpected entry") or _blank(m["student_value"]):
            continue
        key = (m["case_id"], str(m["form"]), str(m["line"]), str(m["student_value"]).strip().upper())
        wrong[key].add(m["student_id"])
        shown[key] = f"{m['form']} line {m['line']}: {m['student_value']}"
    shared = defaultdict(list)
    for key, studs in wrong.items():
        cid, n = key[0], len(by_case[key[0]])
        if len(studs) < 2 or len(studs) > max(3, n * 0.02):
            continue                                           # common misconception, not evidence
        w = 1.0 / (len(studs) - 1)
        ss_ = sorted(studs)
        for i, a in enumerate(ss_):
            for b in ss_[i + 1:]:
                shared[(cid, a, b)].append((w, shown[key]))
                pair_ev[(cid, a, b)].append({"kind": "wrong", "Signal": "Same wrong entry", "Points": None,
                                             "Value": shown[key], "Student A": shown[key], "Student B": shown[key],
                                             "Note": f"made by {len(studs)} of {n} students"})
    for k, items in shared.items():
        wsum = sum(w for w, _ in items)
        pair_pts[k]["wrong"] = min(WRONG_MAX, round(12 * wsum, 1))
        for e in pair_ev[k]:
            if e["kind"] == "wrong":
                e["Points"] = pair_pts[k]["wrong"]
        ex = "; ".join(t for _, t in sorted(items, key=lambda x: -x[0])[:3])
        pair_txt[k]["wrong"] = f"{len(items)} identical wrong entr{'y' if len(items) == 1 else 'ies'} ({ex})"

    # ---- every mistake identical (the whole set of wrong / unexpected entries, blanks included)
    profile = defaultdict(set)
    for m in mistakes:
        if (m["student_id"], m["case_id"]) not in ev or m.get("needs_review"):
            continue
        if m["result"] not in ("Wrong", "Unexpected entry"):
            continue
        v = "(blank)" if _blank(m["student_value"]) else str(m["student_value"]).strip().upper()
        profile[(m["case_id"], m["student_id"])].add((str(m["form"]), str(m["line"]), v))
    how_many = defaultdict(int)                               # how many students made each mistake
    for (cid, _), ms in profile.items():
        for x in ms:
            how_many[(cid, x)] += 1
    same_set = defaultdict(list)
    for (cid, sid), ms in profile.items():
        if len(ms) >= max(1, int(min_mistakes)):
            same_set[(cid, frozenset(ms))].append(sid)
    for (cid, ms), studs in same_set.items():
        n = len(by_case[cid])
        cut = max(3, n * 0.02)
        rare = [x for x in ms if how_many[(cid, x)] <= cut]
        # The set must contain a mistake few students made: one common wrong choice (e.g. skipping QBI) changes
        # many lines at once, so two students can end up with the identical set - and marks - by chance.
        if len(studs) < 2 or len(studs) > cut or not rare:
            continue
        studs = sorted(studs)
        listing = sorted(ms, key=lambda x: how_many[(cid, x)])
        for i, a in enumerate(studs):
            for b in studs[i + 1:]:
                k = (cid, a, b)
                ea, eb = ev[(a, cid)], ev[(b, cid)]
                same_marks = (ea.get("score") is not None and ea.get("score") == eb.get("score")
                              and ea.get("out_of") == eb.get("out_of"))
                kind = "same_mistakes_marks" if same_marks else "same_mistakes"
                pts, text = SIGNALS[kind]
                pair_pts[k][kind] = pts
                marks = (f"; both scored {ea.get('score'):g}/{ea.get('out_of'):g}" if same_marks else
                         f"; marks {ea.get('score')} vs {eb.get('score')}")
                pair_txt[k][kind] = f"{text} ({len(ms)} mistakes{marks})"
                for j, x in enumerate(listing):
                    shown_x = f"{x[0]} line {x[1]}: {x[2]}"
                    pair_ev[k].append({"kind": kind, "Signal": text if j == 0 else "",
                                       "Points": pts if j == 0 else "", "Value": shown_x,
                                       "Student A": shown_x, "Student B": shown_x,
                                       "Note": f"made by {how_many[(cid, x)]} of {n} students"})

    # ---- only the evidence chosen for this report
    use = set()
    for label in (evidence if evidence is not None else DEFAULT_EVIDENCE):
        use |= set(EVIDENCE_TYPES.get(label, ()))
    for k in list(pair_pts):
        for kind in list(pair_pts[k]):
            if kind not in use:
                pair_pts[k].pop(kind)
        if same_batch and (ev[(k[1], k[0])].get("batch") or "") != (ev[(k[2], k[0])].get("batch") or ""):
            pair_pts[k].clear()
    if not ({"file", "filled"} & use):
        trainer_hits.clear()
    floor = MIN_LEVEL.get(min_level, 30)

    # ---- pairs table
    rows = []
    for (cid, a, b), kinds in pair_pts.items():
        txt = pair_txt[(cid, a, b)]
        hit = [x for x in ("file", "filled") if x in kinds]
        n_shared = len(profile.get((cid, a), set()) & profile.get((cid, b), set()))
        if hit and not (pair_proof[(cid, a, b)] & set(hit)):
            # Same content but no student save in it: not proof of sharing on its own. Keep the answer evidence
            # (shared wrong entries can't come from typing the right values) and add a modest amount for the match.
            pts = SAME_CONTENT_WRONG_POINTS if n_shared else SAME_CONTENT_POINTS
            what = ("Exactly the same PDF file" if "file" in hit else
                    "One file contains the other's filled-in work (saved over another student's file)")
            for x in hit:
                kinds.pop(x)
            kinds["same_content"] = pts
            txt["same_content"] = (f"{what}, but with no student save in it - "
                                   + (f"they also share {n_shared} wrong entr{'y' if n_shared == 1 else 'ies'}"
                                      if n_shared else "all shared entries are correct: check by hand"))
            first = True
            for e in pair_ev[(cid, a, b)]:
                if e["kind"] in hit:
                    e.update(kind="same_content", Signal=txt["same_content"] if first else "",
                             Points=pts if first else "")
                    first = False
        else:
            for e in pair_ev[(cid, a, b)]:
                if e["kind"] in ("file", "filled") and e.get("Note"):
                    e["Points"] = 0
        if "file" in kinds:                                    # identical file: other file signals add nothing
            for k in list(kinds):
                if k in FILE_KINDS and k != "file":
                    kinds.pop(k)
        if "same_mistakes_marks" in kinds:                   # the stronger form replaces the plain one
            kinds.pop("same_mistakes", None)
        if "same_mistakes" in kinds or "same_mistakes_marks" in kinds:
            kinds.pop("wrong", None)                          # partial overlap is part of the full match
        if "file" in kinds or "filled" in kinds:
            # Same file -> the entries (right and wrong) are identical as a consequence: not extra evidence.
            n_wrong = n_shared
            for k in ANSWER_KINDS:
                kinds.pop(k, None)
            if n_wrong:
                txt["same_file_note"] = (f"They share {n_wrong} identical wrong entr{'y' if n_wrong == 1 else 'ies'}, "
                                         f"which follows from the same file(s) - not counted again")
        score = min(100.0, sum(kinds.values()))
        lv = level(score)
        if not lv or score < floor:
            continue
        ea, eb = ev[(a, cid)], ev[(b, cid)]
        note = txt.pop("same_file_note", "")
        rows.append({"Level": lv, "Score": round(score), "Case": cid,
                     "Student A": a, "Name A": ea.get("name") or "", "Batch A": ea.get("batch") or "",
                     "Student B": b, "Name B": eb.get("name") or "", "Batch B": eb.get("batch") or "",
                     "Marks A": _marks(ea), "Marks B": _marks(eb),
                     "Evidence": " | ".join([txt[k] for k in sorted(kinds, key=lambda k: -kinds[k])] + ([note] if note else []))})
    pairs = pd.DataFrame(rows, columns=["Level", "Score", "Case", "Student A", "Name A", "Batch A", "Student B",
                                        "Name B", "Batch B", "Marks A", "Marks B", "Evidence"])
    if not pairs.empty:
        pairs = pairs.sort_values(["Score", "Case", "Student A"], ascending=[False, True, True]).reset_index(drop=True)

    # ---- evidence rows for every pair that is flagged
    erows = []
    for _, r in pairs.iterrows() if not pairs.empty else []:
        k = (r["Case"], r["Student A"], r["Student B"])
        kept = set(pair_pts[k])
        for e in pair_ev[k]:
            if e["kind"] not in kept:
                continue
            erows.append({"Case": r["Case"], "Student A": r["Student A"], "Student B": r["Student B"],
                          "Score": r["Score"], "Signal": e["Signal"], "Points": e["Points"],
                          "Value": e.get("Value", ""), "Student A evidence": e["Student A"],
                          "Student B evidence": e["Student B"], "Note": e.get("Note", ""),
                          "What it means": WHY.get(e["kind"], "")})
        if "not counted again" in r["Evidence"]:
            erows.append({"Case": r["Case"], "Student A": r["Student A"], "Student B": r["Student B"],
                          "Score": r["Score"], "Signal": "Same answers", "Points": "", "Value": "",
                          "Student A evidence": "", "Student B evidence": "",
                          "Note": r["Evidence"].split(" | ")[-1],
                          "What it means": "When two students hand in the same file, every entry - right or wrong - "
                                           "is the same as a result, so the matching answers are not extra evidence."})
        for who, sid in (("Student A", r["Student A"]), ("Student B", r["Student B"])):
            for h in history.get((r["Case"], sid), [])[:12]:
                erows.append({"Case": r["Case"], "Student A": r["Student A"], "Student B": r["Student B"],
                              "Score": r["Score"], "Signal": "Save history", "Points": 0, "Value": "",
                              "Student A evidence": h if who == "Student A" else "",
                              "Student B evidence": h if who == "Student B" else "", "Note": "",
                              "What it means": "When and with which program each file was saved (context)."})
    evidence = pd.DataFrame(erows, columns=["Case", "Student A", "Student B", "Score", "Signal", "Points", "Value",
                                            "Student A evidence", "Student B evidence", "Note", "What it means"])

    # ---- trainer file
    trows = []
    for (cid, sid), hits in trainer_hits.items():
        e = ev[(sid, cid)]
        trows.append({"Level": "Very likely copied", "Case": cid, "Student": sid, "Name": e.get("name") or "",
                      "Batch": e.get("batch") or "", "Evidence": " | ".join(hits.values())})
    trainer = pd.DataFrame(trows, columns=["Level", "Case", "Student", "Name", "Batch", "Evidence"])

    # ---- groups (students linked by 'Likely' or stronger, per case)
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for _, r in pairs[pairs["Score"] >= 60].iterrows() if not pairs.empty else []:
        a, b = (r["Case"], r["Student A"]), (r["Case"], r["Student B"])
        parent[find(a)] = find(b)
    clusters = defaultdict(list)
    for x in list(parent):
        clusters[find(x)].append(x)
    grows = []
    for i, members in enumerate(sorted(clusters.values(), key=lambda m: (m[0][0], -len(m))), 1):
        cid = members[0][0]
        sids = sorted(s for _, s in members)
        batches = sorted({ev[(s, cid)].get("batch") or "Unassigned" for s in sids})
        sub = pairs[(pairs["Case"] == cid) & pairs["Student A"].isin(sids) & pairs["Student B"].isin(sids)]
        grows.append({"Group": f"G{i}", "Case": cid, "Students": len(sids), "Student IDs": ", ".join(sids),
                      "Names": ", ".join(ev[(s, cid)].get("name") or "-" for s in sids),
                      "Marks": ", ".join(f"{s}: {_marks(ev[(s, cid)])}" for s in sids),
                      "Batches": ", ".join(batches), "Strongest": int(sub["Score"].max()) if not sub.empty else 0})
    groups_df = pd.DataFrame(grows, columns=["Group", "Case", "Students", "Student IDs", "Names", "Marks", "Batches",
                                             "Strongest"])

    # ---- per student
    flagged = defaultdict(lambda: {"pairs": 0, "best": 0, "cases": set(), "links": set()})
    for _, r in pairs.iterrows() if not pairs.empty else []:
        for me, other in ((r["Student A"], r["Student B"]), (r["Student B"], r["Student A"])):
            f = flagged[me]
            f["pairs"] += 1
            f["best"] = max(f["best"], r["Score"])
            f["cases"].add(r["Case"])
            f["links"].add(other)
    for _, r in trainer.iterrows():
        f = flagged[r["Student"]]
        f["best"], f["trainer"] = 100, True
        f["cases"].add(r["Case"])
    info = {}
    for (sid, cid), e in ev.items():
        x = info.setdefault(sid, {"name": e.get("name") or "", "batch": e.get("batch") or "Unassigned", "n": 0})
        x["n"] += 1
    srows = []
    for sid, x in sorted(info.items(), key=lambda kv: (kv[1]["batch"], kv[0])):
        f = flagged.get(sid)
        srows.append({"Student ID": sid, "Name": x["name"], "Batch": x["batch"], "Returns": x["n"],
                      "Integrity": level(f["best"]) if f else "No concerns",
                      "Highest score": int(f["best"]) if f else 0,
                      "Flagged pairs": f["pairs"] if f else 0,
                      "Built on trainer's file": "Yes" if f and f.get("trainer") else "",
                      "Cases flagged": ", ".join(sorted(f["cases"])) if f else "",
                      "Marks": ", ".join(f"{c}: {_marks(ev.get((sid, c)))}" for c in sorted(f["cases"])) if f else "",
                      "Linked with": ", ".join(sorted(f["links"])) if f else ""})
    students = pd.DataFrame(srows, columns=["Student ID", "Name", "Batch", "Returns", "Integrity", "Highest score",
                                            "Flagged pairs", "Built on trainer's file", "Cases flagged", "Marks",
                                            "Linked with"])

    # ---- per batch
    brows = []
    if not students.empty:
        for b, g in students.groupby("Batch"):
            n = len(g)
            vl = int((g["Integrity"] == "Very likely copied").sum())
            lk = int((g["Integrity"] == "Likely copied").sum())
            rv = int((g["Integrity"] == "Review").sum())
            brows.append({"Batch": b, "Students": n, "Very likely copied": vl, "Likely copied": lk, "Review": rv,
                          "% of students flagged (likely or worse)": round((vl + lk) / n * 100, 1) if n else 0.0})
        tot = students
        n = len(tot)
        vl = int((tot["Integrity"] == "Very likely copied").sum())
        lk = int((tot["Integrity"] == "Likely copied").sum())
        brows.append({"Batch": "ALL BATCHES", "Students": n, "Very likely copied": vl, "Likely copied": lk,
                      "Review": int((tot["Integrity"] == "Review").sum()),
                      "% of students flagged (likely or worse)": round((vl + lk) / n * 100, 1) if n else 0.0})
    batches = pd.DataFrame(brows, columns=["Batch", "Students", "Very likely copied", "Likely copied", "Review",
                                           "% of students flagged (likely or worse)"])
    filters = (f"Evidence used: {', '.join(evidence if evidence is not None else DEFAULT_EVIDENCE)}. "
               f"Shown from: {min_level}. {'Same batch only. ' if same_batch else ''}"
               f"'Every mistake identical' needs at least {int(min_mistakes)} mistakes.")
    return {"pairs": pairs, "trainer": trainer, "groups": groups_df, "students": students, "batches": batches,
            "filters": filters,
            "evidence": evidence, "n_returns": {c: len(v) for c, v in by_case.items()},
            "id_checks": id_checks(evals, roster or [])}


def id_checks(evals, roster):
    """Student-ID problems: results for IDs not on the roster, and one name under several IDs."""
    rows = []
    on_roster = {r["student_id"] for r in roster}
    if roster:
        for sid in sorted({e["student_id"] for e in evals} - on_roster):
            cases = sorted({e["case_id"] for e in evals if e["student_id"] == sid})
            rows.append({"Check": "Evaluated ID not on the roster", "Student IDs": sid,
                         "Detail": "Cases: " + ", ".join(cases)})
    names = defaultdict(set)
    for r in roster:
        nm = re.sub(r"[^a-z]", "", str(r.get("name") or "").lower())
        if nm:
            names[nm].add(r["student_id"])
    for r in roster:
        nm = re.sub(r"[^a-z]", "", str(r.get("name") or "").lower())
        if nm and len(names[nm]) > 1:
            ids = ", ".join(sorted(names.pop(nm)))
            rows.append({"Check": "Same name under several IDs", "Student IDs": ids, "Detail": r.get("name") or ""})
    return pd.DataFrame(rows, columns=["Check", "Student IDs", "Detail"])
