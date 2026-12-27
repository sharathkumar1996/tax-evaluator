"""Script-filled forms: the proven findings on screen, and the check for mocks marked before it existed."""
import streamlit as st

import proof
from ui.core import ctx, data, log, metrics, ss


def result(c, off_roster=True):
    evs = list(c["evs"])
    if off_roster:
        known = set(data.roster)
        evs += [e for e in data.evaluations if e["case_id"] in c["fc"] and e["student_id"] not in known]
    fps = [f for f in ctx.db.fingerprints(list(c["fc"]), cohort=ctx.cohort, kind=proof.KIND)] if evs else []
    return proof.analyse(evs, fps, c["studs"])


def _check_marked():
    """Read the submitted files again for the evidence only: marks, on-time status and reports stay as they are."""
    with st.expander("Check a mock that is already marked"):
        st.caption("Add the same zips you marked. Only the evidence is stored: marks and on-time status do not change.")
        cid = st.selectbox("Mock return", data.final_cases, index=max(len(data.final_cases) - 1, 0), key="pf_case")
        up = st.file_uploader("Submitted files", type=["zip", "pdf"], accept_multiple_files=True, key="pf_up")
        if not st.button("Check files", key="pf_go", type="primary", disabled=not (up and cid)):
            if ss.get("pf_msg"):
                st.success(ss.pop("pf_msg"))
            return
        from bulk import group_uploads
        from ui.core import key_hash
        groups, skipped = group_uploads([(u.name, u.getvalue()) for u in up], case_id=cid, roster_ids=data.roster)
        groups = list(groups.values()) if isinstance(groups, dict) else list(groups)
        marked = {e["student_id"] for e in data.evaluations if e["case_id"] == cid}
        bar, done, other, failed = st.progress(0.0), 0, [], []
        for i, g in enumerate(groups):
            bar.progress((i + 1) / len(groups), f"{g.student_id} ({i + 1} of {len(groups)})")
            if g.student_id not in marked:
                other.append(g.student_id)
                continue
            try:
                ctx.db.replace_fingerprints(g.student_id, cid, proof.KIND, proof.records(g.load()), ctx.cohort)
                done += 1
            except Exception:
                log.exception("script check failed for %s", g.student_id)
                failed.append(g.student_id)
        ss.pf_msg = (f"Checked {done} return(s) of {cid}." + (f" Not marked yet, so skipped: {', '.join(other)}." if other else "")
                     + (f" Could not read: {', '.join(failed)}." if failed else "")
                     + (f" {len(skipped)} other file(s) skipped." if skipped else ""))
        st.rerun()


def show(c):
    if ctx.db:
        _check_marked()
    res = result(c)
    metrics(proof.headline(res))
    st.caption(f"{proof.HOW} {proof.LIMITS}")
    hit = proof.proved(res)
    st.markdown(f"##### Filled by a script ({len(hit)})")
    if hit.empty:
        st.info("No return in this selection is proved to be filled by a script.")
    else:
        st.dataframe(hit.drop(columns=["Finding"]), hide_index=True, use_container_width=True)
        with st.expander(f"Evidence, form by form ({len(res['evidence'])})"):
            st.dataframe(res["evidence"], hide_index=True, use_container_width=True)
    st.markdown("##### Findings by score")
    st.caption(proof.NOT_USED)
    st.dataframe(proof.by_score(res), hide_index=True, use_container_width=True)
