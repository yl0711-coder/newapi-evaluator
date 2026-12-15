"""Two text-only tables. One serialized writer per database, never re-run a test to repair a table."""
from __future__ import annotations

import asyncio
from datetime import datetime
import re

from . import domain, feishu, modeltrace
from .ledger import DETAIL, SUMMARY

TABLES = {"summary": "渠道进度", "detail": "测试明细"}
STATES = {"untested": "未测", "not_submitted": "未提交", "queued": "排队", "running": "测试中",
          "succeeded": "已完成", "failed": "失败", "cancelled": "已取消", "rejected": "未受理",
          "waiting_credentials": "待补原密钥", "scheduled": "已预约", "completed": "已结束",
          "mismatch": "指纹偏离，已停图", "expired": "已过期", "unknown": "结果未确认", "target_changed": "连接已变更",
          "pending": "待人工审核", "": "", **feishu.VERDICTS}


def stamp(value):
    return datetime.fromtimestamp(value, domain.ZONE).strftime("%Y-%m-%d %H:%M:%S") if value else ""


def fields(row, external_id):
    def number(key):
        return str(row[key]) if row.get(key) is not None else ""

    def state(key):
        return STATES.get(row.get(key) or "", "未确认")

    return {
        "记录标识": external_id, "渠道": row.get("channel", ""), "分组": row.get("group_name", ""),
        "提供方": row.get("provider", ""), "倍率": number("multiplier"), "模型": row.get("model") or "待选模型",
        "登记时间": stamp(row.get("created_at")), "准入": state("state"), "测试时间": stamp(row.get("tested_at")),
        "任务编号": number("task_id"), "协议": row.get("protocol") or "", "轮数": number("rounds"),
        "绘图专项": ("开启" if row.get("drawings") else "关闭") if row.get("attempt_id") else "",
        "正式轮成功返回": f"{row['ok']}/{row['planned']}" if row.get("ok") is not None else "",
        "准入报告编号": number("report_id"), "复测": state("recheck"), "预约时间": stamp(row.get("due")),
        "复测编号": number("recheck_id"), "鹈鹕": feishu.RESULTS.get(row.get("first"), ""),
        "随机骑乘": feishu.RESULTS.get(row.get("second"), ""), "人工审核": state("review"),
        "审核时间": stamp(row.get("reviewed")), "审核来源": row.get("reviewer") or "",
        "同步": "已同步" if row.get("channel_id") else "未同步", "渠道编号": number("channel_id"),
        "同步时间": stamp(row.get("synced")),
        "ModelTrace v6": modeltrace.LABELS.get(row.get("trace_state"), ""),
        "指纹候选": row.get("trace_model") or "", "指纹有效样本": number("trace_valid"),
        "指纹请求数": number("trace_requests"),
    }


def table_body(name):
    return {"table": {"name": name, "default_view_name": "全部",
                      "fields": [{"field_name": key, "type": 1} for key in fields({}, "")]}}


def valid_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", value):
        raise ValueError("invalid_identifier")
    return value


async def create_tables(client, save, *, folder=""):
    """Explicit CLI only. Checkpoint each confirmed id before making the next request."""
    body = {"name": "Eval 渠道测试与人工核验", "time_zone": "Asia/Shanghai"}
    if folder:
        body["folder_token"] = valid_id(folder)
    app = await client.api("/bitable/v1/apps", body)
    base = valid_id(app["app"]["app_token"])
    ids = {"BASE_TOKEN": base}
    save(ids)
    for key, name in TABLES.items():
        data = await client.api(f"/bitable/v1/apps/{base}/tables", table_body(name))
        ids[key.upper() + "_TABLE"] = valid_id(data["table_id"])
        save(ids)


async def upsert(client, job, row):
    config = client.config
    table_id = config.summary if job["kind"] == "summary" else config.detail
    path = f"/bitable/v1/apps/{valid_id(config.base)}/tables/{valid_id(table_id)}/records"
    marker = job["external_id"]
    record_id = job["record_id"]
    if not record_id:
        result = await client.api(path + "/search?page_size=2", {
            "field_names": ["记录标识"], "filter": {"conjunction": "and", "conditions": [
                {"field_name": "记录标识", "operator": "is", "value": [marker]}]}})
        items = result.get("items") or []
        if result.get("has_more") is not False or not isinstance(items, list) or len(items) > 1:
            raise ValueError("ambiguous_record")
        if items:
            record_id = valid_id(items[0]["record_id"])
    payload = {"fields": fields(row, marker)}
    if record_id:
        result = await client.api(path + "/" + valid_id(record_id), payload, method="PUT")
    else:
        result = await client.api(path + "?client_token=" + marker, payload)
    actual = valid_id(result["record"]["record_id"])
    if record_id and actual != record_id:
        raise ValueError("wrong_record")
    return actual


class Publisher:
    def __init__(self, ledger, client):
        self.ledger, self.client = ledger, client

    def recover(self):
        with self.ledger.store.connect(True) as db:
            db.execute("UPDATE publications SET status='pending' WHERE status='sending'")

    def claim(self):
        destination = self.client.config.table_destination()
        if not destination:
            return
        with self.ledger.store.connect(True) as db:
            item = db.execute("""SELECT * FROM publications WHERE destination=? AND status!='sending'
                AND sent<revision AND due<=? ORDER BY due,rowid LIMIT 1""",
                              (destination, self.ledger.clock())).fetchone()
            if not item:
                return
            query = SUMMARY if item["kind"] == "summary" else DETAIL
            row = db.execute(f"SELECT * FROM ({query}) WHERE row_id=?", (item["item"],)).fetchone()
            db.execute("UPDATE publications SET status='sending' WHERE kind=? AND item=?", (item["kind"], item["item"]))
            return dict(item), dict(row)

    async def drain(self, limit=30):
        for _ in range(limit):
            claimed = self.claim()
            if not claimed:
                return
            job, row = claimed
            try:
                record_id = await upsert(self.client, job, row)
            except Exception:
                with self.ledger.store.connect(True) as db:
                    db.execute("""UPDATE publications SET status='failed',errors=errors+1,due=?
                                  WHERE kind=? AND item=?""",
                               (self.ledger.clock() + min(3600, 30 * 2**min(job["errors"], 7)),
                                job["kind"], job["item"]))
                return
            with self.ledger.store.connect(True) as db:
                db.execute("""UPDATE publications SET record_id=?,sent=?,errors=0,
                    status=CASE WHEN revision=? THEN 'sent' ELSE 'pending' END WHERE kind=? AND item=?""",
                    (record_id, job["revision"], job["revision"], job["kind"], job["item"]))
            await asyncio.sleep(0.25)
