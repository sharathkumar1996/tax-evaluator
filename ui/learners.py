"""Progress: one row per learner (classes, mock returns, MCQs, marks so far, flags) and a profile for each.

Replaces the old Final results, Batch detail → Students, Learner tracker and Find a report screens."""
import hashlib
import json
import re

import pandas as pd
import streamlit as st

from finalscore import FINAL, final_scores
from grader_core import summarise
from metrics import rebuild_rows
from report_pdf import build_report
from ui.core import (admin_ok, course, ctx, data, excel_download, forget, global_filters, header, metrics,
                     needs_db, outside_course, outsiders, parse_key, pct, report_name, save_settings, ss, staff_name,
                     stamp)

BASE_COLS = ["Student ID", "Name", "Batch", "Readiness", "Flags", "Attendance %", "Mocks evaluated", "Mocks due",
             "MCQ tests taken", "Marks so far", "% of possible so far"]


def _table(track, result, key="lr", extra_cols=(), batch_filter=False, download=None):
    """Searchable learner table with flag filters (both tabs of the page). Returns the clicked Student ID."""
    from attendance import FLAGS
    f1, f2 = st.columns([1, 2])
    q = f1.text_input("Search", placeholder="Name or ID", key=f"{key}_q", label_visibility="collapsed")
    flags = f2.pills("Flags", FLAGS, selection_mode="multi", key=f"{key}_flags", label_visibility="collapsed")
    v = track
    if batch_filter and track["Batch"].nunique() > 1:
        bs = st.pills("Batch", sorted(track["Batch"].unique()), selection_mode="multi", key=f"{key}_batch",
                      label_visibility="collapsed")
        if bs:
            v = v[v["Batch"].isin(bs)]
    if flags:
        v = v[v["Flags"].apply(lambda x: any(f_ in x for f_ in flags))]
    if q.strip():
        v = v[v["Name"].str.contains(q, case=False, na=False) | v["Student ID"].str.contains(q, case=False, na=False)]
    v = v.sort_values(["Flag count", "Attendance %"], ascending=[False, True])
    cols = [c for c in BASE_COLS if c in v.columns] + [c for c in extra_cols if c in v.columns]
    if result is not None:
        v = v.merge(result, on="Student ID", how="left")
        cols.append("Result")
    all_cols = st.toggle("All columns", key=f"{key}_all")
    if all_cols:
        cols = cols + [c for c in v.columns if c not in cols and c not in ("Flag count",)]
    ev = st.dataframe(v[cols], hide_index=True, use_container_width=True, on_select="rerun",
                      selection_mode="single-row", key=f"{key}_table",
                      column_config={"Attendance %": st.column_config.ProgressColumn(format="%.0f%%", min_value=0,
                                                                                     max_value=100),
                                     "Flags": st.column_config.TextColumn(width="medium")})
    if download:
        c1, c2 = st.columns([3, 1])
        c1.caption(f"{len(v)} learner(s). Click a row to open the learner.")
        with c2:
            excel_download("List (Excel)", [(download[0], v[cols])], download[1], key=f"{key}_xls")
    else:
        st.caption(f"{len(v)} learner(s). Click a row to open the learner.")
    rows = ev.selection.rows if ev and ev.selection else []
    if rows:
        return v.iloc[rows[0]]["Student ID"]
    if len(v) == 1 and q.strip():
        return v.iloc[0]["Student ID"]
    return None


