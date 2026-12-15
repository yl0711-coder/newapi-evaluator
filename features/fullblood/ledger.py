"""Local source of truth for extension-created groups, test attempts and manual registration."""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit
from uuid import uuid4

from features.model_coverage.catalog import model_name
from shared.channel_protocol import SECRET_PATTERN
from shared.registry import RegistryError, Conflict

from . import domain

TERMINAL = ("succeeded", "failed", "cancelled", "rejected")
SCHEMA = """
CREATE TABLE IF NOT EXISTS inventory(
    uid TEXT PRIMARY KEY, collection TEXT NOT NULL, source TEXT NOT NULL, grouping TEXT NOT NULL,
    label TEXT NOT NULL, grp TEXT NOT NULL, provider TEXT NOT NULL, multiplier REAL NOT NULL,
    created REAL NOT NULL, channel_id INTEGER, synced REAL, UNIQUE(collection, grouping)
);
CREATE INDEX IF NOT EXISTS inventory_by_grouping ON inventory(grouping,provider,grp);
CREATE TABLE IF NOT EXISTS progress(
    id INTEGER PRIMARY KEY, grouping TEXT NOT NULL, model TEXT NOT NULL,
    stock TEXT NOT NULL REFERENCES inventory(uid), UNIQUE(grouping,model)
);
CREATE TABLE IF NOT EXISTS attempts(
    id INTEGER PRIMARY KEY, batch TEXT NOT NULL, ordinal INTEGER NOT NULL,
    pair INTEGER NOT NULL REFERENCES progress(id), stock TEXT NOT NULL REFERENCES inventory(uid),
    connection TEXT NOT NULL, protocol TEXT NOT NULL, rounds INTEGER NOT NULL, drawings INTEGER NOT NULL,
    created REAL NOT NULL, task_id INTEGER UNIQUE, state TEXT NOT NULL DEFAULT 'not_submitted',
    report_id INTEGER, ok INTEGER, planned INTEGER, finished REAL,
    recheck_id INTEGER, due REAL, recheck TEXT NOT NULL DEFAULT '', first TEXT, second TEXT,
    trace_state TEXT, trace_model TEXT, trace_valid INTEGER, trace_requests INTEGER,
    review TEXT NOT NULL DEFAULT '', reviewed REAL, reviewer TEXT, UNIQUE(batch,ordinal)
);
CREATE INDEX IF NOT EXISTS attempt_by_pair ON attempts(pair,stock,id);
CREATE INDEX IF NOT EXISTS active_attempts ON attempts(batch) WHERE finished IS NULL;
CREATE TABLE IF NOT EXISTS publications(
    kind TEXT NOT NULL, item INTEGER NOT NULL, destination TEXT NOT NULL,
    external_id TEXT NOT NULL UNIQUE, revision INTEGER NOT NULL, sent INTEGER NOT NULL DEFAULT 0, record_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending', due REAL NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(kind,item)
);
"""
_PUBLIC = """i.label AS channel,i.grp AS group_name,i.provider,i.multiplier,i.created AS created_at,
    i.channel_id,i.synced,p.model,a.id AS attempt_id,a.protocol,a.rounds,a.drawings,a.created AS tested_at,
    a.task_id,COALESCE(a.state,'untested') AS state,a.report_id,a.ok,a.planned,a.finished,
    a.recheck_id,a.due,a.recheck,a.first,a.second,a.review,a.reviewed,a.reviewer,
    a.trace_state,a.trace_model,a.trace_valid,a.trace_requests"""
SUMMARY = f"""SELECT p.id AS row_id,{_PUBLIC} FROM progress p JOIN inventory i ON i.uid=p.stock AND i.grouping=p.grouping
    LEFT JOIN attempts a ON a.id=(SELECT MAX(id) FROM attempts WHERE pair=p.id AND stock=i.uid)"""
DETAIL = f"""SELECT a.id AS row_id,{_PUBLIC} FROM attempts a JOIN inventory i ON i.uid=a.stock
    JOIN progress p ON p.id=a.pair"""


def _origin(value):
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise RegistryError("请使用无凭据的 HTTPS 来源")
    if parsed.query or parsed.fragment or "\\" in value:
        raise RegistryError("来源格式不正确")
    return domain.fingerprint([parsed.hostname.casefold(), parsed.port or 443])


