"""Learners: the register of the working cohort - Student ID, name, email ID and batch - to add, edit and remove
learners. Upload a roster file, or type in the table. Performance (attendance, mock returns, MCQs, marks, flags)
is on the Progress page."""
import io

import pandas as pd
import streamlit as st

from ui.core import (admin_ok, ctx, data, editor_key, grid_diff, header, needs_db, read_table, review_bar, saved, ss,
                     staff_name)


def _sid(v):
    """A Student ID cell as text; '' for a blank cell (an empty cell can arrive as NaN, which must not become 'NAN')."""
    s = "" if v is None or pd.isna(v) else str(v).strip().upper()
    return "" if s in ("NAN", "NONE") else s


def _who():
    return staff_name() or "staff"


def _roster_upload_box():
    st.caption("Upload columns: **Student ID**, **Student Name**, **Batch** and **Email** (the learner's Deloitte email, "
               "used to match class attendance). Uploading again adds new learners and updates existing ones.")
    tmpl = io.BytesIO()
    pd.DataFrame({"Student ID": ["S0001"], "Student Name": ["Example Name"], "Batch": ["Batch-1"],
                  "Email": ["example.ext@deloitte.com"]}).to_excel(tmpl, index=False)
    c1, c2 = st.columns([3, 1])
    up = c1.file_uploader("Roster file", type=["xlsx", "csv"], key=f"roster{ss.get('roster_n', 0)}",
                          label_visibility="collapsed")
    c2.download_button("Template", tmpl.getvalue(), file_name="student_roster_template.xlsx",
                       icon=":material/download:", use_container_width=True)
    if up is not None:
        _roster_upload(up)


def _roster_upload(up):
    try:
        rdf = read_table(up)
        cols = {c.lower().strip(): c for c in rdf.columns}
        cid_ = cols.get("student id") or cols.get("studentid") or cols.get("id")
        cnm = cols.get("student name") or cols.get("name")
        cbt = cols.get("batch")
        cem = next((cols[k_] for k_ in ("email", "email id", "deloitte email id", "deloitte email", "mail id",
                                        "e-mail") if k_ in cols), None)
        if not cid_:
            st.error("No 'Student ID' column found.")
            return
        recs, no_id = [], []
        for _, r in rdf.iterrows():
            sid_ = _sid(r[cid_])
            if not sid_ and cnm and pd.notna(r[cnm]):
                no_id.append(str(r[cnm]).strip())
            if sid_:
                em_ = str(r[cem]).strip().lower() if cem and pd.notna(r[cem]) else ""
                recs.append((sid_, str(r[cnm]).strip() if cnm and pd.notna(r[cnm]) else "",
                             str(r[cbt]).strip() if cbt and pd.notna(r[cbt]) else "Unassigned",
                             em_ if "@" in em_ else ""))
    except Exception as e:
        st.error(f"Could not read the roster: {e}")
        return
    if no_id:
        st.warning(f"{len(no_id)} learner(s) have no Student ID and will **not** be added: {', '.join(no_id[:20])}"
                   f"{'…' if len(no_id) > 20 else ''}. Fill in their IDs and upload again.", icon=":material/badge:")
    twice = sorted({r[0] for r in recs if [x[0] for x in recs].count(r[0]) > 1})
    if twice:
        st.warning(f"Student ID(s) used more than once in this file: {', '.join(twice[:10])}. Only the last row of each "
                   "is kept.", icon=":material/content_copy:")
    new_b = sorted({r[2] for r in recs} - set(data.batch_names))
    st.write(f"**{len(recs)}** learners in the file" + (f", {sum(1 for x in recs if x[3])} with an email."
                                                       if cem else " – no Email column.")
             + (f" New batch(es): {', '.join(new_b)}." if new_b else ""))
    st.dataframe(pd.DataFrame(recs[:20], columns=["Student ID", "Name", "Batch", "Email"]), hide_index=True)
    again = [r[0] for r in recs if r[0] not in data.roster and data.other_cohorts(r[0])]
    if again:
        st.info(f"{len(again)} learner(s) in this file were also in an earlier cohort ({', '.join(again[:8])}"
                f"{'…' if len(again) > 8 else ''}). They join **{data.cohort['name']}** fresh – no results, marks or "
                "attendance come with them, and their earlier cohort keeps its own records.",
                icon=":material/fiber_new:")
    if st.button(f"Save roster to {data.cohort['name']}", type="primary"):
        ctx.db.upsert_students(recs, cohort=ctx.cohort, by=_who())
        ss.roster_n = ss.get("roster_n", 0) + 1
        saved("rs", f"Saved {len(recs)} learners")