def _mocks_and_report(sid, improper):
    """Mock-by-mock table, report download and (admin) delete - shared by both kinds of learner."""
    mine = {e["case_id"]: e for e in data.evaluations if e["student_id"] == sid}
    imp = improper[improper["Student ID"] == sid] if not improper.empty else improper
    lab = {1: "On time", 0: "Late", None: "Not set"}
    rows = []
    for cid in data.final_cases:
        e = mine.get(cid)
        problem = "; ".join(imp.loc[imp["Case"] == cid, "Details"].astype(str)) if not imp.empty else ""
        rows.append({"Mock": cid, "Title": (data.case_info.get(cid) or {}).get("title") or "",
                     "Score /100": round(100 * (e["pct"] or 0), 1) if e else None,
                     "Errors": e["errors"] if e else None,
                     "Submission": lab.get(e.get("on_time")) if e else ("Improper" if problem else "Not received"),
                     "Evaluated (UTC)": (e or {}).get("evaluated_at") or "", "Problem": problem})
    st.markdown("##### Mock returns")
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True,
                 column_config={"Score /100": st.column_config.ProgressColumn(format="%.1f", min_value=0,
                                                                              max_value=100),
                                "Problem": st.column_config.TextColumn(width="large")})
    if not mine:
        return
    _report(sid, mine)


def _profile(sid, c):
    t = c["track"].set_index("Student ID").loc[sid]
    st.divider()
    st.subheader(f"{t['Name']} · {sid}")
    st.markdown(" ".join(f"<span class='pill'>{x}</span>" for x in
                         [t.get("Batch") or "", t.get("Readiness") or ""] + [f for f in str(t.get("Flags") or "")
                                                                              .split(", ") if f]),
                unsafe_allow_html=True)
    metrics([("Attendance", pct(t.get("Attendance %"))),
             ("Mocks evaluated", f"{int(t.get('Mocks evaluated') or 0)} / {int(t.get('Mocks due') or 0)}"),
             ("MCQ tests", f"{int(t.get('MCQ tests taken') or 0)} / {int(t.get('MCQ tests held') or 0)}"),
             ("Marks so far", "–" if pd.isna(t.get("Marks so far")) else f"{t['Marks so far']:g} / 100"),
             ("% of possible", pct(t.get("% of possible so far")))])

    _mocks_and_report(sid, c["improper"])


def _report(sid, mine):
    r1, r2, r3 = st.columns([2, 1, 1])
    case_q = r1.selectbox("Evaluation report", list(mine), key=f"lr_case_{sid}", label_visibility="collapsed",
                          format_func=lambda x: f"Report for {x}")
    e = mine[case_q]
    if r2.button("Prepare report", key=f"lr_prep_{sid}", use_container_width=True):
        kb = ctx.db.case_key_bytes(case_q)
        key_q = parse_key(kb)
        rws = rebuild_rows(key_q, ctx.db.mistakes(sid=sid, case_id=case_q, cohort=ctx.cohort))
        cats, total, out_of = summarise(rws)
        ss.lr_found = (sid, case_q, build_report(e.get("name") or "", sid, key_q, rws, cats, total, out_of,
                                                 e["file_name"], ctx.institute,
                                                 evaluated_on=f"{e['evaluated_at']} UTC"))
        if hashlib.sha256(kb).hexdigest()[:16] != e["key_hash"]:
            st.warning("The answer key changed after this return was marked; the report uses the current key with "
                       "the mistakes recorded at the time. Re-evaluate for an exact report.")
    if ss.get("lr_found") and ss.lr_found[:2] == (sid, case_q):
        r3.download_button("Download", ss.lr_found[2], file_name=report_name(sid, case_q), type="primary",
                           mime="application/pdf", icon=":material/download:", use_container_width=True)
    if admin_ok():
        with st.popover("Delete this evaluation", icon=":material/delete:"):
            st.write(f"Permanently delete **{sid} / {case_q}**? Its score and mistakes are removed.")
            if st.button("Delete", type="primary", key=f"lr_del_{sid}_{case_q}"):
                ctx.db.delete_evaluation(sid, case_q, by=staff_name() or "admin", cohort=ctx.cohort)
                st.toast("Deleted")
                st.rerun()


