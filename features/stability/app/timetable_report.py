"""Body-free channel/time tables derived from each occurrence's frozen evidence."""
from __future__ import annotations

import time
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

from shared.registry import get_registry
from . import timetable
from .round_cards import question_issue
from .timetable_contract import manifest_id
from features.integrity.conclusions import conclusion
from features.integrity.strategies import get_strategy

METHOD_LABELS = {"canary": "Canary", "modeltrace": "ModelTrace", "nerfed": "Nerfed", "nerfed-api": "Nerfed API"}
V3_METHOD_LABELS = {"modeltrace": "糖果题", "nerfed": "算法策略题"}


def method_label(method):
    """Return the stable report label while preserving unknown legacy names."""
    return METHOD_LABELS.get(method, str(method))


def method_result(slot):
    if slot is None:
        return {"label": "未安排", "state": "not_scheduled", "planned": 0}
    summary, score = slot["summary"], slot["summary"].get("score", {})
    strategy_id = manifest_id(slot["method"]) if slot["slot_key"].startswith("sampling-v3:") else slot["method"]
    planned = summary.get("planned") or len(get_strategy(strategy_id).probes)
    result = {"question_result": summary.get("question_result"), "planned": planned, "attempted": summary.get("attempted", 0), "valid": summary.get("valid", 0),
              "unknown": summary.get("unknown", 0), "not_run": summary.get("not_run", planned),
              "request_errors": summary.get("request_errors", 0), "physical_attempts": summary.get("physical_attempts", summary.get("attempted", 0)), "score": score, "status": slot["status"],
              "reason": slot["reason"], "baseline_id": summary.get("baseline_id"),
              "slot_key": slot["slot_key"], "sampling_started_at": summary.get("sampling_started_at"),
              "sampling_finished_at": summary.get("sampling_finished_at"), "scheduled_at_utc": slot.get("due"), "fees": summary.get("fees", {})}
    result["manifest_hash"] = score.get("manifest_hash") or summary.get("manifest_hash")
    target_snapshot = slot.get("target_snapshot") or {}
    parts = tuple(target_snapshot.get(key) for key in ("connection_fingerprint", "mapping_revision", "model", "protocol"))
    result["target_identity"] = parts if all(parts) else None
    if slot["status"] in {"pending", "running"} and time.time() < slot.get("deadline", 0):
        if result["attempted"]:
            return {**result, "label": f"采样中 · 已尝试 {result['attempted']}/{planned}", "state": "sampling"}
        return {**result, "label": "待采样", "state": "waiting"}
    if (slot["status"] != "completed" or result["attempted"] != planned or result["unknown"] or result["not_run"]):
        return {**result, "label": "未完成 / 未测", "state": "incomplete"}
    grade = result["question_result"]
    if grade:
        issue = question_issue(slot["method"], slot["status"], grade)
        label = issue or "通过"
        if grade.get("candy_total") is not None:
            label += f"（回答 {grade['candy_total']}）"
        return {**result, "label": label, "state": "review" if issue else "observed"}
    if result["request_errors"]:
        return {**result, "label": "请求异常，需复核", "state": "review"}
    if slot["method"] in {"modeltrace", "nerfed"} and not slot["slot_key"].startswith("sampling-v3:"):
        if score.get("source_verdict") == "MISMATCH":
            return {**result, "label": "指纹差异，需复核", "state": "review"}
        if score.get("status") == "scored" and score.get("prediction") == "gpt-6-astra":
            return {**result, "label": "与 Astra 参考相近（未校准）", "state": "observed"}
        return {**result, "label": "样本不足 / 结果不明确", "state": "review"}
    correct = score.get("correct", sum(bool(v) for v in score.get("outcomes", {}).values()))
    result["current_score"] = f"{correct}/{planned}"
    families = (score.get("comparison") or {}).get("families", [])
    family_rows = families.values() if isinstance(families, dict) else families
    local_loss = any(v.get("multiplicity_adjusted_status") == "degraded" for v in family_rows)
    paired = bool(result["baseline_id"]) and len(score.get("outcomes", {})) == planned
    if paired and score.get("status") == "degraded":
        return {**result, "label": f"{correct}/{planned} · 疑似能力下降", "state": "degraded"}
    if paired and local_loss:
        return {**result, "label": f"{correct}/{planned} · 局部能力下降线索", "state": "degraded"}
    if score.get("status") in {"current_only", "invalid_comparison", "incomplete"} or not paired:
        return {**result, "label": f"{correct}/{planned} · 参照不足", "state": "reference_missing"}
    if score.get("status") == "no_detected_degradation":
        return {**result, "label": f"{correct}/{planned} · 未检出下降", "state": "observed"}
    return {**result, "label": f"{correct}/{planned} · 变化未确认，需复核", "state": "review"}


from .cross_round import compare as cross_round_result


