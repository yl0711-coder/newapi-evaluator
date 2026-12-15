"""Opt-in Feishu delivery. No model text, endpoint, credential or exception goes into a card."""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import os
import re
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from shared.feishu_notify import send_card, validate_webhook
from shared.network import guarded_transport

from . import modeltrace
from .domain import fingerprint

ENDPOINT = "https://open.feishu.cn/open-apis"
VERDICTS = {"pass": "通过", "concern": "存疑", "reject": "不通过"}
RESULTS = {"generated": "已生成，待看图", "review": "待人工查看", "generation_failed": "生成失败",
           "timeout": "超时", "network_error": "网络错误", "unknown": "请求结果未确认",
           "error": "请求异常", "skipped": "未测", "queued": "待测", "running": "请求中"}


def _id(text):
    return bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,160}", text))


@dataclass(frozen=True, repr=False)
class Config:
    app_id: str = ""
    secret: str = ""
    chat: str = ""
    encrypt: str = ""
    verification: str = ""
    reviewers: frozenset[str] = field(default_factory=frozenset)
    origin: str = ""
    webhook: str = ""
    base: str = ""
    summary: str = ""
    detail: str = ""

    @classmethod
    def load(cls):
        def env(key):
            return os.getenv("EVAL_FULLBLOOD_" + key, "").strip()
        return cls(env("APP_ID"), env("APP_SECRET"), env("CHAT_ID"), env("ENCRYPT_KEY"),
                   env("VERIFICATION_TOKEN"), frozenset(env("REVIEWERS").replace(",", " ").split()),
                   env("ORIGIN").rstrip("/"), "", env("BASE_TOKEN"), env("SUMMARY_TABLE"), env("DETAIL_TABLE"))

    def table_destination(self):
        if (self.secret and all(_id(v) for v in (self.app_id, self.base, self.summary, self.detail))
                and self.summary != self.detail):
            return fingerprint([self.app_id, self.base, self.summary, self.detail])
        return ""

    def interactive(self):
        return bool(self.chat.startswith("oc_") and _id(self.chat) and self.secret and _id(self.app_id)
                    and self.encrypt and self.verification and self.reviewers
                    and all(_id(v) and v.startswith("ou_") for v in self.reviewers))

    def delivery(self):
        try:
            parsed = urlsplit(self.origin)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                    or parsed.path or parsed.query or parsed.fragment or not re.fullmatch(
                        r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", self.origin) or parsed.port == 0):
                return "", ""
            if self.interactive():
                return "app", fingerprint([self.origin, self.app_id, self.chat, sorted(self.reviewers)])
            if self.webhook and not self.chat:
                return "webhook", fingerprint([self.origin, validate_webhook(self.webhook)])
        except ValueError:
            pass
        return "", ""


def current():
    from dataclasses import replace
    from features.stability.app import scheduler, storage
    config = Config.load()
    if config.origin and not config.chat:
        return replace(config, webhook=storage.get_setting(scheduler.WEBHOOK_KEY))
    return config


class Rejected(Exception):
    """Definite provider rejection. Never expose the provider response."""


class Client:
    def __init__(self, config, transport=None):
        self.config, self.transport = config, transport
        self.token, self.expires = "", 0

    async def api(self, path, body, *, method="POST", auth=True):
        headers = {"Accept-Encoding": "identity"}
        if auth:
            if time.monotonic() >= self.expires:
                data = await self.api("/auth/v3/tenant_access_token/internal",
                                      {"app_id": self.config.app_id, "app_secret": self.config.secret}, auth=False)
                token = data.get("tenant_access_token")
                if not isinstance(token, str) or not token.isascii() or not token.isprintable() or not token:
                    raise Rejected()
                self.token, self.expires = token, time.monotonic() + max(1, min(7000, int(data.get("expire", 60)) - 60))
            headers["Authorization"] = "Bearer " + self.token
        raw = await asyncio.wait_for(self._transfer(method, path, headers, body), timeout=15)
        data = json.loads(raw)
        if not isinstance(data, dict) or type(data.get("code")) is not int:
            raise ValueError("delivery_not_confirmed")
        if data["code"] != 0:
            raise Rejected()
        return data.get("data") if auth else data

    async def _transfer(self, method, path, headers, body):
        async with httpx.AsyncClient(
                transport=self.transport or guarded_transport(), trust_env=False, timeout=12,
                follow_redirects=False) as client:
            async with client.stream(method, ENDPOINT + path, headers=headers, json=body) as response:
                if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                    raise ValueError("delivery_not_confirmed")
                raw = bytearray()
                async for part in response.aiter_bytes():
                    if len(raw) + len(part) > 256 * 1024:
                        raise ValueError("response_too_large")
                    raw.extend(part)
                return raw

    async def notify(self, report):
        mode, _ = self.config.delivery()
        if not mode:
            raise Rejected()
        card = make_card(self.config, report)
        if mode == "webhook":
            await send_card(self.config.webhook, card, transport=self.transport)
            return ""
        result = await self.api("/im/v1/messages?receive_id_type=chat_id", {
            "receive_id": self.config.chat, "msg_type": "interactive", "uuid": str(uuid4()),
            "content": json.dumps(card, ensure_ascii=False)})
        message = result["message_id"]
        if not _id(message) or not message.startswith("om_"):
            raise ValueError("delivery_not_confirmed")
        return fingerprint(message)


def make_card(config, report):
    def plain(text):
        return {"tag": "plain_text", "content": text}

    lines = [f"准入任务 #{report['task_id']} · 复测 #{report['id']}"]
    trace = report.get("trace")
    if trace:
        verdict = modeltrace.LABELS.get(trace["state"], "无法判定")
        prediction = " · 候选 " + trace["predicted"] if trace.get("predicted") else ""
        lines.append(f"ModelTrace v6 · {verdict}{prediction}")
        if trace["expected"]:
            lines.append(f"预期 {trace['expected']} · 有效 {trace['valid']}/3 · 请求 {trace['requests']} 次")
        lines.append("行为样本仅供参考，无法认证模型身份。")
    for result in report["results"]:
        ms = result.get("elapsed_ms")
        duration = f" · {ms / 1000:.1f} 秒" if ms is not None else ""
        lines.append(result["title"] + " · " + RESULTS.get(result["state"], "未测") + duration)
    complete = all(r["state"] in {"generated", "review"} for r in report["results"])
    lines.append(("请核验画质和骑乘关系。" if complete else "画作不全，请核对指纹与执行记录。") +
                 "审核不会自动上线渠道。")
    actions = [{"tag": "button", "text": plain("核验两幅画作" if complete else "查看复测详情"), "type": "primary",
                "url": f"{config.origin}/fullblood/#recheck={report['id']}"}]
    if config.interactive() and report.get("review", "pending") == "pending":
        for key, label in VERDICTS.items():
            if key == "pass" and not complete:
                continue
            actions.append({"tag": "button", "text": plain(label),
                            "value": {"recheck": str(report["id"]), "verdict": key}})
    return {"config": {"wide_screen_mode": True}, "header": {"template": "blue", "title": plain("Eval · 绘图复测待核验")},
            "elements": [{"tag": "div", "text": plain("\n".join(lines))}, {"tag": "action", "actions": actions}]}


def callback(config, headers, body, now, apply_review):
    """Encrypted Feishu v2 cards. No untrusted URL, token, user ID or role grants workbench access."""
    if not config.interactive() or len(body) > 65536:
        raise ValueError()
    stamp, nonce = headers.get("x-lark-request-timestamp", ""), headers.get("x-lark-request-nonce", "")
    digest = hashlib.sha256((stamp + nonce + config.encrypt).encode() + body).hexdigest()
    # Feishu excludes URL verification from the event-signature protocol. It may only
    # echo an encrypted, token-verified challenge. All state changes require a signature.
    signature = headers.get("x-lark-signature", "")
    if signature and (not re.fullmatch(r"[0-9]{10}", stamp) or abs(now - int(stamp)) > 300
                      or not 1 <= len(nonce) <= 256 or not hmac.compare_digest(digest, signature)):
        raise ValueError()
    data = base64.b64decode(json.loads(body)["encrypt"], validate=True)
    aes = Cipher(algorithms.AES(hashlib.sha256(config.encrypt.encode()).digest()), modes.CBC(data[:16])).decryptor()
    unpad = padding.PKCS7(128).unpadder()
    event = json.loads(unpad.update(aes.update(data[16:]) + aes.finalize()) + unpad.finalize())
    if event.get("type") == "url_verification":
        if not hmac.compare_digest(event["token"], config.verification) or not _id(event["challenge"]):
            raise ValueError()
        return {"challenge": event["challenge"]}
    if not signature:
        raise ValueError()
    header, detail = event["header"], event["event"]
    context, operator = detail["context"], detail["operator"]["open_id"]
    if (event["schema"] != "2.0" or header["event_type"] != "card.action.trigger"
            or not hmac.compare_digest(header["token"], config.verification) or header["app_id"] != config.app_id
            or context["open_chat_id"] != config.chat or operator not in config.reviewers
            or not _id(header["event_id"]) or detail["action"]["tag"] != "button"):
        raise ValueError()
    value = detail["action"]["value"]
    if value["verdict"] not in VERDICTS or not re.fullmatch(r"[1-9]\d{0,17}", value["recheck"]):
        raise ValueError()
    apply_review(int(value["recheck"]), value["verdict"], "飞书 · " + fingerprint(operator)[:8],
                 message=fingerprint(context["open_message_id"]), event=fingerprint(header["event_id"]),
                 destination=config.delivery()[1])
    return {"toast": {"type": "success", "content": "已记录审核结果。同步渠道仍需手动勾选。"}}
