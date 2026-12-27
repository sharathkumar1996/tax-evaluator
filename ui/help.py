"""Help: how the app works, short and task-first."""
import streamlit as st

from ui.core import header

TEXT = """
### Cohorts – one app for every intake
Each intake (e.g. *Cohort 1*, *Jan 2027*) is a **cohort** with its own batches and trainers, roster, mock-return plan,
attendance, MCQ marks and scoring rules. Batch names can repeat across cohorts (both can have *Batch-1*).
- **Working in cohort** (top of the sidebar) decides what every page shows and changes. Its name is shown next to
  each page title.
- **Cohorts** page: all cohorts at a glance, **Start a new cohort** (copy the previous cohort's rules and mock
  returns), edit dates/status, *Archive* a finished one, or delete one (admin).
- Answer keys are shared: a new cohort reuses them (*Setup → Mock returns → Reuse answer keys*). Replacing a key used
  by several cohorts changes it for all of them – give a different paper its own Case ID.
- A learner who joins a new cohort (same Student ID) starts fresh there: just add them to the new cohort's roster.
  Their earlier cohort keeps its results. *Learners → Move learners* is only for someone who switches intake
  part-way and should take their results along.

### Changing saved data
**Learners** is the register (Student ID, name, email ID, batch); every list under **Setup** is an editable table
too: edit a cell, add a row at the bottom, or select rows and delete.
Nothing is saved until **Save changes** (or **Discard**). Batches: rename, merge, add trainers, delete empty ones.
Learners: edit names/batches/emails, add or remove learners, *Fix a Student ID*. Mock returns: titles, what counts,
take off the plan. Attendance: *Correct a class date*. MCQ marks: type, correct or clear marks.
Results: **Submissions** → *Move a result to the right learner* (wrong ID in the folder name) or *Delete a result*.
Every change is recorded in **Admin → Change log**. Erasing learners with results, deleting results and deleting a
cohort need the admin password.

### The weekly loop
1. **Setup → Mock returns** – upload the answer key once per mock (or build a draft from the trainer's correct return).
2. **Evaluate** – pick the mock, then *One student* or *A batch*. Choose On time / Late (with exceptions for a batch).
3. **Submissions** – chase the *Improper* and *Not received* lists; fix On time / Late with a reason.
4. **Progress** – who needs attention. Click a learner for everything about them, including report downloads.
5. **Reports** – trainer, Deloitte, management and integrity files, from the sidebar filters.

The **sidebar filters** (batches, mock returns) apply to Learners, Submissions, Insights and Reports.
Enter **your name** in the sidebar so changes are recorded against you.

### Learners not on the roster
Returns from IDs that are not on the roster are still marked and saved. **Progress → Not on roster** tracks them,
because Deloitte may take on those who are consistent: *Consistent* = submitted at least 80% of the mock returns
held so far and averaged at least the pass mark; *Regular, low scores*; *Irregular*. Each shows the trend (first
vs latest score). Click one to see their returns, download a report, or **Add to roster** – their saved returns
then count in results. The list is also under **Reports → Deloitte**. Limits are under **Setup → Settings**.

### How learners must save their return
- Fill in the IRS fillable PDFs in **Adobe Acrobat Reader** and **save** them (File > Save). One PDF per form.
- **Don't print to PDF** or flatten – that removes the boxes and the file is refused.
- Name the folder or files `StudentID_CaseID` (e.g. `164001_M02`). Near-misses (`MO2`, `M2`, spaces, hyphens) are
  matched and marked **CHECK NAME**. An empty (0-byte) file is treated as a form not submitted.

### How marks are given
- Every item in the key has its own marks; the total is scaled to **100**. One mistake costs only that item.
- An answer must match the key within the key's rounding tolerance.
- Amounts on lines that should be blank deduct the marks set in the key. A missing form makes its items wrong.
- Before sharing a report flagged *check*, open **What the system read**. Unreadable items are marked 0.

### Final course score
| Part | Marks | How |
|---|---|---|
| Return accuracy | 60 | 5 per mock return, in proportion to its score; not submitted = 0 |
| On-time submission | 20 | 1.67 per return submitted on time; late = 0 |
| MCQ tests | 20 | 5 per test, in proportion to its marks out of 50 |

Pass mark **70**. Change these under **Setup → Settings** (admin). Tick only the real mock returns there, so practice
cases don't count. *Progress so far* shows marks earned and marks possible so far; *Final result* gives Pass / At risk.

### Flags (Learners)
*Low class attendance*, *Missed mock returns*, *Improper submission* (sent but not accepted), *Missed MCQ tests*,
*Not performing well*, *Absent for everything*. Readiness: no flag = On track, one = Needs attention, two or more =
Needs urgent attention. Limits are under **Setup → Settings**.

### Attendance
Upload Rajashekhar's daily report under **Setup → Attendance**. 80%+ of the session = Present, left early = Below 80%
(not counted), not in the report = Absent. Learners are matched by Deloitte email, then name; link anyone unmatched
once and it is remembered. People in the report who are **not on the roster** are kept separately (they never affect
batch results): under **Progress → Not on roster**, type each one's Employee ID once and their classes show next to
their mock returns. When they are added to the roster, their classes move across with them.

### Integrity (Insights → Integrity)
Compares returns of the same mock: identical files, files saved over another learner's work, the same hidden save
IDs, the same unusual wrong answers, identical typing habits, and files built on the trainer's correct return.
It refreshes by itself when returns are added. Treat results as leads to check, not proof.

**Script-filled forms** (first tab) lists only returns where the file itself proves that a script filled the boxes. A perfect
score, a fast upload, a missing save date or a browser is never treated as evidence; anything unproved is *No finding*.
For mocks marked before this check existed, add the same zips under *Check a mock that is already marked* – marks do not
change. The evidence report is under **Reports → Integrity**, and stays out of the Deloitte reports unless switched on.

**How the file was made** (last tab, for information) shows which program wrote each PDF: a normal save, another PDF tool, no save date
(a browser or a script), or a script or code library such as pypdf. Filter by type, program and number of mocks. It covers mocks marked earlier too.
It cannot tell who worked out the answers, and never changes a mark. In **Reports → Integrity** choose what to include.

### Admin
**Run history** records every evaluation run – what was uploaded and why each file was evaluated, skipped or failed.
**Erase data** (admin password) removes a mock's results, a mock, a batch, a learner, or everything.

### Privacy
Learner PDFs are not stored – only scores, mistakes and the reader's notes. Without a database nothing is kept after
the tab closes.
"""


def page():
    header("Help", cohort=False, sub="How the app works.")
    st.markdown(TEXT)