# ------------------------------------------------------------------ learners not on the roster
def _add_to_roster(sid, name):
    with st.form(f"add_{sid}", border=True):
        st.markdown("**Add to the roster**")
        st.caption("Their saved returns, on-time status and MCQ marks then count in results and batch reports.")
        c1, c2 = st.columns(2)
        nm = c1.text_input("Name", value=name or "")
        em = c2.text_input("Deloitte email", placeholder="Used to match class attendance")
        c3, c4 = st.columns(2)
        b = c3.selectbox("Batch", data.batch_names + ["New batch…"])
        nb = c4.text_input("New batch name", placeholder="Only if 'New batch…'")
        if st.form_submit_button("Add to roster", type="primary"):
            batch = (nb.strip() if b == "New batch…" else b) or "Unassigned"
            if not nm.strip():
                st.error("Enter the learner's name.")
            else:
                email = em.strip().lower() if "@" in em else ""
                ctx.db.upsert_students([(sid, nm.strip(), batch, email)], cohort=ctx.cohort, by=staff_name())
                forget()
                moved = _move_attendance_to_roster(sid, extra_keys=[email])
                if moved:
                    st.toast(f"{moved} class attendance record(s) moved to the roster")
                ss.lr_scope_next = "roster"          # applied before the switch is drawn on the next run
                st.toast(f"{sid} added to {batch}")
                st.rerun()


def _keys_of(sid):
    """Attendance person_keys that belong to Employee ID sid (saved links, or the ID printed in the report)."""
    from attendance import outside_id
    links = data.outside_links
    return sorted({r["person_key"] for r in data.outside_attendance if outside_id(r, links) == sid})


def _move_attendance_to_roster(sid, extra_keys=()):
    """sid has joined the roster: move their not-on-roster class attendance across and remember their report
    email/name so future attendance reports match them."""
    keys = sorted(set(_keys_of(sid)) | {k for k in extra_keys if k})
    if not keys:
        return 0
    aliases = data.setting_json("attendance_aliases")
    aliases.update({k: sid for k in keys})
    links = {k: v for k, v in data.outside_links.items() if k not in keys}
    save_settings({"attendance_aliases": json.dumps(aliases), "outside_links": json.dumps(links)})
    forget("attendance", "outside_attendance", "outsiders", "outside_course")
    return ctx.db.adopt_outside_attendance(sid, keys, staff_name(), cohort=ctx.cohort)


def _link_attendees(df):
    """Class attendees who are not on the roster and have no Employee ID yet: type it in once, it is remembered."""
    from attendance import name_key
    unlinked = ctx.cache.get("outsiders_unlinked") or []
    if not unlinked:
        return
    with st.expander(f"Class attendees without an Employee ID ({len(unlinked)})", icon=":material/link:",
                     expanded=df.empty):
        st.caption("These people joined classes but are not on the roster, and the attendance report has no "
                   "Employee ID for them. Type the **Employee ID** they use for their mock-return folders – their "
                   "classes then show next to their mock returns. If the ID is on the roster, their attendance moves "
                   "to the roster. Suggestions come from names on marked returns; check them.")
        by_name = {}
        for sid_, nm_ in zip(df["Student ID"], df["Name"]):
            if name_key(nm_):
                by_name.setdefault(name_key(nm_), []).append(sid_)
        for x in data.students:
            if name_key(x.get("name")):
                by_name.setdefault(name_key(x["name"]), []).append(x["student_id"])
        um = pd.DataFrame([{**{k: u[k] for k in ("Name in report", "Email", "Batch", "Classes attended",
                                                  "Left early", "Last class")},
                            "Employee ID": (lambda c: c[0] if len(c) == 1 else "")(
                                by_name.get(name_key(u["Name in report"]), []))} for u in unlinked])
        ed = st.data_editor(um, hide_index=True, use_container_width=True, key="or_link_ed",
                            disabled=[c for c in um.columns if c != "Employee ID"],
                            column_config={"Employee ID": st.column_config.TextColumn(
                                help="The ID used in their mock-return folder names (e.g. 164246)")})
        if st.button("Save links", type="primary", key="or_link_save"):
            links, roster_ids, bad, to_roster = dict(data.outside_links), set(data.roster), [], {}
            for u, v in zip(unlinked, ed["Employee ID"]):
                v = re.sub(r"\.0$", "", str(v or "").strip().upper())
                if not v or v == "NAN":
                    continue
                if not re.fullmatch(r"[A-Z0-9-]+", v):
                    bad.append(f"{u['Name in report']}: '{v}'")
                    continue
                if v in roster_ids:
                    to_roster.setdefault(v, []).append(u["person_key"])
                else:
                    links[u["person_key"]] = v
            save_settings({"outside_links": json.dumps(links)})
            ctx.cache.pop("settings", None)
            moved = sum(_move_attendance_to_roster(v, ks) for v, ks in to_roster.items())
            if bad:
                st.error("Not saved (an Employee ID is letters/digits only): " + "; ".join(bad))
            st.toast("Links saved" + (f"; {moved} record(s) moved to roster learners" if moved else ""))
            if not bad:
                st.rerun()


