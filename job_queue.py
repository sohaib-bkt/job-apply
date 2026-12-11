"""SQLite queue. Network and manual review always happen outside transactions."""
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

from opportunities import LEVEL, PRECISION, Observation, Publication, classify


SCHEMA = (
    """CREATE TABLE opportunities(
        id INTEGER PRIMARY KEY, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','sending','sent')),
        intent_at TEXT, sent_at TEXT)""",
    """CREATE TABLE opportunity_sources(
        id INTEGER PRIMARY KEY, opportunity_id INTEGER NOT NULL REFERENCES opportunities,
        source TEXT NOT NULL, external_key TEXT NOT NULL, local_day TEXT NOT NULL,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, data TEXT NOT NULL,
        UNIQUE(source,external_key))""",
    "CREATE INDEX sources_by_job ON opportunity_sources(opportunity_id)",
    "CREATE INDEX sources_by_day ON opportunity_sources(local_day)",
    """CREATE TABLE source_refs(source_id INTEGER NOT NULL REFERENCES opportunity_sources,
        ref TEXT NOT NULL, PRIMARY KEY(source_id,ref))""",
    "CREATE INDEX shared_refs ON source_refs(ref)",
    """CREATE TABLE collection_runs(id INTEGER PRIMARY KEY, started TEXT NOT NULL,
        finished TEXT, first_day TEXT NOT NULL, last_day TEXT NOT NULL,
        sources TEXT NOT NULL, outcomes TEXT NOT NULL DEFAULT '{}')""",
)


def stamp():
    return datetime.now(UTC).isoformat()


def observation(record):
    fields = json.loads(record["data"])
    fields["published"] = Publication(**fields["published"])
    return Observation(**fields)


def richness(row):
    return LEVEL[row.level], len(row.content), PRECISION[row.published.precision], row.content, row.title


def combine(old, new):
    best, other = sorted((old, new), key=richness, reverse=True)
    # For equally precise publication evidence retain the earliest verified mark.
    pub = min((old.published, new.published),
              key=lambda p: (-PRECISION[p.precision], p.utc or p.day or "~", p.raw))
    fallback = {k: getattr(best, k) or getattr(other, k) for k in
                ("title", "company", "author", "location", "contact", "apply_url", "field_type", "index_hint")}
    return replace(best, **fallback, published=pub, diagnostic=new.diagnostic,
                   queries=sorted(set(old.queries + new.queries)))


