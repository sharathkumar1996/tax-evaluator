# Tax Return Evaluator (IRS fillable forms → evaluation report)

Staff upload a case **answer key** (Excel) once, then upload student returns one at a time or in bulk.
A return is the **IRS fillable forms** (Form 1040, schedules and other forms from irs.gov, filled in and
*saved*). One PDF per form is fine. Printed or flattened PDFs are refused with advice to upload the saved form.

The app checks every item in the key and produces a Simandhar-branded **PDF evaluation report** named
`Evaluation_report_<StudentID>_<CaseID>.pdf`: score out of 100, marks by category, and every mistake
(form + line, student entry, correct entry, marks lost, feedback).

Marking is strict: any difference from the key loses that item's marks. Amounts entered on lines
that should be blank ("unexpected entries") can also deduct marks.

Student PDFs are never stored. With a database (see below) scores and mistakes are saved; without one,
results exist only in the open browser tab.

## Files
| File | Purpose |
|---|---|
| `app.py` | Sign-in, database connection and page navigation |
| `ui/core.py` | Shared state: per-run data cache, the sidebar filters, small UI kit (theme, metrics, on-demand downloads) |
| `ui/evaluate.py` … `ui/help.py` | One file per page: Evaluate, Learners, Submissions, Insights, Reports, Cohorts, Setup, Admin, Help |
| `readers.py` | Entry point for reading a return; checks file limits and damaged files |
| `irs_reader.py` | Reads IRS fillable forms (the values stored in the form's boxes) |
| `grader_core.py` | Form/line names, loading the answer key, and marking a return against it |
| `integrity.py`, `integrity_report.py` | Copying checks and the integrity report |
| `bulk.py` | Groups a bulk upload (PDFs / zips) into one return per student, with zip safety limits |
| `report_pdf.py` | Builds the student PDF report |
| `db.py` | Saves cohorts, batches, students, case keys, scores and mistakes (Neon Postgres); change log |
| `proof.py`, `ui/proof.py` | Script-filled forms: proof from inside the PDF and the evidence report; unproved = no finding |
| `filemade.py`, `ui/filemade.py` | How each file was made: the program that wrote it, filters and report |
| `batchreport.py` | Batch summary, per-mock results, common mistakes, returns not received, integrity per batch |
| `batch_pdf.py` | Consolidated batch report (PDF and Excel) for the trainers |
| `finalscore.py` | Final course score (accuracy + on-time + MCQ), MCQ sheet reading |
| `scorecard.py` | Final scorecard PDF and results workbook |
| `offroster.py` | Consistency rating of learners not on the roster (Deloitte may take on the consistent ones) |
| `metrics.py` | Per-return figures saved with each evaluation; rebuilding a saved report |
| `pdf_common.py` | Shared branded PDF styles (used by the integrity report) |
| `answer_key_template.xlsx` | Blank key for trainers (downloadable inside the app) |
| `make_keys.py` | Template builder and the 'build key from a correct return' function |
| `requirements.txt`, `.streamlit/config.toml` | Deployment settings |
| `tests/` | Automated tests (`python -m pytest tests`), with a blank 2025 Form 1040 as a test form |


## Pages

| Page | What it is for |
|---|---|
| **Evaluate** | Pick the mock return, then mark *One student* or *A batch*; On time / Late, test run |
| **Learners** | The register of the working cohort: Student ID, name, email ID, batch – upload a roster, add, edit, remove, fix an ID, move to another cohort |
| **Progress** | One row per learner (classes, mocks, MCQs, marks, flags); click a row for the learner's profile and reports. *Not on roster* tracks learners whose returns were marked without being on the roster, rated Consistent / Regular, low scores / Irregular (`offroster.py`), with *Add to roster* |
| **Submissions** | One mock return: evaluated (edit On time / Late with a reason), improper, not received, change log |
| **Insights** | Batch comparison and trend, one batch's mocks and common mistakes, integrity checks |
| **Reports** | Trainer, Deloitte, management and integrity files – built only when you press *Prepare* |
| **Cohorts** | Every intake at a glance; start a new cohort (copying rules and mock returns), edit, archive, delete |
| **Setup** | Batches & trainers, mock returns (answer keys, build a key, reuse), class attendance, MCQ marks, settings – each an upload plus an editable table |
| **Admin** | Run history; change log; erasing data (admin password) |
| **Help** | How the app works |

The top of the sidebar sets the **working cohort**; every page shows and changes that cohort only (its name is shown
next to each page title). The sidebar also holds one set of filters (batches, mock returns) used by Learners, Submissions, Insights and Reports,
and *Your name*, recorded with every change. Only the page on screen runs, and each run reads the database once.

## Cohorts (several intakes)

A **cohort** is one intake (e.g. *Cohort 1*, *Jan 2027*). Each cohort has its own batches (with trainers), roster,
mock-return plan (which answer keys it uses and which count in the final score), class attendance, MCQ marks,
scoring rules and flags, and run history. Batch names may repeat across cohorts. Built for about five batches a year,
with no limit on the number of cohorts.

- **Shared answer-key library.** Keys are stored once; a cohort *uses* them (Setup → Mock returns → *Reuse answer
  keys*). A new cohort can copy the previous one's plan. Replacing a key that several cohorts use changes it for all
  of them, so a different paper needs its own Case ID.
- **Enrolment per cohort.** Every learner record (roster entry, result, mistake, MCQ mark, attendance, status
  history) carries its cohort. The same Student ID can join a later cohort and starts there with nothing; their
  earlier cohort keeps its own results. *Move learners* (Learners page) is only for someone who switches intake
  part-way and should take their results along. Results of IDs on no roster are kept under the working cohort.
- **Attendance reports** are matched against the working cohort; people who are learners of another cohort are
  left out (with a note), not treated as "not on roster".
- **Upgrade.** Database version 8 adds the tables `cohorts`, `batches`, `cohort_cases`, `cohort_settings` and
  `change_log`, and a `cohort_id` column to students, evaluations, MCQ marks, attendance and run history.
  Everything saved before becomes **Cohort 1** (batch trainers move from settings into `batches`; the institute name
  stays app-wide). Version 9 makes the cohort part of the key of `students`, `evaluations`, `mistakes`,
  `fingerprints`, `mcq_scores`, `attendance` and `attendance_outside` (and adds it to `submission_log`); the
  trainer's fingerprints are shared (`cohort_id = '*'`). **After version 9, app versions from before it can no
  longer write to the database** – to go back, restore a Neon backup branch made before the upgrade.

## Changing saved data (create, read, update, delete)

| Data | Create | Change | Delete |
|---|---|---|---|
| Cohort | Cohorts → *Start a new cohort* | Cohorts → click a cohort (name, dates, status, notes) | Cohorts (admin; type the name) – or set *Archived* |
| Batch & trainer | Setup → Batches (or a roster naming it) | Rename / merge / trainer in the table | Empty batches, in the table |
| Learner | Learners: roster upload or a new table row; Progress → Not on roster → *Add to roster* | Name, batch, email in the table; *Fix a Student ID*; *Move learners* to another cohort | In the table (admin when they have results) |
| Mock return | Key upload; *Reuse answer keys* | Title, counts in final score (admin) | Off this cohort's plan in the table; whole key under Admin |
| Result | Evaluate | On time / Late (Submissions); *Move a result to the right learner* | Submissions or Learners (admin); a mock's results under Admin |
| Attendance | Report upload | Setup → Attendance → *Correct a class date* | A class date (this cohort only) |
| MCQ marks | Upload; type in the table | In the table | Clear a cell; *Remove a test's marks* |
| Settings | – | Setup → Settings (per cohort; scoring needs admin) | – |

Tables never save as you type: a bar shows what will change, with **Save changes** and **Discard**. Every saved edit
is written to **Admin → Change log** with who made it (the name in the sidebar).

## Programme progress report for Deloitte (PDF)

Reports → Deloitte → **Prepare progress report**. A short,
Simandhar-branded big-picture report for Deloitte management: headline numbers, deployment readiness, key messages,
average score per mock and attendance per class date, batch comparison and concerns at a glance. No learner names and
no integrity check. *Include script-filled forms* (off by default) adds a table of counts to this PDF, or sheets
with learner names to the Excel learner report.

Readiness (also a column in the tracker and the Excel learner report): **On track** = no concern; **Needs attention**
= one concern; **Needs urgent attention** = two or more concerns, or absent for everything. Concerns are the tracker
flags (low class attendance, mock returns missing, submission not accepted, MCQ tests missed, low scores).

## Test runs

Evaluate → **Test run**: returns are marked and reports made as usual, but nothing is written
to the database (no answer key/case, scores, mistakes, integrity data or run history). Reports and downloads are
stamped / named `TEST_...`. Saved cases and the roster can still be used. A key uploaded during a test run is saved
as a case only when you switch the test run off.

## Batch reports

*Insights*: a batch comparison and the average score per mock per batch; one batch's mocks, score spread and common
mistakes; integrity. *Reports → Trainers*: a consolidated
Simandhar-branded PDF + Excel per batch for its trainer (`batchreport.py`, `batch_pdf.py`), one at a time or all as
a zip. Trainers per batch are set under *Setup → Settings* (stored as `batch_trainers`).

## Run history

*Admin → Run history*: every single and bulk evaluation run is recorded (table `eval_runs`):
the files uploaded, the run's options, and for each file or student whether it was evaluated, skipped or failed and
why. Filter by case, period and type; download one run or the whole period as Excel. Student PDF reports are not
stored. Erasing a student removes their rows from the history; admins can delete runs older than 90 days / 1 year.

## Final course score

*Learners* (Progress so far / Final result) and *Reports → Management*: return accuracy 60 (5 marks per mock return × its score; 12 returns at
100 = 60; missing = 0) + on-time submission 20 (1.67 per return on time, all 12 = 20; late = 0) + MCQ tests 20
(5 marks per test × marks/50). Marks add up as the course goes on. Pass mark 70.
All of these are settings (`finalscore.DEFAULTS`, changed in the app with the admin password).

- On-time status is chosen when evaluating (single, or per batch with exceptions), kept on re-evaluation, and
  editable later by staff and admin with a change history (`submission_log`).
- MCQ marks: Excel/CSV with *Student ID* and *Test 1..4* columns (or one *Marks* column plus the test number).
- Views: *Progress so far* (marks earned out of 100, plus marks possible from what the batch has done; no
  result label) and *Final* (Pass, or At risk below 70).
- *Setup → Attendance*: upload the daily 80% attendance reports; the *Learners* page brings classes,
  mock returns (incl. improper submissions, shaded maroon), MCQ tests and marks together with flags; one branded
  Excel report for Deloitte (summary, every learner, one sheet per concern, class-wise).
- Students not on the roster are shaded maroon and tagged NOT ON ROSTER on every screen and Excel download.
- *Submissions* lists, per mock return, improper submissions (could not be evaluated, no PDF, not matched,
  named wrongly) and students not received (did not attempt).
- Downloads: results workbook (results, scoring settings, status changes) and a branded scorecard PDF per student
  (`scorecard.py`).

## Deploy for free on Streamlit Community Cloud (about 15 minutes)

1. **GitHub.** Create a free account at github.com. Click **New repository**, name it
   `tax-evaluator`, choose **Private**, then **Create**.
2. **Upload the code.** In the new repo, click **Add file → Upload files**. Drag in *everything
   from this folder*, including the `.streamlit` folder, and click **Commit changes**.
   Never upload answer keys with real answers or student returns. `.gitignore` blocks them
   if you use git.
3. **Streamlit.** Go to share.streamlit.io, sign in with GitHub, and allow access to the
   private repo when asked.
4. Click **Create app** and choose to deploy from a GitHub repository. Then set:
   - Repository: `your-name/tax-evaluator` · Branch: `irs-fillable` (this version) · Main file: `app.py`
   - App URL: choose one, e.g. `simandhar-tax-eval`
5. Open **Advanced settings**. Set Python to **3.12** and paste into **Secrets**:
   ```toml
   app_password = "choose-a-staff-password"
   institute = "Simandhar Education"
   ```
6. Click **Deploy**. The first build takes a few minutes. Share the URL and password with staff only.

Notes
- The free plan allows **one private app** (from a private repo) and any number of public apps.
  The staff password protects the app either way.
- An app with no visitors for 12 hours goes to sleep. The next visitor clicks
  the wake-up button and waits about a minute.
- To update the app, edit or re-upload files on GitHub. Streamlit redeploys automatically.

## Saving results permanently (Neon database)

Without a database the app works, but results disappear when the browser tab closes.
With one, every evaluation is saved, and the **Learners**, **Progress**, **Submissions**, **Insights**, **Reports** and **Admin** pages work.

1. Create a free account at neon.com and a project (any name, region close to your users).
2. On the project dashboard click **Connect** and copy the connection string. It looks like
   `postgresql://neondb_owner:...@ep-....neon.tech/neondb?sslmode=require`
3. In Streamlit, open the app's **Settings → Secrets** and add a line:
   ```toml
   database_url = "postgresql://neondb_owner:...@ep-....neon.tech/neondb?sslmode=require"
   ```
4. Save. The app restarts, creates its tables, and the sidebar shows **Database connected**.

Only scores and mistakes are stored, not the returns: about 20 rows per return, so 7,200 returns
fit easily in the free 1 GB. The sidebar shows how much space is used.

## Erasing data
**Admin → Erase data** erases (in the working cohort) one mock return's results, a batch, one student, results of IDs
not on the roster; or a whole answer key (all cohorts), or everything. A whole cohort is deleted on the Cohorts page. It is protected by `admin_password` (Secrets); if that is not set, the
staff password is used. Erasing cannot be undone.

Tip: give the test app its own Neon branch (Neon: Branches -> Create branch) and use that branch's
connection string in the test app, so test data never mixes with real results.

## Going back to the previous version

This branch (`irs-fillable`) reads IRS fillable forms only. The branch `database` is the older ATX version with the
database; `stable-v1` is the version without a database. To go back, open the app's
**Settings** in Streamlit and change the branch to `stable-v1`, or deploy a second app from it.
Data already saved in Neon is not affected.

## Run on a laptop instead
```
pip install -r requirements.txt
streamlit run app.py
```

## Writing answer keys
Fastest: in the app, open **Build a key from a correct return** and upload the trainer's correct
return (the saved fillable forms). You get a workbook listing every filled-in item on every form. Set marks, categories and
feedback, then upload it as the key.

Each row is Category, Form (`1040`, `Schedule C`, `Schedule SE`, `Form 8863`, `Schedule C #2` ...),
Line, Correct Value, Marks, Tolerance and Feedback. Line can be:
- a printed line number: `1a`, `2b`, `25a`, `31` (lettered lines like Schedule C `B` work too)
- a column on a multi-column row: `1a (h)`, `8a (d)` on Schedule D (the column letter printed above the row)
- a Form 1040 field: `FS`, `first_name`, `last_name`, `ssn`, `spouse_first_name`, `spouse_last_name`,
  `spouse_ssn`, `address`, `apt`, `city`, `state`, `zip`, `virtual_currency`, `occupation`,
  `spouse_occupation`, and the age/blindness/dependent-of-someone checkboxes
- dependents: `dep1_name`, `dep1_ssn`, `dep1_relationship`, `dep1_ctc`, `dep1_odc` (to `dep4_...`)
- Form 8949 (Form `8949`): `I box` / `II box` = the box ticked (A, B, C, G, H, I in Part I; D, E, F, J, K, L in
  Part II); transaction rows `I 1 row 3 (d)` = Part I, row 3, column (d); totals `I 2 (h)` = Part I line 2, column (h).
  Part II is the same with `II`. A second Form 8949 (another box) is `8949 #2`.
- any other box: `text: <printed label>` or `check: <printed label>` (add `| near: <words>` if needed)

Leave Correct Value blank when the box must be empty.

Only text is lenient: amounts, codes and ZIPs are always matched exactly (within the row's Tolerance).
Names and descriptions are marked leniently: same words in any order, ignoring case and punctuation; an entry with
extra words, or with at least two of the key's words, is accepted ('Software subscription' = 'Video editing software
subscription'). Dates match in any common format (3/2/2023 = 03/02/2023). Write `*` when any entry (or none) is fine,
and `A | B` when either answer is right. Name and SSN boxes at the top of a form never count as unexpected entries.

## Bulk evaluation
Choose **Many returns at once (bulk)**, then upload several PDFs or zips. Name the files:
- With the roster loaded, a folder or file named after the student ("Ravi Kumar", "Ravi_Kumar_M01") is accepted
  with a CHECK NAME warning when the name points to exactly one student.
- `StudentID_CaseID.pdf`: one PDF per student, or
- `StudentID_CaseID_<anything>.pdf`: several PDFs per student (e.g. `S0123_C03_1040.pdf`, `S0123_C03_SchC.pdf`), or
- a folder `StudentID_CaseID` holding that student's PDFs (inside a zip).

Files for another case, badly named files and (optionally) students already evaluated are skipped and
listed. Upload large batches in parts of about 100 returns. Zips are checked before unpacking
(at most 5,000 files, 25 MB per PDF, 1.5 GB unpacked).

## IRS fillable forms
Students download the fillable forms from irs.gov, fill them in **Adobe Acrobat Reader** and save them
(**File > Save**). They must not use *Print to PDF*: printing removes the boxes and the app then
says so instead of marking. Don't merge the forms into one PDF; merging tools often mix up the
boxes, because every IRS form uses the same internal box names (the app warns if it sees this).

How the reader works: every entry is stored in a named box, so the value is exactly what the student
typed, whatever it looks like on screen. The reader links each box to its line from the blank form
itself: the box right of a bold line number is that line (`1a`, `11a`, `25d`; with the column
letter on multi-column rows, `1a (h)`); text boxes are found by the label above them; check boxes by
the label to their right. This link depends only on the blank form, so it is the same for every
student, and it is cached, so bulk marking is fast.

Keys are per tax year: the 2025 Form 1040
has lines such as `11a`, `11b` and `12e`. Build the key from the trainer's correct fillable return
(**Build a key from a correct return**) to get the right line names. A filled-in box the reader
cannot link to a line is listed under **What the system read**, and you can mark it with
`field: <box name>` in the key (e.g. `field: f1_47`).

Tested on the 2025 Form 1040 (every line, the filing status, the dependents table, check boxes and
name/address boxes), Schedules 1, 2, 3, A, B, C, D, E, SE (2026 form) and Form 8949. Schedule SE lines 7 and 14 are amounts
printed on the form, not boxes, so leave them out of answer keys. For each other form you use (Schedules 1-3, C, SE ...), run one trainer
return through the app and check **What the system read** before marking students.

## Integrity checks (copying)
**Insights → Integrity** compares every pair of returns of the same case, across the selected batches,
and explains in plain words what links them. Evidence it looks for:

| Evidence | Points |
|---|---|
| Exactly the same PDF file (also when renamed or uploaded under another ID) | 100 |
| One file contains another student's filled-in work (saved over their file: viewers append each save) | 100 |
| Same PDF save ID (only when the viewer changed it after the blank form was downloaded) | 90 |
| Same created + saved time stamps, to the second, and same software | 70 |
| Same unusual wrong answers on the same lines (rarer mistakes count more; common ones are ignored) | up to 70 |
| Every box identical, including how numbers and names were typed | 50 |
| 0 typed in the same boxes others leave blank / identical capitalisation and spacing | 15 each |
| Saved within 2 minutes of each other | 10 |

Score 90+ = **very likely copied**, 60+ = **likely**, 30+ = **review**. Students linked by "likely" or stronger are
shown as groups. A student file built on the trainer's correct return (uploaded under **Build a key**, with the same
Case ID) is listed separately. Values that every blank IRS form carries, or that most of the batch shares, are
ignored. The tab also lists evaluated IDs that are not on the roster and one name used under several IDs.
Summaries are batch-wise and student-wise, with a PDF and an Excel report.

These are signals for a conversation, not proof: compare the two returns and hear the students before acting.
Only returns evaluated with this version have file fingerprints; older results are compared on wrong answers only.
What is stored: hashes, PDF save IDs and time stamps and the file name. The returns themselves are still not stored.

## Reliability
- Saving an evaluation, and every erase, is a single database transaction: saved completely or not at all.
- Database connections come from a pool and are checked before use (Neon closes idle connections);
  a dropped connection is retried automatically.
- Database upgrades only add columns and are versioned, so the older `database` branch can still use the
  same Neon database. Still, give a test app its own Neon branch.
- Each return in a bulk upload is marked and saved on its own: one bad file is reported as failed and
  the rest continue. Unexpected errors are written to the app log (Streamlit: **Manage app → Logs**).
- Limits on file size, pages and zip contents stop oversized uploads from crashing the app.

## Limits to know
- Form tables with many rows (e.g. Form 8949 transaction lists) are checked through their numbered
  total lines, not row by row.
- PDFs must be the saved fillable forms: not printed, flattened or scanned.