def _label(value, limit):
    if (len(value) > limit or SECRET_PATTERN.search(value)
            or not re.fullmatch(r"[\w .()+·\-:/（）《》【】、，。＋—\u4e00-\u9fff]*", value) or "://" in value
            or value.casefold().startswith(("sk-", "bearer ", "token ", "cli_"))):
        raise RegistryError("只能登记不含凭据和链接的渠道别名、模型与分组")
    return value.strip()


class Ledger:
    def __init__(self, store, clock, destination, catalog):
        self.store, self.clock, self.destination = store, clock, destination
        self.catalog = catalog
        with store.connect() as db:
            db.executescript(SCHEMA)
            fields = {r[1] for r in db.execute("PRAGMA table_info(attempts)")}
            for field, kind in (("trace_state", "TEXT"), ("trace_model", "TEXT"),
                                ("trace_valid", "INTEGER"), ("trace_requests", "INTEGER")):
                if field not in fields:
                    db.execute(f"ALTER TABLE attempts ADD COLUMN {field} {kind}")

    def _publish(self, db, kind, item):
        if kind == "summary" and not db.execute("""SELECT 1 FROM progress p JOIN inventory i
                ON i.uid=p.stock AND i.grouping=p.grouping WHERE p.id=?""", (item,)).fetchone():
            return  # Superseded by an explicit registration for a different destination.
        db.execute("""INSERT INTO publications(kind,item,destination,external_id,revision) VALUES(?,?,?,?,1)
                      ON CONFLICT(kind,item) DO UPDATE SET revision=revision+1,
                      status=CASE WHEN status='sending' THEN status ELSE 'pending' END,due=0""",
                   (kind, item, self.destination(), str(uuid4())))

    def _replace_stock(self, db, grouping, uid):
        # Keep the remote identity on the same table. When the destination changes,
        # start an untested summary without copying old model names or record IDs.
        # Retain the original pair rows for detail/history joins. A late publisher
        # acknowledgement can only reference the obsolete summary's item ID.
        previous = db.execute("""SELECT p.id FROM progress p JOIN publications o
            ON o.kind='summary' AND o.item=p.id WHERE p.grouping=? AND o.destination!=?""",
                              (grouping, self.destination())).fetchall()
        for (item,) in previous:
            db.execute("UPDATE progress SET grouping=? WHERE id=?", ("retired:" + str(item), item))
            db.execute("DELETE FROM publications WHERE kind='summary' AND item=?", (item,))
        db.execute("UPDATE progress SET stock=? WHERE grouping=?", (uid, grouping))
        if not db.execute("SELECT 1 FROM progress WHERE grouping=?", (grouping,)).fetchone():
            db.execute("INSERT INTO progress(grouping,model,stock) VALUES(?,'',?)", (grouping, uid))
        for row in db.execute("SELECT id FROM progress WHERE grouping=?", (grouping,)):
            self._publish(db, "summary", row[0])

    def _change(self, db, attempt_id):
        self._publish(db, "detail", attempt_id)
        pair = db.execute("""SELECT p.id FROM progress p JOIN attempts a ON p.id=a.pair
            WHERE a.id=? AND a.stock=p.stock AND NOT EXISTS
            (SELECT 1 FROM attempts WHERE pair=p.id AND stock=p.stock AND id>a.id)""", (attempt_id,)).fetchone()
        if pair:
            self._publish(db, "summary", pair[0])

    def register(self, collection, origin, label, groups):
        source = _origin(origin)
        label = _label(label, 64) or "渠道 " + source[:8]
        # Registration may publish even for an untested group. Check every group first.
        self.catalog.reject_credentials(label, collection, origin,
            *(g.get(field, "") for g in groups for field in ("uid", "group", "provider")))
        now = self.clock()
        with self.store.connect(True) as db:
            known = {r["uid"] for r in db.execute("SELECT uid FROM inventory WHERE collection=?", (collection,))}
            ids = {g["uid"] for g in groups}
            if len(ids) != len(groups) or known and ids != known:
                raise Conflict("登记批次不一致")
            seen = set()
            for group in groups:
                grp, provider = _label(group["group"], 80), _label(group.get("provider", ""), 80)
                # Upstream groups are case sensitive. Only reuse a legacy folded ID
                # when its stored labels also describe this exact group.
                legacy = domain.fingerprint([source, provider.casefold(), grp.casefold()])
                previous = db.execute("SELECT 1 FROM inventory WHERE grouping=? AND provider=? AND grp=? LIMIT 1",
                                      (legacy, provider, grp)).fetchone()
                grouping = legacy if previous else domain.fingerprint(["group-v2", source, provider, grp])
                uid = group["uid"]
                if not grp or grouping in seen:
                    raise RegistryError("分组为空或重复")
                seen.add(grouping)
                fields = (uid, collection, source, grouping, label, grp, provider, group["multiplier"])
                old = db.execute("SELECT * FROM inventory WHERE uid=?", (uid,)).fetchone()
                if old:
                    if tuple(old)[:len(fields)] != fields:
                        raise Conflict("登记编号不匹配")
                    continue
                db.execute("""INSERT INTO inventory(uid,collection,source,grouping,label,grp,provider,multiplier,created)
                              VALUES(?,?,?,?,?,?,?,?,?)""", (*fields, now))
                self._replace_stock(db, grouping, uid)
        return {"registered": len(groups), "configured": bool(self.destination())}

    def prepare(self, body, batch, connections, reserve):
        """Bind this model to every new group, even if only one was selected for testing."""
        source = _origin(body.base_url)
        model = model_name(body.model)
        # Do this before touching progress, reserving the batch or queuing a publication.
        self.catalog.reject_credentials(model, body.base_url, *(c.name for c in body.candidates))
        with self.store.connect(True) as db:
            groups = {r["uid"]: dict(r) for r in db.execute("SELECT * FROM inventory WHERE collection=?",
                                                            (body.collection,))}
            chosen = [c.stock_id for c in body.candidates]
            if not groups or len(set(chosen)) != len(chosen) or not set(chosen) <= groups.keys():
                raise RegistryError("请核对本次新建分组")
            if any(g["source"] != source for g in groups.values()):
                raise Conflict("来源渠道不同")
            if db.execute("SELECT 1 FROM attempts WHERE batch=?", (batch,)).fetchone():
                # Only replay a tracked attempt when its original digest is still present.
                return reserve(require_existing=True)
            for uid, group in groups.items():
                grouping = group["grouping"]
                if db.execute("SELECT 1 FROM progress WHERE grouping=? AND stock!=?", (grouping, uid)).fetchone():
                    raise Conflict("已有更新的登记，请核对批次")
                db.execute("UPDATE progress SET model=? WHERE grouping=? AND model=''", (model, grouping))
                db.execute("INSERT OR IGNORE INTO progress(grouping,model,stock) VALUES(?,?,?)",
                           (grouping, model, uid))
                pair = db.execute("SELECT id FROM progress WHERE grouping=? AND model=?", (grouping, model)).fetchone()[0]
                if uid in chosen:
                    index = chosen.index(uid)
                    candidate = body.candidates[index]
                    if candidate.name != f"Eval-Test-{group['grp']}-{format(group['multiplier'], '.15g')}x":
                        # JS and Python can print small/long decimals differently. Verify numerically.
                        prefix = f"Eval-Test-{group['grp']}-"
                        if not (candidate.name.startswith(prefix) and candidate.name.endswith("x")
                                and re.fullmatch(r"[0-9.eE+-]+", candidate.name[len(prefix):-1])
                                and float(candidate.name[len(prefix):-1]) == group["multiplier"]):
                            raise RegistryError("分组名称或倍率已变化")
                    cursor = db.execute("""INSERT INTO attempts(batch,ordinal,pair,stock,connection,protocol,rounds,
                        drawings,created) VALUES(?,?,?,?,?,?,?,?,?)""",
                        (batch, -index-1, pair, uid, connections[index], body.protocol, body.rounds,
                         int(body.drawing_probe), self.clock()))
                    self._publish(db, "detail", cursor.lastrowid)
                self._publish(db, "summary", pair)
            # Validate the whole set before reserving an immutable admission batch. A rejected
            # registration leaves neither phantom attempts nor a poisoned idempotency key.
            return reserve()

    def refresh(self, admission_store, batch=None):
        with self.store.connect() as db:
            batches = [batch] if batch else [r[0] for r in db.execute(
                "SELECT DISTINCT batch FROM attempts WHERE finished IS NULL")]
        for batch_id in batches:
            try:
                items = admission_store.batch(batch_id)["items"]
            except KeyError:
                continue
            with self.store.connect(True) as db:
                for item in items:
                    row = db.execute("SELECT * FROM attempts WHERE batch=? AND ordinal=? AND finished IS NULL",
                                     (batch_id, item["channel_id"])).fetchone()
                    if not row or row["state"] == item["state"] and row["task_id"] == item["task_id"]:
                        continue
                    metrics = item.get("metrics") or {}
                    db.execute("""UPDATE attempts SET task_id=?,state=?,report_id=?,ok=?,planned=?,finished=?
                                  WHERE id=?""", (item["task_id"], item["state"], item.get("report_id"),
                                  metrics.get("ok"), metrics.get("planned"),
                                  self.clock() if item["state"] in TERMINAL else None, row["id"]))
                    self._change(db, row["id"])

    def update_recheck(self, db, task_id, *, recheck_id, due, state, results, trace, review, reviewed, reviewer):
        row = db.execute("SELECT id FROM attempts WHERE task_id=?", (task_id,)).fetchone()
        if row:
            summary = json.loads(trace) if trace else {}
            db.execute("""UPDATE attempts SET recheck_id=?,due=?,recheck=?,first=?,second=?,review=?,
                reviewed=?,reviewer=?,trace_state=?,trace_model=?,trace_valid=?,trace_requests=? WHERE id=?""",
                (recheck_id, due, state, *[item["state"] for item in results], review, reviewed, reviewer,
                 summary.get("state"), summary.get("predicted"), summary.get("valid"), summary.get("requests"), row[0]))
            self._change(db, row[0])

    def synced(self, registry, uid, channel_id):
        channel = registry.resolve(channel_id, require_online=True)
        connection = registry.connection_fingerprint(channel)
        with self.store.connect(True) as db:
            row = db.execute("SELECT * FROM inventory WHERE uid=?", (uid,)).fetchone()
            if not row or row["source"] != _origin(channel["base_url"]) or row["grp"].casefold() != channel["scope"]:
                raise Conflict("渠道来源或分组不匹配")
            if row["multiplier"] != channel["multiplier"] or db.execute(
                    "SELECT 1 FROM attempts WHERE stock=? AND connection!=?", (uid, connection)).fetchone():
                raise Conflict("渠道倍率或连接与测试时不一致")
            if row["channel_id"] is not None and row["channel_id"] != channel_id:
                raise Conflict("登记已关联其他渠道")
            if row["channel_id"] is None:
                db.execute("UPDATE inventory SET channel_id=?,synced=? WHERE uid=?", (channel_id, self.clock(), uid))
                for kind, table in (("summary", "progress"), ("detail", "attempts")):
                    for item in db.execute(f"SELECT id FROM {table} WHERE stock=?", (uid,)):
                        self._publish(db, kind, item[0])
        return {"channel_id": channel_id}

    def rows(self, kind="summary", before=2**63-1, limit=100, q="", scope=""):
        scope_filter = {"": "1", "untested": "state='untested'", "tested": "attempt_id IS NOT NULL",
                        "pending": "review='pending'", "approved": "review='pass' AND channel_id IS NULL",
                        "synced": "channel_id IS NOT NULL"}[scope]
        with self.store.connect() as db:
            query = SUMMARY if kind == "summary" else DETAIL
            rows = db.execute(f"""SELECT *,EXISTS(SELECT 1 FROM rechecks WHERE id=recheck_id AND created>=?)
                    AS recheck_available FROM ({query}) WHERE row_id<? AND {scope_filter}
                    AND instr(lower(channel || ' ' || group_name || ' ' || model),lower(?))
                    ORDER BY row_id DESC LIMIT ?""", (self.clock()-domain.RETENTION, before, q, limit))
            return [dict(row) for row in rows]

    def status(self):
        with self.store.connect() as db:
            counts = {r[0]: r[1] for r in db.execute("""SELECT CASE WHEN destination='' OR destination!=?
                     THEN 'unbound' ELSE status END AS display_state,count(*) FROM publications GROUP BY display_state""",
                     (self.destination(),))}
        return {"configured": bool(self.destination()), "counts": counts}