def _attendance_links(sid):
    """Which attendance-report entries count for this learner; a wrong link can be removed."""
    links, keys = data.outside_links, set(_keys_of(sid))
    mine = [r for r in data.outside_attendance if r["person_key"] in keys]
    if not mine:
        return
    per = {}
    for r in mine:
        per.setdefault(r["person_key"], r)
    with st.expander(f"Class attendance taken from ({len(per)})", icon=":material/how_to_reg:"):
        for k, r in per.items():
            c1, c2 = st.columns([4, 1])
            c1.write(f"{r['source_name'] or '–'} · {r['source_email'] or 'no email'} · {r['batch'] or ''}"
                     + ("" if k in links else " · ID from the report"))
            if k in links and c2.button("Unlink", key=f"or_unlink_{sid}_{k}"):
                save_settings({"outside_links": json.dumps({a: b for a, b in links.items() if a != k})})
                st.rerun()


def _outsiders():
    from attendance import FLAG_IMPROPER, FLAG_LOW_ATT, FLAG_LOW_PERF, FLAG_MCQ, FLAG_MOCK, UNKNOWN_BATCH, batch_overview
    from offroster import CONSISTENT
    df = outsiders()
    st.caption(f"Learners who are not on the roster but whose returns were marked or who attend classes, measured "
               f"the same way as roster learners against what their batch has had (their batch is taken from the "
               f"attendance report; *{UNKNOWN_BATCH}* = not seen in class yet, measured against everything held so "
               f"far). They never count in batch results. **{CONSISTENT}** = submitted at least "
               f"{data.off_min_rate:g}% of the mock returns held and averaged {data.off_min_avg:g}% or more "
               f"(Setup → Settings).")
    _link_attendees(df)
    if df.empty:
        st.success("Everyone whose return was marked or who attends classes is on the roster.")
        return
    oc = outside_course()
    track = oc["track"]
    if track.empty:
        st.info("Nobody to show for the chosen mock returns.")
        return
    tot = batch_overview(track).set_index("Batch").loc["All batches"]
    metrics([("Learners", int(tot.get("Learners", 0))),
             ("Avg attendance", pct(tot.get("Average attendance %"))),
             (FLAG_LOW_ATT, int(tot.get(FLAG_LOW_ATT, 0))),
             (FLAG_MOCK, int(tot.get(FLAG_MOCK, 0))),
             (FLAG_IMPROPER, int(tot.get(FLAG_IMPROPER, 0))),
             (FLAG_MCQ, int(tot.get(FLAG_MCQ, 0))),
             (FLAG_LOW_PERF, int(tot.get(FLAG_LOW_PERF, 0))),
             (CONSISTENT, int((track["Consistency"] == CONSISTENT).sum()))])
    view = st.segmented_control("Marks", ["Progress so far", "Final result"], default="Progress so far",
                                key="or_view", label_visibility="collapsed") or "Progress so far"
    result = None
    if view == "Final result":
        fin = final_scores(oc["studs"], oc["evs"], data.mcq, oc["fc"], data.cfg, view=FINAL)
        result = fin[["Student ID", "Result"]]
        st.caption(f"Final result: Pass, or At risk below the pass mark of {data.cfg['pass_mark']:g}.")
    sid = _table(track, result, key="or", extra_cols=("Consistency", "Average score %", "Latest score %"),
                 batch_filter=True, download=("Not on roster", f"Learners_not_on_roster_{stamp()}.xlsx"))
    if not sid:
        return
    r = track.set_index("Student ID").loc[sid]
    st.divider()
    st.subheader(f"{r['Name'] or 'Name not known'} · {sid}")
    st.markdown(f"<span class='pill'>Not on roster</span><span class='pill'>{r['Batch']}</span>"
                f"<span class='pill'>{r['Consistency']}</span><span class='pill'>{r['Readiness']}</span>",
                unsafe_allow_html=True)
    metrics([("Attendance", pct(r["Attendance %"])),
             ("Classes", f"{int(r['Present (80%+)'])} / {int(r['Classes held'])}"),
             ("Mock returns", f"{int(r['Mocks evaluated'])} / {int(r['Mocks due'])}"),
             ("Average score", pct(r["Average score %"])),
             ("MCQ tests", f"{int(r['MCQ tests taken'])} / {int(r['MCQ tests held'])}"),
             ("Marks so far", "–" if pd.isna(r["Marks so far"]) else f"{r['Marks so far']:g}")])
    if r["Flags"]:
        st.caption("Flags: " + r["Flags"])
    _attendance_links(sid)
    _mocks_and_report(sid, ctx.cache.get("outsiders_improper", pd.DataFrame(columns=["Student ID", "Case"])))
    _add_to_roster(sid, r["Name"])


