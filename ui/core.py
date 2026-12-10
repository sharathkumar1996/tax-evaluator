"""Shared state and helpers for every page.

* `ctx` holds what every page needs for one run of the script: the database, who is signed in, test mode.
* Data is read from the database at most once per run (`data()`), and only by the page being shown -
  Streamlit runs only the current page, so nothing is built for pages you are not looking at.
* One set of filters (batches, mock returns) lives in the sidebar and applies to every page that reads results.
* Everything is seen through ONE working cohort (chosen at the top of the sidebar): `data.students`,
  `data.evaluations`, `data.cases`, settings, batches ... return that cohort's rows only, so every page works on
  one cohort without knowing about the others. The `all_*` properties see every cohort (Cohorts page).
"""
import hashlib
import io
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from db import DEFAULT_COHORT, GLOBAL_SETTINGS
from finalscore import SO_FAR, final_scores, load_settings
from grader_core import load_key

log = logging.getLogger("tax_evaluator.ui")
ss = st.session_state

HERE_TEMPLATE = Path(__file__).resolve().parent.parent / "answer_key_template.xlsx"
BATCH_COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300"]


# ------------------------------------------------------------------ run context
@dataclass
class Ctx:
    db: object = None
    db_error: str = ""
    institute: str = "Simandhar Education"
    staff: str = ""
    cache: dict = field(default_factory=dict)
    side: object = None                       # sidebar container for page filters
    cohort: str = DEFAULT_COHORT              # the working cohort (sidebar)
    pages: dict = field(default_factory=dict)  # st.Page objects by url path, for links between pages

    @property
    def test(self):
        return bool(ss.get("test_run"))

    @property
    def save(self):
        """True when results should be written to the database."""
        return bool(self.db) and not self.test


ctx = Ctx()


def secret(name, default=None):
    try:
        return st.secrets.get(name, default)
    except Exception:
        return default


def clean(x):
    return re.sub(r"[^A-Za-z0-9-]+", "_", str(x or "NA")).strip("_") or "NA"


def stamp(fmt="%Y%m%d"):
    return datetime.now().strftime(fmt)


def report_name(student_id, case_id):
    return f"{'TEST_' if ctx.test else ''}Evaluation_report_{clean(student_id)}_{clean(case_id)}.pdf"


@st.cache_data(show_spinner=False)
def parse_key(data: bytes):
    return load_key(data)


def key_hash(data: bytes):
    return hashlib.sha256(data).hexdigest()[:16]


# ------------------------------------------------------------------ data (read once per run)
def _once(name, fn):
    if name not in ctx.cache:
        ctx.cache[name] = fn()
    return ctx.cache[name]


def _mine(row):
    """Row saved under the working cohort (rows from before cohorts belong to Cohort 1)."""
    return (row.get("cohort_id") or DEFAULT_COHORT) == ctx.cohort


