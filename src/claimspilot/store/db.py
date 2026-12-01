"""Persistence.

Stands in for the system of record (claims) and holds what the copilot produces:
reviews, proposed activities and their human decisions, traces, guardrail events and
Q&A history. JSON columns keep the schema small; everything written here is an
append-only audit trail except the activity status, which records who decided what.

Two backends, one schema. SQLite is the default for local use and tests. Postgres is
used when a database URL is configured, which is what a hosted deployment needs: a
serverless function has no disk that survives between requests, and a paused review is
resumed by a later request that may land on a different instance. The SQL is kept to
the subset both engines accept; the few differences live in the two driver classes.

Every row the copilot produces carries a `visitor`. Locally that is the empty string
and everything is shared. In the public demo each browser gets its own value, so one
person's reviews, approvals and workflow edits are invisible to the next. `Store.scoped`
returns a view of the same database bound to one visitor.
"""
from __future__ import annotations

import copy
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..controls.profile import ClientProfile
from ..domain.models import Alert, Checkpoint, Claim, ProposedActivity, ReviewResult

SCHEMA_VERSION = "3"

# {seq} adds an ordering column where the engine has no implicit row id; {serial} is the
# engine's auto-incrementing key.
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS claims (claim_number TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reviews ({seq}run_id TEXT PRIMARY KEY, claim_number TEXT NOT NULL, created_at TEXT NOT NULL,
                                    data TEXT NOT NULL, visitor TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS activities (id TEXT PRIMARY KEY, claim_number TEXT NOT NULL, run_id TEXT NOT NULL,
                                       status TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL,
                                       visitor TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS traces ({seq}run_id TEXT PRIMARY KEY, claim_number TEXT, kind TEXT NOT NULL,
                                   created_at TEXT NOT NULL, label TEXT, usage TEXT NOT NULL, spans TEXT NOT NULL,
                                   visitor TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS guardrail_events (id {serial}, run_id TEXT NOT NULL, claim_number TEXT,
                                             created_at TEXT NOT NULL, data TEXT NOT NULL,
                                             visitor TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS questions (id {serial}, run_id TEXT NOT NULL, claim_number TEXT NOT NULL,
                                      created_at TEXT NOT NULL, question TEXT NOT NULL, data TEXT NOT NULL,
                                      visitor TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS client_profiles (id TEXT PRIMARY KEY, updated_at TEXT NOT NULL, updated_by TEXT NOT NULL,
                                            data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS profile_overrides (visitor TEXT NOT NULL, id TEXT NOT NULL, updated_at TEXT NOT NULL,
                                              updated_by TEXT NOT NULL, data TEXT NOT NULL,
                                              PRIMARY KEY (visitor, id));
CREATE TABLE IF NOT EXISTS checkpoints ({seq}id TEXT PRIMARY KEY, review_id TEXT NOT NULL, claim_number TEXT NOT NULL,
                                        status TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL,
                                        visitor TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS alerts (id {serial}, claim_number TEXT NOT NULL, created_at TEXT NOT NULL,
                                   acknowledged INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL,
                                   visitor TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS demo_usage (day TEXT NOT NULL, visitor TEXT NOT NULL, runs INTEGER NOT NULL DEFAULT 0,
                                       cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0, PRIMARY KEY (day, visitor));
CREATE INDEX IF NOT EXISTS idx_checkpoints_status ON checkpoints (status);
CREATE INDEX IF NOT EXISTS idx_reviews_claim ON reviews (claim_number, created_at);
CREATE INDEX IF NOT EXISTS idx_activities_status ON activities (status)
"""
# Tables holding what a visitor produced. A reset clears exactly these for that visitor.
SCOPED = ("reviews", "activities", "traces", "guardrail_events", "questions", "checkpoints", "alerts")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def is_database_url(target: Path | str) -> bool:
    return str(target).startswith(("postgres://", "postgresql://"))


class _Sqlite:
    order = "rowid"                      # insertion order, used to break ties between equal timestamps
    tokens = {"seq": "", "serial": "INTEGER PRIMARY KEY AUTOINCREMENT"}

    def __init__(self, path: Path | str) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row

    def execute(self, sql: str, params: tuple = ()) -> list:
        with self._lock:
            cur = self._db.execute(sql, params)
            rows = cur.fetchall() if cur.description else []
            if not self._depth:
                self._db.commit()
            return rows

    @contextmanager
    def transaction(self):
        with self._lock:
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if not self._depth:
                    self._db.rollback()
                raise
            self._depth -= 1
            if not self._depth:
                self._db.commit()

    def prepare(self) -> None:
        with self._lock:
            self._db.executescript(SCHEMA.format(**self.tokens))
        # Databases created before visitors existed get the column added in place.
        for table in SCOPED:
            if "visitor" not in {r["name"] for r in self.execute(f"PRAGMA table_info({table})")}:
                self.execute(f"ALTER TABLE {table} ADD COLUMN visitor TEXT NOT NULL DEFAULT ''")
        self.execute("INSERT INTO meta (key, value) VALUES ('schema', ?) "
                     "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (SCHEMA_VERSION,))


class _Postgres:
    order = "seq"
    tokens = {"seq": "seq BIGSERIAL, ", "serial": "BIGSERIAL PRIMARY KEY"}

    def __init__(self, url: str) -> None:
        import psycopg  # only needed when a database URL is set
        from psycopg.rows import dict_row

        self._psycopg, self._row_factory, self._url = psycopg, dict_row, url
        self._lock = threading.RLock()
        self._depth = 0
        self._conn = self._connect()

    def _connect(self):
        # prepare_threshold=None: hosted Postgres is usually reached through a transaction-mode
        # pooler (PgBouncer), which cannot keep server-side prepared statements between queries.
        return self._psycopg.connect(self._url, autocommit=True, row_factory=self._row_factory,
                                     prepare_threshold=None, connect_timeout=15)

    def _reconnect(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
        self._conn = self._connect()

    def _send(self, sql: str, params: tuple | None = None):
        """Run one statement. A serverless database drops idle connections, so a connection error
        outside a transaction gets one reconnect and one retry. Inside a transaction the earlier
        statements are gone with the connection, so the error is raised."""
        try:
            return self._conn.execute(sql, params)
        except (self._psycopg.OperationalError, self._psycopg.InterfaceError):
            if self._depth:
                raise
            self._reconnect()
            return self._conn.execute(sql, params)

    def execute(self, sql: str, params: tuple = ()) -> list:
        with self._lock:
            cur = self._send(sql.replace("?", "%s"), params or None)
            return cur.fetchall() if cur.description else []

    @contextmanager
    def transaction(self):
        with self._lock:
            if self._depth:                # already inside one: join it
                yield
                return
            self._send("BEGIN")            # may reconnect; nothing is at stake yet
            self._depth = 1
            try:
                yield
            except BaseException:
                try:
                    self._conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            else:
                self._conn.execute("COMMIT")
            finally:
                self._depth = 0

    def prepare(self) -> None:
        try:                                             # one round trip on every warm database
            if self.execute("SELECT value FROM meta WHERE key = 'schema'")[0]["value"] == SCHEMA_VERSION:
                return
        except (self._psycopg.Error, IndexError):
            pass
        with self.transaction():
            for statement in SCHEMA.format(**self.tokens).split(";"):
                self.execute(statement)
            self.execute("INSERT INTO meta (key, value) VALUES ('schema', ?) "
                         "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (SCHEMA_VERSION,))


class Store:
    def __init__(self, target: Path | str) -> None:
        self.backend = "postgres" if is_database_url(target) else "sqlite"
        self._db = _Postgres(str(target)) if self.backend == "postgres" else _Sqlite(target)
        self._db.prepare()
        self.visitor = ""

    def scoped(self, visitor: str) -> Store:
        """The same database, limited to one visitor's rows."""
        view = copy.copy(self)
        view.visitor = visitor
        return view

    def _exec(self, sql: str, params: tuple = ()) -> None:
        self._db.execute(sql, params)

    def _rows(self, sql: str, params: tuple = ()) -> list:
        return self._db.execute(sql, params)

    # ---- claims
    def seed_claims(self, seed_file: Path) -> int:
        if self._rows("SELECT 1 FROM claims LIMIT 1"):
            return 0
        claims = [Claim.model_validate(c) for c in json.loads(seed_file.read_text())]
        with self._db.transaction():
            for c in claims:
                self._exec("INSERT INTO claims (claim_number, data) VALUES (?, ?) ON CONFLICT (claim_number) DO NOTHING",
                           (c.claim_number, c.model_dump_json()))
        return len(claims)

    def list_claims(self) -> list[Claim]:
        return [Claim.model_validate_json(r["data"]) for r in self._rows("SELECT data FROM claims ORDER BY claim_number")]

    def get_claim(self, claim_number: str) -> Claim | None:
        rows = self._rows("SELECT data FROM claims WHERE claim_number = ?", (claim_number,))
        return Claim.model_validate_json(rows[0]["data"]) if rows else None

    # ---- reviews
    def save_review(self, review: ReviewResult) -> None:
        with self._db.transaction():
            self._exec("INSERT INTO reviews (run_id, claim_number, created_at, data, visitor) VALUES (?, ?, ?, ?, ?)",
                       (review.run_id, review.claim_number, review.created_at, review.model_dump_json(), self.visitor))
            # A new review supersedes undecided proposals from earlier runs on the same claim.
            self._exec("DELETE FROM activities WHERE claim_number = ? AND status = 'pending_approval' AND visitor = ?",
                       (review.claim_number, self.visitor))
            for act in review.activities:
                self._insert_activity(act, review.created_at)
            for event in review.guardrail_events:
                self._exec("INSERT INTO guardrail_events (run_id, claim_number, created_at, data, visitor) "
                           "VALUES (?, ?, ?, ?, ?)",
                           (review.run_id, review.claim_number, review.created_at, event.model_dump_json(), self.visitor))

    def latest_review(self, claim_number: str) -> ReviewResult | None:
        rows = self._rows(f"SELECT data FROM reviews WHERE claim_number = ? AND visitor = ? "
                          f"ORDER BY created_at DESC, {self._db.order} DESC LIMIT 1", (claim_number, self.visitor))
        return ReviewResult.model_validate_json(rows[0]["data"]) if rows else None

    def review_index(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self._rows(f"SELECT claim_number, data FROM reviews WHERE visitor = ? ORDER BY created_at, {self._db.order}",
                            (self.visitor,)):
            d = json.loads(r["data"])
            out[r["claim_number"]] = {"determination": d["findings"][0]["determination"],
                                      "flags": [f["code"] for f in d["flags"]], "created_at": d["created_at"]}
        return out

    # ---- activities
    def _insert_activity(self, act: ProposedActivity, created_at: str) -> None:
        self._exec("INSERT INTO activities (id, claim_number, run_id, status, created_at, data, visitor) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (act.id, act.claim_number, act.run_id, act.status, created_at, act.model_dump_json(), self.visitor))

    def list_activities(self, status: str | None = None, claim_number: str | None = None) -> list[ProposedActivity]:
        sql, params = "SELECT data FROM activities WHERE visitor = ?", [self.visitor]
        if status:
            sql, params = sql + " AND status = ?", [*params, status]
        if claim_number:
            sql, params = sql + " AND claim_number = ?", [*params, claim_number]
        return [ProposedActivity.model_validate_json(r["data"])
                for r in self._rows(sql + " ORDER BY created_at DESC, id", tuple(params))]

    def get_activity(self, activity_id: str) -> ProposedActivity | None:
        rows = self._rows("SELECT data FROM activities WHERE id = ? AND visitor = ?", (activity_id, self.visitor))
        return ProposedActivity.model_validate_json(rows[0]["data"]) if rows else None

    def add_activity(self, act: ProposedActivity) -> None:
        self._insert_activity(act, now())

    def decide_activity(self, activity_id: str, approve: bool, user: str, note: str | None) -> ProposedActivity | None:
        act = self.get_activity(activity_id)
        if act is None or act.status != "pending_approval":
            return act
        act = act.model_copy(update={"status": "approved" if approve else "rejected", "decided_by": user,
                                     "decided_at": now(), "decision_note": note})
        self._exec("UPDATE activities SET status = ?, data = ? WHERE id = ? AND visitor = ?",
                   (act.status, act.model_dump_json(), act.id, self.visitor))
        return act

    # ---- traces
    def save_trace(self, run_id: str, kind: str, claim_number: str | None, label: str, usage: dict,
                   spans: list[dict]) -> None:
        self._exec("INSERT INTO traces (run_id, claim_number, kind, created_at, label, usage, spans, visitor) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (run_id) DO UPDATE SET "
                   "label = excluded.label, usage = excluded.usage, spans = excluded.spans",
                   (run_id, claim_number, kind, now(), label, json.dumps(usage), json.dumps(spans), self.visitor))

    def list_traces(self, limit: int = 50) -> list[dict]:
        return [{"run_id": r["run_id"], "claim_number": r["claim_number"], "kind": r["kind"],
                 "created_at": r["created_at"], "label": r["label"], "usage": json.loads(r["usage"])}
                for r in self._rows(f"SELECT run_id, claim_number, kind, created_at, label, usage FROM traces "
                                    f"WHERE visitor = ? ORDER BY created_at DESC, {self._db.order} DESC LIMIT ?",
                                    (self.visitor, limit))]

    def get_trace(self, run_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM traces WHERE run_id = ? AND visitor = ?", (run_id, self.visitor))
        if not rows:
            return None
        r = rows[0]
        return {"run_id": r["run_id"], "claim_number": r["claim_number"], "kind": r["kind"],
                "created_at": r["created_at"], "label": r["label"], "usage": json.loads(r["usage"]),
                "spans": json.loads(r["spans"])}

    # ---- guardrails / questions
    def list_guardrail_events(self, limit: int = 100) -> list[dict]:
        return [{"run_id": r["run_id"], "claim_number": r["claim_number"], "created_at": r["created_at"],
                 **json.loads(r["data"])}
                for r in self._rows("SELECT * FROM guardrail_events WHERE visitor = ? ORDER BY id DESC LIMIT ?",
                                    (self.visitor, limit))]

    def save_question(self, run_id: str, claim_number: str, question: str, answer: dict) -> None:
        self._exec("INSERT INTO questions (run_id, claim_number, created_at, question, data, visitor) "
                   "VALUES (?, ?, ?, ?, ?, ?)",
                   (run_id, claim_number, now(), question, json.dumps(answer), self.visitor))

    def list_questions(self, claim_number: str) -> list[dict]:
        return [{"run_id": r["run_id"], "created_at": r["created_at"], "question": r["question"],
                 **json.loads(r["data"])}
                for r in self._rows("SELECT * FROM questions WHERE claim_number = ? AND visitor = ? ORDER BY id",
                                    (claim_number, self.visitor))]

    # ---- client workflow profiles
    def seed_profiles(self, profiles: list[ClientProfile]) -> None:
        """Shipped profiles are the starting point; once a client edits theirs, the edit wins."""
        existing = {r["id"] for r in self._rows("SELECT id FROM client_profiles")}
        for profile in profiles:
            if profile.id not in existing:
                self._exec("INSERT INTO client_profiles (id, updated_at, updated_by, data) VALUES (?, ?, ?, ?) "
                           "ON CONFLICT (id) DO NOTHING", (profile.id, now(), "shipped default", profile.model_dump_json()))

    def _profile_rows(self) -> dict[str, dict]:
        """Shared profiles, with this visitor's own edits laid over them."""
        rows = {r["id"]: r for r in self._rows("SELECT * FROM client_profiles")}
        if self.visitor:
            rows.update({r["id"]: r for r in self._rows("SELECT * FROM profile_overrides WHERE visitor = ?",
                                                        (self.visitor,))})
        return rows

    def list_profiles(self) -> list[dict]:
        return [{"updated_at": r["updated_at"], "updated_by": r["updated_by"],
                 "profile": ClientProfile.model_validate_json(r["data"])}
                for _, r in sorted(self._profile_rows().items())]

    def get_profile(self, client_id: str) -> ClientProfile | None:
        row = self._profile_rows().get(client_id)
        return ClientProfile.model_validate_json(row["data"]) if row else None

    def save_profile(self, profile: ClientProfile, user: str) -> None:
        if self.visitor:
            self._exec("INSERT INTO profile_overrides (visitor, id, updated_at, updated_by, data) VALUES (?, ?, ?, ?, ?) "
                       "ON CONFLICT (visitor, id) DO UPDATE SET updated_at = excluded.updated_at, "
                       "updated_by = excluded.updated_by, data = excluded.data",
                       (self.visitor, profile.id, now(), user, profile.model_dump_json()))
        else:
            self._exec("INSERT INTO client_profiles (id, updated_at, updated_by, data) VALUES (?, ?, ?, ?) "
                       "ON CONFLICT (id) DO UPDATE SET updated_at = excluded.updated_at, "
                       "updated_by = excluded.updated_by, data = excluded.data",
                       (profile.id, now(), user, profile.model_dump_json()))

    # ---- checkpoints (reviews waiting for a person)
    def save_checkpoint(self, cp: Checkpoint) -> None:
        self._exec("INSERT INTO checkpoints (id, review_id, claim_number, status, created_at, data, visitor) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET status = excluded.status, data = excluded.data",
                   (cp.id, cp.review_id, cp.claim_number, cp.status, cp.created_at, cp.model_dump_json(), self.visitor))

    def get_checkpoint(self, checkpoint_id: str) -> Checkpoint | None:
        rows = self._rows("SELECT data FROM checkpoints WHERE id = ? AND visitor = ?", (checkpoint_id, self.visitor))
        return Checkpoint.model_validate_json(rows[0]["data"]) if rows else None

    def list_checkpoints(self, status: str | None = None, claim_number: str | None = None) -> list[Checkpoint]:
        sql, params = "SELECT data FROM checkpoints WHERE visitor = ?", [self.visitor]
        if status:
            sql, params = sql + " AND status = ?", [*params, status]
        if claim_number:
            sql, params = sql + " AND claim_number = ?", [*params, claim_number]
        return [Checkpoint.model_validate_json(r["data"])
                for r in self._rows(sql + f" ORDER BY created_at DESC, {self._db.order} DESC", tuple(params))]

    def supersede_checkpoints(self, claim_number: str) -> None:
        for cp in self.list_checkpoints(status="waiting", claim_number=claim_number):
            self.save_checkpoint(cp.model_copy(update={"status": "superseded"}))

    # ---- alerts
    def add_alert(self, alert: Alert) -> Alert:
        with self._db.transaction():
            new_id = self._rows("INSERT INTO alerts (claim_number, created_at, data, visitor) VALUES (?, ?, ?, ?) "
                                "RETURNING id", (alert.claim_number, alert.created_at, "{}", self.visitor))[0]["id"]
            saved = alert.model_copy(update={"id": str(new_id)})
            self._exec("UPDATE alerts SET data = ? WHERE id = ?", (saved.model_dump_json(), new_id))
        return saved

    def list_alerts(self, open_only: bool = False, limit: int = 200) -> list[Alert]:
        sql = ("SELECT data FROM alerts WHERE visitor = ?" + (" AND acknowledged = 0" if open_only else "")
               + " ORDER BY id DESC LIMIT ?")
        return [Alert.model_validate_json(r["data"]) for r in self._rows(sql, (self.visitor, limit))]

    def acknowledge_alert(self, alert_id: str, user: str) -> Alert | None:
        if not alert_id.isdigit():
            return None
        rows = self._rows("SELECT data FROM alerts WHERE id = ? AND visitor = ?", (int(alert_id), self.visitor))
        if not rows:
            return None
        alert = Alert.model_validate_json(rows[0]["data"])
        if alert.acknowledged_by is None:
            alert = alert.model_copy(update={"acknowledged_by": user, "acknowledged_at": now()})
            self._exec("UPDATE alerts SET acknowledged = 1, data = ? WHERE id = ?", (alert.model_dump_json(), int(alert_id)))
        return alert

    # ---- public demo: usage, reset, clean-up
    def usage_today(self) -> dict:
        """Model-backed runs by this visitor today, and what every visitor together has spent."""
        day = now()[:10]
        mine = self._rows("SELECT runs FROM demo_usage WHERE day = ? AND visitor = ?", (day, self.visitor))
        total = self._rows("SELECT SUM(cost_usd) AS spent FROM demo_usage WHERE day = ?", (day,))
        return {"runs": mine[0]["runs"] if mine else 0, "spent_usd": float(total[0]["spent"] or 0)}

    def record_usage(self, runs: int, cost_usd: float | None) -> None:
        self._exec("INSERT INTO demo_usage (day, visitor, runs, cost_usd) VALUES (?, ?, ?, ?) "
                   "ON CONFLICT (day, visitor) DO UPDATE SET runs = demo_usage.runs + excluded.runs, "
                   "cost_usd = demo_usage.cost_usd + excluded.cost_usd",
                   (now()[:10], self.visitor, runs, float(cost_usd or 0)))

    def reset_visitor(self) -> None:
        """Clear what this visitor produced. Usage is kept, so a reset does not refill the allowance."""
        if not self.visitor:
            raise ValueError("reset is only available to a visitor-scoped store")
        with self._db.transaction():
            for table in (*SCOPED, "profile_overrides"):
                self._exec(f"DELETE FROM {table} WHERE visitor = ?", (self.visitor,))

    def prune_visitors(self, older_than_days: int = 7) -> None:
        """Drop visitor data past its shelf life, so a public demo does not grow without bound."""
        cutoff = (datetime.now(UTC) - timedelta(days=older_than_days)).isoformat(timespec="seconds")
        with self._db.transaction():
            for table in SCOPED:
                self._exec(f"DELETE FROM {table} WHERE visitor <> '' AND created_at < ?", (cutoff,))
            self._exec("DELETE FROM profile_overrides WHERE updated_at < ?", (cutoff,))
            self._exec("DELETE FROM demo_usage WHERE day < ?", (cutoff[:10],))
