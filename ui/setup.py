"""Setup: everything you prepare before or during a cohort - batches and trainers, roster, mock returns (answer
keys), class attendance, MCQ marks and settings. Every section works on the working cohort (sidebar).

Each section has the same shape: import a file at the top, then the saved records in an editable table below it.
Edit cells, add rows at the bottom or select rows and delete them; nothing is written until *Save changes*, and
every saved edit is recorded in Admin -> Change log."""
import io
import json

import pandas as pd
import streamlit as st

from finalscore import LABELS, MCQError, check_settings, parse_mcq, per_item
from grader_core import KeyError_
from integrity import TRAINER, fingerprints
from irs_reader import ReaderError
from make_keys import draft_from_return
from readers import read_return
from roster_flag import callout_html
from ui.core import (HERE_TEMPLATE, admin_ok, clean, ctx, data, editor_key, forget, grid_diff, header, key_hash, log,
                     metrics, parse_key, read_table, review_bar, save_settings, saved, ss, staff_name)


def _who():
    return staff_name() or "staff"


# ------------------------------------------------------------------ batches and trainers
def _batches():
    co = data.cohort
    st.caption(f"The batches of **{co['name']}** and their trainers. Rename a batch by editing its name (learners and "
               "class attendance follow; renaming onto an existing batch merges them). A batch can be deleted once "
               "it has no learners. Batches also appear automatically when a roster names them.")
    n_of = {}
    for x in data.students:
        n_of[x["batch"] or "Unassigned"] = n_of.get(x["batch"] or "Unassigned", 0) + 1
    rows = {b["name"]: b for b in data.batch_rows}
    base = pd.DataFrame([{"Batch": b, "Trainer": (rows.get(b) or {}).get("trainer") or "",
                          "Trainer email": (rows.get(b) or {}).get("trainer_email") or "",
                          "Learners": n_of.get(b, 0), "Notes": (rows.get(b) or {}).get("notes") or ""}
                         for b in data.batch_names], columns=["Batch", "Trainer", "Trainer email", "Learners", "Notes"])
    ed = st.data_editor(base, hide_index=True, use_container_width=True, num_rows="dynamic",
                        key=editor_key("bt"), disabled=["Learners"],
                        column_config={"Batch": st.column_config.TextColumn(required=True),
                                       "Learners": st.column_config.NumberColumn(width="small"),
                                       "Notes": st.column_config.TextColumn(width="medium")})
    cols = ["Batch", "Trainer", "Trainer email", "Notes"]
    added, changed, deleted = grid_diff(base, ed, cols)
    blocked = [d["Batch"] for d in deleted if d["Learners"]]
    if blocked:
        st.error(f"{', '.join(blocked)} still {'has' if len(blocked) == 1 else 'have'} learners. Move them to another "
                 "batch under **Roster** first (or rename the batch onto another one to merge).")
    names = [str(r["Batch"]).strip() for _, r in ed.iterrows()]
    dup = sorted({n for n in names if n and names.count(n) > 1})
    if dup:
        st.caption(f":material/merge: {', '.join(dup)} appears twice – saving merges those batches.")
    if review_bar("bt", added, changed, deleted, "batch") and not blocked:
        try:
            for old, new in changed:
                if str(new["Batch"]).strip() != old["Batch"]:
                    ctx.db.rename_batch(ctx.cohort, old["Batch"], str(new["Batch"]).strip(), by=_who())
                ctx.db.save_batch(ctx.cohort, str(new["Batch"]).strip(), new["Trainer"] or "",
                                  new["Trainer email"] or "", new["Notes"] or "", by=_who())
            for r in added:
                ctx.db.save_batch(ctx.cohort, str(r["Batch"] or "").strip(), r.get("Trainer") or "",
                                  r.get("Trainer email") or "", r.get("Notes") or "", by=_who())
            for r in deleted:
                ctx.db.delete_batch(ctx.cohort, r["Batch"], by=_who())
        except ValueError as e:
            st.error(str(e))
        else:
            saved("bt", "Batches saved")


