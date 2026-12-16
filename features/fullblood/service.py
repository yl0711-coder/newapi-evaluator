"""Registry-bound plans consumed by the existing single-owner stability scheduler."""
from __future__ import annotations

import asyncio
from collections import defaultdict
import time

from features.daily_checks.domain import display
from features.integrity.execution import resolve_registry_target, ResolvedTarget
from features.model_coverage.catalog import Catalog, model_name
from features.stability.app.scheduler import probe_semaphore
from shared.registry import Conflict, RegistryError, get_registry

from . import domain, transport, feishu
from .ledger import Ledger
from .bitable import Publisher
from .rechecks import Rechecks
from .storage import Store


class NotSent(RuntimeError):
    pass


class FullBlood:
    def __init__(self, registry, *, clock=time.time, sender=transport.send):
        self.registry = registry
        self.catalog = Catalog(registry)
        self.store = Store(registry.directory)
        self.clock, self.sender = clock, sender
        self.worker = self.writer = None
        config = feishu.Config.load()
        self.ledger = Ledger(self.store, clock, config.table_destination, self.catalog)
        self.publisher = Publisher(self.ledger, feishu.Client(config))
        self.rechecks = Rechecks(self.store, self.ledger, registry, clock, sender)
        self.last_error = ""
        self.last_tick = self.pruned = None
        self.started = False

    def _resolve(self, channel_id, model, conn):
        model = model_name(model)
        binding = conn.execute("""SELECT COALESCE(b.protocol,c.protocol) FROM model_catalog c
            LEFT JOIN channel_model_bindings b ON b.model_id=c.id AND b.channel_id=? WHERE c.model=?""",
                               (channel_id, model)).fetchone()
        if model in domain.DEFAULT_MODELS and not binding:
            # The two original fixed IDs work even on an older catalog. Never seed or edit it here.
            channel = self.registry.resolve(channel_id)
            if channel["api_key"] in model:
                raise RegistryError("模型标识无效")
            return ResolvedTarget({**channel, "model": model, "protocol": "responses"}, {
                "registry_channel_id": channel_id, "connection_fingerprint": self.registry.connection_fingerprint(channel),
                "model": model, "canonical_model": model, "protocol": "responses", "mapping_revision": "fixed"})
        if not binding:
            raise RegistryError("请选择已登记的模型")
        return resolve_registry_target(self.registry, channel_id, model, binding[0], conn=conn)

    def _binding(self, channel_id, model, conn, *, frozen=None):
        target = self._resolve(channel_id, model, conn)
        channel = target.channel
        name = display(channel["name"], [channel["api_key"]]) or f"渠道 #{channel_id}"
        def identity_for(contract):
            return domain.fingerprint([target.snapshot, channel["status"], contract])
        contract = domain.contract()
        identity = identity_for(contract)
        if frozen is not None and identity != frozen:
            contract = domain.contract(previous=True)
            identity = identity_for(contract)
            if identity != frozen:
                raise RegistryError("原连接或模型条件已变化")
        return {"channel_id": channel_id, "model": model, "wire_model": channel["model"],
                "name": name, "identity": identity, "protocol": channel["protocol"],
                "drawing_max_output_tokens": contract["max_output_tokens"],
                "target_key": domain.fingerprint([target.snapshot["connection_fingerprint"], channel["model"]])}, channel

    def metadata(self):
        channels = []
        for row in self.registry.list():
            if not row["enabled"] or not row["has_key"]:
                continue
            try:
                channel = self.registry.resolve(row["id"])
            except (KeyError, RegistryError):
                continue
            channels.append({"id": row["id"], "name": display(row["name"], [channel["api_key"]]),
                             "status": row["status"]})
        models = [m["model"] for m in self.catalog.models()]
        return {"channels": channels, "models": list(dict.fromkeys([*domain.DEFAULT_MODELS, *models])),
                "contract": domain.contract()}

    def configure(self, channel_ids, models, *, preview=None, confirm_live=False):
        if not channel_ids or not models or len(set(channel_ids)) != len(channel_ids) or len(set(models)) != len(models):
            raise RegistryError("请选择不重复的渠道和模型")
        if any(model_name(m) != m for m in models):
            raise RegistryError("模型标识无效")
        if len(channel_ids) * len(models) > 100:
            raise RegistryError("单次最多选择 100 个渠道与模型组合")
        with self.registry.connect() as conn:
            conn.execute("BEGIN IMMEDIATE" if preview is not None else "BEGIN")
            existing = {(t["channel_id"], t["model"]): t for t in self.store.targets()}
            # Resolve active peers under the same Registry lock as the preview/confirmation.
            # Keep the original alias check across protocols as well as the actual wire address.
            aliases = defaultdict(set)
            for owner, active in existing.items():
                if not active["enabled"]:
                    continue
                aliases[active["target_key"]].add(owner)
                try:
                    _, channel = self._current(active, conn)
                except (KeyError, RegistryError):
                    continue  # Its frozen identity cannot receive a permit.
                aliases[transport.wire_key(self.registry, channel)].add(owner)
            plans = []
            for channel_id in channel_ids:
                for model in models:
                    plan, channel = self._binding(channel_id, model, conn)
                    old = existing.get((channel_id, model))
                    plan.update(revision=old["revision"] if old else 0,
                                action="add" if not old else "rebind" if old["identity"] != plan["identity"]
                                else "keep" if old["enabled"] else "resume")
                    owner = (channel_id, model)
                    for alias in {plan["target_key"], transport.wire_key(self.registry, channel)}:
                        if aliases[alias] - {owner}:
                            raise Conflict("同一连接的实际请求模型重复，请检查渠道及模型映射")
                        aliases[alias].add(owner)
                    plans.append(plan)
            enabled = sum(bool(t["enabled"]) for t in existing.values())
            added = sum(not existing.get((p["channel_id"], p["model"]), {}).get("enabled") for p in plans)
            digest = domain.fingerprint([plans, enabled, added])
            now = self.clock()
            if preview is not None:
                if not confirm_live:
                    raise RegistryError("请确认启用自动请求及可能产生的费用")
                if digest != preview:
                    raise Conflict("预览已失效，请重新核对目标")
                self.store.enable(plans, now)
            base = len(plans) * len(domain.QUESTIONS)
            return {"fingerprint": digest, "next_due": domain.next_slot(now), "first_requests": base,
                    "output_limit_per_target_per_day": domain.contract()["output_limit_per_day"],
                    "candy_max_output_tokens": domain.CANDY_OUTPUT,
                    "drawing_timeout_seconds": domain.DRAWING_TIMEOUT, "timeout_seconds": domain.TIMEOUT,
                    "max_requests": base, "additional_per_day": added * len(domain.QUESTIONS) * 48,
                    "total_per_day": (enabled + added) * len(domain.QUESTIONS) * 48,
                    "targets": [{k: v for k, v in p.items() if k not in ("identity", "target_key")}
                                for p in plans]}

    def _current(self, target, conn):
        if not target["identity"]:
            raise RegistryError("缺少原请求合同")
        return self._binding(target["channel_id"], target["model"], conn, frozen=target["identity"])

    def _permit(self, row):
        # Use the same lock order as configuration. Pause/rebind invalidates all older permits.
        with self.registry.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            _, channel = self._current(row["target"], conn)
            if not self.store.permit(row["sample_id"], self.clock(), transport.wire_key(self.registry, channel)):
                raise NotSent()

    async def _question(self, row):
        sample = row["sample_id"]
        deadline = row["slot"] + domain.WINDOW
        permitted = False

        def before_send():
            nonlocal permitted
            self._permit(row)
            permitted = True

        async with probe_semaphore():
            started = time.monotonic()
            try:
                if self.clock() >= deadline:
                    raise NotSent()
                with self.registry.connect() as conn:
                    binding, channel = self._current(row["target"], conn)
                question = row["question"]
                if question["difficulty"] == "drawing":
                    question = dict(question, max_tokens=binding["drawing_max_output_tokens"])
                timeout = min(domain.timeout_seconds(question), deadline - self.clock())
                state, answer = await asyncio.wait_for(
                    self.sender(channel, question, before_send), timeout)
            except NotSent:
                reason = "deadline" if self.clock() >= deadline else "paused"
                return self.store.save(sample, "skipped", reason, self.clock())
            except (KeyError, RegistryError):
                return self.store.save(sample, "skipped", "target_changed", self.clock())
            except asyncio.TimeoutError:
                state, answer = "timeout", ""
            elapsed = round((time.monotonic() - started) * 1000)
            outcome, note = domain.outcome(row["question"]["id"], state, answer, permitted)
            self.store.save(sample, outcome, note, self.clock(), elapsed, answer)

    async def _channel(self, rows):
        for row in rows:
            await self._question(row)

    async def _run(self, rows):
        grouped = defaultdict(list)
        for row in rows:
            grouped[row["target"]["channel_id"]].append(row)
        tasks = [asyncio.create_task(self._channel(batch)) for batch in grouped.values()]
        slot = rows[0]["slot"]
        try:
            remaining = max(0, slot + domain.WINDOW - self.clock())
            results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), remaining)
            if any(isinstance(result, BaseException) for result in results):
                self.last_error = "execution_failed"
        except asyncio.TimeoutError:
            self.last_error = "deadline"
        except asyncio.CancelledError:
            self.last_error = "interrupted"
            raise
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.store.interrupt(slot, self.clock(), self.last_error or "interrupted")

    async def tick(self, now):
        try:
            await self._tick(now)
        except Exception:
            self.last_error = "scheduler_failed"
            raise

    async def _tick(self, now):
        if not self.started:
            self.store.recover(now)
            self.rechecks.recover()
            self.publisher.recover()
            self.started = True
        self.last_tick = now
        followup_error = self.rechecks.tick(now)
        if followup_error:
            self.last_error = followup_error
        elif self.last_error in {"recheck_failed", "notice_failed"}:
            self.last_error = ""
        from features.admission import api as admission
        manager = admission.app.state.admission_manager
        if manager and manager.registry is self.registry:
            self.ledger.refresh(manager.store)
        if self.writer and self.writer.done():
            if not self.writer.cancelled() and self.writer.exception():
                self.last_error = "ledger_failed"
            self.writer = None
        if not self.writer and self.ledger.destination():
            self.writer = asyncio.create_task(self.publisher.drain(), name="fullblood-ledger")
        if self.pruned is None or now - self.pruned >= 1800:
            self.rechecks.prune(now)
            self.store.prune(now)
            self.pruned = now
        if self.worker:
            if not self.worker.done():
                return
            if not self.worker.cancelled() and self.worker.exception():
                self.last_error = "execution_failed"
            self.worker = None
        rows = self.store.claim(now)
        if rows:
            self.last_error = followup_error
            self.worker = asyncio.create_task(self._run(rows), name="fullblood-round")

    async def stop(self):
        if self.writer:
            self.writer.cancel()
            await asyncio.gather(self.writer, return_exceptions=True)
            self.writer = None
        await self.rechecks.stop()
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        self.worker = None
        self.started = False
        self.last_tick = None

    def status(self):
        return {"active": bool(self.worker and not self.worker.done()), "last_tick": self.last_tick,
                "last_error": self.last_error, "started": self.started}

    def history(self, date=None):
        now = self.clock()
        start, end = domain.period(now, date)
        return {"now": now, "start": start, "end": end, "scheduler": self.status(),
                "targets": self.store.history(start, end)}


_service = None


def get_service():
    global _service
    registry = get_registry()
    if _service is None or _service.registry is not registry:
        _service = FullBlood(registry)
    return _service
