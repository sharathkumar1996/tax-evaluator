"""Cohorts: every intake in one place - how each is doing, start a new one, edit or archive one, and a short
checklist for getting a new cohort ready.

A cohort holds its own batches (with trainers), roster, mock-return plan, attendance, MCQ marks and scoring rules.
Answer keys live in a shared library, so a new cohort can reuse the previous cohort's mock returns without
uploading them again. The working cohort is chosen at the top of the sidebar; every other page shows only it."""
from datetime import date

import pandas as pd
import streamlit as st

from db import COHORT_STATUSES
from ui.core import admin_ok, ctx, data, forget, header, metrics, needs_db, ss, staff_name


def _who():
    return staff_name() or "staff"


def _switch(cid):
    ss.cohort = cid
    for k in ("keep_batches", "keep_mocks", "eval_case_loaded", "last", "bulk_out", "sub_case", "integ_sig"):
        ss.pop(k, None)


def _overview():
    """One row per cohort with the numbers that matter (read once for all cohorts)."""
    studs = data.all_students
    evs = data.all_evaluations
    co_of = {x["student_id"]: (x.get("cohort_id") or "C1") for x in studs}
    rows = []
    for c in data.cohorts:
        cid = c["cohort_id"]
        mine = [x for x in studs if co_of[x["student_id"]] == cid]
        ev = [e for e in evs if co_of.get(e["student_id"], e.get("cohort_id") or "C1") == cid]
        on_roster = [e for e in ev if e["student_id"] in co_of]
        plan = ctx.db.cohort_cases(cid)
        rows.append({"cohort_id": cid, "Cohort": c["name"], "Status": c.get("status") or "",
                     "Starts": c.get("starts_on") or "", "Ends": c.get("ends_on") or "",
                     "Batches": len({x["batch"] or "Unassigned" for x in mine}),
                     "Learners": len(mine), "Mock returns": len(plan), "Returns marked": len(ev),
                     "Average score": round(100 * sum(e["pct"] or 0 for e in on_roster) / len(on_roster), 1)
                     if on_roster else None,
                     "Working in": "●" if cid == ctx.cohort else ""})
    return pd.DataFrame(rows)


def _new_cohort():
    with st.form("new_cohort", border=True):
        st.markdown("**Start a new cohort**")
        n = len(data.cohorts) + 1
        c1, c2, c3 = st.columns([2, 1, 1])
        name = c1.text_input("Name", value=f"Cohort {n}", help="e.g. 'Deloitte Form 1040 – Jan 2027'")
        start = c2.date_input("Starts", value=date.today(), format="DD/MM/YYYY")
        end = c3.date_input("Ends", value=None, format="DD/MM/YYYY")
        c4, c5 = st.columns([1, 2])
        status = c4.selectbox("Status", COHORT_STATUSES, index=0)
        notes = c5.text_input("Notes", placeholder="Client, location, anything useful")
        src_ids = [c["cohort_id"] for c in data.cohorts]
        src = st.selectbox("Start from", [""] + src_ids, index=1 + src_ids.index(ctx.cohort) if ctx.cohort in src_ids
                           else 0, format_func=lambda c: "Nothing – start empty" if not c else
                           f"A copy of {data.cohort_info[c]['name']}'s set-up")
        k1, k2 = st.columns(2)
        cp_set = k1.checkbox("Scoring rules and flags", value=True)
        cp_case = k2.checkbox("Mock returns (same answer keys)", value=True)
        st.caption("Learners, results, attendance and MCQ marks are never copied – a new cohort starts with a clean "
                   "roster.")
        go = st.checkbox("Switch to the new cohort", value=True)
        if st.form_submit_button("Create cohort", type="primary"):
            try:
                cid = ctx.db.save_cohort({"name": name, "starts_on": start.isoformat() if start else None,
                                          "ends_on": end.isoformat() if end else None, "status": status,
                                          "notes": notes}, by=_who(), copy_from=src or None,
                                         copy_settings=cp_set, copy_cases=cp_case)
            except ValueError as e:
                st.error(str(e))
            else:
                if go:
                    _switch(cid)
                ss.pop("co_new_open", None)
                forget()
                st.toast(f"{name} created", icon=":material/check:")
                st.rerun()