def occurrence_comparison(slot, result=None):
    """Shared read-only fallback for history that predates persisted comparisons."""
    if not slot.get("schedule_id") or not slot.get("slot_key", "").startswith("sampling-v3:"):
        return {"status": "unavailable", "baseline_due": None}
    with get_registry().connect() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='integrity_sampling_occurrences'").fetchone():
            return {"status": "unavailable", "baseline_due": None}
        row = conn.execute(
            """SELECT o.* FROM integrity_sampling_occurrences o
               JOIN integrity_sampling_days d ON d.run_id=o.run_id AND d.archived=0
               WHERE o.schedule_id=? AND o.registry_channel_id=? AND o.model=? AND o.protocol=?
                 AND o.method=? AND o.due<? AND o.status='completed'
               ORDER BY o.due DESC LIMIT 1""",
            (slot["schedule_id"], slot["registry_channel_id"], slot["model"], slot["protocol"],
             slot["method"], slot["due"])).fetchone()
    return cross_round_result(result or method_result(slot), method_result(timetable.decode(row)) if row else None,
                              require_identity=True)


def table_rows(slots):
    grouped = {}
    for slot in timetable.canonical_slots(slots):
        if slot["method"] not in {"canary", "modeltrace", "nerfed"}:
            continue
        key = (slot["run_id"], slot["due"], slot["registry_channel_id"], slot.get("model", ""), slot.get("protocol", ""))
        grouped.setdefault(key, {})[slot["method"]] = slot
    rows = []
    labels = {"degraded": "疑似能力下降", "review": "需复核", "reference_missing": "参照不足", "incomplete": "未完成 / 未测", "observed": "正常观测", "waiting": "待采样", "sampling": "采样中"}
    ordered_groups = sorted(grouped.items(), key=lambda item: item[0][1])
    previous_by_target = {}
    for (_, due, channel_id, model, protocol), methods in ordered_groups:
        example = next(iter(methods.values()))
        snapshot = example["snapshot"]
        timezone = snapshot["timezone"]
        zone = ZoneInfo(timezone)
        method_names = timetable.METHODS if example["slot_key"].startswith("sampling-v3:") else ("canary", "modeltrace")
        results = {m: method_result(methods.get(m)) for m in method_names}
        target = (example.get("schedule_id", 0), channel_id, model, protocol)
        previous = previous_by_target.get(target)
        for method, result in results.items():
            raw = methods.get(method)
            if raw is not None and raw.get("schedule_id") and raw.get("slot_key", "").startswith("sampling-v3:"):
                saved = raw["summary"].get("cross_round")
                result["cross_round"] = (saved if raw["summary"].get("comparison_version") == 1 and saved
                                         else occurrence_comparison(raw, result))
            else:
                result["cross_round"] = cross_round_result(result, previous.get(method) if previous else None)
        previous_by_target[target] = results
        displays = []
        for method, slot in methods.items():
            config = slot["snapshot"]["layered_config"]
            name = config.get("channel_names", {}).get(str(channel_id), f"Registry {channel_id}")
            multiplier = config.get("channel_multipliers", {}).get(str(channel_id))
            results[method].update(channel_name=name, channel_multiplier=multiplier)
            displays.append((method, name, multiplier))
        names = {v[1] for v in displays}
        multipliers = {v[2] for v in displays}
        labeler = (lambda method: V3_METHOD_LABELS.get(method, method_label(method))) if example["slot_key"].startswith("sampling-v3:") else method_label
        channel_name = displays[0][1] if len(names) == 1 else " / ".join(f"{labeler(m)}: {n}" for m, n, _ in displays)
        multiplier = displays[0][2] if len(multipliers) == 1 else None
        states = {r["state"] for r in results.values()} - {"not_scheduled"}
        state = next((s for s in ("degraded", "review", "incomplete", "reference_missing", "sampling", "waiting", "observed") if s in states), "incomplete")
        starts = [r["sampling_started_at"] for r in results.values() if r.get("sampling_started_at") is not None]
        ends = [r["sampling_finished_at"] for r in results.values() if r.get("sampling_finished_at") is not None]
        start, end = min(starts) if starts else None, max(ends) if ends else None
        period = f"{datetime.fromtimestamp(start, zone).isoformat()} – {datetime.fromtimestamp(end, zone).isoformat()}" if start is not None and end is not None else "未采样"
        target_key = f"{channel_id}:{model}:{protocol}"
        target_meta = snapshot.get("layered_config", {}).get("target_meta", {}).get(target_key, {})
        group_meta = snapshot.get("layered_config", {}).get("group_meta", {}).get(str(channel_id), {})
        rows.append({"run_id": example["run_id"], "date": example["budget_date"], "timezone": timezone,
                     "scheduled_at": datetime.fromtimestamp(due, zone).isoformat(), "scheduled_at_utc": due,
                     "registry_channel_id": channel_id, "channel_name": channel_name,
                     "registry_group_id": channel_id, "group_family": group_meta.get("family", ""),
                     "group_families": group_meta.get("families", []),
                     "group_multiplier": group_meta.get("multiplier", multiplier),
                     "group_label": f"{group_meta.get('family') or '未标注家族'} · {group_meta.get('multiplier', multiplier) if group_meta.get('multiplier', multiplier) is not None else '?'}x",
                     "source_channel_name": group_meta.get("source_channel_name", channel_name),
                     "model": model, "protocol": protocol, "family": target_meta.get("family", ""),
                     "model_label": target_meta.get("label", model),
                     "channel_multiplier": multiplier, "method_multipliers": {m: v["channel_multiplier"] for m, v in results.items() if "channel_multiplier" in v},
                     "multiplier_basis": "用户配置的渠道倍率标记，未验证实际扣费",
                     "sampling_period": period, "sampling_started_at": start, "sampling_finished_at": end,
                     **results, "state": state,
                     "status": labels[state], "anomaly": state not in {"observed", "waiting", "sampling"}, "calibration_status": "unvalidated"})
        if method_names == timetable.METHODS:
            decision = conclusion(results)
            if any(r.get("question_result") for r in results.values()):
                grades = [r.get("question_result") or {} for r in results.values()]
                if any(r["state"] in {"waiting", "sampling"} for r in results.values()):
                    decision.update(state="sampling", label="采样中")
                elif any(not g.get("valid") for g in grades):
                    decision.update(state="incomplete", label="无法判定：未完整判分")
                elif all(g["correct"] for g in grades):
                    decision.update(state="observed", label="两题通过")
                else:
                    decision.update(state="review", label="、".join(
                        title for title, g in zip(("糖果题", "算法策略题"), grades) if not g["correct"]) + "答错")
                degraded = [name for name, result in (("糖果题", results.get("modeltrace")), ("算法策略题", results.get("nerfed")))
                             if result and result.get("cross_round", {}).get("status") == "degraded"]
                if degraded:
                    decision.update(state="degraded", label="跨轮疑似能力下降：" + "、".join(degraded))
                elif all(g.get("correct") is True for g in grades) and all(result.get("cross_round", {}).get("status") == "stable" for result in results.values()):
                    decision["cross_round"] = "stable"
                    decision["label"] = "两题通过 · 跨轮稳定"
            rows[-1].update(conclusion=decision, state=decision["state"], status=decision["label"],
                            anomaly=decision["state"] not in {"observed", "waiting", "sampling"})
        else:
            rows[-1]["conclusion"] = {"label": "历史记录 · " + rows[-1]["status"], "state": state}
    return sorted(rows, key=lambda r: (r["scheduled_at_utc"], r["registry_channel_id"], r["run_id"]))


