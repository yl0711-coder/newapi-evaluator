"""One Feishu card report per scheduled time, with durable page claims."""
import asyncio
import json
import re
import time

import httpx

from shared.feishu_notify import send_card
from shared.registry import get_registry, RegistryError
from shared.redaction import scrub
from . import storage, timetable

SECTIONS = ("糖果数不为 21", "策略判断错误", "糖果取法错误", "算法理由错误", "唯一性判断错误", "格式不合规", "请求异常或未测")


def freeze_labels(registry, config):
    labels = {}
    for key in config.get("target_bindings", {}):
        group, model, _ = timetable.decode_target_key(key)
        meta = config.get("group_meta", {}).get(str(group), {})
        ratio = meta.get("multiplier", "?")
        label = f"#{group} · {ratio}x"
        try:
            channel = registry.get(group, secret=True)
            family = config.get("target_meta", {}).get(key, {}).get("family") or ""
            label = scrub(f"{channel['name']} · {family} · {label} · {model}", [channel["api_key"]])
            label = re.sub(r"https?://\S+", "[地址]", label, flags=re.I)
        except (KeyError, RegistryError):
            pass
        labels[key] = " ".join(label.split())[:200]
    return labels


def question_issue(method, status, result):
    if status != "completed" or not result.get("valid"):
        return SECTIONS[5] if result.get("invalid_reason") == "answer_format" else SECTIONS[6]
    if method == "modeltrace":
        if result.get("count_correct") is False:
            return SECTIONS[0]
        if not result.get("allocation_correct"):
            return SECTIONS[2]
    else:
        if result.get("strategy_correct") is False:
            return SECTIONS[1]
        if not result.get("reason_correct"):
            return SECTIONS[3]
        if result.get("unique_correct") is False:
            return SECTIONS[4]
    return None


def cards(slots):
    first = slots[0]
    sections = {key: [] for key in SECTIONS}
    cross_loss = []
    for slot in slots:
        group = slot["registry_channel_id"]
        key = f"{group}:{slot['model']}:{slot['protocol']}"
        identity = slot["snapshot"].get("card_labels", {}).get(key, f"倍率分组 #{group}")
        summary = slot["summary"]
        result = summary.get("question_result", {})
        candy = slot["method"] == "modeltrace"
        topic = "糖果题" if candy else "算法策略题"
        issue = question_issue(slot["method"], slot["status"], result)
        comparison = summary.get("cross_round") if summary.get("comparison_version") == 1 else None
        if comparison is None and slot.get("slot_key"):
            from .timetable_report import occurrence_comparison
            comparison = occurrence_comparison(slot)
        if (comparison or {}).get("status") == "degraded":
            baseline = comparison.get("baseline_due")
            cross_loss.append(identity + (f"（基线 {baseline}）" if baseline is not None else "（基线未知）"))
        if issue is not None:
            if issue == SECTIONS[0]:
                value = result.get("candy_total")
                identity += f"（回答 {value if value is not None else '超出记录范围'}）"
            elif issue in SECTIONS[5:]:
                identity += f"（{topic}）"
            sections[issue].append(identity)
        if result.get("unique_correct") is False and issue != SECTIONS[4]:
            sections["唯一性判断错误"].append(identity)
    targets = {(s["registry_channel_id"],s["model"],s["protocol"]) for s in slots}
    summary = f"{first['budget_date']} {first['clock']} {first['snapshot']['timezone']} · 计划 #{first['schedule_id']} · {len(targets)} 个目标"
    overview = "　".join(f"{k} **{len(v)}**" for k,v in sections.items() if v) or "**全部通过**"
    if cross_loss:
        overview += f"　跨轮疑似下降 **{len(cross_loss)}**"
    def page():
        return {"header":{"template":"orange" if any(sections.values()) else "green",
                          "title":{"tag":"plain_text","content":"Eval 定时测试轮报"}},
                "elements":[{"tag":"div","text":{"tag":"lark_md","content":summary+"\n"+overview}}]}
    pages = [page()]
    for title, entries in [*sections.items(), ("跨轮疑似下降", cross_loss)]:
        for start in range(0,len(entries),8):
            block = {"tag":"div","text":{"tag":"plain_text","content":title+"\n"+"\n".join(entries[start:start+8])}}
            pages[-1]["elements"].append(block)
            if len(json.dumps(pages[-1],ensure_ascii=False).encode()) > 17000:
                pages[-1]["elements"].pop()
                pages.append(page())
                pages[-1]["elements"].append(block)
    if len(pages)>1:
        for i,card in enumerate(pages,1):
            card["header"]["title"]["content"] += f"（{i}/{len(pages)}）"
    return pages


async def deliver(now=None):
    now = time.time() if now is None else now
    registry = get_registry()
    with registry.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("""SELECT r.* FROM integrity_round_cards r
          JOIN integrity_sampling_days d ON d.run_id=r.run_id AND d.archived=0
          WHERE r.state='pending' AND r.due<=? AND NOT EXISTS (
          SELECT 1 FROM integrity_sampling_occurrences o WHERE o.run_id=r.run_id AND o.due=r.due
          AND o.status IN ('pending','running')) ORDER BY r.due LIMIT 1""",(now,)).fetchone()
        if not row:
            return
        key = (row["run_id"],row["due"])
        slots = list(timetable.canonical_slots(timetable.decode(s) for s in conn.execute("""SELECT * FROM integrity_sampling_occurrences
            WHERE run_id=? AND due=? ORDER BY registry_channel_id,model,protocol,method""",key)))
        slots = [s for s in slots if "card_labels" in s["snapshot"]]
        def target_key(slot):
            return slot["registry_channel_id"], slot["model"], slot["protocol"]
        sampled = {target_key(s) for s in slots if s["job_id"] or s["status"] not in {"cancelled", "skipped"}}
        slots = [s for s in slots if target_key(s) in sampled]
        hook = storage.get_setting("feishu_webhook")
        state = "sending" if hook and slots else "disabled"
        conn.execute("UPDATE integrity_round_cards SET state=? WHERE run_id=? AND due=?", (state,*key))
    if state != "sending":
        return
    try:
        pages = cards(slots)
        for index,card in enumerate(pages):
            await send_card(hook,card)
            with registry.connect() as conn:
                conn.execute("UPDATE integrity_round_cards SET sent_pages=? WHERE run_id=? AND due=?", (index+1,*key))
        state = "sent"
    except (ValueError,httpx.HTTPError):
        state = "failed_or_unconfirmed"
    with registry.connect() as conn:
        conn.execute("UPDATE integrity_round_cards SET state=? WHERE run_id=? AND due=?", (state,*key))


_task = None


def recover():
    timetable.init_tables()
    with get_registry().connect() as conn:
        conn.execute("UPDATE integrity_round_cards SET state='failed_or_unconfirmed' WHERE state='sending'")


def tick(now):
    global _task
    if _task is None or _task.done():
        if _task is not None:
            finished, _task = _task, None
            finished.result()
        _task = asyncio.create_task(deliver(now), name="stability-round-card")


async def stop():
    global _task
    if _task is not None:
        _task.cancel()
        await asyncio.gather(_task, return_exceptions=True)
        _task = None