class Data:
    """Lazy, per-run view of the database for the working cohort. Each property hits the database at most once
    per run."""

    # -------------------------------------------------- cohorts
    @property
    def cohorts(self):
        return _once("cohorts", ctx.db.cohorts)

    @property
    def cohort_info(self):
        return {c["cohort_id"]: c for c in self.cohorts}

    @property
    def cohort(self):
        return self.cohort_info.get(ctx.cohort) or {"cohort_id": ctx.cohort, "name": ctx.cohort}

    # -------------------------------------------------- every cohort
    @property
    def all_students(self):
        return _once("all_students", ctx.db.students)

    @property
    def all_roster(self):
        return _once("all_roster", lambda: {x["student_id"]: x for x in self.all_students})

    @property
    def all_evaluations(self):
        return _once("all_evaluations", ctx.db.evaluations)

    @property
    def library(self):
        """Every answer key saved, whichever cohort uses it."""
        return _once("library", ctx.db.cases)

    def cohort_of(self, sid):
        """Cohort id of a learner on any roster, else None."""
        x = self.all_roster.get(sid)
        return (x.get("cohort_id") or DEFAULT_COHORT) if x else None

    def _scoped(self, rows):
        """Rows of learners on this cohort's roster, plus rows of people on no roster recorded under this cohort."""
        mine, every = self.roster, self.all_roster
        return [r for r in rows if r["student_id"] in mine or (r["student_id"] not in every and _mine(r))]

    # -------------------------------------------------- the working cohort
    @property
    def students(self):
        return _once("students", lambda: [x for x in self.all_students if _mine(x)])

    @property
    def roster(self):
        return _once("roster", lambda: {x["student_id"]: x for x in self.students})

    @property
    def evaluations(self):
        return _once("evaluations", lambda: self._scoped(self.all_evaluations))

    @property
    def cases(self):
        def read():
            plan = {k["case_id"] for k in ctx.db.cohort_cases(ctx.cohort)}
            return [c for c in self.library if c["case_id"] in plan]
        return _once("cases", read)

    @property
    def case_info(self):
        return _once("case_info", lambda: {c["case_id"]: c for c in self.cases})

    @property
    def final_cases(self):
        return _once("final_cases", lambda: ctx.db.final_cases(ctx.cohort))

    @property
    def settings(self):
        """App-wide settings (institute) plus the working cohort's own settings."""
        def read():
            g = ctx.db.settings()
            return dict({k: g[k] for k in GLOBAL_SETTINGS if k in g}, **ctx.db.cohort_settings(ctx.cohort))
        return _once("settings", read)

    @property
    def cfg(self):
        return _once("cfg", lambda: load_settings(self.settings))

    @property
    def mcq(self):
        return _once("mcq", lambda: self._scoped(ctx.db.mcq_scores()))

    @property
    def attendance(self):
        return _once("attendance", lambda: [a for a in ctx.db.attendance() if a["student_id"] in self.roster])

    @property
    def outside_attendance(self):
        return _once("outside_attendance", lambda: [a for a in ctx.db.outside_attendance() if _mine(a)])

    @property
    def outside_links(self):
        """{person_key (email, or 'name:...') : Employee ID} for class attendees who are not on the roster."""
        return self.setting_json("outside_links")

    @property
    def mistakes(self):
        def read():
            ids = {e["student_id"] for e in self.evaluations}
            return [m for m in ctx.db.mistakes() if m["student_id"] in ids]
        return _once("mistakes", read)

    @property
    def batches(self):
        """Batches with learners (what filters, results and reports work on)."""
        return sorted({(x["batch"] or "Unassigned") for x in self.students})

    @property
    def batch_rows(self):
        return _once("batch_rows", lambda: ctx.db.batches_of(ctx.cohort))

    @property
    def batch_names(self):
        """Every batch of the cohort, including ones with no learners yet (for choosing a batch)."""
        return sorted({b["name"] for b in self.batch_rows} | set(self.batches))

    def setting_json(self, name):
        try:
            return json.loads(self.settings.get(name) or "{}")
        except ValueError:
            return {}

    @property
    def trainers(self):
        return {b["name"]: {"trainer": b["trainer"] or "", "email": b["trainer_email"] or ""} for b in self.batch_rows}

    @property
    def min_att(self):
        return float(self.settings.get("att_min_pct") or 80)

    @property
    def low_perf(self):
        return float(self.settings.get("low_perf_pct") or self.cfg["pass_mark"])

    @property
    def off_min_rate(self):
        return float(self.settings.get("offroster_min_rate") or 80)

    @property
    def off_min_avg(self):
        return float(self.settings.get("offroster_min_avg") or self.cfg["pass_mark"])

    def runs(self, case_ids):
        key = "runs:" + ",".join(sorted(case_ids))
        def read():
            try:
                return ctx.db.run_rows(list(case_ids), cohort=ctx.cohort)
            except Exception:
                log.exception("reading the evaluation runs failed")
                return []
        return _once(key, read)


data = Data()


def forget(*names):
    """Drop cached reads after a change so the rest of this run sees it ('everything' when no names)."""
    if not names:
        ctx.cache.clear()
    for n in names:
        ctx.cache.pop(n, None)


