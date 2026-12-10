"""Runs one page of the app the way app.py does, for tests/test_pages.py (Streamlit AppTest).
The page comes from session_state['PAGE']; the database URL from secrets."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import streamlit as st  # noqa: E402

from db import DB  # noqa: E402
from ui import admin, cohorts, evaluate, help as helppage, insights, learners, register, reports, setup, submissions  # noqa
from ui.core import CSS, choose_cohort, ctx, ss  # noqa: E402

st.markdown(CSS, unsafe_allow_html=True)
ctx.cache = {}
if "dbo" not in ss:
    ss.dbo = DB(st.secrets["database_url"])
    ss.dbo.ensure_cohort()
ctx.db, ctx.institute, ctx.staff = ss.dbo, "Simandhar Education", "Tester"
ctx.pages = {"setup": st.Page(setup.page, title="Setup", url_path="setup"),
             "learners": st.Page(register.page, title="Learners", url_path="learners")}
choose_cohort(st.sidebar.container())
ctx.side = st.sidebar.container()
{"evaluate": evaluate.page, "learners": register.page, "progress": learners.page, "submissions": submissions.page, "insights": insights.page,
 "reports": reports.page, "cohorts": cohorts.page, "setup": setup.page, "admin": admin.page,
 "help": helppage.page}[ss.get("PAGE", "cohorts")]()
