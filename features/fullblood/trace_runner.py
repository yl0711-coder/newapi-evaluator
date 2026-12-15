"""Serial, bounded retries for a single verified one-shot ModelTrace sample packet."""
from __future__ import annotations

import asyncio
import json
import time

from features.stability.app.scheduler import probe_semaphore
from shared.registry import Conflict

from . import modeltrace as mt


def _write(db, key, trace):
    changed = db.execute("UPDATE rechecks SET trace=? WHERE id=? AND state='running'",
                         (json.dumps(trace), key)).rowcount
    if not changed:
        raise Conflict("复测已停止")


def _permit(owner, key, index, attempt, deadline, trace):
    with owner.registry.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        with owner.store.connect(True) as db:
            row = owner._get(db, key)
            saved = json.loads(row["trace"])
            sample = saved["samples"][index]
            expected = "queued" if attempt == 0 else "retry"
            if (row["state"] != "running" or not row["due"] <= owner.clock() < deadline
                    or saved["state"] not in {"queued", "sampling"} or sample["state"] != expected
                    or attempt > len(mt.BACKOFF) or sample["attempts"] != trace["samples"][index]["attempts"]
                    or saved["requests"] >= mt.SAMPLES * (1 + len(mt.BACKOFF))):
                raise Conflict("指纹复测许可已失效")
            owner._channel(row)
            trace["requests"] += 1
            item = trace["samples"][index]
            item["state"] = "running"
            item["attempts"].append({"sent": True, "status": "running"})
            _write(db, key, trace)


async def _try(owner, row, trace, question, idx, attempt, deadline):
    key = row["id"]
    sample = trace["samples"][idx]
    gate = probe_semaphore()
    try:
        await asyncio.wait_for(gate.acquire(), max(0, deadline - owner.clock()))
    except asyncio.TimeoutError:
        return "deadline", None
    try:
        remaining = deadline - owner.clock()
        if remaining <= 0:
            return "deadline", None
        channel = owner._channel(row)
        start = time.monotonic()
        try:
            status, answer = await asyncio.wait_for(owner.sender(
                channel, question, lambda: _permit(owner, key, idx, attempt, deadline, trace)
            ), min(mt.TIMEOUT, remaining))
        except asyncio.TimeoutError:
            status, answer = "timeout", ""
        elapsed = round((time.monotonic() - start) * 1000)
    finally:
        gate.release()
    if sample["state"] != "running":
        sample["attempts"].append({"sent": False})
        if status == "completed":
            status = "unconfirmed"
    numbers = mt.sequence(answer, question["expected_count"]) if status == "completed" else None
    if status == "completed":
        status = "valid" if numbers else "invalid_sample"
    sample["attempts"][-1].update(status=status, elapsed_ms=elapsed)
    sample["state"] = status
    return status, numbers


async def run(owner, row):
    """Retain only per-attempt metadata. Never reuse partial responses or replay a lost permit."""
    if not row["trace"]:
        return False
    trace = json.loads(row["trace"])
    if trace["state"] == "unsupported":
        return False
    if trace["state"] != "queued":
        raise Conflict("指纹任务已经执行")
    owner._channel(row)
    key = row["id"]
    deadline = row["due"] + mt.WINDOW
    trace["state"] = "sampling"
    sequences = []
    try:
        questions = await asyncio.to_thread(mt.prepare)
    except Exception:
        questions = []
        trace["reason"] = "scoring_error"
    for idx, question in enumerate(questions):
        sample = trace["samples"][idx]
        sample["expected"] = question["expected_count"]
        for attempt, pause in enumerate((0, *mt.BACKOFF)):
            if deadline <= owner.clock() + pause:
                trace["reason"] = "deadline"
                break
            if pause:
                await asyncio.sleep(pause)
            status, numbers = await _try(owner, row, trace, question, idx, attempt, deadline)
            retry = status in mt.RETRYABLE and attempt < len(mt.BACKOFF)
            if retry:
                sample["state"] = "retry"
            elif numbers:
                sequences.append(numbers)
                sample["received"] = len(numbers)
                trace["valid"] += 1
            else:
                trace["reason"] = status
            with owner.store.connect(True) as db:
                _write(db, key, trace)
            if not retry:
                break
        if trace["reason"]:
            break  # The required packet can no longer be completed.
    if len(sequences) == mt.SAMPLES:
        try:
            trace.update(await asyncio.to_thread(mt.classify, sequences, trace["expected"]))
        except Exception:
            trace.update(state="inconclusive", reason="scoring_error")
    else:
        trace["state"] = "inconclusive"
    mt.finish(trace, trace["state"])
    with owner.store.connect(True) as db:
        _write(db, key, trace)
        owner._publish(db, key)
    return trace["state"] == "mismatch"