def save_settings(values):
    """Save settings: the institute name for the whole app, everything else for the working cohort."""
    g = {k: v for k, v in values.items() if k in GLOBAL_SETTINGS}
    c = {k: v for k, v in values.items() if k not in GLOBAL_SETTINGS}
    if g:
        ctx.db.save_settings(g)
    if c:
        ctx.db.save_cohort_settings(ctx.cohort, c)
    forget("settings", "cfg")


def status_history(**kw):
    """Submission-status changes of this cohort's results."""
    keys = {(e["student_id"], e["case_id"]) for e in data.evaluations}
    return [h for h in ctx.db.status_history(**kw) if (h["student_id"], h["case_id"]) in keys]


# ------------------------------------------------------------------ the course picture (shared by most pages)
def course():
    """Everything the learner-facing pages need, for the batches and mock returns chosen in the sidebar."""
    def build():
        from attendance import tracker
        from batchreport import improper_submissions, prepare
        fc = mocks_selected()
        studs_all, evs_all = prepare(data.students, data.evaluations, data.final_cases)
        sel_b = set(batches_selected())
        studs = [x for x in studs_all if x["batch"] in sel_b]
        ids = {x["student_id"] for x in studs}
        evs = [e for e in evs_all if e["case_id"] in fc and e["student_id"] in ids]
        runs = data.runs(fc)
        improper = improper_submissions(studs, evs, runs, case_ids=fc, all_evaluations=data.evaluations)
        scores = final_scores(studs, evs, data.mcq, fc, data.cfg, view=SO_FAR)
        track = tracker(studs, data.attendance, evs, data.mcq, fc, improper, scores, data.cfg,
                        min_att=data.min_att, low_perf=data.low_perf)
        return {"studs": studs, "evs": evs, "fc": fc, "runs": runs, "improper": improper, "scores": scores,
                "track": track}
    return _once("course", build)


def outsiders():
    """Learners not on the roster with evaluated mock returns or class attendance, rated for consistency
    (offroster.py). Attendees not yet linked to an Employee ID are left in ctx.cache['outsiders_unlinked'].
    Uses the mock-return filter; batches don't apply - these learners have none yet."""
    def build():
        from attendance import outside_summary
        from offroster import candidates, names_from_runs
        fc = mocks_selected()
        att, unlinked = outside_summary(data.outside_attendance, data.outside_links, data.attendance,
                                        list(data.roster))
        ctx.cache["outsiders_unlinked"] = unlinked
        runs = data.runs(fc)
        from batchreport import improper_submissions
        imp = improper_submissions([], [], runs, case_ids=fc, all_evaluations=data.evaluations)
        ctx.cache["outsiders_improper"] = imp
        return candidates(data.evaluations, list(data.roster), fc, data.mcq, imp, names_from_runs(runs),
                          min_rate=data.off_min_rate, min_avg=data.off_min_avg, attendance=att)
    return _once("outsiders", build)


