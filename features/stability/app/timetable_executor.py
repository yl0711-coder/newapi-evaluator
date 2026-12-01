"""Bounded v3 fan-out; each multiplier-group target keeps its own ledger."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime
from dataclasses import replace
from functools import lru_cache
from zoneinfo import ZoneInfo

from shared.registry import get_registry, RegistryError
from features.integrity.execution import execute_requests
from features.integrity import retries
from features.integrity.durable import IntegrityStore, default_pricing
from features.integrity.strategies import get_strategy
from features.integrity.scoring import project_observation
from features.integrity.transport import send_probe, send_probe_with_capacity
from . import timetable, storage, integrity, layered
from .timetable_contract import manifest_id, MAX_CONCURRENT_GROUPS

logger = logging.getLogger(__name__)

# Frozen v2.0.7/v2.0.8 strategies. Matching a release digest is necessary
# but not sufficient: the durable request manifest is checked separately.
_FROZEN = {
    ("modeltrace", "modeltrace", "e41bcee33957746b85ec96aaf718467925bd8a70b683ad3fe4b92554042b8acb"):
        ("fc11d2c1a48fad6da145e388b0a06547f24b92af758bdd4abffe7df0aa37f7b0", "367d263805ad91a98883c88d25b3b979184948eb973baf670997dd772acf8156", "deadb2419f8672cfcbcb161460220432f9eb6d1f8d9709fc55e00af1340e1796"),
    ("nerfed", "nerfed-api", "c993268c482c365d7b0ffd895c2797c8ec731e74761cc0c4753c6f50aa503628"):
        ("04067841868fb17028fed644540605f5c61b870010f9151d96c6203626df3bf5", "367d263805ad91a98883c88d25b3b979184948eb973baf670997dd772acf8156", "deadb2419f8672cfcbcb161460220432f9eb6d1f8d9709fc55e00af1340e1796"),
    ("modeltrace", "ability-static", "1df5497d87246534bdd80196ea42953b7eefb8218aeef9382ee8341d11b41c2c"):
        ("94914f8a7db9f7a0e4c6b40ab0b8086ba20fa3cefa203cf7d3e235357b9a0086", "f1eaf62c539c500823b6d1eaf0cbb247d0de4c10f36c24cb126963930b481bd6", "8590ed8422284c27312ccde924537f2b2d99d3e8050c825ed7b688f01a64bb20"),
    ("nerfed", "ability-structured", "30e84e1edd7c0a95c38153f7ece5121f99ffc8115d3939378923b5d51f871c90"):
        ("fd6a038bd7f5dca72431d8cc32583a83b9c3fb97fb932d62ed7b7648044313ca", "5d9dc308b195a3a27b29143c1b37508bd9c9cc7a27dbffb6cff0be829b82af6e", "8590ed8422284c27312ccde924537f2b2d99d3e8050c825ed7b688f01a64bb20"),
}

_task = None
_reconciled = {}
TIMETABLE_MAX_CONCURRENT_PROBES = MAX_CONCURRENT_GROUPS
_timetable_semaphore = None
_timetable_loop = None
_dispatch_wakeup = None


def timetable_semaphore():
    """Bound v3 fan-out without changing legacy stability concurrency."""
    global _timetable_semaphore, _timetable_loop
    loop = asyncio.get_running_loop()
    if _timetable_semaphore is None or _timetable_loop is not loop:
        _timetable_loop = loop
        _timetable_semaphore = asyncio.Semaphore(TIMETABLE_MAX_CONCURRENT_PROBES)
    return _timetable_semaphore


@asynccontextmanager
async def send_capacity():
    """Capacity dedicated to v3 multiplier-group fan-out."""
    async with timetable_semaphore():
        yield


async def run_timetable_probe(slot):
    try:
        async with send_capacity():
            if slot["deadline"] <= time.time():
                timetable.update_slot(slot["slot_key"], "expired", reason="window_expired")
                refresh_run(slot["run_id"])
                return
            await execute_probe(slot, sender=send_probe_with_capacity)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        timetable.update_slot(slot["slot_key"], "failed", reason=type(exc).__name__)
        refresh_run(slot["run_id"])


@lru_cache(maxsize=3)
def strategy(method):
    return get_strategy(manifest_id(method))


@lru_cache(maxsize=3)
def fixed_requests(method):
    return retries.requests(strategy(method), timetable.DEFAULTS)


def requests_for_slot(slot, manifest):
    if manifest is strategy(slot["method"]):
        return fixed_requests(slot["method"])
    return retries.requests(manifest, timetable.DEFAULTS)


def frozen_job_requests(job, current_requests):
    """Rehydrate a queued legacy job's immutable request identities.

    A resumed job must use the request IDs, token reservations and identity
    hashes persisted when it was queued.  Current code may have changed its
    scorer or retry policy, so rebuilding those values would either resend a
    different request or trigger ``request_identity_changed``.
    """
    frozen = {item["request_id"]: item for item in job.get("request_manifest", [])}
    if not frozen:
        raise ValueError("legacy_manifest_incompatible")
    if {request.request_id for request in current_requests} != set(frozen):
        raise ValueError("legacy_manifest_incompatible")
    # The durable manifest stores the request identity hash, while the probe
    # body remains out of persistence.  Only rehydrate when the current probe
    # still hashes identically.  Replacing a changed body with an old hash
    # would silently bypass the identity fence.
    if any(request.manifest()["identity_hash"] != frozen[request.request_id]["identity_hash"]
           for request in current_requests):
        raise ValueError("legacy_manifest_incompatible")
    return [replace(request, input_tokens_reserved=frozen[request.request_id]["input_tokens_reserved"],
                    output_tokens_reserved=frozen[request.request_id]["output_tokens_reserved"],
                    identity_hash=frozen[request.request_id]["identity_hash"])
            for request in current_requests]


def job_strategy(slot, job):
    current = strategy(slot["method"])
    frozen = job["strategy"]
    if (frozen["strategy_id"], frozen["manifest_hash"]) == (current.strategy_id, current.manifest_hash):
        return current, False
    known = _FROZEN.get((slot["method"], frozen["strategy_id"], frozen["manifest_hash"]))
    if known is None:
        raise ValueError("frozen_strategy_unavailable")
    # The asset bundle is still registered and verified. Never retag a
    # request to pass the persisted per-request identity check.
    registered = get_strategy(frozen["strategy_id"])
    if (registered.asset_hash, registered.sampling_hash) != known[:2]:
        raise ValueError("frozen_strategy_unavailable")
    return replace(registered, manifest_hash=frozen["manifest_hash"], scorer_hash=known[2]), True


def park_incompatible(slot, job, reason):
    with get_registry().connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if job:
            row = conn.execute("SELECT status FROM integrity_jobs WHERE job_id=?", (job["job_id"],)).fetchone()
            if row is not None and row["status"] == "running":
                return
            conn.execute("""UPDATE integrity_jobs SET status='rejected',reason=?,updated_at=?
                            WHERE job_id=? AND status='queued'""", (reason, time.time(), job["job_id"]))
        conn.execute("""UPDATE integrity_sampling_occurrences SET status='failed',reason=?,updated_at=?
                        WHERE slot_key=? AND status IN ('pending','running')""", (reason, time.time(), slot["slot_key"]))
    refresh_run(slot["run_id"])


def store():
    return IntegrityStore(get_registry())


def ensure_days(now):
    timetable.synchronize_controls()
    for schedule in storage.list_schedules(enabled_only=True):
        if schedule["plan_version"] != timetable.VERSION:
            continue
        day = datetime.fromtimestamp(now, ZoneInfo(schedule["timezone"])).date()
        key = (schedule["id"], str(day))
        if _reconciled.get(key) != schedule["updated_at"]:
            run_id = timetable.reconcile(schedule, day, now=now)
            if run_id is not None:
                _reconciled[key] = schedule["updated_at"]
                refresh_run(run_id)
    if len(_reconciled) > 1000:
        _reconciled.clear()


def publish(slot, job):
    manifest, legacy = job_strategy(slot, job)
    config = slot["snapshot"]["layered_config"]
    baseline_id = config.get("baseline_ids", {}).get(str(slot["registry_channel_id"]), config.get("baseline_id") if len(config["registry_channel_ids"]) == 1 else None)
    with get_registry().connect() as conn:
        attempts = [dict(r) for r in conn.execute("SELECT * FROM integrity_attempts WHERE job_id=?", (job["job_id"],))]
    logical = retries.summarize(attempts, len(manifest.probes))
    outputs = logical.pop("outputs")
    if legacy:
        # Preserve the old projected grades. The known releases share the same
        # aggregate scoring of already projected observations. Normalize only
        # a checked in-memory copy to call that aggregate; never edit the ledger.
        if any(r.get("manifest_hash") != manifest.manifest_hash for r in outputs):
            raise ValueError("observation manifest drift")
        registered = get_strategy(manifest.strategy_id)
        compatible = [{**r, "manifest_hash": registered.manifest_hash} for r in outputs]
        summary = integrity.slot_summary(slot, {**job, "results": compatible}, registered, config, job["target_snapshot"])
        summary["score"].update(manifest_hash=manifest.manifest_hash, scorer_hash=manifest.scorer_hash)
        summary["legacy_projection"] = True
    else:
        summary = integrity.slot_summary(slot, {**job, "results": outputs}, manifest, config, job["target_snapshot"])
    summary.update(logical)
    if outputs and outputs[0].get("probe_id") in {"candy-anchor", "algorithm-strategy"}:
        summary["question_result"] = {k: outputs[0][k] for k in (
            "probe_id","valid","invalid_reason","correct","candy_total","count_correct",
            "allocation_correct","strategy_correct","reason_correct","unique_correct","duration_ms"
        ) if k in outputs[0]}
    with get_registry().connect() as conn:
        span = conn.execute("SELECT MIN(created_at),MAX(completed_at) FROM integrity_attempts WHERE job_id=?", (job["job_id"],)).fetchone()
    summary["sampling_started_at"] = span[0]
    summary["sampling_finished_at"] = span[1] if not summary["unknown"] else job["updated_at"]
    summary["sampling_end_basis"] = "local_wait_ended_upstream_unknown" if summary["unknown"] else "confirmed_results"
    final = job["status"]
    if final == "completed" and (summary["unknown"] or summary["not_run"]):
        final = "partially_completed"
    from .timetable_report import occurrence_comparison
    summary["cross_round"] = occurrence_comparison({**slot, "status": final, "reason": job["reason"], "summary": summary})
    summary["comparison_version"] = 1
    timetable.update_slot(slot["slot_key"], final, reason=job["reason"], summary=summary, job_id=job["job_id"])
    refresh_run(slot["run_id"])


def publish_progress(slot, job_id, manifest=None):
    """Read bounded numeric projections for this job, without rescoring its answers."""
    with get_registry().connect() as conn:
        attempts = [dict(r) for r in conn.execute("SELECT * FROM integrity_attempts WHERE job_id=?", (job_id,))]
    summary = retries.summarize(attempts, len((manifest or strategy(slot["method"])).probes))
    summary.pop("outputs")
    summary.update(score={"status": "incomplete"},
                   sampling_started_at=min((a["created_at"] for a in attempts), default=None),
                   sampling_finished_at=max((a["completed_at"] or 0 for a in attempts), default=None),
                   sampling_end_basis="latest_confirmed_result_batch_in_progress", calibration_status="unvalidated")
    timetable.update_slot(slot["slot_key"], "pending", summary=summary, last_probe=time.time())
    refresh_run(slot["run_id"])


def refresh_run(run_id):
    keys = ("planned", "attempted", "valid", "invalid", "unknown", "not_run")
    planned = str(len(strategy("modeltrace").probes))
    sums = ",".join(f"COALESCE(SUM(COALESCE(json_extract(summary_json,'$.{k}'),{planned if k in {'planned', 'not_run'} else 0})),0)" for k in keys)
    with get_registry().connect() as conn:
        counts = conn.execute("SELECT COUNT(*),SUM(status NOT IN ('completed','partially_completed','cancelled','expired','rejected','failed','skipped')),SUM(status!='completed')," + sums + " FROM integrity_sampling_occurrences WHERE run_id=? AND reason!='duplicate_occurrence'", (run_id,)).fetchone()
        day = conn.execute("SELECT * FROM integrity_sampling_days WHERE run_id=?", (run_id,)).fetchone()
    total, active, not_completed = counts[:3]
    counters = dict(zip(keys, counts[3:]))
    terminal = not active
    status = "cancelled" if day["cancelled"] else "completed" if terminal and not not_completed else "incomplete" if terminal else "running"
    summary = {"plan_version": timetable.VERSION, **counters, "empty_plan": not total,
               "verdict": "unmeasured" if not total else "observed" if status == "completed" else "incomplete",
               "calibration_status": "unvalidated", "metadata_status": "unavailable", "cost_stopping_limit": None}
    with storage.cursor() as cur:
        cur.execute("UPDATE runs SET status=?,summary_json=?,notify_status='disabled',started_at=COALESCE(started_at,?),finished_at=? WHERE id=?", (status, storage.dumps(summary), time.time(), time.time() if terminal else None, run_id))


def select_ready(now):
    registry = get_registry()
    with registry.connect() as conn:
        candidates = [dict(r) for r in conn.execute("""SELECT o.slot_key,o.dependency FROM integrity_sampling_occurrences o
          JOIN integrity_sampling_days d ON d.run_id=o.run_id
          WHERE o.status='pending' AND o.due<=? AND o.deadline>? AND d.cancelled=0
          ORDER BY o.priority,o.deadline,o.last_probe,o.registry_channel_id,o.due LIMIT 64""", (now, now))]
    for slot in candidates:
        if slot["dependency"]:
            dependency = timetable.get_slot(slot["dependency"])
            if dependency["status"] not in timetable.TERMINAL:
                continue
            if dependency["status"] != "completed" or not dependency["summary"].get("health_pass"):
                full = timetable.get_slot(slot["slot_key"])
                timetable.update_slot(slot["slot_key"], "skipped", reason="health_failed_or_unmeasured")
                refresh_run(full["run_id"])
                continue
        return timetable.get_slot(slot["slot_key"])
    return None


def select_ready_batch(now, limit=TIMETABLE_MAX_CONCURRENT_PROBES, active_groups=()):
    """Select distinct ready targets for one same-time fan-out batch."""
    occupied = set(active_groups)
    registry = get_registry()
    with registry.connect() as conn:
        candidates = [dict(r) for r in conn.execute("""SELECT o.slot_key,o.dependency,o.registry_channel_id FROM integrity_sampling_occurrences o
          JOIN integrity_sampling_days d ON d.run_id=o.run_id
          WHERE o.status='pending' AND o.due<=? AND o.deadline>? AND d.cancelled=0
          ORDER BY o.priority,o.deadline,o.last_probe,o.registry_channel_id,o.due""", (now, now))]
    selected = []
    for candidate in candidates:
        key = candidate["slot_key"]
        group = candidate["registry_channel_id"]
        if group in occupied:
            continue
        if candidate["dependency"]:
            dependency = timetable.get_slot(candidate["dependency"])
            if dependency["status"] not in timetable.TERMINAL:
                continue
            if dependency["status"] != "completed" or not dependency["summary"].get("health_pass"):
                full = timetable.get_slot(key)
                timetable.update_slot(key, "skipped", reason="health_failed_or_unmeasured")
                refresh_run(full["run_id"])
                continue
        slot = timetable.get_slot(key)
        if slot is None:
            continue
        selected.append(slot)
        occupied.add(group)
        if len(selected) >= limit:
            break
    return selected


def settle_pending(now):
    """Bounded recovery/expiry reads never parse complete historical job results."""
    registry = get_registry()
    with registry.connect() as conn:
        # Repair the state split left by v2.0.9. Claim still checks the
        # original deadline, target, immutable requests and prior attempts.
        conn.execute("""UPDATE integrity_sampling_occurrences SET status='pending',reason=''
                        WHERE status='failed' AND reason='legacy_manifest_incompatible'
                          AND deadline>? AND job_id IN (SELECT job_id FROM integrity_jobs
                          WHERE status='queued' AND cancel_requested=0)""", (now,))
        rows = [timetable.decode(r) for r in conn.execute("""SELECT o.* FROM integrity_sampling_occurrences o
          LEFT JOIN integrity_jobs j ON j.job_id=o.job_id
          WHERE o.status IN ('pending','running') AND
          (o.deadline<=? OR j.status IN ('completed','partially_completed','cancelled','expired','rejected','failed'))
          ORDER BY o.deadline LIMIT 128""", (now,))]
    ledger = store()
    for slot in rows:
        job = ledger.job(slot["job_id"]) if slot["job_id"] else ledger.job_by_key(slot["slot_key"])
        if job and job["status"] in timetable.TERMINAL:
            try:
                publish(slot, job)
            except (ValueError, RegistryError, KeyError):
                logger.warning("timetable result quarantined: invalid frozen publication")
                park_incompatible(slot, job, "frozen_result_unavailable")
        elif slot["status"] != "running":
            timetable.update_slot(slot["slot_key"], "expired", reason="window_expired")
            refresh_run(slot["run_id"])
    if _task is None or _task.done():
        with registry.connect() as conn:
            conn.execute("UPDATE integrity_sampling_occurrences SET status='pending' WHERE status='running' AND job_id IN (SELECT job_id FROM integrity_jobs WHERE status='queued')")


async def execute_probe(slot, *, sender=None):
    if slot["method"] not in timetable.METHODS or not slot["slot_key"].startswith("sampling-v3:"):
        raise ValueError("旧定时任务已停用")
    ledger = store()
    manifest = strategy(slot["method"])
    config = slot["snapshot"]["layered_config"]
    requests = requests_for_slot(slot, manifest)
    job = ledger.job(slot["job_id"]) if slot["job_id"] else ledger.job_by_key(slot["slot_key"])
    if job and job["status"] in timetable.TERMINAL:
        try:
            publish(slot, job)
        except (ValueError, RegistryError, KeyError):
            park_incompatible(slot, job, "frozen_result_unavailable")
        return
    if slot["protocol"] == "anthropic":
        park_incompatible(slot, job, "fixed_reasoning_unsupported_by_messages")
        return
    target = integrity.resolve_target(slot, slot["snapshot"])
    if target is None:
        timetable.update_slot(slot["slot_key"], "rejected", reason="target_unavailable")
        refresh_run(slot["run_id"])
        return
    try:
        if job is not None:
            manifest, legacy = job_strategy(slot, job)
            requests = requests_for_slot(slot, manifest)
            requests = frozen_job_requests(job, requests)
        else:
            legacy = False
        if job is None:
            with get_registry().connect() as conn:
                day = conn.execute("SELECT limits_json,budget_timezone FROM integrity_sampling_days WHERE run_id=?", (slot["run_id"],)).fetchone()
            job = ledger.enqueue(idempotency_key=slot["slot_key"], target_snapshot=target.snapshot,
                strategy={"strategy_id": manifest.strategy_id, "manifest_hash": manifest.manifest_hash}, requests=requests,
                limits=timetable.request_limits(slot["method"]), not_before=slot["due"], deadline=slot["deadline"],
                pricing=default_pricing(slot["model"]), budget_scope="daily", budget_key=timetable.budget_key(slot["schedule_id"]),
                budget_date=slot["budget_date"], timezone=day["budget_timezone"],
                daily_limits=json.loads(day["limits_json"]), plan_version=timetable.VERSION, principal="workbench")
            timetable.update_slot(slot["slot_key"], "pending", job_id=job["job_id"])
        claimed = ledger.claim(job_id=job["job_id"], owner="timetable-scheduler")
        if not claimed:
            return
        timetable.update_slot(slot["slot_key"], "running", job_id=job["job_id"])
        def project(request, raw, started, finished):
            observation = project_observation(manifest, request.probe["id"], raw)
            if legacy and manifest.strategy_id == "ability-structured" and observation.get("valid"):
                observation["correct"] = bool(observation.get("strategy_correct") and observation.get("reason_correct"))
            return {**observation,
                    "input_tokens_reported": raw.get("input_tokens_reported"), "output_tokens_reported": raw.get("output_tokens_reported"),
                    "reasoning_tokens_reported": raw.get("reasoning_tokens_reported"), "duration_ms": raw.get("latency_ms"),
                    "status": raw.get("status", "unknown"),
                    "started_at": started, "finished_at": finished}
        state = await execute_requests(ledger.session(claimed["job_id"], claimed["owner"], reserve_guard=timetable.send_guard(slot)),
            requests, lambda: integrity.resolve_target(slot, slot["snapshot"]), sender or send_probe, project, yield_after=1,
            skip_request=retries.skip_reason, record_connect_failure=True)
        if state == "yielded":
            publish_progress(slot, job["job_id"], manifest)
        elif state != "lost":
            publish(slot, ledger.job(job["job_id"]))
    except asyncio.CancelledError:
        if job:
            publish(slot, ledger.job(job["job_id"]))
        raise
    except (ValueError, RegistryError, KeyError) as exc:
        reason = "frozen_strategy_unavailable" if str(exc) in {"legacy_manifest_incompatible", "frozen_strategy_unavailable"} else type(exc).__name__
        park_incompatible(slot, job, reason)


async def dispatch(wakeup=None):
    # Keep independent multiplier-group workers flowing without a batch barrier.
    active = {}
    wakeup = wakeup or asyncio.Event()
    try:
        while True:
            now = time.time()
            ensure_days(now)
            settle_pending(now)
            available = TIMETABLE_MAX_CONCURRENT_PROBES - len(active)
            if available > 0:
                slots = select_ready_batch(now, limit=available,
                                           active_groups=active.values())
                for slot in slots:
                    task = asyncio.create_task(run_timetable_probe(slot))
                    active[task] = slot["registry_channel_id"]
            if not active:
                return
            wakeup.clear()
            wake = asyncio.create_task(wakeup.wait())
            try:
                done, _ = await asyncio.wait((*active, wake), return_when=asyncio.FIRST_COMPLETED)
            finally:
                wake.cancel()
                await asyncio.gather(wake, return_exceptions=True)
            for task in done:
                if task is wake:
                    continue
                active.pop(task, None)
                await task
            await asyncio.sleep(0)
    finally:
        pending = list(active)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


async def tick(now=None):
    global _task, _dispatch_wakeup
    timetable.init_tables()
    now = time.time() if now is None else now
    store().recover_expired_leases()
    ensure_days(now)
    settle_pending(now)
    if _task is None or _task.done():
        _dispatch_wakeup = asyncio.Event()
        _task = asyncio.create_task(dispatch(_dispatch_wakeup), name="integrity-timetable-dispatch")
    else:
        _dispatch_wakeup.set()
    from . import round_cards
    round_cards.tick(now)


async def stop():
    global _task, _timetable_semaphore, _timetable_loop, _dispatch_wakeup
    if _task and not _task.done():
        _task.cancel()
        await asyncio.gather(_task, return_exceptions=True)
    _task = None
    _dispatch_wakeup = None
    from . import round_cards
    await round_cards.stop()
    _reconciled.clear()
    _timetable_semaphore = None
    _timetable_loop = None


def cancel_run(run_id):
    with get_registry().connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE integrity_sampling_days SET cancelled=1 WHERE run_id=?", (run_id,))
        conn.execute("UPDATE integrity_jobs SET cancel_requested=1,status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END WHERE job_id IN (SELECT job_id FROM integrity_sampling_occurrences WHERE run_id=? AND status IN ('pending','running'))", (run_id,))
        conn.execute("UPDATE integrity_sampling_occurrences SET status='cancelled',reason='cancel_requested' WHERE run_id=? AND status='pending'", (run_id,))
    refresh_run(run_id)


def resume_run(run_id):
    now = time.time()
    ledger = store()
    ledger.recover_expired_leases()
    with get_registry().connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("""SELECT * FROM integrity_sampling_occurrences
            WHERE run_id=? AND deadline>? AND status IN ('cancelled','failed','partially_completed')
              AND reason NOT IN ('duplicate_occurrence','frozen_strategy_unavailable','frozen_result_unavailable',
                                 'fixed_reasoning_unsupported_by_messages')""", (run_id, now)).fetchall()
        if not rows:
            raise ValueError("没有可恢复的任务；不能延长原时间窗或重发不可兼容任务")
        schedule = storage.get_schedule(rows[0]["schedule_id"])
        if not schedule or not schedule["enabled"]:
            raise ValueError("计划已暂停或删除")
        control = conn.execute("SELECT * FROM integrity_sampling_controls WHERE schedule_id=?", (schedule["id"],)).fetchone()
        eligible = [row for row in rows if control and timetable.selected(control, row)]
        if not eligible:
            raise ValueError("当前计划没有可恢复的任务")
        for slot in eligible:
            if slot["job_id"]:
                ledger.resume_in_transaction(conn, slot["job_id"], now=now,
                    allow_already_queued=slot["reason"] == "legacy_manifest_incompatible")
            conn.execute("""UPDATE integrity_sampling_occurrences SET status='pending',
                         reason='explicit_resume',updated_at=? WHERE slot_key=?""", (now, slot["slot_key"]))
        conn.execute("UPDATE integrity_sampling_days SET cancelled=0 WHERE run_id=?", (run_id,))
    refresh_run(run_id)
