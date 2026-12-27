"""The 'How the file was made' filters, shared by Insights and Reports."""
import streamlit as st

import filemade as fm
from ui.core import ctx, data, ss


def result(c, off_roster=True):
    """Every evaluated return of the chosen batches and mock returns (optionally also learners not on the roster)."""
    evs = list(c["evs"])
    if off_roster:
        known = set(data.roster)
        evs += [e for e in data.evaluations if e["case_id"] in c["fc"] and e["student_id"] not in known]
    sig = (ctx.cohort, tuple(c["fc"]), off_roster, tuple(sorted({x["batch"] for x in c["studs"]})), len(c["studs"]),
           len(evs), max((str(e.get("evaluated_at") or "") for e in evs), default=""))
    if ss.get("fm_sig") != sig:
        ss.fm_res = fm.analyse(evs, ctx.db.fingerprints(list(c["fc"]), cohort=ctx.cohort), c["studs"])
        ss.fm_sig = sig
    return ss.fm_res


def filters(c, key):
    """The filter box. -> (result, selection, text that changes with every option)."""
    with st.container(border=True):
        st.markdown("**How the file was made**")
        kinds = st.pills("Show", fm.KINDS, selection_mode="multi", default=fm.DEFAULT_KINDS, key=f"{key}_kinds",
                         help="Script or code library: written by a programming library such as pypdf. Other PDF tool: "
                              "Apple Preview, iLovePDF and similar. No save date: the file still carries only the IRS's own dates (many browsers do "
                              "this, a script can too). Normal save: the IRS form saved in Acrobat Reader or "
                              "a similar viewer.") or []
        a, b, d = st.columns([2, 1, 1.2])
        off = d.checkbox("Include not on roster", value=True, key=f"{key}_off")
        res = result(c, off)
        progs = a.multiselect("Program", fm.programs(res, kinds), key=f"{key}_prog", placeholder="Every program")
        mm = b.number_input("In at least this many mocks", min_value=1, max_value=20, value=1, step=1,
                            key=f"{key}_min")
    sel = fm.select(res, kinds, progs, mm)
    return res, sel, f"{sorted(kinds)}|{sorted(progs)}|{mm}|{off}|{ss.get('fm_sig')}"


def show(c, key):
    """On-screen view (Insights)."""
    res, sel, _ = filters(c, key)
    from ui.core import metrics
    metrics([(k, n, f"{m} learner(s)") for k, n, m in fm.headline(res)])
    st.caption(fm.NOTE)
    st.markdown(f"##### Learners matching the filter ({len(sel['students'])})")
    if sel["students"].empty:
        st.info("No returns match these filters.")
        return
    st.dataframe(sel["students"], hide_index=True, use_container_width=True)
    with st.expander(f"Mock by mock ({len(sel['returns'])}) and every form ({len(sel['files'])})"):
        st.dataframe(sel["returns"], hide_index=True, use_container_width=True)
        st.dataframe(sel["files"], hide_index=True, use_container_width=True)