def outside_course():
    """The learner tracker for people not on the roster: same flags, attendance, mock returns, MCQs and marks as
    roster learners (attendance.tracker), measured against what their batch has had. Their batch comes from the
    attendance report; anyone not seen in class is in 'Batch unknown' and measured against everything held so
    far. Returns {"track", "scores", "studs"} (empty track when there is nobody)."""
    def build():
        from attendance import UNKNOWN_BATCH, outside_learners, tracker
        from batchreport import improper_submissions, prepare
        from offroster import held_mocks
        off = outsiders()
        fc = mocks_selected()
        empty = {"track": pd.DataFrame(), "scores": pd.DataFrame(), "studs": []}
        if off.empty:
            return empty
        names = dict(zip(off["Student ID"], off["Name"]))
        o_studs, o_att = outside_learners(list(off["Student ID"]), names, data.outside_attendance,
                                          data.outside_links, data.students)
        if not o_studs:
            return empty
        r_studs, _ = prepare(data.students, data.evaluations, data.final_cases)
        studs = r_studs + o_studs
        ids = {x["student_id"] for x in studs}
        evs = [e for e in data.evaluations if e["case_id"] in fc and e["student_id"] in ids]
        o_ids = {x["student_id"] for x in o_studs}
        tests = sorted({int(m["test_no"]) for m in data.mcq if 1 <= int(m["test_no"]) <= int(data.cfg["n_mcq"])})
        due = {UNKNOWN_BATCH: (held_mocks(data.evaluations, fc), tests)}
        runs = data.runs(fc)
        improper = improper_submissions(studs, evs, runs, case_ids=fc, all_evaluations=data.evaluations)
        scores = final_scores(studs, evs, data.mcq, fc, data.cfg, view=SO_FAR, due_override=due)
        track = tracker(studs, list(data.attendance) + o_att, evs, data.mcq, fc, improper, scores, data.cfg,
                        min_att=data.min_att, low_perf=data.low_perf, due_override=due)
        track = track[track["Student ID"].isin(o_ids)].reset_index(drop=True)
        keep = ["Student ID", "Consistency", "Average score %", "Latest score %", "Trend"]
        track = track.merge(off[keep], on="Student ID", how="left")
        o_evs = [e for e in evs if e["student_id"] in o_ids]
        return {"track": track, "studs": o_studs, "evs": o_evs, "fc": fc, "due": due,
                "scores": scores[scores["Student ID"].isin(o_ids)].reset_index(drop=True)}
    return _once("outside_course", build)


def integrity(case_ids, evidence=None, min_level="Review", same_batch=False, min_mistakes=2):
    """Integrity analysis of the chosen mock returns; re-run only when the evaluations or filters change."""
    from integrity import analyse
    evs_in = [e for e in data.evaluations if e["case_id"] in case_ids]
    opts = (tuple(evidence) if evidence is not None else None, min_level, bool(same_batch), int(min_mistakes))
    sig = (ctx.cohort, tuple(sorted(case_ids)), len(evs_in), max((str(e.get("evaluated_at") or "") for e in evs_in), default=""),
           len(data.students), opts)
    if ss.get("integ_sig") != sig:
        ids = {e["student_id"] for e in evs_in}
        mis = [m for m in data.mistakes if m["case_id"] in case_ids and m["student_id"] in ids]
        from integrity import TRAINER
        fps = [f for f in ctx.db.fingerprints(list(case_ids)) if f["student_id"] in ids or f["student_id"] == TRAINER]
        ss.integ_res = analyse(evs_in, fps, mis, data.students,
                               evidence=list(evidence) if evidence is not None else None, min_level=min_level,
                               same_batch=same_batch, min_mistakes=min_mistakes) if evs_in else None
        ss.integ_sig = sig
        ss.integ_at = datetime.now().strftime("%d %b %H:%M")
    return ss.integ_res


# ------------------------------------------------------------------ working cohort (top of the sidebar)
def cohort_label(c):
    st_ = c.get("status") or ""
    return f"{c['name']}" + (f" · {st_.lower()}" if st_ in ("Planned", "Completed", "Archived") else "")


def _default_cohort(cohorts):
    running = [c for c in cohorts if c.get("status") == "Running"]
    return (running or [c for c in cohorts if c.get("status") != "Archived"] or cohorts)[-1]["cohort_id"]


def _switch_cohort():
    ss.cohort = ss.w_cohort
    for k in ("keep_batches", "keep_mocks", "eval_case_loaded", "last", "bulk_out", "sub_case", "integ_sig"):
        ss.pop(k, None)


