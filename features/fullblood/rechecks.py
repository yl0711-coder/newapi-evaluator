"""One voluntary follow-up per admission. No credentials in persistent storage."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hmac
import json
import time

from features.daily_checks.domain import display
from features.model_coverage.catalog import model_name
from features.stability.app.scheduler import probe_semaphore
from shared.registry import RegistryError, Conflict, normalize

from . import domain, feishu, modeltrace, trace_runner, transport

SCHEMA = """
CREATE TABLE IF NOT EXISTS rechecks(
 id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER NOT NULL, run TEXT NOT NULL UNIQUE,
 target TEXT NOT NULL, name TEXT NOT NULL, base_url TEXT NOT NULL, model TEXT NOT NULL,
 protocol TEXT NOT NULL, connection TEXT NOT NULL, registry_id INTEGER,
 created REAL NOT NULL, due REAL NOT NULL, contract TEXT NOT NULL,
 state TEXT NOT NULL, results TEXT NOT NULL, finished REAL,
 destination TEXT NOT NULL, delivery TEXT NOT NULL, notice TEXT NOT NULL DEFAULT 'waiting',
 message TEXT, review TEXT NOT NULL DEFAULT '', reviewed REAL, reviewer TEXT, event TEXT UNIQUE,
 trace TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS pending_target ON rechecks(target)
 WHERE state IN ('scheduled','waiting_credentials','running');
CREATE INDEX IF NOT EXISTS by_due ON rechecks(state,due);
"""
PUBLIC = "id,task_id,name,model,protocol,registry_id,created,due,state,finished,delivery,notice,review,reviewed,reviewer"
ACTIVE = ("scheduled", "waiting_credentials", "running")


def _window(row):
    return domain.RECHECK_WINDOW if row["trace"] else domain.LEGACY_RECHECK_WINDOW


def _contract(model, protocol, *, previous=False):
    return domain.fingerprint([domain.contract(previous=previous), modeltrace.profile(model, protocol)])


def _drawing_limit(row):
    if not row["trace"]:
        if row["contract"] == domain.fingerprint(domain.contract(legacy=True)):
            return domain.V2_DRAWING_OUTPUT
    else:
        if row["contract"] == _contract(row["model"], row["protocol"]):
            return domain.DRAWING_OUTPUT
        if row["contract"] == _contract(row["model"], row["protocol"], previous=True):
            return domain.V2_DRAWING_OUTPUT
    raise Conflict("请求合同已变化")


@asynccontextmanager
async def _capacity(seconds):
    gate = probe_semaphore()
    await asyncio.wait_for(gate.acquire(), max(0, seconds))
    try:
        yield
    finally:
        gate.release()


def _public(row, *, detail=False):
    data = {key: row[key] for key in PUBLIC.split(",")}
    data["window_seconds"] = _window(row)
    data["trace"] = json.loads(row["trace"]) if row["trace"] else None
    data["results"] = json.loads(row["results"])
    if not detail:
        data["results"] = [{k: v for k, v in r.items() if k not in {"prompt", "answer"}} for r in data["results"]]
    return data


class Rechecks:
    def __init__(self, store, ledger, registry, clock, sender, *, config=feishu.current, notifier=None):
        self.store, self.ledger, self.registry = store, ledger, registry
        self.clock, self.sender, self.config, self.notifier = clock, sender, config, notifier
        self.secrets, self.workers = {}, {}
        self.delivery_worker = None
        with store.connect() as db:
            db.executescript(SCHEMA)
            if "trace" not in {r[1] for r in db.execute("PRAGMA table_info(rechecks)")}:
                db.execute("ALTER TABLE rechecks ADD COLUMN trace TEXT NOT NULL DEFAULT ''")

    def _hold(self, key, secret, deadline):
        self._release(key)
        timer = asyncio.get_running_loop().call_later(max(0, deadline - self.clock()), self._release, key)
        self.secrets[key] = secret, timer

    def _release(self, key):
        if item := self.secrets.pop(key, None):
            item[1].cancel()

    def _get(self, db, key):
        row = db.execute("SELECT * FROM rechecks WHERE id=? AND created>=?",
                         (key, self.clock()-domain.RETENTION)).fetchone()
        if not row:
            raise KeyError()
        return row

    def get(self, key):
        with self.store.connect() as db:
            return _public(self._get(db, key), detail=True)

    def recent(self, before):
        with self.store.connect() as db:
            return [_public(row) for row in db.execute(
                "SELECT * FROM rechecks WHERE created>=? AND id<? ORDER BY id DESC LIMIT 100",
                (self.clock()-domain.RETENTION, before))]

    def _publish(self, db, key):
        row = db.execute("SELECT * FROM rechecks WHERE id=?", (key,)).fetchone()
        self.ledger.update_recheck(db, row["task_id"], recheck_id=key, due=row["due"], state=row["state"],
                                   results=json.loads(row["results"]), trace=row["trace"], review=row["review"],
                                   reviewed=row["reviewed"], reviewer=row["reviewer"])

    def _source(self, manager, task_id):
        job = manager.store.get(task_id)
        cfg = job["configuration"]
        if (job["state"] != "succeeded" or not job["report"] or not cfg.get("candidate_identity")
                or not job["finished_at"] or job["finished_at"] < self.clock() - domain.RETENTION):
            raise Conflict("请选择七日内已完成且仍有报告的候选端")
        target = cfg["candidate"]
        model_name(target["model"])
        return cfg, target

    def _public_channel(self, cfg, target):
        candidates = [target["channel_id"]] if target.get("channel_id") else [
            r["id"] for r in self.registry.list() if r["base_url"] == target["base_url"] and r["enabled"]]
        for key in candidates:
            try:
                channel = self.registry.resolve(key)
                if hmac.compare_digest(self.registry.connection_fingerprint(channel), cfg["candidate_identity"]):
                    return key
            except (KeyError, RegistryError):
                continue
        if target.get("channel_id"):
            raise Conflict("原公共渠道已变化")
        return None

    def offer(self, manager, task_id):
        cfg, target = self._source(manager, task_id)
        with self.store.connect() as db:
            old = db.execute("SELECT id FROM rechecks WHERE run=?", (cfg["run_id"],)).fetchone()
        registry_id = self._public_channel(cfg, target)
        mode, destination = self.config().delivery()
        profile = _contract(target["model"], target["protocol"])
        digest = domain.fingerprint([cfg["run_id"], cfg["candidate_identity"], target["model"],
                                     target["protocol"], registry_id, mode, destination, profile])
        return {**modeltrace.offer(target["model"], target["protocol"]), "task_id": task_id, "model": target["model"],
                "drawing_max_output_tokens": domain.DRAWING_OUTPUT,
                "protocol": target["protocol"], "registry_id": registry_id, "delivery": mode or "none",
                "fingerprint": digest, "existing": old[0] if old else None,
                "needs_credentials": not registry_id and not manager.offered_key(task_id)}

    def _validate(self, url, secret, identity):
        clean = normalize({"base_url": url, "api_key": secret})
        if not hmac.compare_digest(self.registry.connection_fingerprint(clean), identity):
            raise Conflict("请补充原候选密钥")
        return clean["api_key"]

    def schedule(self, manager, task_id, *, fingerprint, confirm_live, confirm_local=False, secret=None):
        if not confirm_live:
            raise RegistryError("请确认复测请求上限及费用风险")
        cfg, candidate = self._source(manager, task_id)
        preview = self.offer(manager, task_id)
        if preview["existing"]:
            return self.get(preview["existing"])
        mode, destination = self.config().delivery()
        if preview["fingerprint"] != fingerprint or preview["delivery"] != (mode or "none"):
            raise Conflict("条件已变化，请重新确认")
        if not mode and not confirm_local:
            raise Conflict("飞书未配置，请先配置或明确同意只在工作台查看")
        connection = cfg["candidate_identity"]
        registry_id = preview["registry_id"]
        if registry_id:
            secret = self.registry.resolve(registry_id)["api_key"]
        secret = self._validate(candidate["base_url"], secret or manager.offered_key(task_id) or "", connection)
        wire = transport.wire_key(self.registry, {**candidate, "api_key": secret})
        name = display(candidate["name"], [secret]) or f"候选任务 #{task_id}"
        now = self.clock()
        due = now + domain.INTERVAL
        results = [dict(q, answer="", state="queued", reason="", attempts=0) for q in domain.DRAWINGS]
        trace = modeltrace.initial(modeltrace.profile(candidate["model"], candidate["protocol"]))
        target = domain.fingerprint([connection, candidate["model"]])
        with self.store.connect(True) as db:
            # Test the supplied key against each frozen URL. This also covers old rows and
            # reservations waiting for the original secret after a restart, without persisting it.
            for peer in db.execute("""SELECT target,base_url,model,protocol,connection FROM rechecks
                    WHERE model=? AND state IN ('scheduled','waiting_credentials','running')""",
                                   (candidate["model"],)):
                other = {**peer, "api_key": secret}
                same_key = hmac.compare_digest(self.registry.connection_fingerprint(other), peer["connection"])
                if peer["target"] == target or (same_key and transport.wire_key(self.registry, other) == wire):
                    raise Conflict("同一连接和模型已有待执行的复测")
            key = db.execute("""INSERT INTO rechecks(task_id,run,target,name,base_url,model,protocol,connection,
                registry_id,created,due,contract,state,results,destination,delivery,trace)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'scheduled',?,?,?,?)""",
                (task_id, cfg["run_id"], target, name, candidate["base_url"], candidate["model"],
                 candidate["protocol"], connection, registry_id, now, due, _contract(candidate["model"], candidate["protocol"]),
                 json.dumps(results, ensure_ascii=False), destination, mode or "none", json.dumps(trace))).lastrowid
            self._publish(db, key)
        if not registry_id:
            self._hold(key, secret, due+domain.RECHECK_WINDOW)
        manager.release_offer(task_id)
        return self.get(key)

    def supply(self, key, secret):
        with self.store.connect(True) as db:
            row = self._get(db, key)
            deadline = row["due"] + _window(row)
            if row["state"] != "waiting_credentials" or self.clock() >= deadline or row["registry_id"]:
                raise Conflict("当前复测无需补充凭据或已过期")
            clean = self._validate(row["base_url"], secret, row["connection"])
            db.execute("UPDATE rechecks SET state='scheduled' WHERE id=?", (key,))
            self._publish(db, key)
        self._hold(key, clean, deadline)
        return self.get(key)

    def _finish(self, db, key, state):
        row = db.execute("SELECT * FROM rechecks WHERE id=?", (key,)).fetchone()
        if not row or row["state"] not in ACTIVE:
            return
        trace = json.loads(row["trace"]) if row["trace"] else {}
        state = modeltrace.finish(trace, state)
        results = json.loads(row["results"])
        for item in results:
            if item["state"] == "running":
                item.update(state="unknown", reason="interrupted")
                state = "unknown"
            elif item["state"] == "queued":
                item.update(state="skipped", reason=state)
        notice = "pending" if row["delivery"] != "none" and state != "cancelled" else "disabled"
        review = "pending" if state in {"completed", "unknown", "mismatch"} else ""
        db.execute("UPDATE rechecks SET state=?,finished=?,notice=?,results=?,review=?,trace=? WHERE id=?",
                   (state, self.clock(), notice, json.dumps(results, ensure_ascii=False), review,
                    json.dumps(trace) if trace else "", key))
        self._publish(db, key)
        self._release(key)

    def cancel(self, key):
        with self.store.connect(True) as db:
            row = self._get(db, key)
            if row["state"] not in ACTIVE:
                raise Conflict("复测已经结束")
            self._finish(db, key, "cancelled")
        if key in self.workers:
            self.workers[key].cancel()
        return self.get(key)

    def recover(self):
        with self.store.connect(True) as db:
            db.execute("UPDATE rechecks SET notice='unknown' WHERE notice='sending'")
            for row in db.execute("SELECT * FROM rechecks WHERE finished IS NULL").fetchall():
                key = row["id"]
                if row["state"] == "running":
                    self._finish(db, key, "unknown")
                elif self.clock() >= row["due"] + _window(row):
                    self._finish(db, key, "expired")
                elif not row["registry_id"] and key not in self.secrets:
                    db.execute("UPDATE rechecks SET state='waiting_credentials' WHERE id=?", (key,))
                    self._publish(db, key)

    def review(self, key, verdict, reviewer, *, message=None, event=None, destination=None):
        if verdict not in feishu.VERDICTS:
            raise RegistryError("未知审核结果")
        with self.store.connect(True) as db:
            row = self._get(db, key)
            if message and (row["notice"] != "sent" or row["message"] != message
                            or row["destination"] != destination or row["delivery"] != "app"):
                raise Conflict("卡片不匹配")
            if event and db.execute("SELECT 1 FROM rechecks WHERE event=? AND id!=?", (event, key)).fetchone():
                raise Conflict("事件不匹配")
            if row["review"] == verdict:
                return {"review": verdict}
            if row["review"] != "pending":
                raise Conflict("当前已审核或不可审核")
            if verdict == "pass" and not all(r["state"] in {"generated", "review"} for r in json.loads(row["results"])):
                raise Conflict("两题均需有可核验的画作")
            db.execute("UPDATE rechecks SET review=?,reviewed=?,reviewer=?,event=? WHERE id=?",
                       (verdict, self.clock(), reviewer, event, key))
            self._publish(db, key)
        return {"review": verdict}

    def _channel(self, row):
        _drawing_limit(row)
        if row["registry_id"]:
            channel = self.registry.resolve(row["registry_id"])
            if not hmac.compare_digest(self.registry.connection_fingerprint(channel), row["connection"]):
                raise Conflict("公共连接已变化")
        else:
            channel = {"base_url": row["base_url"], "api_key": self.secrets[row["id"]][0]}
        return {**channel, "model": row["model"], "protocol": row["protocol"]}

    def _permit(self, key, index):
        with self.registry.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            with self.store.connect(True) as db:
                row = self._get(db, key)
                results = json.loads(row["results"])
                trace = json.loads(row["trace"]) if row["trace"] else {}
                if (trace and trace.get("state") not in {"match", "inconclusive", "unsupported"}):
                    raise Conflict("指纹检查尚未放行绘图")
                if (row["state"] != "running" or results[index]["state"] != "queued"
                        or not row["due"] <= self.clock() < row["due"] + _window(row)):
                    raise Conflict("复测已停止或超出时限")
                self._channel(row)
                results[index].update(state="running", attempts=1)
                db.execute("UPDATE rechecks SET results=? WHERE id=?", (json.dumps(results), key))

    async def _execute(self, key):
        state = "completed"
        try:
            with self.store.connect() as db:
                row = self._get(db, key)
            if await trace_runner.run(self, row):
                state = "mismatch"
                return
            for index, question in enumerate(domain.DRAWINGS):
                async with _capacity(row["due"] + _window(row) - self.clock()):
                    with self.store.connect() as db:
                        row = self._get(db, key)
                    remaining = row["due"] + _window(row) - self.clock()
                    if remaining <= 0 or row["state"] != "running":
                        state = "expired"
                        break
                    channel = self._channel(row)
                    question = dict(question, max_tokens=_drawing_limit(row))
                    started = time.monotonic()
                    try:
                        status, answer = await asyncio.wait_for(
                            self.sender(channel, question, lambda: self._permit(key, index)),
                            min(domain.DRAWING_TIMEOUT if row["trace"] else domain.TIMEOUT, remaining))
                    except asyncio.TimeoutError:
                        status, answer = "timeout", ""
                    elapsed = round((time.monotonic() - started)*1000)
                    with self.store.connect(True) as db:
                        current = self._get(db, key)
                        if current["state"] != "running":
                            return
                        results = json.loads(current["results"])
                        item = results[index]
                        outcome, note = domain.outcome(question["id"], status, answer, item["attempts"] == 1)
                        item.update(state=outcome, reason=note, elapsed_ms=elapsed, answer=answer)
                        db.execute("UPDATE rechecks SET results=? WHERE id=?", (json.dumps(results), key))
        except asyncio.TimeoutError:
            state = "expired"
        except (KeyError, RegistryError):
            state = "target_changed"
        except asyncio.CancelledError:
            state = "unknown"
            raise
        except Exception:
            state = "unknown"
        finally:
            self._release(key)
            with self.store.connect(True) as db:
                self._finish(db, key, state)

    async def _notify(self, key):
        with self.store.connect(True) as db:
            try:
                row = self._get(db, key)
            except KeyError:
                return  # Pruning and the seven-day cutoff can race a queued notification.
            if row["notice"] != "pending":
                return
            db.execute("UPDATE rechecks SET notice='sending' WHERE id=?", (key,))
        message, state = "", "unknown"
        try:
            config = self.config()
            if config.delivery() != (row["delivery"], row["destination"]):
                state = "destination_changed"
            else:
                sender = self.notifier or feishu.Client(config).notify
                message = await asyncio.wait_for(sender(_public(row)), 35)
                state = "sent"
        except feishu.Rejected:
            state = "failed"
        except Exception:
            state = "unknown"
        finally:
            with self.store.connect(True) as db:
                db.execute("UPDATE rechecks SET notice=?,message=? WHERE id=? AND notice='sending'",
                           (state, message, key))

    def tick(self, now):
        error = ""
        for key, worker in list(self.workers.items()):
            if worker.done():
                self.workers.pop(key)
                if not worker.cancelled() and worker.exception():
                    error = "recheck_failed"
        if self.delivery_worker and self.delivery_worker.done():
            finished, self.delivery_worker = self.delivery_worker, None
            if not finished.cancelled() and finished.exception():
                error = "notice_failed"
        with self.store.connect(True) as db:
            rows = db.execute("""SELECT * FROM rechecks WHERE finished IS NULL AND due<=?
                              AND state IN ('scheduled','waiting_credentials') ORDER BY due,id""", (now,)).fetchall()
            for row in rows:
                key = row["id"]
                if row["due"] + _window(row) <= now:
                    self._finish(db, key, "expired")
                elif not row["registry_id"] and key not in self.secrets:
                    if row["state"] != "waiting_credentials":
                        db.execute("UPDATE rechecks SET state='waiting_credentials' WHERE id=?", (key,))
                        self._publish(db, key)
                elif len(self.workers) < 8:
                    db.execute("UPDATE rechecks SET state='running' WHERE id=?", (key,))
                    self._publish(db, key)
                    self.workers[key] = asyncio.create_task(self._execute(key), name=f"recheck-{key}")
            if not self.delivery_worker:
                pending = db.execute("""SELECT id FROM rechecks WHERE notice='pending' AND created>=?
                                        ORDER BY id LIMIT 1""", (now-domain.RETENTION,)).fetchone()
                if pending:
                    self.delivery_worker = asyncio.create_task(self._notify(pending[0]), name="recheck-notice")
        return error

    def prune(self, now):
        with self.store.connect(True) as db:
            db.execute("DELETE FROM rechecks WHERE created<? AND finished IS NOT NULL", (now-domain.RETENTION,))

    async def stop(self):
        tasks = list(self.workers.values())
        if self.delivery_worker:
            tasks.append(self.delivery_worker)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.workers.clear()
        self.delivery_worker = None
        for key in list(self.secrets):
            self._release(key)
        self.recover()