def page():
    header("Progress", "How every learner is doing – attendance, mock returns, MCQs and marks so far.")
    if needs_db():
        return
    global_filters()
    n_out = len(outsiders())
    if ss.get("lr_scope_next"):
        ss.lr_scope = ss.pop("lr_scope_next")
    scope = st.segmented_control("Learners", ["roster", "outside"], default="roster", key="lr_scope",
                                 label_visibility="collapsed",
                                 format_func=lambda x: "On the roster" if x == "roster" else f"Not on roster ({n_out})")
    if scope == "outside":
        _outsiders()
        return
    _roster_view()


def _roster_view():
    if not data.students:
        st.info("Add learners on the **Learners** page first.")
        return
    c = course()
    track = c["track"]
    if track.empty:
        st.info("No learners in these batches.")
        return
    from attendance import FLAG_IMPROPER, FLAG_LOW_ATT, FLAG_LOW_PERF, FLAG_MCQ, FLAG_MOCK, batch_overview
    tot = batch_overview(track).set_index("Batch").loc["All batches"]
    metrics([("Learners", int(tot.get("Learners", 0))),
             ("Avg attendance", pct(tot.get("Average attendance %"))),
             (FLAG_LOW_ATT, int(tot.get(FLAG_LOW_ATT, 0))),
             (FLAG_MOCK, int(tot.get(FLAG_MOCK, 0))),
             (FLAG_IMPROPER, int(tot.get(FLAG_IMPROPER, 0))),
             (FLAG_MCQ, int(tot.get(FLAG_MCQ, 0))),
             (FLAG_LOW_PERF, int(tot.get(FLAG_LOW_PERF, 0)))])
    view = st.segmented_control("Marks", ["Progress so far", "Final result"], default="Progress so far",
                                key="lr_view", label_visibility="collapsed") or "Progress so far"
    result = None
    if view == "Final result":
        fin = final_scores(c["studs"], c["evs"], data.mcq, c["fc"], data.cfg, view=FINAL)
        result = fin[["Student ID", "Result"]]
        st.caption(f"Final result: Pass, or At risk below the pass mark of {data.cfg['pass_mark']:g}.")
    sid = _table(track, result)
    if sid:
        _profile(sid, c)