def choose_cohort(where):
    """Sets ctx.cohort from the session (default: the latest running cohort) and draws the picker in `where`.
    Archived cohorts are listed last."""
    cohorts = data.cohorts
    if not cohorts:
        return
    order = sorted(cohorts, key=lambda c: (c.get("status") == "Archived", c.get("created_at") or "", c["cohort_id"]))
    ids = [c["cohort_id"] for c in order]
    if ss.get("cohort") not in ids:
        ss.cohort = _default_cohort(cohorts)
    ctx.cohort = ss.cohort
    info = {c["cohort_id"]: c for c in cohorts}
    ss.w_cohort = ss.cohort
    with where:
        st.selectbox("Working in cohort", ids, key="w_cohort", on_change=_switch_cohort,
                     format_func=lambda c: cohort_label(info[c]),
                     help="Every page shows and changes this cohort only. Add or edit cohorts on the Cohorts page.")


# ------------------------------------------------------------------ global filters (sidebar)
def _mock_options():
    done = {e["case_id"] for e in data.evaluations}
    return [c for c in data.final_cases if c in done] or list(data.final_cases)


def batches_selected():
    """Chosen batches (empty choice = all). Kept outside the widget so it survives moving between pages."""
    opts = data.batches
    return [b for b in ss.get("keep_batches", opts) if b in opts] or opts


def mocks_selected():
    opts = _mock_options()
    return [c for c in ss.get("keep_mocks", opts) if c in opts] or opts


def _keep(widget, keep):
    ss[keep] = list(ss[widget])


def global_filters():
    """Batches and mock returns, shown in the sidebar. Every results page reads them."""
    if not ctx.db:
        return
    b_opts, m_opts = data.batches, _mock_options()
    with (ctx.side or st.sidebar):
        st.caption("FILTERS")
        if b_opts:
            ss.w_batches = [b for b in ss.get("keep_batches", []) if b in b_opts]
            st.multiselect("Batches", b_opts, key="w_batches", placeholder="All batches",
                           on_change=_keep, args=("w_batches", "keep_batches"))
        if m_opts:
            ss.w_mocks = [c for c in ss.get("keep_mocks", []) if c in m_opts]
            st.multiselect("Mock returns", m_opts, key="w_mocks", placeholder="All mock returns",
                           on_change=_keep, args=("w_mocks", "keep_mocks"),
                           format_func=lambda c: f"{c} · {(data.case_info.get(c) or {}).get('title') or ''}"[:40])


# ------------------------------------------------------------------ small UI kit
CSS = """
<style>
#MainMenu, footer, [data-testid="stDecoration"] {visibility: hidden;}
.block-container {padding-top: 2.2rem; padding-bottom: 3rem; max-width: 1280px;}
h1 {font-size: 1.6rem !important; font-weight: 600 !important; letter-spacing: -0.01em;}
h2, h3 {font-weight: 600 !important; letter-spacing: -0.01em;}
h3 {font-size: 1.1rem !important; margin-top: 1.2rem !important;}
[data-testid="stMetric"] {background: #FAFAFA; border: 1px solid #EEE; border-radius: 10px; padding: 12px 14px;}
[data-testid="stMetricLabel"] p {font-size: 0.78rem; color: #666;}
[data-testid="stMetricValue"] {font-size: 1.45rem;}
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {letter-spacing: 0.06em; font-size: 0.7rem;}
.sub {color: #666; margin: -0.6rem 0 1.2rem 0; font-size: 0.95rem;}
.pill {display:inline-block; padding: 2px 10px; border-radius: 999px; font-size: 0.78rem; margin-right: 6px;
       background: #F7ECEF; color: #8E1B3A;}
.pill.cohort {background: #8E1B3A; color: #FFF; margin-right: 10px;}
</style>
"""


def header(title, sub=None, cohort=True):
    """Page title. Pages that work on the working cohort show it next to the subtitle, so nobody uploads or edits
    in the wrong cohort by mistake."""
    st.title(title)
    tag = ""
    if cohort and ctx.db:
        tag = f"<span class='pill cohort'>{_esc(data.cohort.get('name') or ctx.cohort)}</span>"
    if sub or tag:
        st.markdown(f"<div class='sub'>{tag}{sub or ''}</div>", unsafe_allow_html=True)


def _esc(x):
    import html
    return html.escape(str(x or ""))


def needs_db(what="This page"):
    if ctx.db:
        return False
    st.info(f"{what} needs the database. Add `database_url` to the app's secrets.")
    return True


