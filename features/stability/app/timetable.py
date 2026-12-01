"""Ten-minute daily occurrences, immutable sampling identity and current send controls."""
from __future__ import annotations

import json
import time
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo

from shared.registry import get_registry
from features.integrity.execution import ExecutionStopped, build_requests
from features.integrity.strategies import get_strategy
from features.integrity import retries
from . import layered, storage

from .timetable_contract import VERSION, LEGACY_VERSIONS, METHODS, GRID, DEFAULTS, WINDOWS, MAX_CONCURRENT_GROUPS, validate_config, local_epoch, build_slots, decode_target_key, manifest_id

TERMINAL = layered.TERMINAL


def request_limits(method, config=None):
    return dict(_request_limits(method))


@lru_cache(maxsize=3)
def _request_limits(method):
    requests = retries.requests(get_strategy(manifest_id(method)), DEFAULTS)
    return {"max_requests": len(requests), "max_input_tokens": sum(r.input_tokens_reserved for r in requests),
            "max_output_tokens": sum(r.output_tokens_reserved for r in requests)}


def _targets(config):
    """Return immutable scheduled targets, retaining legacy Astra fallback."""
    bindings = config.get("target_bindings") or {}
    targets = []
    for key in bindings:
        decoded = decode_target_key(key)
        if decoded:
            targets.append(decoded)
    if targets:
        return sorted(set(targets))
    return [(int(group_id), "gpt-6-astra", "responses") for group_id in config.get("group_ids", config.get("registry_channel_ids", []))]


def preview(config, timezone, day=None):
    config = validate_config(config)
    day = day or datetime.now(ZoneInfo(timezone)).date()
    rows = build_slots({"id": 1, "layered_config": config, "timezone": timezone}, day)
    limits = {k: 0 for k in request_limits("modeltrace")}
    for row in rows:
        for key, value in request_limits(row["method"], config).items():
            limits[key] += value
    return {**limits, "date": str(day), "timezone": timezone, "occurrences": len(rows),
            "channels": len(config["registry_channel_ids"]), "targets": len(_targets(config)),
            "nerfed_batches": sum(r["method"] == "nerfed" for r in rows),
            "initial_requests": len(rows), "max_retries": retries.MAX_RETRIES,
            "modeltrace_batches": sum(r["method"] == "modeltrace" for r in rows),
            "shared_health": sum(r["method"] == "health" for r in rows), "cost_stopping_limit": None,
            "windows_seconds": WINDOWS, "inflight": MAX_CONCURRENT_GROUPS, "per_group_inflight": 1}


