from __future__ import annotations
import sqlite3, time
from contextlib import contextmanager
from pathlib import Path


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                id INTEGER PRIMARY KEY, url TEXT UNIQUE, kind TEXT NOT NULL, page TEXT,
                status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0,
                error TEXT, output TEXT, sha256 TEXT, bytes INTEGER DEFAULT 0,
                created REAL NOT NULL, updated REAL NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status_id ON jobs(status, id)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_kind_hash_status ON jobs(kind, sha256, status)")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")

    @contextmanager
    def connect(self):
        """Commit or roll back each unit of work and always close its connection."""
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def add_many(self, items):
        """Insert new URLs and requeue prior failures when a later scan rediscovers them.

        Completed and currently-running jobs are left untouched to avoid duplicate work.
        """
        now = time.time()
        with self.connect() as db:
            for item in items:
                db.execute("""INSERT INTO jobs(url,kind,page,status,created,updated)
                    VALUES(?,?,?,'queued',?,?)
                    ON CONFLICT(url) DO UPDATE SET
                        kind=excluded.kind,
                        page=excluded.page,
                        status=CASE
                            WHEN jobs.status IN ('done','downloading') THEN jobs.status
                            ELSE 'queued'
                        END,
                        attempts=CASE
                            WHEN jobs.status IN ('done','downloading') THEN jobs.attempts
                            ELSE 0
                        END,
                        error=CASE
                            WHEN jobs.status IN ('done','downloading') THEN jobs.error
                            ELSE NULL
                        END,
                        updated=CASE
                            WHEN jobs.status IN ('done','downloading') THEN jobs.updated
                            ELSE excluded.updated
                        END""",
                    (item["url"], item["kind"], item.get("page"), now, now))

    def enqueue_selected(self, items):
        now = time.time()
        with self.connect() as db:
            for item in items:
                db.execute("""INSERT INTO jobs(url,kind,page,status,attempts,error,output,sha256,bytes,created,updated)
                    VALUES(?,?,?,'queued',0,NULL,NULL,NULL,0,?,?)
                    ON CONFLICT(url) DO UPDATE SET kind=excluded.kind,page=excluded.page,
                    status=CASE WHEN jobs.status IN ('done','downloading') THEN jobs.status ELSE 'queued' END,
                    attempts=CASE WHEN jobs.status IN ('done','downloading') THEN jobs.attempts ELSE 0 END,
                    error=CASE WHEN jobs.status IN ('done','downloading') THEN jobs.error ELSE NULL END,
                    updated=CASE WHEN jobs.status IN ('done','downloading') THEN jobs.updated ELSE excluded.updated END""",
                    (item["url"], item["kind"], item.get("page"), now, now))

    def next_job(self, only_urls=None):
        """Atomically claim one queued/retry job; safe for multiple downloader workers."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if only_urls is not None:
                values = list(dict.fromkeys(only_urls))
                if not values:
                    db.commit()
                    return None
                row = None
                # Stay below SQLite's conservative 999-variable limit on older builds.
                for start in range(0, len(values), 900):
                    part = values[start:start + 900]
                    marks = ",".join("?" for _ in part)
                    row = db.execute(
                        f"SELECT id FROM jobs WHERE status IN ('queued','retry') AND url IN ({marks}) ORDER BY id LIMIT 1",
                        part,
                    ).fetchone()
                    if row:
                        break
            else:
                row = db.execute(
                    "SELECT id FROM jobs WHERE status IN ('queued','retry') ORDER BY id LIMIT 1"
                ).fetchone()
            if not row:
                db.commit()
                return None
            job_id = row["id"]
            db.execute(
                "UPDATE jobs SET status='downloading',attempts=attempts+1,updated=? WHERE id=?",
                (time.time(), job_id),
            )
            claimed = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            db.commit()
            return dict(claimed)

    def finish(self, job_id, path, digest, size):
        with self.connect() as db:
            db.execute("UPDATE jobs SET status='done',output=?,sha256=?,bytes=?,error=NULL,updated=? WHERE id=?",
                       (str(path), digest, size, time.time(), job_id))

    def finish_deduplicated(self, job_id, path, digest, size):
        """Atomically reuse an existing completed file with the same kind and SHA-256."""
        new_path = Path(path)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT kind FROM jobs WHERE id=?", (job_id,)).fetchone()
            final_path = new_path
            if current:
                existing = db.execute(
                    """SELECT output FROM jobs
                       WHERE kind=? AND sha256=? AND status='done' AND id<>?
                       ORDER BY id LIMIT 1""",
                    (current["kind"], digest, job_id),
                ).fetchone()
                if existing and existing["output"]:
                    candidate = Path(existing["output"])
                    if candidate.is_file():
                        final_path = candidate
            db.execute(
                "UPDATE jobs SET status='done',output=?,sha256=?,bytes=?,error=NULL,updated=? WHERE id=?",
                (str(final_path), digest, size, time.time(), job_id),
            )
            db.commit()
        return final_path

    def fail(self, job_id, error):
        with self.connect() as db:
            row = db.execute("SELECT attempts FROM jobs WHERE id=?", (job_id,)).fetchone()
            status = "retry" if row and row["attempts"] < 4 else "failed"
            db.execute("UPDATE jobs SET status=?,error=?,updated=? WHERE id=?",
                       (status, str(error)[:2000], time.time(), job_id))

    def skip(self, job_id, reason):
        with self.connect() as db:
            db.execute("UPDATE jobs SET status='skipped',error=?,updated=? WHERE id=?",
                       (str(reason)[:2000], time.time(), job_id))

    def reset_interrupted(self):
        with self.connect() as db:
            db.execute("UPDATE jobs SET status='retry',updated=? WHERE status='downloading'", (time.time(),))

    def rows(self, limit=1500):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))]

    def counts(self):
        with self.connect() as db:
            return {r["status"]: r["n"] for r in db.execute("SELECT status,count(*) n FROM jobs GROUP BY status")}

    def statuses_for_urls(self, urls):
        values = list(dict.fromkeys(urls))
        result = {}
        with self.connect() as db:
            for start in range(0, len(values), 400):
                part = values[start:start+400]
                marks = ",".join("?" for _ in part)
                for row in db.execute(f"SELECT url,kind,status FROM jobs WHERE url IN ({marks})", part):
                    result[row["url"]] = dict(row)
        return result
