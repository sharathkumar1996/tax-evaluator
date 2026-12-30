"""
db.py - permanent storage for students, cases (answer keys), evaluations and mistakes.

* Production: PostgreSQL (Neon). Set `database_url` in Streamlit Secrets, e.g.
  database_url = "postgresql://user:password@ep-xxx-pooler.neon.tech/neondb?sslmode=require"
* Testing / laptop: a local SQLite file is used when database_url starts with "sqlite:///".
* If no database_url is set the app still works, but nothing is saved after the tab closes.

Design
------
* Every multi-statement change (saving an evaluation, erasing a batch ...) runs in ONE transaction:
  it is saved completely or not at all - never half-written.
* Connections come from a small pool (psycopg_pool), so several staff members can work at the
  same time without sharing one connection. Each connection is checked before use, which
  handles Neon closing idle connections when it scales to zero.
* A transaction that fails because the connection dropped is retried (up to 3 times, with a
  short wait). All writes are upserts or deletes, so retrying them is safe.
* The schema is versioned (table `schema_version`). Upgrades only ADD tables, columns and
  indexes, so an older copy of the app can keep using the same database. Upgrades take a
  database lock, so two app instances starting together cannot run them twice.

To keep the database small, only the items a student got wrong (plus unexpected entries
and unreadable items) are stored. Correct items are rebuilt from the case's answer key
when a report is regenerated.
"""
import base64
import hashlib
import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone

log = logging.getLogger("tax_evaluator.db")

