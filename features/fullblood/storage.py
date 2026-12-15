"""SQLite ledger for the workbench scheduler. Only the lock owner may recover or claim."""
from __future__ import annotations

from contextlib import contextmanager, closing
import sqlite3

from shared.registry import Conflict

from . import domain

TARGET_FIELDS = "id,channel_id,name,model,wire_model,protocol,enabled,revision,next_due"
SAMPLE_FIELDS = "id,target_id,slot,question_id,state,reason,attempts,elapsed_ms,finished_at,name,wire_model,protocol"


class Store:
    def __init__(self, directory):
        root = directory / "fullblood"
        root.mkdir(mode=0o700, exist_ok=True)
        root.chmod(0o700)
        self.path = root / "history.db"
        with closing(sqlite3.connect(self.path, timeout=3)) as db:
            self.path.chmod(0o600)
            db.execute("PRAGMA journal_mode=WAL")
        with self.connect(True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS targets (
                    id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL, name TEXT NOT NULL,
                    model TEXT NOT NULL, wire_model TEXT NOT NULL, identity TEXT NOT NULL,
                    enabled INTEGER NOT NULL, revision INTEGER NOT NULL, next_due INTEGER,
                    UNIQUE(channel_id,model)
                );
                CREATE TABLE IF NOT EXISTS samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, target_id INTEGER NOT NULL REFERENCES targets(id),
                    revision INTEGER NOT NULL, slot INTEGER NOT NULL, name TEXT NOT NULL,
                    wire_model TEXT NOT NULL, question_id TEXT NOT NULL, prompt TEXT NOT NULL,
                    state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0,
                    elapsed_ms INTEGER, finished_at REAL, answer TEXT NOT NULL DEFAULT '',
                    UNIQUE(target_id,slot,question_id)
                );
                CREATE INDEX IF NOT EXISTS by_slot ON samples(slot,target_id);
                CREATE INDEX IF NOT EXISTS pending_samples ON samples(state) WHERE finished_at IS NULL;
            """)
            # Older development checkouts used Responses only. No implicit re-authorization.
            for table, column, default in (("targets", "protocol", "responses"),
                                           ("targets", "target_key", ""),
                                           ("samples", "protocol", "responses"),
                                           ("samples", "wire_key", "")):
                if column not in {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT '{default}'")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS enabled_connection_model ON targets(target_key)
                         WHERE enabled=1 AND target_key<>''""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS unique_wire_per_slot
                          ON samples(slot,question_id,wire_key) WHERE wire_key<>''""")

    @contextmanager
    def connect(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    def targets(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM targets ORDER BY channel_id,id")]

    def enable(self, plans, now):
        due = domain.next_slot(now)
        with self.connect(True) as db:
            for plan in plans:
                row = db.execute("SELECT * FROM targets WHERE channel_id=? AND model=?",
                                 (plan["channel_id"], plan["model"])).fetchone()
                if (row["revision"] if row else 0) != plan["revision"]:
                    raise Conflict("配置已变化，请重新预览")
                if row and row["enabled"] and row["identity"] == plan["identity"]:
                    continue
                if db.execute("""SELECT 1 FROM targets WHERE enabled=1 AND target_key=?
                        AND NOT(channel_id=? AND model=?)""",
                        (plan["target_key"], plan["channel_id"], plan["model"])).fetchone():
                    raise Conflict("同一连接的实际模型已在巡检")
                db.execute("""INSERT INTO targets(channel_id,name,model,wire_model,identity,protocol,target_key,enabled,revision,next_due)
                    VALUES(:channel_id,:name,:model,:wire_model,:identity,:protocol,:target_key,1,1,:due)
                    ON CONFLICT(channel_id,model) DO UPDATE SET name=excluded.name,wire_model=excluded.wire_model,
                    identity=excluded.identity,protocol=excluded.protocol,target_key=excluded.target_key,
                    enabled=1,revision=targets.revision+1,next_due=excluded.next_due""",
                           {**plan, "due": due})
        return due

    def pause(self, target_id, revision, now):
        with self.connect(True) as db:
            changed = db.execute("""UPDATE targets SET enabled=0,revision=revision+1
                WHERE id=? AND revision=? AND enabled=1""", (target_id, revision))
            if not changed.rowcount:
                raise Conflict("目标状态已变化，请刷新")
            db.execute("""UPDATE samples SET state='paused',reason='paused',finished_at=?
                WHERE target_id=? AND finished_at IS NULL AND state!='running'""", (now, target_id))

    def recover(self, now):
        # A committed permit may have reached the upstream. Never replay that slot on restart.
        with self.connect(True) as db:
            db.execute("""UPDATE samples SET state=CASE WHEN state='running' THEN 'unknown' ELSE 'skipped' END,
                reason='interrupted',finished_at=? WHERE finished_at IS NULL""", (now,))

    def prune(self, now):
        with self.connect(True) as db:
            db.execute("DELETE FROM samples WHERE slot < ? AND finished_at IS NOT NULL", (now - domain.RETENTION,))

    def claim(self, now):
        """Freeze only the current half hour. A missed window cannot borrow the next one."""
        slot = domain.next_slot(now) - domain.INTERVAL
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM targets WHERE next_due<=? LIMIT 1", (slot,)).fetchone():
                return []
        rows = []
        with self.connect(True) as db:
            targets = db.execute("""SELECT * FROM targets WHERE next_due<=?
                ORDER BY channel_id,id""", (slot,)).fetchall()
            for target in targets:
                db.execute("UPDATE targets SET next_due=? WHERE id=?", (slot + domain.INTERVAL, target["id"]))
                for q in domain.QUESTIONS:
                    state = "queued" if target["enabled"] else "paused"
                    cursor = db.execute("""INSERT INTO samples
                        (target_id,revision,slot,name,wire_model,protocol,question_id,prompt,state,finished_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(target_id,slot,question_id) DO NOTHING""",
                        (target["id"], target["revision"], slot, target["name"], target["wire_model"],
                         target["protocol"], q["id"], q["prompt"], state, None if target["enabled"] else now))
                    if cursor.rowcount and target["enabled"]:
                        rows.append({"sample_id": cursor.lastrowid, "target": dict(target),
                                     "slot": slot, "question": q})
        return rows

    def permit(self, sample_id, now, wire_key):
        if not wire_key:
            raise Conflict("缺少实际发送身份")
        with self.connect(True) as db:
            # Aliases in older plans must not consume a second permit, even after a restart.
            duplicate = db.execute("""SELECT 1 FROM samples x JOIN samples y
                ON x.slot=y.slot AND x.question_id=y.question_id
                WHERE x.id=? AND y.wire_key=? AND y.id!=x.id""", (sample_id, wire_key)).fetchone()
            if duplicate:
                raise Conflict("该时段实际端点已发送")
            changed = db.execute("""UPDATE samples SET state='running',attempts=attempts+1,reason='',wire_key=?
                WHERE id=? AND finished_at IS NULL AND state='queued'
                  AND attempts<? AND slot<=? AND slot+?>?
                  AND EXISTS (SELECT 1 FROM targets WHERE id=samples.target_id AND enabled=1
                              AND revision=samples.revision)""", (wire_key, sample_id, domain.ATTEMPTS, now, domain.WINDOW, now))
            return bool(changed.rowcount)

    def save(self, sample_id, state, reason, now, elapsed_ms=None, answer=""):
        with self.connect(True) as db:
            db.execute("""UPDATE samples SET state=?,reason=?,finished_at=?,elapsed_ms=COALESCE(?,elapsed_ms),
                answer=? WHERE id=? AND finished_at IS NULL""",
                       (state, reason, now, elapsed_ms, answer, sample_id))

    def interrupt(self, slot, now, reason):
        with self.connect(True) as db:
            db.execute("""UPDATE samples SET state=CASE WHEN state='running' THEN 'unknown' ELSE 'skipped' END,
                reason=?,finished_at=? WHERE slot=? AND finished_at IS NULL""", (reason, now, slot))

    def history(self, start, end):
        with self.connect() as db:
            targets = [dict(t, samples=[]) for t in db.execute(
                f"SELECT {TARGET_FIELDS} FROM targets ORDER BY channel_id,id")]
            by_id = {t["id"]: t["samples"] for t in targets}
            rows = db.execute(f"""SELECT {SAMPLE_FIELDS} FROM samples
                WHERE slot BETWEEN ? AND ? ORDER BY slot,id""", (start, end))
            for row in rows:
                by_id[row["target_id"]].append(dict(row))
        return targets

    def detail(self, sample_id, now):
        with self.connect() as db:
            row = db.execute(f"""SELECT {SAMPLE_FIELDS},prompt,answer,
                (SELECT model FROM targets WHERE id=s.target_id) model,
                (SELECT channel_id FROM targets WHERE id=s.target_id) channel_id
                FROM samples s WHERE id=? AND slot>=?""", (sample_id, now - domain.RETENTION)).fetchone()
            if row:
                return dict(row)
            raise KeyError("记录不存在或已过期")