def report(*, run_id=None, day=None, channel_id=None, anomalies_only=False):
    slots, empty = [], []
    with get_registry().connect() as conn:
        for table, days in (("integrity_sampling_occurrences", "integrity_sampling_days"),
                            ("integrity_occurrences", "integrity_timetable_days")):
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                continue
            filters = [f"EXISTS (SELECT 1 FROM {days} d WHERE d.run_id={table}.run_id AND d.archived=0)"]
            values = []
            for field, value in (("run_id", run_id), ("budget_date", day), ("registry_channel_id", channel_id)):
                if value is not None:
                    filters.append(field + "=?")
                    values.append(value)
            slots.extend(timetable.decode(r) for r in conn.execute("SELECT * FROM " + table + " WHERE " + " AND ".join(filters) + " ORDER BY due,registry_channel_id,run_id,method LIMIT 10001", values))
            empty.extend(dict(r) for r in conn.execute(f"SELECT d.run_id,d.budget_date FROM {days} d WHERE d.archived=0 AND NOT EXISTS (SELECT 1 FROM {table} o WHERE o.run_id=d.run_id)" + (" AND d.run_id=?" if run_id else " AND d.budget_date=?"), (run_id or day,)))
    slots.sort(key=lambda r: (r["due"], r["registry_channel_id"], r["run_id"], r["method"]))
    slots = slots[:10001]
    truncated = len(slots) > 10000
    # A raw SQL cap can cut one method or a channel group. Drop the complete
    # boundary group so absence never masquerades as an unscheduled method.
    if truncated:
        boundary = (slots[-1]["run_id"], slots[-1]["due"], slots[-1]["registry_channel_id"], slots[-1].get("model", ""), slots[-1].get("protocol", ""))
        slots = [s for s in slots if (s["run_id"], s["due"], s["registry_channel_id"], s.get("model", ""), s.get("protocol", "")) != boundary]
    rows = table_rows(slots)
    with get_registry().connect() as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='integrity_round_cards'").fetchone():
            notices = {(r[0],r[1]):r[2] for r in conn.execute(
                "SELECT c.run_id,c.due,c.state FROM integrity_round_cards c JOIN integrity_sampling_days d ON d.run_id=c.run_id WHERE d.archived=0 AND "
                + ("c.run_id=?" if run_id is not None else "d.budget_date=?"), (run_id if run_id is not None else day,))}
            for row in rows:
                row["round_card_status"] = notices.get((row["run_id"],row["scheduled_at_utc"]))
    counts = dict(Counter(r["status"] for r in rows))
    visible = [r for r in rows if r["anomaly"]] if anomalies_only else rows
    return {"rows": visible, "counts": counts, "total": len(rows), "displayed": len(visible),
            "empty_plans": empty if channel_id is None else [], "truncated": truncated,
            "period_basis": "本地许可至收到结果/停止等待；unknown 的上游结束未确认", "calibration_status": "unvalidated"}