def _edit(c):
    cid = c["cohort_id"]
    with st.form(f"edit_{cid}", border=True):
        st.markdown(f"**{c['name']}**")
        c1, c2, c3, c4 = st.columns([2, 1, 1, 1])
        name = c1.text_input("Name", value=c["name"])
        d = lambda v: date.fromisoformat(v) if v else None
        start = c2.date_input("Starts", value=d(c.get("starts_on")), format="DD/MM/YYYY")
        end = c3.date_input("Ends", value=d(c.get("ends_on")), format="DD/MM/YYYY")
        status = c4.selectbox("Status", COHORT_STATUSES, index=COHORT_STATUSES.index(c["status"])
                              if c.get("status") in COHORT_STATUSES else 1,
                              help="Archived cohorts are listed last in the sidebar; nothing is deleted.")
        notes = st.text_input("Notes", value=c.get("notes") or "")
        if st.form_submit_button("Save", type="primary"):
            try:
                ctx.db.save_cohort({"cohort_id": cid, "name": name, "starts_on": start.isoformat() if start else None,
                                    "ends_on": end.isoformat() if end else None, "status": status, "notes": notes},
                                   by=_who())
            except ValueError as e:
                st.error(str(e))
            else:
                forget()
                st.toast("Saved", icon=":material/check:")
                st.rerun()
    b1, b2 = st.columns(2)
    if cid != ctx.cohort:
        b1.button(f"Work in {c['name']}", type="primary", icon=":material/login:", on_click=_switch, args=(cid,),
                  use_container_width=True)
    with b2.popover("Delete this cohort", icon=":material/delete:", use_container_width=True,
                    disabled=len(data.cohorts) <= 1):
        if not admin_ok():
            st.caption(":material/lock: Needs the admin password (Admin page).")
        else:
            st.write(f"Deletes **{c['name']}**: its learners with all their results, attendance and MCQ marks, its "
                     "batches, settings and run history. Answer keys stay in the library. This cannot be undone – "
                     "consider *Archived* instead.")
            if st.text_input("Type the cohort name to confirm", key=f"del_{cid}").strip() == c["name"]:
                if st.button("Delete cohort", type="primary", key=f"del_btn_{cid}"):
                    try:
                        ctx.db.delete_cohort(cid, by=_who())
                    except ValueError as e:
                        st.error(str(e))
                    else:
                        if ss.get("cohort") == cid:
                            ss.pop("cohort", None)
                        forget()
                        st.rerun()


def _checklist():
    """What a cohort needs before evaluating, with a link to each step."""
    trainers = data.trainers
    steps = [
        ("Batches and trainers", bool(data.batch_names) and all(trainers.get(b, {}).get("trainer")
                                                                for b in data.batches), "Batches"),
        ("Learners added (with email IDs)", bool(data.students) and all(x["email"] for x in data.students), "Learners"),
        ("Mock returns on the plan", bool(data.cases), "Mock returns"),
        ("Scoring rules checked", bool(data.settings.get("pass_mark")), "Settings"),
    ]
    if all(ok for _, ok, _ in steps):
        return
    st.markdown(f"##### Getting {data.cohort['name']} ready")
    for label, ok, sec in steps:
        c1, c2 = st.columns([4, 1])
        c1.markdown(f"{':material/check_circle:' if ok else ':material/radio_button_unchecked:'} {label}")
        if not ok and c2.button("Open", key=f"chk_{sec}", use_container_width=True):
            if sec == "Learners":
                st.switch_page(ctx.pages["learners"])
            ss.set_sec_next = sec
            st.switch_page(ctx.pages["setup"])


def page():
    header("Cohorts", "Every intake: progress at a glance, start a new cohort, edit or archive one.", cohort=False)
    if needs_db():
        return
    ov = _overview()
    running = ov[ov["Status"] == "Running"]
    metrics([("Cohorts", len(ov)), ("Running", len(running)), ("Learners", int(ov["Learners"].sum())),
             ("Batches", int(ov["Batches"].sum())), ("Returns marked", int(ov["Returns marked"].sum()))])
    show_arch = st.toggle("Show archived", value=False, key="co_arch") if (ov["Status"] == "Archived").any() else True
    view = ov if show_arch else ov[ov["Status"] != "Archived"]
    ev = st.dataframe(view.drop(columns=["cohort_id"]), hide_index=True, use_container_width=True,
                      on_select="rerun", selection_mode="single-row", key="co_table",
                      column_config={"Average score": st.column_config.ProgressColumn(format="%.1f", min_value=0,
                                                                                      max_value=100),
                                     "Working in": st.column_config.TextColumn(" ", width="small")})
    st.caption("Click a cohort to edit it or work in it. ● = the cohort you are working in.")
    sel = ev.selection.rows if ev and ev.selection else []
    if sel:
        _edit(data.cohort_info[view.iloc[sel[0]]["cohort_id"]])
    if st.toggle("Start a new cohort", key="co_new_open",
                 help="For a new intake: its own batches, roster and results. Rules and mock returns can be copied."):
        _new_cohort()
    st.divider()
    _checklist()