def metrics(items):
    """items: list of (label, value) or (label, value, help)."""
    cols = st.columns(len(items))
    for c, it in zip(cols, items):
        c.metric(it[0], it[1], help=it[2] if len(it) > 2 else None)


def pct(v):
    return "–" if v is None or pd.isna(v) else f"{v:g}%"


def excel_download(label, sheets, file_name, key=None):
    from roster_flag import excel_bytes
    st.download_button(label, excel_bytes(sheets), file_name=file_name, key=key, icon=":material/download:")


def prepared(key, label, build, file_name, mime=None, help=None):
    """Build a file only when asked (reports are slow to make), then offer it for download.
    A prepared file is forgotten when the sidebar filters change, so it never shows stale data."""
    if ctx.db:
        key = f"{key}_{key_hash('|'.join([ctx.cohort] + batches_selected() + ['#'] + mocks_selected()).encode())}"
    c1, c2 = st.columns([1, 1])
    if c1.button(label, key=f"prep_{key}", help=help, use_container_width=True):
        with st.spinner("Preparing..."):
            try:
                ss[f"file_{key}"] = build()
            except Exception:
                log.exception("preparing %s failed", key)
                st.error("Could not prepare this file. The details were logged.")
    if ss.get(f"file_{key}"):
        c2.download_button("Download", ss[f"file_{key}"], file_name=file_name, mime=mime, key=f"dl_{key}",
                           type="primary", icon=":material/download:", use_container_width=True)


def admin_ok():
    return bool(ss.get("admin_ok"))


def staff_name():
    return (ctx.staff or "").strip()


def read_table(upload):
    raw = io.BytesIO(upload.getvalue())
    return pd.read_csv(raw, dtype=str) if upload.name.lower().endswith(".csv") else pd.read_excel(raw, dtype=str)


# ------------------------------------------------------------------ editable tables (create / update / delete)
def grid_diff(base, edited, cols):
    """Compare a st.data_editor result with the table it started from (same index).
    Returns (added rows, changed [(old row, new row)], deleted rows) - rows as dicts."""
    def v(x):
        return "" if x is None or (isinstance(x, float) and pd.isna(x)) else (x.strip() if isinstance(x, str) else x)
    added = [r.to_dict() for i, r in edited.iterrows() if i not in base.index
             and any(v(r.get(c)) != "" for c in cols)]
    deleted = [r.to_dict() for i, r in base.iterrows() if i not in edited.index]
    changed = [(base.loc[i].to_dict(), edited.loc[i].to_dict()) for i in edited.index if i in base.index
               and any(v(base.loc[i, c]) != v(edited.loc[i, c]) for c in cols)]
    return added, changed, deleted


def review_bar(key, added, changed, deleted, what="row"):
    """One line saying what will change, plus Save / Discard. Returns True when Save is pressed.
    Nothing is written until Save, so a slip in the table costs nothing."""
    if not (added or changed or deleted):
        return False
    parts = [f"{len(x)} {lab}" for x, lab in ((added, "new"), (changed, "changed"), (deleted, "deleted")) if x]
    c1, c2, c3 = st.columns([3, 1, 1])
    c1.markdown(f":material/edit_note: **Unsaved:** {', '.join(parts)} {what}(s)")
    save_ = c2.button("Save changes", type="primary", key=f"{key}_save", use_container_width=True)
    if c3.button("Discard", key=f"{key}_discard", use_container_width=True):
        ss[f"{key}_v"] = ss.get(f"{key}_v", 0) + 1          # a new editor key resets the table
        st.rerun()
    return save_


def editor_key(key):
    """Key for a data_editor that review_bar can reset (Discard) and that resets itself after a save."""
    return f"{key}_ed{ss.get(f'{key}_v', 0)}"


def saved(key, msg):
    ss[f"{key}_v"] = ss.get(f"{key}_v", 0) + 1
    forget()
    st.toast(msg, icon=":material/check:")
    st.rerun()
