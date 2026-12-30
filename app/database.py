# app/database.py
import json
import logging
import os
import re
import sqlite3
from datetime import date, datetime

logger = logging.getLogger(__name__)

# Absolute path so the app works no matter which directory it is started from.
# create_app() overrides this with the Flask instance path (and tests monkeypatch it).
DATABASE_NAME = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "instance", "jobs.db")


def json_serial(obj):
    """JSON serializer for objects not serializable by default json code"""
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    raise TypeError(f"Type {type(obj)} not serializable for JSON")


def get_db_connection():
    """Establishes a connection to the SQLite database."""
    conn = sqlite3.connect(DATABASE_NAME, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db():
    """Initializes the database and creates tables if they don't exist."""
    os.makedirs(os.path.dirname(os.path.abspath(DATABASE_NAME)), exist_ok=True)
    conn = get_db_connection()
    try:
        # Lets screens read while background work writes, and keeps each write short. Remembered by the file.
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute('''
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                company TEXT,
                location TEXT,
                description TEXT,
                url TEXT UNIQUE NOT NULL,
                source TEXT NOT NULL,
                date_scraped TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                raw_job_data TEXT,
                applied INTEGER NOT NULL DEFAULT 0
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS generated_cvs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL,
                cv_filename TEXT NOT NULL,
                tailored_cv_json TEXT NOT NULL,
                FOREIGN KEY (job_id) REFERENCES jobs (id) ON DELETE CASCADE
            )
        ''')
        conn.execute("CREATE INDEX IF NOT EXISTS idx_generated_cvs_job_id ON generated_cvs (job_id);")
        conn.execute('''
            CREATE TABLE IF NOT EXISTS applicant_profile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                data TEXT NOT NULL,
                updated_at TIMESTAMP
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER,
                url TEXT NOT NULL,
                cv_filename TEXT,
                status TEXT NOT NULL,
                message TEXT,
                ats TEXT,
                auto_submit INTEGER NOT NULL DEFAULT 0,
                model TEXT,
                log TEXT NOT NULL DEFAULT '[]',
                fields TEXT NOT NULL DEFAULT '[]',
                screenshot TEXT,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (job_id) REFERENCES jobs (id) ON DELETE CASCADE
            )
        ''')
        conn.execute("CREATE INDEX IF NOT EXISTS idx_applications_job_id ON applications (job_id);")

        # The user's own CV, which every tailored CV starts from.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS base_cv (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                filename TEXT NOT NULL,
                content TEXT NOT NULL,
                updated_at TIMESTAMP
            )
        ''')
        # Things written for one job: its cover letter, and answered questions (as JSON).
        conn.execute('''
            CREATE TABLE IF NOT EXISTS job_documents (
                job_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                content TEXT NOT NULL,
                updated_at TIMESTAMP,
                PRIMARY KEY (job_id, kind),
                FOREIGN KEY (job_id) REFERENCES jobs (id) ON DELETE CASCADE
            )
        ''')

        # Companies whose own careers pages are searched. status: following | suggested | ignored
        conn.execute('''
            CREATE TABLE IF NOT EXISTS companies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                provider TEXT NOT NULL,
                token TEXT NOT NULL COLLATE NOCASE,
                status TEXT NOT NULL,
                open_jobs INTEGER,
                last_checked_at TIMESTAMP,
                last_error TEXT,
                UNIQUE (provider, token)
            )
        ''')
        conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")

        # Simple migrations: add columns that older databases don't have yet.
        _add_missing_columns(conn, "jobs", {
            "applied": "INTEGER NOT NULL DEFAULT 0",
            "applied_at": "TIMESTAMP",
            "outcome": "TEXT",
            "notes": "TEXT",
            "fit_score": "INTEGER",
            "fit_reason": "TEXT",
            "posting_notes": "TEXT",  # odd requests found in the description, as JSON; NULL = not checked yet
            "autopilot": "TEXT",  # pending | done | skipped | failed
        })
        _add_missing_columns(conn, "generated_cvs", {"created_at": "TIMESTAMP"})
        conn.commit()
    finally:
        conn.close()
    logger.info("Database initialized at %s", DATABASE_NAME)


def _add_missing_columns(conn, table: str, columns: dict[str, str]):
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for name, definition in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition};")
            logger.info("Column '%s' added to '%s' table.", name, table)


def save_job(job_data):
    """Saves a single job listing to the database. Duplicate URLs are ignored.
    Returns the new row id, or None if the job already existed or could not be saved.
    """
    data_to_serialize = job_data.get('raw_job_data', job_data)
    try:
        raw_job_json_string = json.dumps(data_to_serialize, default=json_serial)
    except (TypeError, ValueError) as e:
        logger.warning("Error serializing raw_job_data for %s: %s", job_data.get('url'), e)
        raw_job_json_string = json.dumps({"error": "raw_job_data serialization failed", "details": str(e)})

    conn = get_db_connection()
    try:
        cursor = conn.execute('''
            INSERT INTO jobs (title, company, location, description, url, source, date_scraped, raw_job_data)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url) DO NOTHING
        ''', (
            job_data.get('title') or 'Untitled role',
            job_data.get('company'),
            job_data.get('location'),
            job_data.get('description'),
            job_data.get('url'),
            job_data.get('source'),
            datetime.now(),
            raw_job_json_string,
        ))
        conn.commit()
        if cursor.rowcount > 0:
            logger.info("Job saved: %s at %s", job_data.get('title'), job_data.get('company'))
            return cursor.lastrowid
        logger.info("Job already exists: %s at %s", job_data.get('title'), job_data.get('company'))
        return None
    except sqlite3.Error as e:
        logger.error("Database error while saving job %s: %s", job_data.get('url'), e)
        return None
    finally:
        conn.close()


def toggle_applied_status(job_id: int) -> dict | None:
    """Toggles the 'applied' status of a job.

    Returns {"id": job_id, "applied": new_status}, or None if the job doesn't exist.
    Raises sqlite3.Error for database errors.
    """
    conn = get_db_connection()
    try:
        job = conn.execute("SELECT applied FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if job is None:
            return None
        new_status = 1 - job['applied']
        conn.execute("UPDATE jobs SET applied = ?, applied_at = ? WHERE id = ?",
                     (new_status, datetime.now() if new_status else None, job_id))
        conn.commit()
        return {"id": job_id, "applied": new_status}
    except sqlite3.Error as e:
        logger.error("Database error toggling applied status for job %s: %s", job_id, e)
        raise
    finally:
        conn.close()


def save_generated_cv(job_id: int, cv_filename: str, tailored_cv_json: str) -> int | None:
    """Saves a generated CV record for a job. Returns the new record id. Raises sqlite3.Error."""
    conn = get_db_connection()
    try:
        cursor = conn.execute('''
            INSERT INTO generated_cvs (job_id, cv_filename, tailored_cv_json, created_at)
            VALUES (?, ?, ?, ?)
        ''', (job_id, cv_filename, tailored_cv_json, datetime.now()))
        conn.commit()
        logger.info("Generated CV for job ID %s saved: %s", job_id, cv_filename)
        return cursor.lastrowid
    finally:
        conn.close()


def get_generated_cv_by_job_id(job_id: int) -> dict | None:
    """Fetches the most recent generated CV record for a job."""
    conn = get_db_connection()
    try:
        row = conn.execute('''
            SELECT id, job_id, cv_filename, tailored_cv_json
            FROM generated_cvs
            WHERE job_id = ?
            ORDER BY id DESC
            LIMIT 1
        ''', (job_id,)).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as e:
        logger.error("Database error while fetching generated CV for job ID %s: %s", job_id, e)
        return None
    finally:
        conn.close()


def job_url_exists(url: str) -> bool:
    """Checks if a job URL already exists in the database."""
    conn = get_db_connection()
    try:
        return conn.execute("SELECT 1 FROM jobs WHERE url = ? LIMIT 1", (url,)).fetchone() is not None
    except sqlite3.Error as e:
        logger.error("Database error while checking if URL exists %s: %s", url, e)
        return False
    finally:
        conn.close()


def get_job(job_id: int) -> dict | None:
    """Fetches one job (without raw data) by id."""
    conn = get_db_connection()
    try:
        row = conn.execute('''
            SELECT id, title, company, location, description, url, source, date_scraped, applied, applied_at, outcome, notes,
                   fit_score, fit_reason, autopilot, posting_notes
            FROM jobs WHERE id = ?
        ''', (job_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def set_applied(job_id: int, applied: bool = True):
    """Sets (rather than toggles) a job's applied status."""
    conn = get_db_connection()
    try:
        conn.execute("UPDATE jobs SET applied = ?, applied_at = CASE WHEN ? THEN COALESCE(applied_at, ?) END WHERE id = ?",
                     (1 if applied else 0, applied, datetime.now(), job_id))
        conn.commit()
    finally:
        conn.close()


def get_job_apply_url(job_id: int) -> str | None:
    """The best URL to apply at: the employer's own page when the scraper found one, else the listing."""
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT url, raw_job_data FROM jobs WHERE id = ?", (job_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    try:
        raw = json.loads(row["raw_job_data"] or "{}")
    except json.JSONDecodeError:
        raw = {}
    direct = raw.get("job_url_direct") if isinstance(raw, dict) else None
    url = direct or row["url"]
    return url if str(url).lower().startswith(("http://", "https://")) else None  # pasted jobs may have no link


def delete_job(job_id: int) -> bool:
    """Deletes a job and (via cascade) its generated CV records. Returns True if a row was deleted."""
    conn = get_db_connection()
    try:
        cursor = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def get_jobs(filters=None):
    """Fetches jobs from the database based on provided filters.

    Supported filters: 'keyword' (title/company/description), 'location', 'source',
    'applied_status' ('applied' | 'not_applied' | 'all'). Each job includes the most
    recently generated CV (generated_cv_id, cv_filename), if any.
    """
    # Only join the latest generated CV per job, so a job with several CVs appears once.
    base_query = """
        SELECT j.id, j.title, j.company, j.location, j.description, j.url, j.source, j.date_scraped, j.applied,
               gc.id AS generated_cv_id, gc.cv_filename
        FROM jobs j
        LEFT JOIN generated_cvs gc
               ON gc.id = (SELECT MAX(id) FROM generated_cvs WHERE job_id = j.id)
    """
    where_clauses = []
    params = []

    filters = filters or {}
    keyword = filters.get('keyword')
    location = filters.get('location')
    source = filters.get('source')
    applied_status = filters.get('applied_status')

    if keyword:
        where_clauses.append("(j.title LIKE ? OR j.description LIKE ? OR j.company LIKE ?)")
        params.extend([f"%{keyword}%"] * 3)
    if location:
        where_clauses.append("j.location LIKE ?")
        params.append(f"%{location}%")
    if source:
        where_clauses.append("j.source = ?")
        params.append(source)
    if applied_status == 'applied':
        where_clauses.append("j.applied = 1")
    elif applied_status == 'not_applied':
        where_clauses.append("j.applied = 0")

    query = base_query
    if where_clauses:
        query += f" WHERE {' AND '.join(where_clauses)}"
    query += " ORDER BY j.date_scraped DESC, j.id DESC"

    conn = get_db_connection()
    try:
        return [dict(job) for job in conn.execute(query, params).fetchall()]
    except sqlite3.Error as e:
        logger.error("Database error while fetching jobs: %s", e)
        return []
    finally:
        conn.close()


def list_job_summaries() -> list[dict]:
    """Every job without its description, for the job list."""
    conn = get_db_connection()
    try:
        return [dict(row) for row in conn.execute("""
            SELECT j.id, j.title, j.company, j.location, j.source, j.date_scraped, j.applied, j.applied_at, j.outcome, j.fit_score,
                   EXISTS (SELECT 1 FROM generated_cvs g WHERE g.job_id = j.id) AS has_cv
            FROM jobs j ORDER BY j.date_scraped DESC, j.id DESC
        """)]
    finally:
        conn.close()


def search_job_ids(text: str) -> list[int]:
    """Ids of jobs whose title, company, location or description contains the text."""
    pattern = "%" + re.sub(r"([%_\\\\])", r"\\\1", text) + "%"
    conn = get_db_connection()
    try:
        return [row[0] for row in conn.execute(
            "SELECT id FROM jobs WHERE title LIKE ?1 ESCAPE '\\' OR company LIKE ?1 ESCAPE '\\' "
            "OR location LIKE ?1 ESCAPE '\\' OR description LIKE ?1 ESCAPE '\\'", (pattern,))]
    finally:
        conn.close()


def update_job(job_id: int, fields: dict) -> bool:
    """Updates a job's editable columns. Raises sqlite3.IntegrityError if the URL belongs to another job."""
    allowed = {k: v for k, v in fields.items() if k in ("title", "company", "location", "description", "url", "notes", "outcome", "posting_notes")}
    if not allowed:
        return True
    if "description" in allowed and "posting_notes" not in allowed:
        allowed["posting_notes"] = None  # a changed description has to be checked again
    conn = get_db_connection()
    try:
        cursor = conn.execute(f"UPDATE jobs SET {', '.join(f'{k} = ?' for k in allowed)} WHERE id = ?", (*allowed.values(), job_id))
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def list_cvs(job_id: int) -> list[dict]:
    """Every CV version of a job, newest first."""
    conn = get_db_connection()
    try:
        return [dict(row) for row in conn.execute(
            "SELECT id, cv_filename, created_at FROM generated_cvs WHERE job_id = ? ORDER BY id DESC", (job_id,))]
    finally:
        conn.close()


def get_cv(cv_id: int) -> dict | None:
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM generated_cvs WHERE id = ?", (cv_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_cv_by_filename(cv_filename: str) -> dict | None:
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM generated_cvs WHERE cv_filename = ? ORDER BY id DESC LIMIT 1", (cv_filename,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_companies() -> list[dict]:
    conn = get_db_connection()
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM companies ORDER BY name COLLATE NOCASE")]
    finally:
        conn.close()


def save_company(name: str, provider: str, token: str, status: str, open_jobs: int | None = None) -> dict:
    """Adds a company. One that's already there keeps its name; following it always wins over a suggestion."""
    conn = get_db_connection()
    try:
        conn.execute("""INSERT INTO companies (name, provider, token, status, open_jobs) VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(provider, token) DO UPDATE SET open_jobs = excluded.open_jobs,
                        status = CASE WHEN excluded.status = 'following' THEN 'following' ELSE status END""",
                     (name, provider, token, status, open_jobs))
        conn.commit()
        return dict(conn.execute("SELECT * FROM companies WHERE provider = ? AND token = ?", (provider, token)).fetchone())
    finally:
        conn.close()


def update_company(company_id: int, **fields):
    conn = get_db_connection()
    try:
        conn.execute(f"UPDATE companies SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", (*fields.values(), company_id))
        conn.commit()
    finally:
        conn.close()


def job_companies() -> list[tuple]:
    conn = get_db_connection()
    try:
        return [tuple(row) for row in conn.execute("SELECT company, raw_job_data FROM jobs ORDER BY id DESC")]
    finally:
        conn.close()


def find_same_job(title: str, company: str, location: str) -> dict | None:
    """A saved job with this title and company in the same place, whichever site it came from."""
    conn = get_db_connection()
    try:
        place = (location or "").split(",")[0].split(";")[0].strip().lower()
        for row in conn.execute("SELECT id, url, location, raw_job_data FROM jobs WHERE lower(trim(title)) = lower(trim(?)) "
                                "AND lower(trim(company)) = lower(trim(?))", (title, company)):
            other = (row["location"] or "").split(",")[0].split(";")[0].strip().lower()
            if not place or not other or place == other:
                return dict(row)
        return None
    finally:
        conn.close()


def set_direct_link(job_id: int, url: str):
    """Points an existing job at the employer's own posting, if it only had a job site's."""
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT raw_job_data FROM jobs WHERE id = ?", (job_id,)).fetchone()
        try:
            raw = json.loads(row["raw_job_data"] or "{}")
        except json.JSONDecodeError:
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        if not raw.get("job_url_direct"):
            conn.execute("UPDATE jobs SET raw_job_data = ? WHERE id = ?", (json.dumps({**raw, "job_url_direct": url}), job_id))
            conn.commit()
    finally:
        conn.close()


def get_setting(key: str, default):
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default
    finally:
        conn.close()


def save_setting(key: str, value):
    conn = get_db_connection()
    try:
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (key, json.dumps(value)))
        conn.commit()
    finally:
        conn.close()


def set_fit(job_id: int, score: int | None, reason: str):
    conn = get_db_connection()
    try:
        conn.execute("UPDATE jobs SET fit_score = ?, fit_reason = ? WHERE id = ?", (score, reason, job_id))
        conn.commit()
    finally:
        conn.close()


def set_autopilot(job_id: int, status: str):
    conn = get_db_connection()
    try:
        conn.execute("UPDATE jobs SET autopilot = ? WHERE id = ?", (status, job_id))
        conn.commit()
    finally:
        conn.close()


def autopilot_jobs(status: str) -> list[dict]:
    conn = get_db_connection()
    try:
        return [dict(row) for row in conn.execute(
            "SELECT id, title, company, location, description, applied, fit_score FROM jobs WHERE autopilot = ? ORDER BY id", (status,))]
    finally:
        conn.close()


def started_jobs() -> list[dict]:
    """Title and company of every job the user has applied to or has an application for."""
    conn = get_db_connection()
    try:
        return [dict(row) for row in conn.execute(
            "SELECT title, company FROM jobs WHERE applied = 1 OR id IN (SELECT job_id FROM applications WHERE status != 'cancelled')")]
    finally:
        conn.close()


def get_base_cv() -> dict | None:
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT filename, content, updated_at FROM base_cv WHERE id = 1").fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def save_base_cv(filename: str, content: str):
    conn = get_db_connection()
    try:
        conn.execute("INSERT INTO base_cv (id, filename, content, updated_at) VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE "
                     "SET filename = excluded.filename, content = excluded.content, updated_at = excluded.updated_at",
                     (filename, content, datetime.now()))
        conn.commit()
    finally:
        conn.close()


def get_document(job_id: int, kind: str) -> str | None:
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT content FROM job_documents WHERE job_id = ? AND kind = ?", (job_id, kind)).fetchone()
        return row["content"] if row else None
    finally:
        conn.close()


def save_document(job_id: int, kind: str, content: str):
    """Saves a job's document; empty content removes it."""
    conn = get_db_connection()
    try:
        if content:
            conn.execute("INSERT INTO job_documents (job_id, kind, content, updated_at) VALUES (?, ?, ?, ?) "
                         "ON CONFLICT(job_id, kind) DO UPDATE SET content = excluded.content, updated_at = excluded.updated_at",
                         (job_id, kind, content, datetime.now()))
        else:
            conn.execute("DELETE FROM job_documents WHERE job_id = ? AND kind = ?", (job_id, kind))
        conn.commit()
    finally:
        conn.close()


def get_sources() -> list[str]:
    """Distinct job sources present in the database (for the filter dropdown)."""
    conn = get_db_connection()
    try:
        return [row[0] for row in conn.execute("SELECT DISTINCT source FROM jobs WHERE source IS NOT NULL ORDER BY source")]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


if __name__ == '__main__':
    init_db()