BASE_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS students (
        student_id TEXT PRIMARY KEY,
        name TEXT,
        batch TEXT,
        updated_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS cases (
        case_id TEXT PRIMARY KEY,
        title TEXT,
        tax_year INTEGER,
        total_marks REAL,
        n_steps INTEGER,
        key_file TEXT,
        key_b64 TEXT,
        key_hash TEXT,
        uploaded_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS evaluations (
        student_id TEXT NOT NULL,
        case_id TEXT NOT NULL,
        file_name TEXT,
        score REAL,
        out_of REAL,
        pct REAL,
        file_ready INTEGER,
        bottom_line INTEGER,
        errors INTEGER,
        critical_errors INTEGER,
        unexpected INTEGER,
        needs_review INTEGER,
        key_hash TEXT,
        evaluated_at TEXT,
        evaluated_by TEXT,
        PRIMARY KEY (student_id, case_id))""",
    """CREATE TABLE IF NOT EXISTS mistakes (
        student_id TEXT NOT NULL,
        case_id TEXT NOT NULL,
        step INTEGER NOT NULL,
        category TEXT,
        form TEXT,
        line TEXT,
        description TEXT,
        correct_value TEXT,
        student_value TEXT,
        marks REAL,
        awarded REAL,
        result TEXT,
        feedback TEXT,
        note TEXT,
        critical INTEGER,
        needs_review INTEGER,
        PRIMARY KEY (student_id, case_id, step))""",
    "CREATE INDEX IF NOT EXISTS ix_eval_case ON evaluations (case_id)",
    "CREATE INDEX IF NOT EXISTS ix_mistakes_case ON mistakes (case_id)",
]

# (version, [statements]) - append only. Column additions use ("add_column", table, column, type).
MIGRATIONS = [
    (1, BASE_SCHEMA),
    (2, [("add_column", "evaluations", "source_format", "TEXT"),
         ("add_column", "evaluations", "reader_notes", "TEXT"),
         "CREATE INDEX IF NOT EXISTS ix_students_batch ON students (batch)"]),
    # integrity checks: small anonymous fingerprints of each return (see integrity.py)
    (3, ["""CREATE TABLE IF NOT EXISTS fingerprints (
            student_id TEXT NOT NULL,
            case_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            value TEXT NOT NULL,
            detail TEXT,
            PRIMARY KEY (student_id, case_id, kind, value))""",
         "CREATE INDEX IF NOT EXISTS ix_fp_match ON fingerprints (case_id, kind, value)"]),
    # final course score: on-time submission per return (1 / 0 / NULL = not set), its change history,
    # MCQ test marks, scoring settings and which cases are the course's mock returns
    (4, [("add_column", "evaluations", "on_time", "INTEGER"),
         ("add_column", "cases", "in_final", "INTEGER"),
         """CREATE TABLE IF NOT EXISTS submission_log (
            student_id TEXT NOT NULL,
            case_id TEXT NOT NULL,
            old_status TEXT,
            new_status TEXT,
            changed_by TEXT,
            reason TEXT,
            changed_at TEXT)""",
         "CREATE INDEX IF NOT EXISTS ix_sublog ON submission_log (case_id, student_id)",
         """CREATE TABLE IF NOT EXISTS mcq_scores (
            student_id TEXT NOT NULL,
            test_no INTEGER NOT NULL,
            marks REAL,
            uploaded_at TEXT,
            uploaded_by TEXT,
            PRIMARY KEY (student_id, test_no))""",
         """CREATE TABLE IF NOT EXISTS settings (
            name TEXT PRIMARY KEY,
            value TEXT)"""]),
    # history of evaluation runs: what was uploaded, what was evaluated, skipped or failed and why
    (5, ["""CREATE TABLE IF NOT EXISTS eval_runs (
            run_id TEXT PRIMARY KEY,
            started_at TEXT,
            finished_at TEXT,
            kind TEXT,
            case_id TEXT,
            run_by TEXT,
            files INTEGER,
            evaluated INTEGER,
            skipped INTEGER,
            failed INTEGER,
            warnings INTEGER,
            detail TEXT)""",
         "CREATE INDEX IF NOT EXISTS ix_runs_case ON eval_runs (case_id, started_at)"]),
    # class attendance (one row per learner per class date) and the learner's Deloitte email for matching
    (6, [("add_column", "students", "email", "TEXT"),
         """CREATE TABLE IF NOT EXISTS attendance (
            session_date TEXT NOT NULL,
            student_id TEXT NOT NULL,
            batch TEXT,
            status TEXT,
            pct REAL,
            matched_by TEXT,
            source_name TEXT,
            source_email TEXT,
            uploaded_at TEXT,
            uploaded_by TEXT,
            PRIMARY KEY (session_date, student_id))""",
         "CREATE INDEX IF NOT EXISTS ix_att_student ON attendance (student_id)"]),
    # class attendance of people in the report who are not on the roster, kept apart so batch results are not
    # touched; person_key is their email (or name), linked to an Employee ID under Progress -> Not on roster
    (7, ["""CREATE TABLE IF NOT EXISTS attendance_outside (
            session_date TEXT NOT NULL,
            person_key TEXT NOT NULL,
            batch TEXT,
            status TEXT,
            pct REAL,
            source_name TEXT,
            source_email TEXT,
            report_id TEXT,
            uploaded_at TEXT,
            uploaded_by TEXT,
            PRIMARY KEY (session_date, person_key))"""]),
    # cohorts: several intakes (cohorts), each with its own batches, mock-return plan and settings. Existing data
    # becomes Cohort 1 (DEFAULT_COHORT); rows written by an older copy of the app (cohort_id NULL) also count as
    # Cohort 1, so the older branches can keep sharing this database. change_log records every manual edit.
    (8, ["""CREATE TABLE IF NOT EXISTS cohorts (
            cohort_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            starts_on TEXT,
            ends_on TEXT,
            status TEXT,
            notes TEXT,
            created_at TEXT,
            created_by TEXT)""",
         """CREATE TABLE IF NOT EXISTS batches (
            cohort_id TEXT NOT NULL,
            name TEXT NOT NULL,
            trainer TEXT,
            trainer_email TEXT,
            notes TEXT,
            created_at TEXT,
            PRIMARY KEY (cohort_id, name))""",
         """CREATE TABLE IF NOT EXISTS cohort_cases (
            cohort_id TEXT NOT NULL,
            case_id TEXT NOT NULL,
            in_final INTEGER,
            added_at TEXT,
            PRIMARY KEY (cohort_id, case_id))""",
         """CREATE TABLE IF NOT EXISTS cohort_settings (
            cohort_id TEXT NOT NULL,
            name TEXT NOT NULL,
            value TEXT,
            PRIMARY KEY (cohort_id, name))""",
         """CREATE TABLE IF NOT EXISTS change_log (
            changed_at TEXT,
            changed_by TEXT,
            cohort_id TEXT,
            entity TEXT,
            item TEXT,
            action TEXT,
            detail TEXT)""",
         "CREATE INDEX IF NOT EXISTS ix_changes ON change_log (cohort_id, changed_at)",
         ("add_column", "students", "cohort_id", "TEXT"),
         ("add_column", "evaluations", "cohort_id", "TEXT"),
         ("add_column", "mcq_scores", "cohort_id", "TEXT"),
         ("add_column", "attendance", "cohort_id", "TEXT"),
         ("add_column", "attendance_outside", "cohort_id", "TEXT"),
         ("add_column", "eval_runs", "cohort_id", "TEXT"),
         "CREATE INDEX IF NOT EXISTS ix_students_cohort ON students (cohort_id, batch)",
         ("call", "_backfill_cohort_1")]),
    # enrolments: the cohort becomes part of the key of every learner record, so the same Student ID can join a
    # later cohort and start fresh while their earlier cohort keeps its own results. Rows still without a cohort
    # belong to Cohort 1; the trainer's fingerprints are shared by all cohorts (cohort_id '*').
    (9, [("add_column", "mistakes", "cohort_id", "TEXT"),
         ("add_column", "fingerprints", "cohort_id", "TEXT"),
         ("add_column", "submission_log", "cohort_id", "TEXT"),
         ("call", "_rekey_by_cohort")]),
]
DEFAULT_COHORT = "C1"
ANY_COHORT = "*"            # cohort_id of the trainer's fingerprints, shared by every cohort
# settings that belong to the whole app; every other setting belongs to one cohort
GLOBAL_SETTINGS = ("institute",)
COHORT_STATUSES = ["Planned", "Running", "Completed", "Archived"]
SCHEMA_VERSION = MIGRATIONS[-1][0]
TRANSIENT = ("OperationalError", "InterfaceError", "PoolTimeout", "ConnectionTimeout")


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _to_text(v):
    if v is None:
        return None
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return str(v)


class DB:
    def __init__(self, url, pool_size=5):
        self.url = url
        self.kind = "sqlite" if url.startswith("sqlite") else "pg"
        self._lock = threading.RLock()       # guards the single connection when there is no pool
        self._pool, self._conn = None, None
        self.pool_size = pool_size
        self._open()
        self._migrate()

    # ------------------------------------------------------------ connections
    def _open(self):
        if self.kind == "sqlite":
            path = self.url.split("sqlite:///", 1)[1] or ":memory:"
            self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
            self._conn.execute("PRAGMA foreign_keys = ON")
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
            return
        import psycopg
        kwargs = {"autocommit": True, "prepare_threshold": None, "connect_timeout": 20}
        # prepare_threshold=None: no server-side prepared statements, so Neon's pooled
        # ("-pooler") and direct connection strings both work.
        # 1) Connect once directly. A wrong password/host then shows its real error message
        #    (a pool would only say "couldn't get a connection"). Retried once: a Neon compute
        #    that was asleep can take a few seconds to wake up.
        for attempt in (1, 2):
            try:
                self._conn = psycopg.connect(self.url, **kwargs)
                break
            except psycopg.OperationalError:
                if attempt == 2:
                    raise
                time.sleep(3)
        # 2) Hand over to a pool; if the pool cannot start, keep the working single connection.
        try:
            from psycopg_pool import ConnectionPool
            pool = ConnectionPool(self.url, min_size=1, max_size=self.pool_size, kwargs=kwargs, timeout=30,
                                  max_idle=240, check=ConnectionPool.check_connection, open=False,
                                  name="tax-evaluator")
            pool.open(wait=True, timeout=30)
        except Exception as e:                 # ImportError, PoolTimeout ...
            log.warning("connection pool not used (%s: %s); using one shared connection", type(e).__name__, e)
            return
        self._conn.close()
        self._conn, self._pool = None, pool

    def _reconnect(self):
        if self._pool is not None:
            return                              # the pool checks and replaces broken connections itself
        try:
            self._conn.close()
        except Exception:
            pass
        self._open()

    @contextmanager
    def _transaction(self):
        """Yield a cursor inside one transaction: committed on success, rolled back on any error."""
        if self._pool is not None:
            with self._pool.connection() as conn:
                with conn.transaction():
                    yield conn.cursor()
            return
        with self._lock:
            if self.kind == "pg":
                with self._conn.transaction():
                    yield self._conn.cursor()
            else:
                cur = self._conn.cursor()
                cur.execute("BEGIN IMMEDIATE")
                try:
                    yield cur
                except BaseException:
                    cur.execute("ROLLBACK")
                    raise
                cur.execute("COMMIT")

    def _sql(self, sql):
        return sql if self.kind == "sqlite" else sql.replace("?", "%s")

    def tx(self, fn, retries=3):
        """Run fn(cursor_wrapper) in one transaction, retrying the WHOLE unit if the connection dropped."""
        delay = 0.5
        for attempt in range(1, retries + 1):
            try:
                with self._transaction() as cur:
                    return fn(_Cursor(cur, self._sql))
            except Exception as e:
                if attempt < retries and self.kind == "pg" and type(e).__name__ in TRANSIENT:
                    log.warning("database connection problem (%s), retry %d", type(e).__name__, attempt)
                    time.sleep(delay)
                    delay *= 3
                    self._reconnect()
                    continue
                raise

    # convenience wrappers (each call is its own transaction)
    def run(self, sql, params=()):
        self.tx(lambda c: c.execute(sql, params))

    def many(self, sql, rows):
        if rows:
            self.tx(lambda c: c.executemany(sql, rows))

    def rows(self, sql, params=()):
        return self.tx(lambda c: c.fetch(sql, params))

    def close(self):
        try:
            if self._pool is not None:
                self._pool.close()
            elif self._conn is not None:
                self._conn.close()
        except Exception:
            pass

    def health(self):
        """True if the database answers a trivial query."""
        try:
            return self.rows("SELECT 1 AS ok")[0]["ok"] == 1
        except Exception as e:
            log.warning("health check failed: %s", e)
            return False

    # ------------------------------------------------------------ schema upgrades
    def _columns(self, c, table):
        if self.kind == "sqlite":
            return {r["name"] for r in c.fetch(f"PRAGMA table_info({table})")}
        return {r["column_name"] for r in c.fetch(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ?", (table,))}

    def _migrate(self):
        def up(c):
            if self.kind == "pg":
                c.execute("SELECT pg_advisory_xact_lock(724501)")     # one upgrader at a time
            c.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
            r = c.fetch("SELECT MAX(version) AS v FROM schema_version")
            current = (r[0]["v"] if r else None) or 0
            for version, steps in MIGRATIONS:
                if version <= current:
                    continue
                for s in steps:
                    if isinstance(s, tuple) and s[0] == "add_column":
                        _, table, col, typ = s
                        if col not in self._columns(c, table):
                            c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
                    elif isinstance(s, tuple) and s[0] == "call":
                        getattr(self, s[1])(c)
                    else:
                        c.execute(s)
                c.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
                log.info("database schema upgraded to version %d", version)
        self.tx(up)

    def schema_version(self):
        return self.rows("SELECT MAX(version) AS v FROM schema_version")[0]["v"]

    def _backfill_cohort_1(self, c):
        """Version 8: everything saved so far becomes Cohort 1 - its batches (with their trainers), its mock
        returns (with 'counts in the final score') and its settings."""
        import json
        t = now()
        if not c.fetch("SELECT 1 AS x FROM cohorts WHERE cohort_id = ?", (DEFAULT_COHORT,)):
            c.execute("INSERT INTO cohorts (cohort_id, name, status, created_at, created_by) VALUES (?, ?, ?, ?, ?)",
                      (DEFAULT_COHORT, "Cohort 1", "Running", t, "upgrade"))
        for tb in ("students", "evaluations", "mcq_scores", "attendance", "attendance_outside", "eval_runs"):
            c.execute(f"UPDATE {tb} SET cohort_id = ? WHERE cohort_id IS NULL", (DEFAULT_COHORT,))
        trainers = {}
        for r in c.fetch("SELECT value FROM settings WHERE name = 'batch_trainers'"):
            try:
                trainers = json.loads(r["value"] or "{}")
            except ValueError:
                pass
        for r in c.fetch("SELECT DISTINCT batch FROM students"):
            b = (r["batch"] or "").strip() or "Unassigned"
            tr = trainers.get(b) or {}
            c.execute("""INSERT INTO batches (cohort_id, name, trainer, trainer_email, created_at) VALUES (?, ?, ?, ?, ?)
                         ON CONFLICT (cohort_id, name) DO NOTHING""",
                      (DEFAULT_COHORT, b, tr.get("trainer") or "", tr.get("email") or "", t))
        for r in c.fetch("SELECT case_id, in_final FROM cases"):
            c.execute("""INSERT INTO cohort_cases (cohort_id, case_id, in_final, added_at) VALUES (?, ?, ?, ?)
                         ON CONFLICT (cohort_id, case_id) DO NOTHING""",
                      (DEFAULT_COHORT, r["case_id"], 1 if r["in_final"] is None else int(r["in_final"]), t))
        for r in c.fetch("SELECT name, value FROM settings"):
            if r["name"] not in GLOBAL_SETTINGS and r["name"] != "batch_trainers":
                c.execute("""INSERT INTO cohort_settings (cohort_id, name, value) VALUES (?, ?, ?)
                             ON CONFLICT (cohort_id, name) DO NOTHING""", (DEFAULT_COHORT, r["name"], r["value"]))

    # version 9: (cohort_id, ...) keys
    REKEY = {"students": ("cohort_id", "student_id"),
             "evaluations": ("cohort_id", "student_id", "case_id"),
             "mistakes": ("cohort_id", "student_id", "case_id", "step"),
             "fingerprints": ("cohort_id", "student_id", "case_id", "kind", "value"),
             "mcq_scores": ("cohort_id", "student_id", "test_no"),
             "attendance": ("cohort_id", "session_date", "student_id"),
             "attendance_outside": ("cohort_id", "session_date", "person_key")}
    REKEY_INDEXES = ["CREATE INDEX IF NOT EXISTS ix_eval_case ON evaluations (case_id)",
                     "CREATE INDEX IF NOT EXISTS ix_mistakes_case ON mistakes (case_id)",
                     "CREATE INDEX IF NOT EXISTS ix_students_batch ON students (batch)",
                     "CREATE INDEX IF NOT EXISTS ix_students_cohort ON students (cohort_id, batch)",
                     "CREATE INDEX IF NOT EXISTS ix_students_id ON students (student_id)",
                     "CREATE INDEX IF NOT EXISTS ix_fp_match ON fingerprints (case_id, kind, value)",
                     "CREATE INDEX IF NOT EXISTS ix_att_student ON attendance (student_id)",
                     "CREATE INDEX IF NOT EXISTS ix_sublog_cohort ON submission_log (cohort_id, case_id)"]

    def _rekey_by_cohort(self, c):
        """Version 9: fill in every learner record's cohort, then make the cohort part of each table's key."""
        D = DEFAULT_COHORT
        for tb in ("students", "evaluations", "mcq_scores", "attendance", "attendance_outside"):
            c.execute(f"UPDATE {tb} SET cohort_id = ? WHERE cohort_id IS NULL OR cohort_id = ''", (D,))
        c.execute("UPDATE fingerprints SET cohort_id = ? WHERE student_id = '#TRAINER'", (ANY_COHORT,))
        for tb in ("mistakes", "fingerprints", "submission_log"):
            c.execute(f"""UPDATE {tb} SET cohort_id = COALESCE((SELECT e.cohort_id FROM evaluations e WHERE
                          e.student_id = {tb}.student_id AND e.case_id = {tb}.case_id), ?)
                          WHERE cohort_id IS NULL""", (D,))
        for tb, key in self.REKEY.items():
            if self.kind == "pg":
                c.execute(f"ALTER TABLE {tb} ALTER COLUMN cohort_id SET DEFAULT '{D}'")
                c.execute(f"ALTER TABLE {tb} ALTER COLUMN cohort_id SET NOT NULL")
                for r in c.fetch("SELECT constraint_name FROM information_schema.table_constraints WHERE "
                                 "table_name = ? AND constraint_type = 'PRIMARY KEY'", (tb,)):
                    c.execute(f'ALTER TABLE {tb} DROP CONSTRAINT "{r["constraint_name"]}"')
                c.execute(f"ALTER TABLE {tb} ADD PRIMARY KEY ({', '.join(key)})")
            else:                                   # SQLite cannot change a key: rebuild the table
                cols = c.fetch(f"PRAGMA table_info({tb})")
                defs = []
                for x in cols:
                    d = f"{x['name']} {x['type'] or 'TEXT'}"
                    if x["name"] in key:
                        d += " NOT NULL"
                    if x["name"] == "cohort_id":
                        d += f" DEFAULT '{D}'"
                    defs.append(d)
                names = ", ".join(x["name"] for x in cols)
                c.execute(f"CREATE TABLE {tb}__new ({', '.join(defs)}, PRIMARY KEY ({', '.join(key)}))")
                c.execute(f"INSERT INTO {tb}__new ({names}) SELECT {names} FROM {tb}")
                c.execute(f"DROP TABLE {tb}")
                c.execute(f"ALTER TABLE {tb}__new RENAME TO {tb}")
        for ix in self.REKEY_INDEXES:
            c.execute(ix)

    # ------------------------------------------------------------ change log (every manual edit)
    @staticmethod
    def _log(c, by, cohort, entity, item, action, detail=""):
        c.execute("INSERT INTO change_log (changed_at, changed_by, cohort_id, entity, item, action, detail) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?)", (now(), (by or "")[:100], cohort, entity, str(item)[:200], action,
                                                   str(detail or "")[:1000]))

    def log_change(self, by, cohort, entity, item, action, detail=""):
        self.tx(lambda c: self._log(c, by, cohort, entity, item, action, detail))

    def changes(self, cohort=None, limit=1000):
        sql, p = "SELECT * FROM change_log", ()
        if cohort:
            sql, p = sql + " WHERE cohort_id = ? OR cohort_id IS NULL", (cohort,)
        return self.rows(sql + f" ORDER BY changed_at DESC LIMIT {int(limit)}", p)

    # ------------------------------------------------------------ cohorts
    def cohorts(self):
        return self.rows("SELECT * FROM cohorts ORDER BY created_at, cohort_id")

    def ensure_cohort(self):
        """At least one cohort always exists (a brand-new or fully erased database gets Cohort 1)."""
        def f(c):
            if not c.fetch("SELECT 1 AS x FROM cohorts"):
                c.execute("INSERT INTO cohorts (cohort_id, name, status, created_at) VALUES (?, ?, ?, ?)",
                          (DEFAULT_COHORT, "Cohort 1", "Running", now()))
        self.tx(f)

    def next_cohort_id(self):
        n = [int(r["cohort_id"][1:]) for r in self.rows("SELECT cohort_id FROM cohorts")
             if r["cohort_id"][:1] == "C" and r["cohort_id"][1:].isdigit()]
        return f"C{max(n, default=0) + 1}"

    def save_cohort(self, rec, by="", copy_from=None, copy_settings=True, copy_cases=True):
        """Create or update a cohort. rec: cohort_id (blank = new), name, starts_on, ends_on, status, notes.
        A new cohort can start from another cohort's scoring/flag settings and mock-return plan."""
        cid = rec.get("cohort_id") or self.next_cohort_id()
        name = (rec.get("name") or "").strip()
        if not name:
            raise ValueError("A cohort needs a name.")

        def f(c):
            clash = c.fetch("SELECT cohort_id FROM cohorts WHERE LOWER(name) = LOWER(?) AND cohort_id <> ?",
                            (name, cid))
            if clash:
                raise ValueError(f"Another cohort is already called '{name}'.")
            new = not c.fetch("SELECT 1 AS x FROM cohorts WHERE cohort_id = ?", (cid,))
            if new:
                c.execute("INSERT INTO cohorts (cohort_id, name, starts_on, ends_on, status, notes, created_at, "
                          "created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                          (cid, name, rec.get("starts_on"), rec.get("ends_on"), rec.get("status") or "Planned",
                           rec.get("notes") or "", now(), (by or "")[:100]))
                if copy_from and copy_settings:
                    for r in c.fetch("SELECT name, value FROM cohort_settings WHERE cohort_id = ?", (copy_from,)):
                        if r["name"] not in ("outside_links", "attendance_aliases"):     # people, not rules
                            c.execute("INSERT INTO cohort_settings (cohort_id, name, value) VALUES (?, ?, ?)",
                                      (cid, r["name"], r["value"]))
                if copy_from and copy_cases:
                    for r in c.fetch("SELECT case_id, in_final FROM cohort_cases WHERE cohort_id = ?", (copy_from,)):
                        c.execute("INSERT INTO cohort_cases (cohort_id, case_id, in_final, added_at) VALUES (?, ?, ?, ?)",
                                  (cid, r["case_id"], r["in_final"], now()))
                self._log(c, by, cid, "Cohort", name, "created", f"copied from {copy_from}" if copy_from else "")
            else:
                c.execute("UPDATE cohorts SET name = ?, starts_on = ?, ends_on = ?, status = ?, notes = ? "
                          "WHERE cohort_id = ?", (name, rec.get("starts_on"), rec.get("ends_on"),
                                                  rec.get("status") or "Running", rec.get("notes") or "", cid))
                self._log(c, by, cid, "Cohort", name, "edited")
            return cid
        return self.tx(f)

    def delete_cohort(self, cohort, by=""):
        """Delete a cohort with everything recorded in it: its roster with every result, mistake, MCQ mark and
        attendance record, its batches, settings and run history. Enrolments of the same people in other cohorts
        and the answer keys stay."""
        def f(c):
            if len(c.fetch("SELECT cohort_id FROM cohorts")) <= 1:
                raise ValueError("The last cohort cannot be deleted. Rename it or erase its data instead.")
            n = c.fetch("SELECT COUNT(*) AS n FROM students WHERE cohort_id = ?", (cohort,))[0]["n"]
            for tb in self.LEARNER_TABLES + ("students", "attendance_outside", "eval_runs", "batches", "cohort_cases",
                                             "cohort_settings", "cohorts"):
                c.execute(f"DELETE FROM {tb} WHERE cohort_id = ?", (cohort,))
            self._log(c, by, None, "Cohort", cohort, "deleted", f"{n} learners")
        self.tx(f)

    @staticmethod
    def _in_cohort(col="cohort_id"):
        """SQL test 'row belongs to cohort ?' - rows saved by an older app (NULL) belong to Cohort 1."""
        return f"COALESCE({col}, '{DEFAULT_COHORT}') = ?"

    # ------------------------------------------------------------ batches
    def batches_of(self, cohort):
        return self.rows("SELECT * FROM batches WHERE cohort_id = ? ORDER BY name", (cohort,))

    def save_batch(self, cohort, name, trainer="", trainer_email="", notes="", by=""):
        name = (name or "").strip()
        if not name:
            raise ValueError("A batch needs a name.")

        def f(c):
            c.execute("""INSERT INTO batches (cohort_id, name, trainer, trainer_email, notes, created_at)
                         VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (cohort_id, name) DO UPDATE SET
                         trainer = excluded.trainer, trainer_email = excluded.trainer_email, notes = excluded.notes""",
                      (cohort, name, trainer or "", trainer_email or "", notes or "", now()))
            self._log(c, by, cohort, "Batch", name, "saved", f"trainer {trainer or '-'}")
        self.tx(f)

    def rename_batch(self, cohort, old, new, by=""):
        """Rename a batch of one cohort everywhere (roster, class attendance). Renaming onto an existing batch
        merges the two."""
        new = (new or "").strip()
        if not new or new == old:
            return

        def f(c):
            ids = f"SELECT student_id FROM students WHERE {self._in_cohort()} AND COALESCE(batch, 'Unassigned') = ?"
            p = (cohort, old)
            c.execute(f"UPDATE attendance SET batch = ? WHERE student_id IN ({ids})", (new,) + p)
            c.execute(f"UPDATE students SET batch = ? WHERE student_id IN ({ids})", (new,) + p)
            c.execute(f"UPDATE attendance_outside SET batch = ? WHERE {self._in_cohort()} AND batch = ?",
                      (new, cohort, old))
            row = c.fetch("SELECT * FROM batches WHERE cohort_id = ? AND name = ?", (cohort, old))
            merged = bool(c.fetch("SELECT 1 AS x FROM batches WHERE cohort_id = ? AND name = ?", (cohort, new)))
            if row and not merged:
                c.execute("UPDATE batches SET name = ? WHERE cohort_id = ? AND name = ?", (new, cohort, old))
            else:
                c.execute("DELETE FROM batches WHERE cohort_id = ? AND name = ?", (cohort, old))
                if not merged:
                    c.execute("INSERT INTO batches (cohort_id, name, created_at) VALUES (?, ?, ?)", (cohort, new, now()))
            self._log(c, by, cohort, "Batch", old, "merged into" if merged else "renamed", new)
        self.tx(f)

    def delete_batch(self, cohort, name, by=""):
        """Delete an empty batch (move or remove its learners first)."""
        def f(c):
            n = c.fetch(f"SELECT COUNT(*) AS n FROM students WHERE {self._in_cohort()} AND "
                        "COALESCE(batch, 'Unassigned') = ?", (cohort, name))[0]["n"]
            if n:
                raise ValueError(f"{name} still has {n} learner(s). Move them to another batch first.")
            c.execute("DELETE FROM batches WHERE cohort_id = ? AND name = ?", (cohort, name))
            self._log(c, by, cohort, "Batch", name, "deleted")
        self.tx(f)

    # ------------------------------------------------------------ mock returns used by a cohort
    def cohort_cases(self, cohort):
        return self.rows("SELECT case_id, in_final FROM cohort_cases WHERE cohort_id = ? ORDER BY case_id", (cohort,))

    def link_cases(self, cohort, case_ids, by=""):
        def f(c):
            for cid in case_ids:
                c.execute("""INSERT INTO cohort_cases (cohort_id, case_id, in_final, added_at) VALUES (?, ?, 1, ?)
                             ON CONFLICT (cohort_id, case_id) DO NOTHING""", (cohort, cid, now()))
                self._log(c, by, cohort, "Mock return", cid, "added to cohort")
        self.tx(f)

    def unlink_case(self, cohort, case_id, by=""):
        """Take a mock return off a cohort's plan. Its results stay saved (and come back if it is added again)."""
        def f(c):
            c.execute("DELETE FROM cohort_cases WHERE cohort_id = ? AND case_id = ?", (cohort, case_id))
            self._log(c, by, cohort, "Mock return", case_id, "removed from cohort")
        self.tx(f)

    def update_case_title(self, case_id, title, by="", cohort=None):
        def f(c):
            c.execute("UPDATE cases SET title = ? WHERE case_id = ?", ((title or "").strip(), case_id))
            self._log(c, by, cohort, "Mock return", case_id, "title changed", title)
        self.tx(f)

    # ------------------------------------------------------------ per-cohort settings
    def cohort_settings(self, cohort):
        return {r["name"]: r["value"] for r in self.rows("SELECT name, value FROM cohort_settings WHERE cohort_id = ?",
                                                          (cohort,))}

    def save_cohort_settings(self, cohort, values):
        self.many("""INSERT INTO cohort_settings (cohort_id, name, value) VALUES (?, ?, ?)
                     ON CONFLICT (cohort_id, name) DO UPDATE SET value = excluded.value""",
                  [(cohort, k, str(v)) for k, v in values.items()])

    # ------------------------------------------------------------ learners (one enrolment per cohort)
    # A learner is enrolled in a cohort: (cohort_id, student_id) is the key of the roster and of every result,
    # mistake, MCQ mark and attendance record. The same Student ID can be enrolled again in a later cohort and
    # starts there with nothing; what they did in the earlier cohort stays in that cohort.
    @staticmethod
    def _co(cohort):
        return cohort or DEFAULT_COHORT

    def upsert_students(self, recs, cohort=None, by=""):
        """recs: list of (student_id, name, batch) or (student_id, name, batch, email). Adds the learners to the
        cohort's roster or updates them there; a blank email keeps the one already saved. New batch names are added
        to the cohort's batches. Enrolments in other cohorts are not touched."""
        co, t = self._co(cohort), now()
        if any(str(r[0] or "").strip().upper() in ("", "NAN", "NONE") for r in recs):
            raise ValueError("A learner has no Student ID.")                 # blank IDs would overwrite each other
        rows = [(co, r[0], r[1], r[2], (r[3] if len(r) > 3 else "") or None, t) for r in recs]

        def f(c):
            c.executemany("""INSERT INTO students (cohort_id, student_id, name, batch, email, updated_at)
                             VALUES (?, ?, ?, ?, ?, ?)
                             ON CONFLICT (cohort_id, student_id) DO UPDATE SET name = excluded.name,
                             batch = excluded.batch, email = COALESCE(excluded.email, students.email),
                             updated_at = excluded.updated_at""", rows)
            for b in sorted({(r[2] or "").strip() or "Unassigned" for r in recs}):
                c.execute("""INSERT INTO batches (cohort_id, name, created_at) VALUES (?, ?, ?)
                             ON CONFLICT (cohort_id, name) DO NOTHING""", (co, b, t))
            if by:
                self._log(c, by, co, "Roster", f"{len(recs)} learner(s)", "uploaded / added")
        if rows:
            self.tx(f)

    def students(self, cohort=None):
        """The roster of a cohort (every cohort's enrolments when cohort is None)."""
        sql = "SELECT student_id, name, batch, email, cohort_id FROM students"
        if cohort:
            return self.rows(sql + " WHERE cohort_id = ? ORDER BY batch, student_id", (cohort,))
        return self.rows(sql + " ORDER BY cohort_id, batch, student_id")

    def student(self, sid, cohort=None):
        """The learner's enrolment in the cohort (cohort None: their most recent enrolment)."""
        if cohort:
            r = self.rows("SELECT student_id, name, batch, email, cohort_id FROM students WHERE cohort_id = ? AND "
                          "student_id = ?", (cohort, sid))
        else:
            r = self.rows("SELECT s.student_id, s.name, s.batch, s.email, s.cohort_id FROM students s LEFT JOIN "
                          "cohorts k ON k.cohort_id = s.cohort_id WHERE s.student_id = ? "
                          "ORDER BY k.created_at DESC, s.cohort_id DESC", (sid,))
        return r[0] if r else None

    def update_student(self, sid, name, batch, email, by="", cohort=None):
        """Edit one learner's name, batch and email in a cohort (a blank email clears it)."""
        co = self._co(cohort)

        def f(c):
            old = c.fetch("SELECT name, batch, email FROM students WHERE cohort_id = ? AND student_id = ?", (co, sid))
            if not old:
                raise ValueError(f"{sid} is not on this cohort's roster.")
            b = (batch or "").strip() or "Unassigned"
            c.execute("UPDATE students SET name = ?, batch = ?, email = ?, updated_at = ? WHERE cohort_id = ? AND "
                      "student_id = ?", ((name or "").strip(), b, (email or "").strip().lower() or None, now(), co, sid))
            c.execute("UPDATE attendance SET batch = ? WHERE cohort_id = ? AND student_id = ?", (b, co, sid))
            c.execute("""INSERT INTO batches (cohort_id, name, created_at) VALUES (?, ?, ?)
                         ON CONFLICT (cohort_id, name) DO NOTHING""", (co, b, now()))
            o = old[0]
            diff = [f"{k}: {o[k] or ''} -> {v}" for k, v in (("name", (name or "").strip()), ("batch", b),
                                                            ("email", (email or "").strip().lower()))
                    if (o[k] or "") != v]
            self._log(c, by, co, "Learner", sid, "edited", "; ".join(diff))
        self.tx(f)

    LEARNER_TABLES = ("evaluations", "mistakes", "fingerprints", "submission_log", "mcq_scores", "attendance")

    def move_students(self, ids, cohort, batch, by="", from_cohort=None):
        """Move learners' enrolment (with all their results) from one cohort to another. Refused for a learner who
        is already enrolled in the target cohort."""
        b, src = (batch or "").strip() or "Unassigned", self._co(from_cohort)
        if src == cohort:
            return

        def f(c):
            for sid in ids:
                if c.fetch("SELECT 1 AS x FROM students WHERE cohort_id = ? AND student_id = ?", (cohort, sid)):
                    raise ValueError(f"{sid} is already enrolled in that cohort.")
            c.execute("""INSERT INTO batches (cohort_id, name, created_at) VALUES (?, ?, ?)
                         ON CONFLICT (cohort_id, name) DO NOTHING""", (cohort, b, now()))
            for sid in ids:
                c.execute("UPDATE students SET cohort_id = ?, batch = ?, updated_at = ? WHERE cohort_id = ? AND "
                          "student_id = ?", (cohort, b, now(), src, sid))
                for tb in self.LEARNER_TABLES:
                    c.execute(f"UPDATE {tb} SET cohort_id = ? WHERE cohort_id = ? AND student_id = ?", (cohort, src, sid))
                c.execute("UPDATE attendance SET batch = ? WHERE cohort_id = ? AND student_id = ?", (b, cohort, sid))
            self._log(c, by, cohort, "Learner", ", ".join(ids)[:200], "moved", f"from {src} to {cohort} / {b}")
        self.tx(f)

    def change_student_id(self, old, new, by="", cohort=None):
        """Correct a learner's Student ID in one cohort (roster, results, mistakes, MCQs, attendance, history).
        Refused when the new ID already has data in that cohort."""
        new, co = (new or "").strip().upper(), self._co(cohort)
        if not new or new == old:
            return

        def f(c):
            for tb in ("students", "evaluations", "mcq_scores", "attendance"):
                if c.fetch(f"SELECT 1 AS x FROM {tb} WHERE cohort_id = ? AND student_id = ?", (co, new)):
                    raise ValueError(f"{new} already has data ({tb}) in this cohort. Erase or fix that learner first.")
            for tb in ("students",) + self.LEARNER_TABLES:
                c.execute(f"UPDATE {tb} SET student_id = ? WHERE cohort_id = ? AND student_id = ?", (new, co, old))
            self._rename_in_runs(c, old, new, co)
            self._log(c, by, co, "Learner", old, "Student ID changed", new)
        self.tx(f)

    # ------------------------------------------------------------------ class attendance
    def save_attendance(self, session_date, recs, by, cohort=None):
        """Replace a cohort's attendance of one class date with recs (attendance.session_records output) for the
        batches in recs; other batches' and other cohorts' records for that date are kept."""
        co, t = self._co(cohort), now()

        def f(c):
            for b in sorted({r["batch"] for r in recs}):
                c.execute("DELETE FROM attendance WHERE cohort_id = ? AND session_date = ? AND batch = ?",
                          (co, session_date, b))
            for r in recs:
                c.execute("""INSERT INTO attendance (cohort_id, session_date, student_id, batch, status, pct, matched_by,
                             source_name, source_email, uploaded_at, uploaded_by)
                             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                             ON CONFLICT (cohort_id, session_date, student_id) DO UPDATE SET batch = excluded.batch,
                             status = excluded.status, pct = excluded.pct, matched_by = excluded.matched_by,
                             source_name = excluded.source_name, source_email = excluded.source_email,
                             uploaded_at = excluded.uploaded_at, uploaded_by = excluded.uploaded_by""",
                          (co, session_date, r["student_id"], r["batch"], r["status"], r.get("pct"),
                           r.get("matched_by"), r.get("source_name"), r.get("source_email"), t, by))
            return len(recs)
        return self.tx(f)

    def attendance(self, cohort=None):
        sql = ("SELECT session_date, student_id, batch, status, pct, matched_by, source_name, source_email, cohort_id "
               "FROM attendance")
        if cohort:
            return self.rows(sql + " WHERE cohort_id = ? ORDER BY session_date, student_id", (cohort,))
        return self.rows(sql + " ORDER BY session_date, student_id")

    def attendance_dates(self, cohort=None):
        return self.rows("SELECT session_date, COUNT(*) AS n, MAX(uploaded_at) AS uploaded_at, "
                         "MAX(uploaded_by) AS uploaded_by FROM attendance WHERE cohort_id = ? GROUP BY session_date "
                         "ORDER BY session_date", (self._co(cohort),))

    def erase_attendance(self, session_date, cohort=None, by=""):
        """Remove a cohort's records of one class date."""
        co = self._co(cohort)

        def f(c):
            c.execute("DELETE FROM attendance WHERE cohort_id = ? AND session_date = ?", (co, session_date))
            c.execute("DELETE FROM attendance_outside WHERE cohort_id = ? AND session_date = ?", (co, session_date))
            self._log(c, by, co, "Class date", session_date, "removed")
        self.tx(f)

    def set_attendance(self, changes, by, cohort=None):
        """changes: list of (session_date, student_id, status). Edits (or adds) single class records of a cohort;
        status None deletes the record."""
        co = self._co(cohort)

        def f(c):
            for d, sid, status in changes:
                if status is None:
                    c.execute("DELETE FROM attendance WHERE cohort_id = ? AND session_date = ? AND student_id = ?",
                              (co, d, sid))
                    self._log(c, by, co, "Attendance", f"{d} {sid}", "deleted")
                    continue
                b = c.fetch("SELECT batch FROM students WHERE cohort_id = ? AND student_id = ?", (co, sid))
                c.execute("""INSERT INTO attendance (cohort_id, session_date, student_id, batch, status, matched_by,
                             uploaded_at, uploaded_by) VALUES (?, ?, ?, ?, ?, 'edited by hand', ?, ?)
                             ON CONFLICT (cohort_id, session_date, student_id) DO UPDATE SET status = excluded.status,
                             matched_by = excluded.matched_by, uploaded_at = excluded.uploaded_at,
                             uploaded_by = excluded.uploaded_by""",
                          (co, d, sid, (b[0]["batch"] if b else "") or "", status, now(), (by or "")[:100]))
                self._log(c, by, co, "Attendance", f"{d} {sid}", "set", status)
            return len(changes)
        return self.tx(f)

    def save_outside_attendance(self, session_date, batches, recs, by, cohort=None):
        """Replace a cohort's not-on-roster attendance of one class date for the report's batches with recs
        (attendance.outside_records output)."""
        co, t = self._co(cohort), now()

        def f(c):
            for b in sorted(set(batches)):
                c.execute("DELETE FROM attendance_outside WHERE cohort_id = ? AND session_date = ? AND batch = ?",
                          (co, session_date, b))
            for r in recs:
                c.execute("""INSERT INTO attendance_outside (cohort_id, session_date, person_key, batch, status, pct,
                             source_name, source_email, report_id, uploaded_at, uploaded_by)
                             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                             ON CONFLICT (cohort_id, session_date, person_key) DO UPDATE SET batch = excluded.batch,
                             status = excluded.status, pct = excluded.pct, source_name = excluded.source_name,
                             source_email = excluded.source_email, report_id = excluded.report_id,
                             uploaded_at = excluded.uploaded_at, uploaded_by = excluded.uploaded_by""",
                          (co, session_date, r["person_key"], r["batch"], r["status"], r.get("pct"),
                           r.get("source_name"), r.get("source_email"), r.get("report_id"), t, by))
            return len(recs)
        return self.tx(f)

    def outside_attendance(self, cohort=None):
        sql = ("SELECT session_date, person_key, batch, status, pct, source_name, source_email, report_id, cohort_id "
               "FROM attendance_outside")
        if cohort:
            return self.rows(sql + " WHERE cohort_id = ? ORDER BY session_date, person_key", (cohort,))
        return self.rows(sql + " ORDER BY session_date, person_key")

    def adopt_outside_attendance(self, sid, person_keys, by, cohort=None):
        """Move a cohort's not-on-roster attendance of person_keys to roster learner sid (after they join the
        roster). An existing 'Absent' for the same date is replaced; any other existing record is kept."""
        keys, co = sorted({k for k in person_keys if k}), self._co(cohort)
        if not keys:
            return 0
        t = now()

        def f(c):
            r = c.fetch("SELECT batch FROM students WHERE cohort_id = ? AND student_id = ?", (co, sid))
            batch = (r[0]["batch"] if r else "") or ""
            marks = ", ".join("?" for _ in keys)
            rows = c.fetch(f"SELECT * FROM attendance_outside WHERE cohort_id = ? AND person_key IN ({marks})",
                           (co,) + tuple(keys))
            for x in rows:
                c.execute("""INSERT INTO attendance (cohort_id, session_date, student_id, batch, status, pct, matched_by,
                             source_name, source_email, uploaded_at, uploaded_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                             ON CONFLICT (cohort_id, session_date, student_id) DO UPDATE SET status = excluded.status,
                             pct = excluded.pct, matched_by = excluded.matched_by,
                             source_name = excluded.source_name, source_email = excluded.source_email,
                             uploaded_at = excluded.uploaded_at, uploaded_by = excluded.uploaded_by
                             WHERE attendance.status = 'Absent'""",
                          (co, x["session_date"], sid, batch, x["status"], x["pct"], "linked by hand",
                           x["source_name"], x["source_email"], t, by))
            c.execute(f"DELETE FROM attendance_outside WHERE cohort_id = ? AND person_key IN ({marks})",
                      (co,) + tuple(keys))
            return len(rows)
        return self.tx(f)

    # ------------------------------------------------------------ cases
    def save_case(self, key, key_bytes, file_name, cohort=None):
        """Save (or replace) an answer key in the library; with a cohort it is also added to that cohort's plan."""
        h = hashlib.sha256(key_bytes).hexdigest()[:16]
        if cohort:
            self.link_cases(cohort, [key.case_id])
        self.run("""INSERT INTO cases (case_id, title, tax_year, total_marks, n_steps, key_file, key_b64, key_hash, uploaded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (case_id) DO UPDATE SET title = excluded.title, tax_year = excluded.tax_year,
                    total_marks = excluded.total_marks, n_steps = excluded.n_steps, key_file = excluded.key_file,
                    key_b64 = excluded.key_b64, key_hash = excluded.key_hash, uploaded_at = excluded.uploaded_at""",
                 (key.case_id, key.title, key.tax_year, key.total, len(key.steps), file_name,
                  base64.b64encode(key_bytes).decode(), h, now()))
        return h

    def cases(self):
        return self.rows("SELECT case_id, title, tax_year, total_marks, n_steps, key_file, key_hash, uploaded_at "
                         "FROM cases ORDER BY case_id")

    def case_key_bytes(self, case_id):
        r = self.rows("SELECT key_b64 FROM cases WHERE case_id = ?", (case_id,))
        return base64.b64decode(r[0]["key_b64"]) if r else None

    def case_eval_count(self, case_id, cohort=None):
        """Evaluated returns of a case (in one cohort, or in all of them)."""
        if cohort:
            return self.rows("SELECT COUNT(*) AS n FROM evaluations WHERE case_id = ? AND cohort_id = ?",
                             (case_id, cohort))[0]["n"]
        return self.rows("SELECT COUNT(*) AS n FROM evaluations WHERE case_id = ?", (case_id,))[0]["n"]

    # ------------------------------------------------------------ evaluations
    def evaluated(self, case_id, cohort=None):
        return {r["student_id"] for r in self.rows("SELECT student_id FROM evaluations WHERE case_id = ? AND "
                                                   "cohort_id = ?", (case_id, self._co(cohort)))}

    def save_evaluation(self, sid, case_id, file_name, m, rows, key_hash, by, source_format="", notes="",
                        fingerprints=None, on_time=None, cohort=None):
        """m: metrics dict from metrics.return_metrics; rows: graded rows. Saved atomically, in the cohort.
        on_time: True / False sets the submission status; None keeps the status already saved (re-evaluating
        a return never resets it)."""
        co = self._co(cohort)
        keep = [r for r in rows if r["Result"] != "Correct" or r.get("Needs Review")]
        mistakes = [(co, sid, case_id, int(r["Step"]), r["Category"], str(r["Form"]), str(r["Line"]),
                     r["Description"], _to_text(r["Correct Value"]), _to_text(r["Student Value"]), r["Marks"],
                     r["Awarded"], r["Result"], r["Feedback"], r.get("Note", ""), int(bool(r.get("Critical"))),
                     int(bool(r.get("Needs Review")))) for r in keep]

        def write(c):
            if on_time is not None:
                self._log_status(c, sid, case_id, bool(on_time), by, "set while evaluating", co)
            c.execute("""INSERT INTO evaluations (cohort_id, student_id, case_id, file_name, score, out_of, pct,
                        file_ready, bottom_line, errors, critical_errors, unexpected, needs_review, key_hash,
                        evaluated_at, evaluated_by, source_format, reader_notes, on_time)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (cohort_id, student_id, case_id) DO UPDATE SET file_name = excluded.file_name,
                        score = excluded.score, out_of = excluded.out_of, pct = excluded.pct,
                        file_ready = excluded.file_ready, bottom_line = excluded.bottom_line, errors = excluded.errors,
                        critical_errors = excluded.critical_errors, unexpected = excluded.unexpected,
                        needs_review = excluded.needs_review, key_hash = excluded.key_hash,
                        evaluated_at = excluded.evaluated_at, evaluated_by = excluded.evaluated_by,
                        source_format = excluded.source_format, reader_notes = excluded.reader_notes,
                        on_time = COALESCE(excluded.on_time, evaluations.on_time)""",
                      (co, sid, case_id, file_name[:500], m["score"], m["out_of"], m["pct"], int(m["file_ready"]),
                       None if m["bottom_line"] is None else int(m["bottom_line"]), m["errors"], m["critical_errors"],
                       m["unexpected"], m["needs_review"], key_hash, now(), by, source_format, (notes or "")[:2000],
                       None if on_time is None else int(bool(on_time))))
            c.execute("DELETE FROM mistakes WHERE cohort_id = ? AND student_id = ? AND case_id = ?", (co, sid, case_id))
            if mistakes:
                c.executemany("""INSERT INTO mistakes (cohort_id, student_id, case_id, step, category, form, line,
                                 description, correct_value, student_value, marks, awarded, result, feedback, note,
                                 critical, needs_review) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                              mistakes)
            if fingerprints is not None:
                self._write_fingerprints(c, sid, case_id, fingerprints, co)
        self.tx(write)

    # ------------------------------------------------------------ evaluation run history
    RUN_COLS = "run_id, started_at, finished_at, kind, case_id, run_by, files, evaluated, skipped, failed, warnings"
    MAX_RUN_DETAIL = 3_000_000                  # characters of JSON kept per run

    def save_run(self, run):
        """run: dict with the RUN_COLS fields, 'cohort_id' and 'detail' (a JSON-able dict). Long details are
        trimmed."""
        import json
        detail = json.dumps(run.get("detail") or {}, default=str)
        if len(detail) > self.MAX_RUN_DETAIL:
            d = dict(run.get("detail") or {})
            for k in ("rows", "skipped"):
                if isinstance(d.get(k), list):
                    d[k] = d[k][:2000]
            d["trimmed"] = True
            detail = json.dumps(d, default=str)[:self.MAX_RUN_DETAIL]
        self.run(f"INSERT INTO eval_runs ({self.RUN_COLS}, detail, cohort_id) VALUES "
                 "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (run["run_id"], run["started_at"], run["finished_at"], run["kind"], run.get("case_id") or "",
                  (run.get("run_by") or "")[:100], int(run.get("files") or 0), int(run.get("evaluated") or 0),
                  int(run.get("skipped") or 0), int(run.get("failed") or 0), int(run.get("warnings") or 0), detail,
                  self._co(run.get("cohort_id"))))

    def runs(self, case_id=None, since=None, limit=1000, cohort=None):
        sql, p = f"SELECT {self.RUN_COLS} FROM eval_runs WHERE 1 = 1", []
        if cohort:
            sql += f" AND {self._in_cohort()}"
            p.append(cohort)
        if case_id:
            sql += " AND case_id = ?"
            p.append(case_id)
        if since:
            sql += " AND started_at >= ?"
            p.append(since)
        return self.rows(sql + f" ORDER BY started_at DESC LIMIT {int(limit)}", tuple(p))

    def run_detail(self, run_id):
        import json
        r = self.rows("SELECT detail FROM eval_runs WHERE run_id = ?", (run_id,))
        try:
            return json.loads(r[0]["detail"]) if r else None
        except ValueError:
            return {}

    def run_rows(self, case_ids, cohort=None):
        """Every per-student / per-file row recorded in the evaluation runs of these cases, newest run first,
        each with 'case_id', 'run_at' and 'run_kind' added. Used to find improper submissions."""
        import json
        ids = [c for c in dict.fromkeys(case_ids or []) if c]
        if not ids:
            return []
        marks = ", ".join("?" for _ in ids)
        out = []
        extra = f" AND {self._in_cohort()}" if cohort else ""
        for r in self.rows(f"SELECT case_id, started_at, kind, detail FROM eval_runs WHERE case_id IN ({marks})"
                           f"{extra} ORDER BY started_at DESC", tuple(ids) + ((cohort,) if cohort else ())):
            try:
                d = json.loads(r["detail"] or "{}")
            except ValueError:
                continue
            for x in d.get("rows") or []:
                if isinstance(x, dict):
                    out.append(dict(x, case_id=r["case_id"], run_at=r["started_at"], run_kind=r["kind"]))
        return out

    def erase_runs(self, before=None):
        if before:
            self.run("DELETE FROM eval_runs WHERE started_at < ?", (before,))
        else:
            self.run("DELETE FROM eval_runs")

    def _edit_runs(self, c, cohort, fn):
        """Apply fn(rows) -> new rows (or None = unchanged) to the stored run details of one cohort (all if None)."""
        import json
        sql, p = "SELECT run_id, detail FROM eval_runs", ()
        if cohort:
            sql, p = sql + f" WHERE {self._in_cohort()}", (cohort,)
        for r in c.fetch(sql, p):
            try:
                d = json.loads(r["detail"] or "{}")
            except ValueError:
                continue
            new = fn(d.get("rows") or [])
            if new is not None:
                d["rows"] = new
                c.execute("UPDATE eval_runs SET detail = ? WHERE run_id = ?", (json.dumps(d, default=str), r["run_id"]))

    def _rename_in_runs(self, c, old, new, cohort=None):
        """A corrected Student ID: update it in the cohort's stored run details too."""
        def fn(rows):
            hit = False
            for x in rows:
                if isinstance(x, dict) and str(x.get("Student ID") or "").upper() == old.upper():
                    x["Student ID"], hit = new, True
            return rows if hit else None
        self._edit_runs(c, cohort, fn)

    def _scrub_runs(self, c, ids, cohort=None):
        """Remove the given students' rows from the cohort's stored run details (when their data is erased)."""
        ids = {str(i).upper() for i in ids}
        if not ids:
            return

        def fn(rows):
            keep = [x for x in rows if str(x.get("Student ID") or "").upper() not in ids]
            return keep if len(keep) != len(rows) else None
        self._edit_runs(c, cohort, fn)

    # ------------------------------------------------------------ on-time submission
    @staticmethod
    def _status(v):
        return "Not set" if v is None else ("On time" if int(v) else "Late")

    def _log_status(self, c, sid, case_id, on_time, by, reason, cohort):
        """Record a status change (only when it really changes) in submission_log."""
        r = c.fetch("SELECT on_time FROM evaluations WHERE cohort_id = ? AND student_id = ? AND case_id = ?",
                    (cohort, sid, case_id))
        if not r:
            return True                      # first evaluation of this return: nothing to record yet
        old = r[0]["on_time"]
        if old is not None and int(old) == int(on_time):
            return False
        c.execute("INSERT INTO submission_log (cohort_id, student_id, case_id, old_status, new_status, changed_by, "
                  "reason, changed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (cohort, sid, case_id, self._status(old), self._status(on_time), (by or "")[:100],
                   (reason or "")[:300], datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")))
        return True

    def set_on_time(self, changes, by, reason, cohort=None):
        """changes: list of (student_id, case_id, True/False). Only evaluated returns can be changed.
        All changes are saved together; returns how many statuses actually changed."""
        co = self._co(cohort)

        def f(c):
            n = 0
            for sid, case_id, ok in changes:
                if not c.fetch("SELECT 1 AS x FROM evaluations WHERE cohort_id = ? AND student_id = ? AND case_id = ?",
                               (co, sid, case_id)):
                    continue
                if self._log_status(c, sid, case_id, bool(ok), by, reason, co):
                    c.execute("UPDATE evaluations SET on_time = ? WHERE cohort_id = ? AND student_id = ? AND "
                              "case_id = ?", (int(bool(ok)), co, sid, case_id))
                    n += 1
            return n
        return self.tx(f)

    def status_history(self, case_id=None, student_id=None, limit=500, cohort=None):
        sql, p = "SELECT * FROM submission_log WHERE 1 = 1", []
        for col, v in (("cohort_id", cohort), ("case_id", case_id), ("student_id", student_id)):
            if v:
                sql += f" AND {col} = ?"
                p.append(v)
        return self.rows(sql + f" ORDER BY changed_at DESC LIMIT {int(limit)}", tuple(p))

    # ------------------------------------------------------------ MCQ tests
    def save_mcq(self, recs, by, cohort=None):
        """recs: list of (student_id, test_no, marks). Replaces those (student, test) marks in the cohort.
        marks None deletes."""
        co, t = self._co(cohort), now()

        def f(c):
            for s_, n, m in recs:
                if m is None:
                    c.execute("DELETE FROM mcq_scores WHERE cohort_id = ? AND student_id = ? AND test_no = ?",
                              (co, s_, int(n)))
                    continue
                c.execute("""INSERT INTO mcq_scores (cohort_id, student_id, test_no, marks, uploaded_at, uploaded_by)
                             VALUES (?, ?, ?, ?, ?, ?)
                             ON CONFLICT (cohort_id, student_id, test_no) DO UPDATE SET marks = excluded.marks,
                             uploaded_at = excluded.uploaded_at, uploaded_by = excluded.uploaded_by""",
                          (co, s_, int(n), float(m), t, (by or "")[:100]))
        if recs:
            self.tx(f)

    def mcq_scores(self, cohort=None):
        sql = "SELECT student_id, test_no, marks, uploaded_at, uploaded_by, cohort_id FROM mcq_scores"
        if cohort:
            return self.rows(sql + " WHERE cohort_id = ? ORDER BY student_id, test_no", (cohort,))
        return self.rows(sql + " ORDER BY student_id, test_no")

    def erase_mcq_test(self, test_no, cohort=None):
        """Remove one MCQ test's marks of a cohort."""
        self.run("DELETE FROM mcq_scores WHERE cohort_id = ? AND test_no = ?", (self._co(cohort), int(test_no)))

    # ------------------------------------------------------------ settings / mock returns in the final score
    def settings(self):
        return {r["name"]: r["value"] for r in self.rows("SELECT name, value FROM settings")}

    def save_settings(self, values):
        self.many("INSERT INTO settings (name, value) VALUES (?, ?) ON CONFLICT (name) DO UPDATE SET value = excluded.value",
                  [(k, str(v)) for k, v in values.items()])

    def set_final_cases(self, case_ids, cohort=None):
        """The cases that are the course's mock returns (counted in the final score)."""
        keep = set(case_ids)
        if cohort:
            self.tx(lambda c: [c.execute("UPDATE cohort_cases SET in_final = ? WHERE cohort_id = ? AND case_id = ?",
                                         (int(r["case_id"] in keep), cohort, r["case_id"]))
                               for r in c.fetch("SELECT case_id FROM cohort_cases WHERE cohort_id = ?", (cohort,))])
            return

        def f(c):
            for r in c.fetch("SELECT case_id FROM cases"):
                c.execute("UPDATE cases SET in_final = ? WHERE case_id = ?", (int(r["case_id"] in keep), r["case_id"]))
        self.tx(f)

    def final_cases(self, cohort=None):
        """Cases counted in the final score; a case never set either way counts (NULL = yes)."""
        if cohort:
            return [r["case_id"] for r in self.rows(
                "SELECT k.case_id FROM cohort_cases k JOIN cases c ON c.case_id = k.case_id WHERE k.cohort_id = ? "
                "AND (k.in_final IS NULL OR k.in_final = 1) ORDER BY k.case_id", (cohort,))]
        return [r["case_id"] for r in self.rows("SELECT case_id FROM cases WHERE in_final IS NULL OR in_final = 1 "
                                                "ORDER BY case_id")]

    # ------------------------------------------------------------ integrity fingerprints
    @staticmethod
    def _write_fingerprints(c, sid, case_id, fps, cohort):
        c.execute("DELETE FROM fingerprints WHERE cohort_id = ? AND student_id = ? AND case_id = ?",
                  (cohort, sid, case_id))
        rows = list({(k, str(v)[:200]): (cohort, sid, case_id, k, str(v)[:200], str(d or "")[:300])
                     for k, v, d in fps}.values())
        if rows:
            c.executemany("INSERT INTO fingerprints (cohort_id, student_id, case_id, kind, value, detail) "
                          "VALUES (?, ?, ?, ?, ?, ?)", rows)

    def save_fingerprints(self, sid, case_id, fps):
        """Fingerprints without an evaluation: the trainer's correct return (sid = integrity.TRAINER), shared by
        every cohort that uses the case."""
        self.tx(lambda c: self._write_fingerprints(c, sid, case_id, fps, ANY_COHORT))

    def replace_fingerprints(self, sid, case_id, kind, fps, cohort):
        """Replace one kind of evidence of a marked return; its marks and other evidence stay untouched."""
        rows = [(cohort, sid, case_id, k, str(v)[:200], str(d or "")[:300]) for k, v, d in fps if k == kind]

        def run(c):
            c.execute("DELETE FROM fingerprints WHERE cohort_id = ? AND student_id = ? AND case_id = ? AND kind = ?",
                      (cohort, sid, case_id, kind))
            if rows:
                c.executemany("INSERT INTO fingerprints (cohort_id, student_id, case_id, kind, value, detail) "
                              "VALUES (?, ?, ?, ?, ?, ?)", rows)
        self.tx(run)

    def fingerprints(self, case_ids=None, cohort=None, kind=None):
        """Fingerprints of the cases: one cohort's learners plus the trainer's (cohort None: everything)."""
        sql, p, where = "SELECT student_id, case_id, kind, value, detail FROM fingerprints", [], []
        if case_ids:
            where.append(f"case_id IN ({', '.join('?' for _ in case_ids)})")
            p += list(case_ids)
        if cohort:
            where.append("cohort_id IN (?, ?)")
            p += [cohort, ANY_COHORT]
        if kind:
            where.append("kind = ?")
            p.append(kind)
        return self.rows(sql + (" WHERE " + " AND ".join(where) if where else ""), tuple(p))

    def evaluations(self, student_id=None, cohort=None):
        sql = """SELECT e.*, s.name, s.batch FROM evaluations e
                 LEFT JOIN students s ON s.cohort_id = e.cohort_id AND s.student_id = e.student_id WHERE 1 = 1"""
        p = []
        if cohort:
            sql += " AND e.cohort_id = ?"
            p.append(cohort)
        if student_id:
            sql += " AND e.student_id = ?"
            p.append(student_id)
        return self.rows(sql + " ORDER BY e.case_id, e.student_id", tuple(p))

    def mistakes(self, sid=None, case_id=None, cohort=None):
        sql, p = "SELECT * FROM mistakes WHERE 1 = 1", []
        for col, v in (("cohort_id", cohort), ("student_id", sid), ("case_id", case_id)):
            if v:
                sql += f" AND {col} = ?"
                p.append(v)
        return self.rows(sql + " ORDER BY case_id, step", tuple(p))

    def reassign_evaluation(self, sid, case_id, new_sid, by="", cohort=None):
        """A return marked under the wrong Student ID: move its result (score, mistakes, status, integrity data)
        to the right learner of the same cohort. Refused if that learner already has a result for this mock."""
        new_sid, co = (new_sid or "").strip().upper(), self._co(cohort)

        def f(c):
            if c.fetch("SELECT 1 AS x FROM evaluations WHERE cohort_id = ? AND student_id = ? AND case_id = ?",
                       (co, new_sid, case_id)):
                raise ValueError(f"{new_sid} already has a result for {case_id}. Delete one of them first.")
            for tb in ("evaluations", "mistakes", "fingerprints", "submission_log"):
                c.execute(f"UPDATE {tb} SET student_id = ? WHERE cohort_id = ? AND student_id = ? AND case_id = ?",
                          (new_sid, co, sid, case_id))
            self._log(c, by, co, "Result", f"{sid} / {case_id}", "moved to", new_sid)
        self.tx(f)

    def delete_evaluation(self, sid, case_id, by="", cohort=None):
        co = self._co(cohort)

        def f(c):
            if by:
                self._log(c, by, co, "Result", f"{sid} / {case_id}", "deleted")
            for tb in ("mistakes", "fingerprints", "submission_log", "evaluations"):
                c.execute(f"DELETE FROM {tb} WHERE cohort_id = ? AND student_id = ? AND case_id = ?", (co, sid, case_id))
        self.tx(f)

    # ------------------------------------------------------------ erasing data (each one atomic)
    def counts(self):
        def f(c):
            return {t: c.fetch(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"]
                    for t in ("students", "cases", "evaluations", "mistakes")}
        return self.tx(f)

    def batches(self, cohort=None):
        if cohort:
            return [r["batch"] for r in self.rows("SELECT DISTINCT batch FROM students WHERE cohort_id = ? "
                                                  "ORDER BY batch", (cohort,))]
        return [r["batch"] for r in self.rows("SELECT DISTINCT batch FROM students ORDER BY batch")]

    def erase_case_results(self, case_id, cohort=None):
        """Delete a case's evaluations (of one cohort, or of all); keep the answer key and the trainer's
        fingerprints."""
        def f(c):
            for tb in ("fingerprints", "mistakes", "submission_log", "evaluations"):
                if cohort:
                    c.execute(f"DELETE FROM {tb} WHERE case_id = ? AND cohort_id = ?", (case_id, cohort))
                else:
                    c.execute(f"DELETE FROM {tb} WHERE case_id = ? AND cohort_id <> ?", (case_id, ANY_COHORT))
        self.tx(f)

    def erase_case(self, case_id):
        """Delete a case's answer key and all its evaluations in every cohort."""
        def f(c):
            for tb in ("fingerprints", "mistakes", "submission_log", "evaluations", "eval_runs", "cohort_cases",
                       "cases"):
                c.execute(f"DELETE FROM {tb} WHERE case_id = ?", (case_id,))
        self.tx(f)

    def _erase_student(self, c, sid, cohort):
        for tb in self.LEARNER_TABLES + ("students",):
            c.execute(f"DELETE FROM {tb} WHERE cohort_id = ? AND student_id = ?", (cohort, sid))

    def erase_student(self, sid, by="", cohort=None):
        """Delete a learner from the cohort's roster with all their results in that cohort."""
        self.erase_students([sid], by=by, cohort=cohort)

    def erase_students(self, ids, by="", cohort=None):
        """Delete several learners of a cohort (roster entry and all results there) in one go."""
        co = self._co(cohort)

        def f(c):
            for sid in ids:
                self._erase_student(c, sid, co)
            self._scrub_runs(c, ids, co)
            if by:
                self._log(c, by, co, "Learner", ", ".join(ids)[:200], "erased", f"{len(ids)} learner(s)")
        if ids:
            self.tx(f)

    def erase_batch(self, batch, roster_too=True, cohort=None):
        """Delete all results of a cohort's batch (and its learners if roster_too)."""
        co = self._co(cohort)
        sub, p = "SELECT student_id FROM students WHERE cohort_id = ? AND batch = ?", (co, batch)

        def f(c):
            self._scrub_runs(c, [r["student_id"] for r in c.fetch(sub, p)], co)
            for tb in self.LEARNER_TABLES:
                c.execute(f"DELETE FROM {tb} WHERE cohort_id = ? AND student_id IN ({sub})", (co,) + p)
            if roster_too:
                c.execute("DELETE FROM students WHERE cohort_id = ? AND batch = ?", p)
                c.execute("DELETE FROM batches WHERE cohort_id = ? AND name = ?", p)
        self.tx(f)

    def erase_unlisted(self, cohort=None):
        """Delete a cohort's results of student IDs that are not on its roster."""
        co = self._co(cohort)
        sub = "SELECT student_id FROM students WHERE cohort_id = ?"

        def f(c):
            for tb in ("mistakes", "fingerprints", "submission_log", "mcq_scores", "evaluations"):
                c.execute(f"DELETE FROM {tb} WHERE cohort_id = ? AND student_id NOT IN ({sub})", (co, co))
        self.tx(f)

    def erase_all(self):
        def f(c):
            for t in ("mistakes", "fingerprints", "submission_log", "mcq_scores", "attendance", "attendance_outside",
                      "evaluations", "students", "cases", "eval_runs", "batches", "cohort_cases", "cohort_settings",
                      "cohorts", "change_log"):
                c.execute(f"DELETE FROM {t}")
        self.tx(f)

    def size_mb(self):
        if self.kind == "pg":
            return self.rows("SELECT pg_database_size(current_database()) / 1048576.0 AS mb")[0]["mb"]
        r = self.rows("SELECT page_count * page_size / 1048576.0 AS mb FROM pragma_page_count(), pragma_page_size()")
        return r[0]["mb"]


class _Cursor:
    """Small wrapper: '?' placeholders on both databases, rows as dicts."""

    def __init__(self, cur, sql):
        self._c, self._sql = cur, sql

    def execute(self, sql, params=()):
        self._c.execute(self._sql(sql), params)

    def executemany(self, sql, rows):
        self._c.executemany(self._sql(sql), rows)

    def fetch(self, sql, params=()):
        self._c.execute(self._sql(sql), params)
        if self._c.description is None:
            return []
        cols = [d[0] for d in self._c.description]
        return [dict(zip(cols, r)) for r in self._c.fetchall()]