def init_tables(registry=None):
    with (registry or get_registry()).connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS integrity_round_cards (
          run_id INTEGER NOT NULL, due REAL NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
          sent_pages INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(run_id,due));
        CREATE TABLE IF NOT EXISTS integrity_sampling_controls (
          schedule_id INTEGER PRIMARY KEY, revision REAL NOT NULL, enabled INTEGER NOT NULL,
          timezone TEXT NOT NULL, config_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS integrity_sampling_days (
          schedule_id INTEGER NOT NULL, budget_date TEXT NOT NULL, run_id INTEGER NOT NULL UNIQUE,
          cancelled INTEGER NOT NULL DEFAULT 0, limits_json TEXT NOT NULL DEFAULT '{}', budget_timezone TEXT NOT NULL DEFAULT '',
          PRIMARY KEY(schedule_id,budget_date));
        CREATE TABLE IF NOT EXISTS integrity_sampling_occurrences (
          slot_key TEXT PRIMARY KEY, schedule_id INTEGER NOT NULL, run_id INTEGER NOT NULL,
          budget_date TEXT NOT NULL, clock TEXT NOT NULL, registry_channel_id INTEGER NOT NULL,
          model TEXT NOT NULL DEFAULT 'gpt-6-astra', protocol TEXT NOT NULL DEFAULT 'responses',
          method TEXT NOT NULL, due REAL NOT NULL, deadline REAL NOT NULL, dependency TEXT,
          priority INTEGER NOT NULL, revision REAL NOT NULL, snapshot_json TEXT NOT NULL,
          job_id TEXT, status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
          summary_json TEXT NOT NULL DEFAULT '{}', last_probe REAL NOT NULL DEFAULT 0,
          updated_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_integrity_sampling_occurrences_due ON integrity_sampling_occurrences(status,due,deadline,priority);
        CREATE INDEX IF NOT EXISTS idx_integrity_sampling_occurrences_day ON integrity_sampling_occurrences(schedule_id,budget_date);
        CREATE INDEX IF NOT EXISTS idx_integrity_sampling_occurrences_run ON integrity_sampling_occurrences(run_id,due,registry_channel_id);
        """)
        if "budget_timezone" not in {r[1] for r in conn.execute("PRAGMA table_info(integrity_sampling_days)")}:
            conn.execute("ALTER TABLE integrity_sampling_days ADD COLUMN budget_timezone TEXT NOT NULL DEFAULT ''")
        if "archived" not in {r[1] for r in conn.execute("PRAGMA table_info(integrity_sampling_days)")}:
            conn.execute("ALTER TABLE integrity_sampling_days ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
        columns = {r[1] for r in conn.execute("PRAGMA table_info(integrity_sampling_occurrences)")}
        if "model" not in columns:
            conn.execute("ALTER TABLE integrity_sampling_occurrences ADD COLUMN model TEXT NOT NULL DEFAULT 'gpt-6-astra'")
        if "protocol" not in columns:
            conn.execute("ALTER TABLE integrity_sampling_occurrences ADD COLUMN protocol TEXT NOT NULL DEFAULT 'responses'")


def write_control(conn, schedule_id, revision, enabled, timezone, config):
    conn.execute("INSERT INTO integrity_sampling_controls VALUES(?,?,?,?,?) ON CONFLICT(schedule_id) DO UPDATE SET revision=excluded.revision,enabled=excluded.enabled,timezone=excluded.timezone,config_json=excluded.config_json",
                 (schedule_id, revision, int(enabled), timezone, storage.dumps(config)))


def disable_control(conn, schedule_id):
    conn.execute("UPDATE integrity_sampling_controls SET enabled=0 WHERE schedule_id=?", (schedule_id,))
    conn.execute("UPDATE integrity_jobs SET cancel_requested=1,status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END WHERE job_id IN (SELECT job_id FROM integrity_sampling_occurrences WHERE schedule_id=? AND status IN ('pending','running'))", (schedule_id,))
    conn.execute("UPDATE integrity_sampling_occurrences SET status='cancelled',reason='schedule_cancelled',updated_at=? WHERE schedule_id=? AND status='pending'", (time.time(), schedule_id))


def selected(control, row):
    config = json.loads(control["config_json"])
    if (row["reason"] == "duplicate_occurrence" or not control["enabled"]
            or row["registry_channel_id"] not in config["registry_channel_ids"]
            or local_epoch(row["budget_date"], row["clock"], ZoneInfo(control["timezone"])) != row["due"]):
        return False
    if config.get("target_bindings"):
        key = f"{row['registry_channel_id']}:{row['model']}:{row['protocol']}"
        if key not in config["target_bindings"]:
            return False
    if row["method"] == "health":
        return any(row["clock"] in config[m + "_times"] for m in METHODS)
    return row["clock"] in config[row["method"] + "_times"]


def canonical_slots(slots):
    """Keep raw audit evidence, but never present a cancelled alias as a new round."""
    chosen = {}
    rank = lambda r: (r["status"] == "completed",
                      bool(r.get("summary", {}).get("physical_attempts")), r["status"] == "running")
    for row in slots:
        if row.get("reason") == "duplicate_occurrence":
            continue
        if not row.get("slot_key", "").startswith("sampling-v3:"):
            yield row
            continue
        key = tuple(row.get(k) for k in ("run_id", "due", "registry_channel_id", "model", "protocol", "method"))
        if key not in chosen or rank(row) > rank(chosen[key]):
            chosen[key] = row
    yield from chosen.values()


def decode(row):
    row = dict(row)
    row["summary"] = storage.loads(row.pop("summary_json"), {})
    row["snapshot"] = storage.loads(row.pop("snapshot_json"), {})
    row["model"] = row.get("model") or "gpt-6-astra"
    row["protocol"] = row.get("protocol") or "responses"
    row["slot"] = row["clock"] + "-" + row["method"]
    key = f"{row['registry_channel_id']}:{row['model']}:{row['protocol']}"
    row["target_snapshot"] = row["snapshot"].get("layered_config", {}).get("target_bindings", {}).get(key, {})
    row["target_meta"] = row["snapshot"].get("layered_config", {}).get("target_meta", {}).get(key, {})
    row["family"] = row["target_meta"].get("family", "")
    row["model_label"] = row["target_meta"].get("label", row["model"])
    return row


def slots(run_id, *, legacy=False):
    with get_registry().connect() as conn:
        return [decode(r) for r in conn.execute("SELECT * FROM " + ("integrity_occurrences" if legacy else "integrity_sampling_occurrences") + " WHERE run_id=? ORDER BY due,registry_channel_id,method", (run_id,))]


def get_slot(key):
    with get_registry().connect() as conn:
        table = "integrity_occurrences" if key.startswith("timetable:") else "integrity_sampling_occurrences"
        row = conn.execute("SELECT * FROM " + table + " WHERE slot_key=?", (key,)).fetchone()
    return decode(row) if row else None


def update_slot(key, status, *, reason="", summary=None, job_id=None, last_probe=None):
    with get_registry().connect() as conn:
        conn.execute("UPDATE integrity_sampling_occurrences SET status=?,reason=?,summary_json=COALESCE(?,summary_json),job_id=COALESCE(?,job_id),last_probe=COALESCE(?,last_probe),updated_at=? WHERE slot_key=?",
                     (status, reason, storage.dumps(summary) if summary is not None else None, job_id, last_probe, time.time(), key))


def reconcile(schedule, day, *, now=None):
    """Keep one occurrence across revisions; only zero-attempt future slots may reopen."""
    now = time.time() if now is None else now
    registry = get_registry()
    from features.integrity.durable import IntegrityStore
    IntegrityStore(registry)
    init_tables(registry)
    rows = build_slots(schedule, day)
    midnight = local_epoch(day, "00:00", ZoneInfo(schedule["timezone"]))
    if midnight is None:
        midnight = datetime.fromisoformat(str(day)).replace(tzinfo=ZoneInfo(schedule["timezone"])).timestamp()
    with registry.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = storage.get_schedule(schedule["id"])
        if current is None or current["plan_version"] != VERSION:
            disable_control(conn, schedule["id"])
            return None
        if current["updated_at"] != schedule["updated_at"]:
            return None
        control = conn.execute("SELECT * FROM integrity_sampling_controls WHERE schedule_id=?", (schedule["id"],)).fetchone()
        if control is None or control["revision"] != schedule["updated_at"]:
            # The stability save can commit just before the Registry mirror.
            # Rebuild from the exact committed source snapshot, without changing
            # its target bindings. The sending guard still rejects target drift.
            current = storage.get_schedule(schedule["id"])
            if current is None or current["plan_version"] != VERSION or current["updated_at"] != schedule["updated_at"]:
                return None
            validate_config(current["layered_config"])
            if not current["layered_config"].get("target_bindings"):
                return None
            write_control(conn, current["id"], current["updated_at"], current["enabled"], current["timezone"], current["layered_config"])
            control = conn.execute("SELECT * FROM integrity_sampling_controls WHERE schedule_id=?", (schedule["id"],)).fetchone()
        saved = conn.execute("SELECT * FROM integrity_sampling_days WHERE schedule_id=? AND budget_date=?", (schedule["id"], str(day))).fetchone()
        if saved:
            if saved["archived"]:
                return None
            run_id = saved["run_id"]
        else:
            run_id = storage.create_run(schedule, midnight, source="timetable-v3")
            if run_id is None:
                # A previous process may have committed the stability run before
                # its Registry day transaction. Reattach that stable identity.
                with storage.cursor() as cur:
                    existing = cur.execute("SELECT id FROM runs WHERE schedule_id=? AND scheduled_for=? AND source='timetable-v3'", (schedule["id"], midnight)).fetchone()
                if existing is None:
                    return None
                run_id = existing[0]
            conn.execute("INSERT INTO integrity_sampling_days(schedule_id,budget_date,run_id,budget_timezone) VALUES(?,?,?,?)", (schedule["id"], str(day), run_id, schedule["timezone"]))
        snapshot = storage.get_run(run_id)["snapshot"]
        if saved and not saved["budget_timezone"]:
            conn.execute("UPDATE integrity_sampling_days SET budget_timezone=? WHERE run_id=?", (snapshot["timezone"], run_id))
        snapshot = {**snapshot, "layered_config": schedule["layered_config"], "timezone": schedule["timezone"],
                    "revision": schedule["updated_at"], "targets": [{k: t[k] for k in ("id", "registry_channel_id", "model", "protocol")} for t in storage.list_channels(ids=schedule["channel_ids"])]}
        from .round_cards import freeze_labels
        snapshot["card_labels"] = freeze_labels(registry, schedule["layered_config"])
        conn.executemany("INSERT OR IGNORE INTO integrity_round_cards(run_id,due) VALUES(?,?)",
                         [(run_id, due) for due in {r["due"] for r in rows if r["deadline"] > now and r["due"] > schedule["updated_at"]}])
        for row in rows:
            # Older mixed-model plans used another key for the same Astra
            # occurrence. Keep the existing ledger, preferring evidence that
            # has already crossed the physical send boundary.
            matches = conn.execute("""SELECT o.slot_key,o.job_id,o.status,
                    EXISTS(SELECT 1 FROM integrity_attempts a WHERE a.job_id=o.job_id) AS attempted
                FROM integrity_sampling_occurrences o
                WHERE o.run_id=? AND o.due=? AND o.registry_channel_id=? AND o.model=? AND o.protocol=? AND o.method=?
                ORDER BY attempted DESC, (o.status='completed') DESC, (o.status='running') DESC,
                         (o.status='pending') DESC, o.slot_key""",
                (run_id, row["due"], row["registry_channel_id"], row["model"], row["protocol"], row["method"])).fetchall()
            if matches:
                row["slot_key"] = matches[0]["slot_key"]
            for duplicate in matches[1:]:
                if duplicate["status"] not in {"pending", "running"}:
                    continue
                if duplicate["job_id"]:
                    conn.execute("""UPDATE integrity_jobs SET cancel_requested=1,
                        status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END
                        WHERE job_id=?""", (duplicate["job_id"],))
                if duplicate["status"] == "pending":
                    conn.execute("""UPDATE integrity_sampling_occurrences
                        SET status='cancelled',reason='duplicate_occurrence',updated_at=? WHERE slot_key=?""",
                        (now, duplicate["slot_key"]))
            state = "pending" if row["due"] > schedule["updated_at"] else "skipped"
            reason = "" if state == "pending" else "not_scheduled_before_save"
            conn.execute("INSERT OR IGNORE INTO integrity_sampling_occurrences(slot_key,schedule_id,run_id,budget_date,clock,registry_channel_id,model,protocol,method,due,deadline,dependency,priority,revision,snapshot_json,status,reason,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (row["slot_key"], row["schedule_id"], run_id, row["budget_date"], row["clock"], row["registry_channel_id"], row["model"], row["protocol"], row["method"], row["due"], row["deadline"], row["dependency"], row["priority"], schedule["updated_at"], storage.dumps(snapshot), state, reason, now))
            old = conn.execute("SELECT o.*, (SELECT COUNT(*) FROM integrity_attempts a WHERE a.job_id=o.job_id) AS attempts FROM integrity_sampling_occurrences o WHERE slot_key=?", (row["slot_key"],)).fetchone()
            if (old["attempts"] == 0 and old["due"] > now and old["status"] in {"pending", "cancelled"}
                    and old["reason"] != "duplicate_occurrence" and control["enabled"] and not (saved and saved["cancelled"])):
                conn.execute("UPDATE integrity_sampling_occurrences SET status='pending',reason='',revision=?,snapshot_json=?,priority=?,deadline=?,updated_at=? WHERE slot_key=?", (schedule["updated_at"], storage.dumps(snapshot), row["priority"], row["deadline"], now, row["slot_key"]))
                if old["job_id"]:
                    target = snapshot["layered_config"]["target_bindings"][f"{row['registry_channel_id']}:{row['model']}:{row['protocol']}"]
                    target_id = next(t["id"] for t in snapshot["targets"] if t["registry_channel_id"] == row["registry_channel_id"] and t["model"] == row["model"] and t["protocol"] == row["protocol"])
                    conn.execute("UPDATE integrity_jobs SET status='queued',cancel_requested=0,target_json=? WHERE job_id=? AND status IN ('queued','cancelled')", (storage.dumps({**target, "target_id": str(target_id)}), old["job_id"]))
        current = conn.execute("SELECT * FROM integrity_sampling_occurrences WHERE schedule_id=? AND status IN ('pending','running')", (schedule["id"],)).fetchall()
        for row in current:
            if selected(control, row):
                continue
            if row["job_id"]:
                conn.execute("UPDATE integrity_jobs SET cancel_requested=1,status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END WHERE job_id=?", (row["job_id"],))
            if row["status"] != "running":
                conn.execute("UPDATE integrity_sampling_occurrences SET status='cancelled',reason='time_removed',updated_at=? WHERE slot_key=?", (now, row["slot_key"]))
        for budget_day in conn.execute("SELECT budget_date FROM integrity_sampling_days WHERE schedule_id=? AND (budget_date=? OR run_id IN (SELECT run_id FROM integrity_sampling_occurrences WHERE schedule_id=? AND status IN ('pending','running') AND deadline>?))", (schedule["id"], str(day), schedule["id"], now)).fetchall():
            caps = daily_limits(conn, schedule["id"], budget_day[0], control)
            conn.execute("UPDATE integrity_sampling_days SET limits_json=? WHERE schedule_id=? AND budget_date=?", (storage.dumps(caps), schedule["id"], budget_day[0]))
    with storage.cursor() as cur:
        cur.execute("UPDATE runs SET notify_status='disabled' WHERE id=?", (run_id,))
    return run_id


def retire_legacy():
    """Publish committed legacy evidence before retiring unsettled sampling."""
    from . import integrity
    from features.integrity.durable import IntegrityStore
    ledger = IntegrityStore(get_registry())
    layered.init_tables()
    with storage.cursor() as cur:
        active_legacy = [(r['id'], r['version']) for r in cur.execute("SELECT id,json_extract(snapshot_json,'$.plan_version') AS version FROM runs WHERE json_extract(snapshot_json,'$.plan_version') IN ('layered-integrity-v1','layered-integrity-v2') AND status IN ('pending','running')")]

    def old_summary(job):
        # Keep the original ledger and its recorded attempts. The old scorer
        # may no longer be available; in that case do not invent a new grade.
        requested = {item["request_id"].partition(":retry-")[0] for item in job["request_manifest"]}
        with get_registry().connect() as conn:
            attempted = {row[0].partition(":retry-")[0] for row in conn.execute(
                "SELECT request_id FROM integrity_attempts WHERE job_id=?", (job["job_id"],))}
        consumed = job["consumed"]
        counts = {"planned": len(requested), "attempted": len(attempted),
                  "physical_attempts": consumed["requests"], "unknown": consumed["unknown_requests"],
                  "not_run": len(requested - attempted)}
        return {**counts, "fees": job["fees"], "score": {"status": "incomplete",
                 "manifest_hash": job["strategy"].get("manifest_hash"), "reason": "legacy_publication_incompatible"}}

    affected = {run_id for run_id, version in active_legacy if version == layered.VERSION}
    for slot in layered.slots():
        if slot["status"] in TERMINAL:
            continue
        job = ledger.job(slot["job_id"]) if slot["job_id"] else ledger.job_by_key(slot["slot_key"])
        affected.add(slot["run_id"])
        if job and job["status"] in TERMINAL:
            try:
                integrity.publish_slot(slot, job)
            except (ValueError, KeyError):
                layered.update_slot(slot["slot_key"], "partially_completed", reason="legacy_publication_incompatible",
                                    summary=old_summary(job), job_id=job["job_id"], target=job["target_snapshot"])
        else:
            if job:
                ledger.retire(job["job_id"])
            summary = None
            if job:
                job = ledger.job(job["job_id"])
                run = storage.get_run(slot["run_id"])
                try:
                    summary = integrity.slot_summary(slot, job, get_strategy(job["strategy"]["strategy_id"]),
                                run["snapshot"]["layered_config"], job["target_snapshot"])
                except (ValueError, KeyError):
                    summary = old_summary(job)
            layered.update_slot(slot["slot_key"], "cancelled", reason="scheduled_methods_upgraded", summary=summary,
                                job_id=job["job_id"] if job else None,
                                target=job["target_snapshot"] if job else None)
    for run_id in affected:
        integrity.refresh_run(run_id)
    with get_registry().connect() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='integrity_occurrences'").fetchone():
            return
        legacy = [decode(r) for r in conn.execute("SELECT * FROM integrity_occurrences WHERE status IN ('pending','running')")]
    affected_v2 = {run_id for run_id, version in active_legacy if version == 'layered-integrity-v2'}
    for slot in legacy:
        affected_v2.add(slot["run_id"])
        job = ledger.job(slot["job_id"]) if slot["job_id"] else ledger.job_by_key(slot["slot_key"])
        summary = None
        status, reason = "cancelled", "scheduled_methods_upgraded"
        if job:
            if job["status"] not in TERMINAL:
                ledger.retire(job["job_id"])
                job = ledger.job(job["job_id"])
            config = slot["snapshot"]["layered_config"]
            baseline_id = config.get("baseline_ids", {}).get(str(slot["registry_channel_id"]))
            try:
                summary = integrity.slot_summary(slot, job, get_strategy(job["strategy"]["strategy_id"]),
                            {**config, "baseline_id": baseline_id}, job["target_snapshot"])
            except (ValueError, KeyError):
                summary = old_summary(job)
                status, reason = "partially_completed", "legacy_publication_incompatible"
            else:
                summary["request_errors"] = sum(r.get("status", "completed") not in {"completed", "success", "ok"} for r in job["results"])
                if job["status"] in TERMINAL and job["status"] != "cancelled":
                    status, reason = job["status"], job["reason"]
        with get_registry().connect() as conn:
            conn.execute("UPDATE integrity_occurrences SET status=?,reason=?,summary_json=COALESCE(?,summary_json),job_id=COALESCE(?,job_id) WHERE slot_key=?",
                         (status, reason, storage.dumps(summary) if summary else None, job["job_id"] if job else None, slot["slot_key"]))
    with get_registry().connect() as conn:
        conn.execute("UPDATE integrity_timetable_controls SET enabled=0")



    for run_id in affected_v2:
        rows = slots(run_id, legacy=True)
        keys = ("planned", "attempted", "valid", "invalid", "unknown", "not_run")
        counters = {k: sum(r["summary"].get(k, len(get_strategy(manifest_id(r["method"])).probes) if k in {"planned", "not_run"} else 0) for r in rows) for k in keys}
        with storage.cursor() as cur:
            cur.execute("UPDATE runs SET status=?,summary_json=?,notify_status='disabled',finished_at=? WHERE id=? AND status IN ('pending','running')",
                ("completed" if all(r["status"] == "completed" for r in rows) else "incomplete",
                 storage.dumps({"plan_version": "layered-integrity-v2", **counters, "retired": True}), time.time(), run_id))


def synchronize_controls():
    """Converge interrupted save/pause/delete mirrors from committed schedules."""
    retire_legacy()
    schedules = {s["id"]: s for s in storage.list_schedules()}
    affected_schedules = set()
    with get_registry().connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ids = {r[0] for r in conn.execute("SELECT schedule_id FROM integrity_sampling_controls")}
        ids |= {i for i, s in schedules.items() if s["plan_version"] == VERSION}
        for schedule_id in ids:
            current = storage.get_schedule(schedule_id)
            if current is None or current["plan_version"] != VERSION:
                disable_control(conn, schedule_id)
                affected_schedules.add(schedule_id)
                continue
            control = conn.execute("SELECT revision,enabled FROM integrity_sampling_controls WHERE schedule_id=?", (schedule_id,)).fetchone()
            if control is None or control["revision"] != current["updated_at"] or bool(control["enabled"]) != bool(current["enabled"]):
                affected_schedules.add(schedule_id)
                validate_config(current["layered_config"])
                write_control(conn, schedule_id, current["updated_at"], current["enabled"], current["timezone"], current["layered_config"])
                for row in conn.execute("SELECT * FROM integrity_sampling_occurrences WHERE schedule_id=? AND status IN ('pending','running')", (schedule_id,)).fetchall():
                    restored = conn.execute("SELECT * FROM integrity_sampling_controls WHERE schedule_id=?", (schedule_id,)).fetchone()
                    if not selected(restored, row):
                        if row["job_id"]:
                            conn.execute("UPDATE integrity_jobs SET cancel_requested=1,status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END WHERE job_id=?", (row["job_id"],))
                        if row["status"] == "pending":
                            conn.execute("UPDATE integrity_sampling_occurrences SET status='cancelled',reason='time_removed' WHERE slot_key=?", (row["slot_key"],))
            # Both saves can commit before the API reconciles its occurrences.
            # An already-matching disabled mirror still needs this idempotent
            # cancellation on restart; completed evidence is left untouched.
            if not current["enabled"]:
                disable_control(conn, schedule_id)
                affected_schedules.add(schedule_id)
        known_runs = {r[0] for schedule_id in affected_schedules for r in conn.execute("SELECT run_id FROM integrity_sampling_days WHERE schedule_id=? AND archived=0", (schedule_id,))}
    # A crash can leave the source aggregate running after its Registry slots
    # have already been cancelled. Refresh only active, attached parents after
    # the control transaction commits, including deleted/changed-version plans.
    if not known_runs:
        return
    with storage.cursor() as cur:
        active_runs = [r[0] for r in cur.execute("SELECT id FROM runs WHERE source='timetable-v3' AND status IN ('pending','running')") if r[0] in known_runs]
    from .timetable_executor import refresh_run
    for run_id in active_runs:
        refresh_run(run_id)


def send_guard(slot):
    def guard(conn, job, request):
        row = conn.execute("SELECT * FROM integrity_sampling_occurrences WHERE slot_key=?", (slot["slot_key"],)).fetchone()
        control = conn.execute("SELECT * FROM integrity_sampling_controls WHERE schedule_id=?", (slot["schedule_id"],)).fetchone()
        day = conn.execute("SELECT * FROM integrity_sampling_days WHERE run_id=?", (slot["run_id"],)).fetchone()
        current = storage.get_schedule(slot["schedule_id"])
        if (row is None or control is None or current is None or not current["enabled"] or current["plan_version"] != VERSION or current["updated_at"] != control["revision"]
                or day["cancelled"] or row["status"] in {"cancelled", "skipped", "expired"} or not selected(control, row)):
            raise ExecutionStopped("cancelled", "schedule_time_cancelled")
        # This hook runs after the shared transport capacity is acquired. A
        # higher-priority occurrence may have become due while we were waiting.
        candidates = conn.execute("""SELECT o.*,c.config_json,c.enabled,c.timezone FROM integrity_sampling_occurrences o
            JOIN integrity_sampling_days d ON d.run_id=o.run_id
            JOIN integrity_sampling_controls c ON c.schedule_id=o.schedule_id
            LEFT JOIN integrity_sampling_occurrences h ON h.slot_key=o.dependency
            WHERE o.status='pending' AND o.due<=? AND o.deadline>? AND d.cancelled=0
            AND (o.dependency IS NULL OR (h.status='completed' AND json_extract(h.summary_json,'$.health_pass')=1))
            ORDER BY o.priority,o.deadline,o.last_probe,o.registry_channel_id,o.due LIMIT 64""", (time.time(), time.time()))
        order = lambda r: (r["priority"], r["deadline"], r["last_probe"], r["registry_channel_id"], r["due"])
        for other in candidates:
            # Priority fencing is scoped to one multiplier group.  A pending
            # probe from another group must not invalidate a permit selected by
            # the independent-group dispatcher.
            if other["registry_channel_id"] != slot["registry_channel_id"]:
                continue
            if order(other) >= order(row):
                break
            if selected(other, other):
                raise ExecutionStopped("yielded", "higher_priority_ready")
        config = json.loads(control["config_json"])
        bound = config["target_bindings"].get(f"{slot['registry_channel_id']}:{slot['model']}:{slot['protocol']}")
        frozen = json.loads(job["target_json"])
        if not bound or any(frozen.get(k) != value for k, value in bound.items()):
            raise ExecutionStopped("rejected", "schedule_target_changed")
        if not conn.execute("SELECT 1 FROM integrity_attempts WHERE job_id=?", (job["job_id"],)).fetchone():
            channel = get_registry().public(conn.execute("SELECT * FROM channels WHERE id=?", (slot["registry_channel_id"],)).fetchone())
            snapshot = json.loads(row["snapshot_json"])
            snapshot["layered_config"].setdefault("channel_names", {})[str(channel["id"])] = channel["name"]
            snapshot["layered_config"].setdefault("channel_multipliers", {})[str(channel["id"])] = channel["multiplier"]
            conn.execute("UPDATE integrity_sampling_occurrences SET snapshot_json=? WHERE slot_key=?", (storage.dumps(snapshot), slot["slot_key"]))
        return json.loads(day["limits_json"])
    return guard


def daily_limits(conn, schedule_id, day, control=None):
    """Estimate the fixed graph for previews/accounting, never a sending cap."""
    control = control or conn.execute("SELECT * FROM integrity_sampling_controls WHERE schedule_id=?", (schedule_id,)).fetchone()
    limits = {k: 0 for k in request_limits("modeltrace")}
    # Retain consumed and unknown estimates across revisions in the same ledger.
    for row in conn.execute("SELECT o.*, (SELECT COUNT(*) FROM integrity_attempts a WHERE a.job_id=o.job_id) AS attempts, (SELECT COALESCE(SUM(input_cap),0) FROM integrity_attempts a WHERE a.job_id=o.job_id) AS input_used, (SELECT COALESCE(SUM(output_cap),0) FROM integrity_attempts a WHERE a.job_id=o.job_id) AS output_used FROM integrity_sampling_occurrences o WHERE schedule_id=? AND budget_date=?", (schedule_id, day)):
        caps = request_limits(row["method"]) if selected(control, row) and row["reason"] not in {"not_scheduled_before_save", "duplicate_occurrence"} else {"max_requests": row["attempts"], "max_input_tokens": row["input_used"], "max_output_tokens": row["output_used"]}
        for key in limits:
            limits[key] += caps[key]
    return limits


def budget_key(schedule_id):
    return f"sampling-v3:{schedule_id}"