class Queue:
    def __init__(self, path):
        Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(Path(path).expanduser(), timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            # Another process may initialize the schema while we acquire the write lock.
            with self.transaction():
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    for stmt in SCHEMA:
                        self.db.execute(stmt)
                    self.db.execute("PRAGMA user_version=1")
                    version = 1
        if version != 1:
            self.db.close()
            raise ValueError(f"Unsupported queue schema {version}.")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def start_run(self, win, sources):
        return self.db.execute(
            "INSERT INTO collection_runs(started,first_day,last_day,sources) VALUES (?,?,?,?)",
            (win.now.isoformat(), win.first.isoformat(), win.today.isoformat(), json.dumps(sources)),
        ).lastrowid

    def source(self, source, key):
        return self.db.execute("SELECT * FROM opportunity_sources WHERE source=? AND external_key=?",
                               (source, key)).fetchone()

    def related(self, refs):
        if not refs:
            return set()
        marks = ",".join("?" for _ in refs)
        return {r[0] for r in self.db.execute(
            f"""SELECT DISTINCT opportunity_id FROM source_refs r JOIN opportunity_sources s
                ON r.source_id=s.id WHERE ref IN ({marks})""", tuple(sorted(refs)))}

    def _upsert(self, row, old, seen):
        """Caller holds the write transaction."""
        created = False
        if old:
            job_id = old["opportunity_id"]
        else:
            matches = self.related(row.references())
            if len(matches) == 1:
                job_id = matches.pop()
            else:
                created = True
                job_id = self.db.execute("INSERT INTO opportunities(first_seen,last_seen) VALUES (?,?)",
                                         (seen, seen)).lastrowid
        self.db.execute("UPDATE opportunities SET first_seen=min(first_seen,?),last_seen=max(last_seen,?) WHERE id=?",
                        (seen, seen, job_id))
        self.db.execute("""INSERT INTO opportunity_sources
            (opportunity_id,source,external_key,local_day,first_seen,last_seen,data) VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(source,external_key) DO UPDATE SET
            local_day=excluded.local_day,first_seen=min(first_seen,excluded.first_seen),
            last_seen=max(last_seen,excluded.last_seen),data=excluded.data""",
                        (job_id, row.source, row.key, row.published.day, seen, seen, json.dumps(asdict(row))))
        source_id = self.source(row.source, row.key)["id"]
        self.db.execute("DELETE FROM source_refs WHERE source_id=?", (source_id,))
        self.db.executemany("INSERT INTO source_refs VALUES (?,?)",
                            [(source_id, ref) for ref in row.references()])
        return created

    def store_batch(self, win, batch, run_id, outcomes):
        seen = win.now.astimezone(UTC).isoformat()
        with self.transaction():
            for candidate in batch.rows:
                old = self.source(candidate.source, candidate.key)
                row = combine(observation(old), candidate) if old else candidate
                if classify(row).exclude:
                    batch.counts["out-of-scope"] += 1
                    continue
                day = win.verified_day(row.published)
                if day and day < win.first.isoformat():
                    batch.counts["out-of-window"] += 1
                    if old:  # Resolve a previously unknown publication day even when it is old.
                        self._upsert(row, old, seen)
                    continue
                if not day:
                    batch.counts["unknown-date"] += 1
                created = self._upsert(row, old, seen)
                batch.counts["new" if created else "updated/duplicate"] += 1
            outcomes[batch.source] = batch.summary()
            self.db.execute("UPDATE collection_runs SET outcomes=? WHERE id=?", (json.dumps(outcomes), run_id))

    def finish_run(self, run_id):
        self.db.execute("UPDATE collection_runs SET finished=? WHERE id=?", (stamp(), run_id))

    def enrich(self, row):
        with self.transaction():
            old = self.source(row.source, row.key)
            if old:
                self._upsert(combine(observation(old), row), old, stamp())

    def details(self, job_id):
        job = self.db.execute("SELECT * FROM opportunities WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise ValueError(f"Unknown opportunity ID {job_id}.")
        sources = [(observation(r), r["first_seen"], r["last_seen"]) for r in self.db.execute(
            "SELECT * FROM opportunity_sources WHERE opportunity_id=? ORDER BY id", (job_id,))]
        return job, sources

    def listing(self, win, status, sources, all_dates):
        where = "" if status == "all" else " WHERE status=?"
        args = () if status == "all" else (status,)
        entries = []
        for job in self.db.execute("SELECT * FROM opportunities" + where, args):
            _, records = self.details(job["id"])
            rows = [r for r, _, _ in records if not sources or r.source in sources]
            if not rows:
                continue
            known, unknown = [], []
            for row in rows:
                day = win.verified_day(row.published)
                if not day:
                    unknown.append(row)
                elif all_dates or day >= win.first.isoformat():
                    known.append(row)
            if not known and not unknown:
                continue
            displayed = max(known or unknown, key=lambda r: (win.verified_day(r.published), classify(r).score, richness(r)))
            day = displayed.published.day if known else ""
            entries.append((job, displayed, day, sorted({r.source for r, _, _ in records})))
        # Stable secondary sorts, with unknown dates last.
        entries.sort(key=lambda e: e[0]["id"])
        entries.sort(key=lambda e: e[0]["last_seen"] if not e[2] else "", reverse=True)
        entries.sort(key=lambda e: (e[2], classify(e[1]).score), reverse=True)
        return entries

    def transition(self, job_id, old, new):
        now = stamp()
        fields = {"pending": "intent_at=NULL,sent_at=NULL", "sending": "intent_at=?",
                  "sent": "sent_at=?"}[new]
        args = (() if new == "pending" else (now,)) + (job_id, old)
        with self.transaction():
            result = self.db.execute(f"UPDATE opportunities SET status='{new}',{fields} WHERE id=? AND status=?",
                                     args)
            if not result.rowcount:
                job, _ = self.details(job_id)
                raise ValueError(f"Opportunity {job_id} is {job['status']}; expected {old}.")