# ------------------------------------------------------------------ roster
def _roster():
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
    _roster_table()
    _roster_tools()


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
        recs = []
        for _, r in rdf.iterrows():
            sid_ = str(r[cid_]).strip().upper()
            if sid_ and sid_ != "NAN":
                em_ = str(r[cem]).strip().lower() if cem and pd.notna(r[cem]) else ""
                recs.append((sid_, str(r[cnm]).strip() if cnm and pd.notna(r[cnm]) else "",
                             str(r[cbt]).strip() if cbt and pd.notna(r[cbt]) else "Unassigned",
                             em_ if "@" in em_ else ""))
    except Exception as e:
        st.error(f"Could not read the roster: {e}")
        return
    new_b = sorted({r[2] for r in recs} - set(data.batch_names))
    st.write(f"**{len(recs)}** learners in the file" + (f", {sum(1 for x in recs if x[3])} with an email."
                                                       if cem else " – no Email column.")
             + (f" New batch(es): {', '.join(new_b)}." if new_b else ""))
    st.dataframe(pd.DataFrame(recs[:20], columns=["Student ID", "Name", "Batch", "Email"]), hide_index=True)
    elsewhere = {}
    for r in recs:
        oc = data.cohort_of(r[0])
        if oc and oc != ctx.cohort:
            elsewhere.setdefault(oc, []).append(r[0])
    move_ok = True
    if elsewhere:
        txt = "; ".join(f"{len(v)} in {(data.cohort_info.get(k) or {}).get('name', k)} ({', '.join(v[:5])}"
                        f"{'…' if len(v) > 5 else ''})" for k, v in elsewhere.items())
        st.warning(f"Some learners in this file are already in another cohort: {txt}. Saving moves them – with their "
                   f"results – into **{data.cohort['name']}**.", icon=":material/swap_horiz:")
        move_ok = st.checkbox("Yes, move them into this cohort", key="roster_move_ok")
    if st.button(f"Save roster to {data.cohort['name']}", type="primary", disabled=not move_ok):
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
    st.markdown("##### Learners")
    f1, f2 = st.columns([2, 3])
    q = f1.text_input("Search", placeholder="Name, ID or email", key="rs_q", label_visibility="collapsed")
    pick_b = f2.pills("Batch", data.batch_names, selection_mode="multi", key="rs_b", label_visibility="collapsed")
    view = [x for x in studs if (not pick_b or (x["batch"] or "Unassigned") in pick_b) and
            (not q.strip() or q.lower() in f"{x['student_id']} {x['name'] or ''} {x['email'] or ''}".lower())]
    base = pd.DataFrame([{"Student ID": x["student_id"], "Name": x["name"] or "", "Batch": x["batch"] or "Unassigned",
                          "Email": x["email"] or "", "Results": n_res.get(x["student_id"], 0)} for x in view],
                        columns=["Student ID", "Name", "Batch", "Email", "Results"])
    ed = st.data_editor(base, hide_index=True, use_container_width=True, num_rows="dynamic",
                        key=editor_key("rs") + f"_{q}_{'|'.join(pick_b or [])}", disabled=["Results"],
                        column_config={"Batch": st.column_config.SelectboxColumn(
                            options=data.batch_names or ["Unassigned"], required=True),
                            "Results": st.column_config.NumberColumn(help="Evaluated mock returns", width="small")})
    st.caption(f"{len(view)} of {len(studs)} learner(s). Edit cells, add a row at the bottom, or select rows and press "
               "Delete. A new batch is added under **Batches** first. To correct a Student ID use *Fix a Student "
               "ID* below.")
    added, changed, deleted = grid_diff(base, ed, ["Student ID", "Name", "Batch", "Email"])
    problems = []
    for old, new in changed:
        if str(new["Student ID"]).strip().upper() != old["Student ID"]:
            problems.append(f"Student ID {old['Student ID']} can't be edited in the table – use *Fix a Student ID*.")
    for r in added:
        sid_ = str(r.get("Student ID") or "").strip().upper()
        if not sid_:
            problems.append("A new row has no Student ID.")
        elif sid_ in data.all_roster:
            oc = data.cohort_of(sid_)
            problems.append(f"{sid_} is already on the roster" + ("" if oc == ctx.cohort else
                            f" of {(data.cohort_info.get(oc) or {}).get('name', oc)} (move them with *Move learners*)."))
        if not str(r.get("Name") or "").strip():
            problems.append(f"{sid_ or 'A new row'} needs a name.")
    with_res = [d for d in deleted if d["Results"]]
    for p_ in problems:
        st.error(p_)
    ok_del = True
    if deleted:
        st.warning(f"Deleting {len(deleted)} learner(s) also erases their results, MCQ marks and attendance"
                   + (f" ({sum(d['Results'] for d in with_res)} evaluated returns)" if with_res else "") + ".",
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
            ctx.db.upsert_students([(str(r["Student ID"]).strip().upper(), str(r["Name"]).strip(),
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
        st.caption("For a learner who switches intake. Their results, MCQ marks and attendance go with them.")
        who = st.multiselect("Learners", ids, format_func=label.get, key="mv_ids")
        to = st.selectbox("To cohort", [c["cohort_id"] for c in others], key="mv_to",
                          format_func=lambda c: data.cohort_info[c]["name"])
        tb = [b["name"] for b in ctx.db.batches_of(to)] if to else []
        b = st.selectbox("Batch", tb + ["Unassigned"], key="mv_b")
        if st.button(f"Move {len(who)} learner(s)", type="primary", disabled=not who, key="mv_btn"):
            ctx.db.move_students(who, to, b, by=_who())
            saved("rs", f"Moved {len(who)} learner(s)")


# ------------------------------------------------------------------ mock returns
def _use_key(data_, name):
    """Without a database the key is kept for this session only (Evaluate reads it)."""
    ss.key, ss.key_bytes, ss.eval_case_loaded = parse_key(data_), data_, None


def _plan():
    """This cohort's mock returns: edit titles, what counts in the final score, take off the plan; reuse keys
    another cohort already has."""
    counts = {}
    for e in data.evaluations:
        counts[e["case_id"]] = counts.get(e["case_id"], 0) + 1
    users = {}
    for co in data.cohorts:
        for k in ctx.db.cohort_cases(co["cohort_id"]):
            users.setdefault(k["case_id"], []).append(co["name"])
    if data.cases:
        st.markdown(f"##### Mock returns of {data.cohort['name']}")
        base = pd.DataFrame([{"Mock return": c["case_id"], "Title": c["title"] or "",
                              "Counts in final score": c["case_id"] in data.final_cases,
                              "Evaluated": counts.get(c["case_id"], 0), "Tax year": c["tax_year"],
                              "Also used by": ", ".join(n for n in users.get(c["case_id"], [])
                                                        if n != data.cohort["name"])} for c in data.cases])
        ed = st.data_editor(base, hide_index=True, use_container_width=True, num_rows="dynamic", key=editor_key("pl"),
                            disabled=["Mock return", "Evaluated", "Tax year", "Also used by"],
                            column_config={"Counts in final score": st.column_config.CheckboxColumn(),
                                           "Title": st.column_config.TextColumn(width="large")})
        added, changed, deleted = grid_diff(base, ed, ["Title", "Counts in final score"])
        if added:
            st.caption(":material/info: New mock returns come from an answer key – upload one below or reuse a saved "
                       "one. The added row is ignored.")
            added = []
        if any(o["Title"] != n["Title"] and n["Also used by"] for o, n in changed):
            st.caption(":material/info: The title is shared by every cohort that uses this answer key.")
        if deleted:
            st.caption(f"Taking {', '.join(d['Mock return'] for d in deleted)} off this cohort's plan hides it here; "
                       "the answer key and any results stay saved and come back if you add it again.")
        if not admin_ok() and (deleted or any(o["Counts in final score"] != n["Counts in final score"]
                                              for o, n in changed)):
            st.caption(":material/lock: Changing what counts in the final score needs the admin password (Admin).")
        elif review_bar("pl", added, changed, deleted, "mock return"):
            for o, n in changed:
                if o["Title"] != n["Title"]:
                    ctx.db.update_case_title(o["Mock return"], n["Title"], by=_who(), cohort=ctx.cohort)
            final = [r["Mock return"] for _, r in ed.iterrows() if r["Counts in final score"]]
            if any(o["Counts in final score"] != n["Counts in final score"] for o, n in changed):
                ctx.db.set_final_cases(final, cohort=ctx.cohort)
                ctx.db.log_change(_who(), ctx.cohort, "Mock return", ", ".join(final)[:200], "final score set")
            for d in deleted:
                ctx.db.unlink_case(ctx.cohort, d["Mock return"], by=_who())
            saved("pl", "Mock returns saved")
    spare = [c for c in data.library if c["case_id"] not in data.case_info]
    if spare:
        with st.expander(f"Reuse answer keys already saved ({len(spare)})", icon=":material/library_add:",
                         expanded=not data.cases):
            st.caption("Answer keys another cohort uses (or used). Adding one here lets you evaluate this cohort "
                       "against the same key – no need to upload it again.")
            pick = st.multiselect("Answer keys", [c["case_id"] for c in spare], key="reuse_pick",
                                  format_func=lambda c: f"{c} · {next(x['title'] for x in spare if x['case_id'] == c)}"
                                  + (f"  (used by {', '.join(users[c])})" if users.get(c) else ""))
            if st.button(f"Add {len(pick)} to {data.cohort['name']}", disabled=not pick, type="primary"):
                ctx.db.link_cases(ctx.cohort, pick, by=_who())
                saved("pl", f"{len(pick)} mock return(s) added")


def _cases():
    if ctx.db:
        _plan()
    st.markdown("##### Add or update an answer key")
    c1, c2 = st.columns([3, 1])
    key_file = c1.file_uploader("Answer key (.xlsx)", type=["xlsx"], key="keyfile", label_visibility="collapsed")
    if HERE_TEMPLATE.exists():
        c2.download_button("Blank key", HERE_TEMPLATE.read_bytes(), file_name="answer_key_template.xlsx",
                           icon=":material/download:", use_container_width=True)
    if key_file is not None and (key_file.name, key_file.size) != ss.get("prev_keyfile"):
        try:
            k_new = parse_key(key_file.getvalue())
        except KeyError_ as e:
            st.error(f"The answer key has problems:\n\n{e}")
            k_new = None
        except Exception as e:
            st.error(f"Could not read this workbook: {e}")
            k_new = None
        if k_new:
            st.write(f"**{k_new.case_id}** · {k_new.title} · {len(k_new.steps)} items · {k_new.total:g} marks")
            if not ctx.db:
                _use_key(key_file.getvalue(), key_file.name)
                st.success("Ready – go to Evaluate. (No database: the key lasts for this session.)")
                ss.prev_keyfile = (key_file.name, key_file.size)
            else:
                lib = {c["case_id"]: c for c in data.library}
                old = lib.get(k_new.case_id)
                n_done = ctx.db.case_eval_count(k_new.case_id) if old else 0
                changed = bool(old) and old["key_hash"] != key_hash(key_file.getvalue())
                others = [co["name"] for co in data.cohorts if co["cohort_id"] != ctx.cohort and k_new.case_id in
                          {k["case_id"] for k in ctx.db.cohort_cases(co["cohort_id"])}]
                if changed and n_done:
                    st.warning(f"{k_new.case_id} already has {n_done} evaluated returns. They keep their scores; "
                               "re-evaluate them if the key's answers changed.")
                if changed and others:
                    st.warning(f"{k_new.case_id} is also used by {', '.join(others)}. Replacing it changes the key "
                               "for them too. If this cohort's paper is different, give it its own Case ID in the "
                               "key file (e.g. a new number) and upload again.", icon=":material/share:")
                if st.button(f"Replace the key for {k_new.case_id}" if changed else
                             f"Save {k_new.case_id} to {data.cohort['name']}", type="primary"):
                    ctx.db.save_case(k_new, key_file.getvalue(), key_file.name, cohort=ctx.cohort)
                    ctx.db.log_change(_who(), ctx.cohort, "Mock return", k_new.case_id,
                                      "key replaced" if changed else "key saved", key_file.name)
                    forget()
                    ss.prev_keyfile = (key_file.name, key_file.size)
                    ss.eval_case_loaded = None
                    st.toast(f"{k_new.case_id} saved")
                    st.rerun()

    with st.expander("No key yet? Build one from the trainer's correct return"):
        st.caption("Every filled-in item becomes a line in a draft key. Set marks, categories and feedback in Excel, "
                   "then upload it above. The trainer's file is also remembered for the integrity checks.")
        good = st.file_uploader("Correct return (PDF files)", type=["pdf"], accept_multiple_files=True, key="goodret")
        b1, b2, b3 = st.columns([1, 2, 1])
        cid = b1.text_input("Case ID", "C01")
        ctitle = b2.text_input("Case title", "")
        cyear = b3.number_input("Tax year", 2015, 2035, 2025)
        b4, b5 = st.columns(2)
        dmarks = b4.number_input("Default marks per item", 0.0, 100.0, 1.0, 0.5)
        dunx = b5.number_input("Marks deducted per unexpected entry", 0.0, 100.0, 1.0, 0.5)
        if st.button("Build draft key", disabled=not good):
            try:
                gfiles = [(f.name, f.getvalue()) for f in good]
                out, n, forms = draft_from_return(gfiles, cid, ctitle, int(cyear), dmarks, dunx)
                if ctx.db and n:
                    try:
                        ctx.db.save_fingerprints(TRAINER, str(cid).strip(), fingerprints(gfiles, read_return(gfiles)))
                    except Exception:
                        log.exception("saving trainer fingerprints failed")
            except ReaderError as e:
                st.error(str(e))
            except Exception:
                log.exception("building a key failed")
                st.error("Could not read this return. The details were logged.")
            else:
                if n == 0:
                    st.error("No filled-in items found. Upload the saved fillable forms, not a printed PDF.")
                else:
                    st.success(f"{n} items found on: {', '.join(forms)}")
                    st.download_button("Download draft key (.xlsx)", out, file_name=f"answer_key_{clean(cid)}.xlsx",
                                       icon=":material/download:")


# ------------------------------------------------------------------ attendance
def _attendance():
    from attendance import (ABSENT, BELOW, PRESENT, AttendanceError, alias_key, match_rows, outside_records,
                            read_reports, report_batches, session_records)
    roster_all = data.students
    if not roster_all:
        st.info("Add the roster first (with the Email column, so attendance can be matched).")
        return
    st.caption("Upload Rajashekhar's daily report (*Deloitte-Form1040-Attendance-80pct-<date>.xlsx*), one or more days "
               "at once. 80%+ of the session = Present; left early = Below 80%; on the roster but not in the report = "
               "Absent. People in the report who are not on the roster are kept too – link them to their Employee ID "
               "under **Learners → Not on roster**. Uploading a date again replaces it.")
    aliases = data.setting_json("attendance_aliases")
    files = st.file_uploader("Attendance reports", type=["xlsx", "csv"], accept_multiple_files=True,
                             key=f"att_files{ss.get('att_n', 0)}", label_visibility="collapsed")
    done_dates = {r["session_date"] for r in ctx.db.attendance_dates(cohort=ctx.cohort)}
    # people in the report who are on ANOTHER cohort's roster: not this cohort's business, and not 'not on roster'
    other_email = {(x["email"] or "").lower(): x for x in data.all_students
                   if x["email"] and x["student_id"] not in data.roster}

    def elsewhere(unmatched_):
        return [r for r in unmatched_ if (r.get("email") or "").lower() in other_email]

    def save_date(ds_, rows_, recs_, unmatched_):
        n_ = ctx.db.save_attendance(ds_, recs_, staff_name(), cohort=ctx.cohort)
        keep = [r for r in unmatched_ if (r.get("email") or "").lower() not in other_email]
        ctx.db.save_outside_attendance(ds_, report_batches(rows_), outside_records(ds_, keep), staff_name(),
                                       cohort=ctx.cohort)
        return n_
    id_opts = [""] + [f"{x['student_id']} - {x['name'] or ''} ({x['batch'] or ''})" for x in roster_all]
    parsed = []
    for f in files or []:
        try:
            for d0, rows in read_reports(f.getvalue(), f.name):
                parsed.append((f"{f.name} | {d0:%d %b %Y}", d0, rows))
        except AttendanceError as e:
            st.error(f"{f.name}: {e}")
        except Exception:
            log.exception("reading attendance failed")
            st.error(f"{f.name} could not be read. Check it is an attendance report.")
    if len(parsed) > 1 and st.button(f"Save all {len(parsed)} dates", type="primary", key="att_save_all"):
        n_all = 0
        for _, d0, rows in parsed:
            recs_, um_ = session_records(d0.isoformat(), match_rows(rows, roster_all, aliases), roster_all)
            n_all += save_date(d0.isoformat(), rows, recs_, um_)
        st.toast(f"Saved {n_all} records for {len(parsed)} dates")
    for label, d0, rows in parsed:
        with st.expander(label, expanded=len(parsed) == 1):
            d = st.date_input("Class date", value=d0, key=f"att_d_{label}")
            ds = d.isoformat()
            recs, unmatched = session_records(ds, match_rows(rows, roster_all, aliases), roster_all)
            away = elsewhere(unmatched)
            unmatched = [r for r in unmatched if r not in away]
            if away:
                names_ = sorted({(data.cohort_info.get(other_email[r["email"].lower()].get("cohort_id") or "C1")
                                  or {}).get("name", "another cohort") for r in away})
                st.caption(f":material/swap_horiz: {len(away)} people in this report are learners of "
                           f"{', '.join(names_)} – they are left out here. Switch to that cohort to save their "
                           "attendance.")
            if not recs and not unmatched:
                st.warning("Nobody in this report belongs to this cohort. Check the working cohort in the sidebar.")
            cnt = pd.Series([r["status"] for r in recs], dtype=str).value_counts()
            metrics([("In the report", len(rows)), (PRESENT, int(cnt.get(PRESENT, 0))),
                     (BELOW, int(cnt.get(BELOW, 0))), (ABSENT, int(cnt.get(ABSENT, 0))),
                     ("Not on roster", len(unmatched))])
            if ds in done_dates:
                st.caption(f"{d:%d %b %Y} is already saved – saving replaces it for the batches in this file.")
            links = {}
            if unmatched:
                st.caption("Not matched to the roster. If someone **is** on the roster (e.g. a different email), link "
                           "them here – the link is remembered. Leave the rest blank: they are saved as **not on "
                           "the roster** and tracked under Learners → Not on roster.")
                um = pd.DataFrame([{"Batch": r["batch"], "Name in report": r["name"], "Email": r["email"],
                                    "Status": r["status"], "Link to roster learner": ""} for r in unmatched])
                ed = st.data_editor(um, hide_index=True, use_container_width=True, key=f"att_um_{label}",
                                    disabled=["Batch", "Name in report", "Email", "Status"],
                                    column_config={"Link to roster learner": st.column_config.SelectboxColumn(
                                        options=id_opts, width="large")})
                for (_, e_), r in zip(ed.iterrows(), unmatched):
                    if e_["Link to roster learner"]:
                        links[alias_key(r)] = e_["Link to roster learner"].split(" - ")[0]
            if st.button(f"Save {d:%d %b %Y}", type="primary", key=f"att_save_{label}"):
                if links:
                    aliases.update(links)
                    save_settings({"attendance_aliases": json.dumps(aliases)})
                    recs, unmatched = session_records(ds, match_rows(rows, roster_all, aliases), roster_all)
                n = save_date(ds, rows, recs, unmatched)
                st.toast(f"Saved {n} records for {d:%d %b %Y}")
    dates = ctx.db.attendance_dates(cohort=ctx.cohort)
    if dates:
        st.markdown("##### Class dates saved")
        st.dataframe(pd.DataFrame(dates).rename(columns={"session_date": "Date", "n": "Records",
                                                         "uploaded_at": "Uploaded", "uploaded_by": "By"}),
                     hide_index=True, use_container_width=True)
        _attendance_editor([r["session_date"] for r in dates])
        with st.popover("Remove a class date", icon=":material/delete:"):
            rm = st.selectbox("Date", [r["session_date"] for r in dates], key="att_rm")
            st.caption(f"Removes {data.cohort['name']}'s records for this date only.")
            if st.button(f"Remove {rm}", type="primary", key="att_rm_btn"):
                ctx.db.erase_attendance(rm, cohort=ctx.cohort, by=_who())
                saved("att", f"{rm} removed")


def _attendance_editor(dates):
    """Correct single records of one class date (e.g. a learner who joined from another device)."""
    from attendance import ABSENT, BELOW, PRESENT
    with st.expander("Correct a class date", icon=":material/edit_calendar:"):
        d = st.selectbox("Class date", dates[::-1], key="att_ed_date")
        have = {a["student_id"]: a for a in data.attendance if a["session_date"] == d}
        NONE = "– no class –"
        base = pd.DataFrame([{"Student ID": x["student_id"], "Name": x["name"] or "", "Batch": x["batch"] or "",
                              "Status": (have.get(x["student_id"]) or {}).get("status") or NONE,
                              "How matched": (have.get(x["student_id"]) or {}).get("matched_by") or ""}
                             for x in data.students])
        st.caption("*– no class –* means the learner's batch had no class that day (no record). Changes are logged.")
        ed = st.data_editor(base, hide_index=True, use_container_width=True, key=editor_key("att") + d,
                            disabled=["Student ID", "Name", "Batch", "How matched"],
                            column_config={"Status": st.column_config.SelectboxColumn(
                                options=[PRESENT, BELOW, ABSENT, NONE], required=True)})
        _, changed, _ = grid_diff(base, ed, ["Status"])
        if review_bar("att", [], changed, [], "record"):
            ctx.db.set_attendance([(d, n["Student ID"], None if n["Status"] == NONE else n["Status"])
                                   for _, n in changed], _who(), cohort=ctx.cohort)
            saved("att", f"{len(changed)} record(s) saved")


# ------------------------------------------------------------------ MCQ marks
def _mcq():
    cfg = data.cfg
    st.caption(f"A **Student ID** column and one column per test, **Test 1** … **Test {cfg['n_mcq']:g}** (out of "
               f"{cfg['mcq_out_of']:g}). Blank cells are left as they are; uploading a mark again replaces it.")
    c1, c2 = st.columns([3, 1])
    up = c1.file_uploader("MCQ marks", type=["xlsx", "csv"], key="mcq_file", label_visibility="collapsed")
    tno = c2.selectbox("Single 'Marks' column is test", list(range(1, int(cfg["n_mcq"]) + 1)), key="mcq_tno")
    if up is not None:
        try:
            recs = parse_mcq(read_table(up) if up.name.lower().endswith(".csv") else
                             pd.read_excel(io.BytesIO(up.getvalue())), cfg, test_no=tno)
        except MCQError as e:
            st.error(str(e))
            recs = []
        except Exception:
            log.exception("reading MCQ file failed")
            st.error("This file could not be read. Save it as .xlsx or .csv and try again.")
            recs = []
        if recs:
            unknown = sorted({sid for sid, _, _ in recs} - set(data.roster))
            away = [x for x in unknown if data.cohort_of(x)]
            if away:
                st.warning(f"{len(away)} ID(s) belong to another cohort ({', '.join(away[:6])}"
                           f"{'…' if len(away) > 6 else ''}). Their marks are saved with them and show in their cohort.",
                           icon=":material/swap_horiz:")
                unknown = [x for x in unknown if x not in away]
            st.write(f"**{len(recs)}** marks for **{len({r[0] for r in recs})}** learners, test(s) "
                     f"{', '.join(map(str, sorted({t for _, t, _ in recs})))}.")
            if unknown:
                st.markdown(callout_html(unknown, "student ID(s) in this sheet are",
                                         "Their marks are saved and count once they are on the roster."),
                            unsafe_allow_html=True)
            if st.button("Save MCQ marks", type="primary"):
                ctx.db.save_mcq(recs, staff_name(), cohort=ctx.cohort)
                ctx.db.log_change(_who(), ctx.cohort, "MCQ marks", up.name, "uploaded", f"{len(recs)} marks")
                saved("mq", f"{len(recs)} marks saved")
    _mcq_table(cfg)


def _mcq_table(cfg):
    """Every learner of the cohort (plus IDs not on the roster that have marks), one column per test, editable."""
    if not data.students and not data.mcq:
        return
    n = int(cfg["n_mcq"])
    tests = [f"Test {t}" for t in range(1, n + 1)]
    marks = {(m["student_id"], int(m["test_no"])): m["marks"] for m in data.mcq}
    people = [(x["student_id"], x["name"] or "", x["batch"] or "") for x in data.students]
    people += [(i, "", "NOT ON ROSTER") for i in sorted({m["student_id"] for m in data.mcq} - set(data.roster))]
    st.markdown("##### Marks")
    q = st.text_input("Search", placeholder="Name or ID", key="mq_q", label_visibility="collapsed")
    people = [p_ for p_ in people if not q.strip() or q.lower() in f"{p_[0]} {p_[1]}".lower()]
    base = pd.DataFrame([dict({"Student ID": i, "Name": nm, "Batch": b},
                              **{f"Test {t}": marks.get((i, t)) for t in range(1, n + 1)}) for i, nm, b in people],
                        columns=["Student ID", "Name", "Batch"] + tests)
    for c in tests:
        base[c] = pd.to_numeric(base[c], errors="coerce").astype(float)
    ed = st.data_editor(base, hide_index=True, use_container_width=True, key=editor_key("mq") + q,
                        disabled=["Student ID", "Name", "Batch"],
                        column_config={c: st.column_config.NumberColumn(min_value=0.0, max_value=float(
                            cfg["mcq_out_of"]), step=0.5, format="%g") for c in tests})
    st.caption(f"Type or correct a mark (out of {cfg['mcq_out_of']:g}); clear a cell to remove it. Blank = test not "
               "taken.")
    _, changed, _ = grid_diff(base, ed, tests)
    recs = []
    for o, nw in changed:
        for t in range(1, n + 1):
            a, b = o[f"Test {t}"], nw[f"Test {t}"]
            a = None if a is None or pd.isna(a) else float(a)
            b = None if b is None or pd.isna(b) else float(b)
            if a != b:
                recs.append((o["Student ID"], t, b))
    if review_bar("mq", [], changed, [], "learner"):
        ctx.db.save_mcq(recs, _who(), cohort=ctx.cohort)
        ctx.db.log_change(_who(), ctx.cohort, "MCQ marks", f"{len(recs)} mark(s)", "edited",
                          "; ".join(f"{s_} T{t}={'-' if m is None else f'{m:g}'}" for s_, t, m in recs)[:900])
        saved("mq", f"{len(recs)} mark(s) saved")
    held = sorted({t for _, t in marks})
    if held:
        with st.popover("Remove a test's marks", icon=":material/delete:"):
            t = st.selectbox("Test", held, key="mq_rm", format_func=lambda x: f"Test {x}")
            st.caption(f"Removes Test {t} marks of {data.cohort['name']} only.")
            if st.button(f"Remove Test {t}", type="primary", key="mq_rm_btn"):
                ids = sorted({i for (i, tt) in marks if tt == t})
                ctx.db.erase_mcq_test(t, ids=ids)
                ctx.db.log_change(_who(), ctx.cohort, "MCQ marks", f"Test {t}", "removed", f"{len(ids)} marks")
                saved("mq", f"Test {t} removed")


# ------------------------------------------------------------------ settings
def _settings():
    cfg = data.cfg
    pa, po, pt = per_item(cfg)
    st.caption(f"These rules apply to **{data.cohort['name']}** only; a new cohort starts with a copy of them.")
    st.markdown("##### Final course score")
    st.caption(f"Accuracy {cfg['w_accuracy']:g} + on time {cfg['w_on_time']:g} + MCQ {cfg['w_mcq']:g} = 100. Each "
               f"mock return is worth {pa:.2f} accuracy and {po:.2f} on-time marks; each MCQ test {pt:.2f}. "
               f"Pass mark {cfg['pass_mark']:g}.")
    if not admin_ok():
        st.caption(":material/lock: Changing the scoring rules needs the admin password (Admin page).")
    with st.form("cfg_form"):
        vals, cols = {}, st.columns(3)
        for i, (k_, lab_) in enumerate(LABELS.items()):
            vals[k_] = cols[i % 3].number_input(lab_, value=float(cfg[k_]), min_value=0.0, step=1.0,
                                                disabled=not admin_ok(), key=f"cfg_{k_}")
        pick = st.multiselect("Mock returns that count in the final score", list(data.case_info),
                              default=[c for c in data.final_cases if c in data.case_info], disabled=not admin_ok(),
                              format_func=lambda c: f"{c} · {data.case_info[c]['title'] or ''}")
        if st.form_submit_button("Save scoring", disabled=not admin_ok()):
            newcfg = {k_: (int(v) if float(v).is_integer() else v) for k_, v in vals.items()}
            errs = check_settings(newcfg)
            if errs:
                st.error(" ".join(errs))
            else:
                save_settings(newcfg)
                ctx.db.set_final_cases(pick, cohort=ctx.cohort)
                ctx.db.log_change(_who(), ctx.cohort, "Settings", "final course score", "changed",
                                  ", ".join(f"{k}={v}" for k, v in newcfg.items()))
                saved("cfg", "Scoring saved")

    st.markdown("##### Flags and ratings")
    with st.form("flags_form"):
        r1, r2 = st.columns(2)
        new_min = r1.number_input("Low class attendance below (% of classes at 80%+)", 0.0, 100.0, data.min_att, 5.0)
        new_low = r2.number_input("Not performing well below (% of marks possible so far)", 0.0, 100.0,
                                  data.low_perf, 5.0)
        st.caption("Learners not on the roster are rated **Consistent** when they submit at least this share of the "
                   "mock returns held so far and average at least this score.")
        r3, r4 = st.columns(2)
        off_rate = r3.number_input("Consistent: mock returns submitted (% of those held)", 0.0, 100.0,
                                   data.off_min_rate, 5.0)
        off_avg = r4.number_input("Consistent: average score at least (%)", 0.0, 100.0, data.off_min_avg, 5.0)
        if st.form_submit_button("Save flags"):
            save_settings({"att_min_pct": str(new_min), "low_perf_pct": str(new_low),
                           "offroster_min_rate": str(off_rate), "offroster_min_avg": str(off_avg)})
            ctx.db.log_change(_who(), ctx.cohort, "Settings", "flags and ratings", "changed")
            saved("cfg", "Saved")

    st.caption(":material/person: Trainers are set per batch under **Batches**.")
    st.markdown("##### Reports (all cohorts)")
    with st.form("inst_form"):
        inst = st.text_input("Institute name on reports", ctx.institute)
        if st.form_submit_button("Save"):
            save_settings({"institute": inst.strip()})
            saved("cfg", "Saved")


SECTIONS = {"Batches": _batches, "Roster": _roster, "Mock returns": _cases, "Attendance": _attendance,
            "MCQ marks": _mcq, "Settings": _settings}


def page():
    header("Setup", "Batches, roster, mock returns, attendance, MCQ marks and settings – upload, then edit in the "
                    "tables.")
    if not ctx.db:
        st.info("Without a database only an answer key can be loaded, for this session.")
        _cases()
        return
    if ss.get("set_sec_next"):                          # another page asked to open a section
        ss.set_sec = ss.pop("set_sec_next")
    first = "Roster" if not data.students else "Mock returns"
    sec = st.segmented_control("Section", list(SECTIONS), default=first, key="set_sec",
                               label_visibility="collapsed") or first
    st.write("")
    SECTIONS[sec]()