def _roster_table():
    studs = data.students
    if not studs:
        st.info("No learners in this cohort yet. Upload a roster above, or add rows in the table below.")
    n_res = {}
    for e in data.evaluations:
        n_res[e["student_id"]] = n_res.get(e["student_id"], 0) + 1
    f1, f2 = st.columns([2, 3])
    q = f1.text_input("Search", placeholder="Name, ID or email", key="rs_q", label_visibility="collapsed")
    pick_b = f2.pills("Batch", data.batch_names, selection_mode="multi", key="rs_b", label_visibility="collapsed")
    view = [x for x in studs if (not pick_b or (x["batch"] or "Unassigned") in pick_b) and
            (not q.strip() or q.lower() in f"{x['student_id']} {x['name'] or ''} {x['email'] or ''}".lower())]
    base = pd.DataFrame([{"Student ID": x["student_id"], "Name": x["name"] or "", "Email": x["email"] or "",
                          "Batch": x["batch"] or "Unassigned"} for x in view],
                        columns=["Student ID", "Name", "Email", "Batch"])
    ed = st.data_editor(base, hide_index=True, use_container_width=True, num_rows="dynamic",
                        key=editor_key("rs") + f"_{q}_{'|'.join(pick_b or [])}",
                        column_config={"Batch": st.column_config.SelectboxColumn(
                            options=data.batch_names or ["Unassigned"], required=True),
                            "Email": st.column_config.TextColumn("Email ID", width="large")})
    st.caption(f"{len(view)} of {len(studs)} learner(s). Edit cells, add a row at the bottom, or select rows and press "
               "Delete. A new batch is added under **Setup → Batches** first. To correct a Student ID use *Fix a Student "
               "ID* below.")
    added, changed, deleted = grid_diff(base, ed, ["Student ID", "Name", "Batch", "Email"])
    problems = []
    for old, new in changed:
        if str(new["Student ID"]).strip().upper() != old["Student ID"]:
            problems.append(f"Student ID {old['Student ID']} can't be edited in the table – use *Fix a Student ID*.")
    new_ids = [_sid(r.get("Student ID")) for r in added]
    for r, sid_ in zip(added, new_ids):
        if not sid_:
            problems.append("A new row has no Student ID.")
        elif sid_ in data.roster:
            problems.append(f"{sid_} is already on this cohort's roster.")
        elif new_ids.count(sid_) > 1:
            problems.append(f"{sid_} is used in more than one new row.")
        if not str(r.get("Name") or "").strip():
            problems.append(f"{sid_ or 'A new row'} needs a name.")
    with_res = [d for d in deleted if n_res.get(d["Student ID"])]
    for p_ in problems:
        st.error(p_)
    ok_del = True
    if deleted:
        st.warning(f"Deleting {len(deleted)} learner(s) also erases their results, MCQ marks and attendance"
                   + (f" ({sum(n_res[d['Student ID']] for d in with_res)} evaluated returns)" if with_res else "") + ".",
                   icon=":material/delete:")
        if with_res and not admin_ok():
            st.caption(":material/lock: Erasing learners with results needs the admin password (Admin page).")
            ok_del = False
        else:
            ok_del = st.checkbox("I understand – erase them", key="rs_del_ok")
    if review_bar("rs", added, changed, deleted, "learner") and not problems and ok_del:
        for old, new in changed:
            ctx.db.update_student(old["Student ID"], new["Name"], new["Batch"], new["Email"], by=_who(),
                                  cohort=ctx.cohort)
        if added:
            ctx.db.upsert_students([(_sid(r["Student ID"]), str(r["Name"]).strip(),
                                     r.get("Batch") or "Unassigned", str(r.get("Email") or "").strip().lower())
                                    for r in added], cohort=ctx.cohort, by=_who())
        if deleted:
            ctx.db.erase_students([d["Student ID"] for d in deleted], by=_who(), cohort=ctx.cohort)
        saved("rs", "Roster saved")


def _roster_tools():
    ids = [x["student_id"] for x in data.students]
    if not ids:
        return
    label = {x["student_id"]: f"{x['student_id']} · {x['name'] or ''} ({x['batch'] or ''})" for x in data.students}
    c1, c2 = st.columns(2)
    with c1.popover("Fix a Student ID", icon=":material/badge:", use_container_width=True):
        st.caption("Corrects the ID everywhere: roster, results, mistakes, MCQ marks, attendance and history.")
        old = st.selectbox("Learner", ids, format_func=label.get, key="fix_old")
        new = st.text_input("Correct Student ID", key="fix_new").strip().upper()
        if st.button("Change ID", type="primary", disabled=not new, key="fix_btn"):
            try:
                ctx.db.change_student_id(old, new, by=_who(), cohort=ctx.cohort)
            except ValueError as e:
                st.error(str(e))
            else:
                saved("rs", f"{old} is now {new}")
    others = [c for c in data.cohorts if c["cohort_id"] != ctx.cohort]
    with c2.popover("Move learners to another cohort", icon=":material/swap_horiz:", use_container_width=True,
                    disabled=not others):
        st.caption("For a learner who switches intake part-way and should keep their results, MCQ marks and "
                   "attendance. (To start someone fresh in a new cohort, just add them to that cohort's roster.)")
        who = st.multiselect("Learners", ids, format_func=label.get, key="mv_ids")
        to = st.selectbox("To cohort", [c["cohort_id"] for c in others], key="mv_to",
                          format_func=lambda c: data.cohort_info[c]["name"])
        tb = [b["name"] for b in ctx.db.batches_of(to)] if to else []
        b = st.selectbox("Batch", tb + ["Unassigned"], key="mv_b")
        if st.button(f"Move {len(who)} learner(s)", type="primary", disabled=not who, key="mv_btn"):
            try:
                ctx.db.move_students(who, to, b, by=_who(), from_cohort=ctx.cohort)
            except ValueError as e:
                st.error(str(e))
            else:
                saved("rs", f"Moved {len(who)} learner(s)")



def page():
    header("Learners", "The register: Student ID, name, email ID and batch. Add, edit or remove learners here – "
                       "performance is on the Progress page.")
    if needs_db():
        return
    _roster_table()
    _roster_tools()
    with st.expander("Upload a roster file", icon=":material/upload_file:", expanded=not data.students):
        _roster_upload_box()
