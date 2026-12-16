"""Bounded non-streaming probes with a final send permit and no automatic HTTP retries."""
from __future__ import annotations

import asyncio
import json
import socket

import httpx

from features.admission.evidence import response_output
from features.stability.app.egress import EgressDenied, validate_url
from features.admission import main as engine
from shared.channel_protocol import SECRET_PATTERN
from shared.network import SocketEgressDenied, guarded_transport, socket_egress_denied
from shared.redaction import scrub
from shared.registry import RegistryError

from . import domain

BODY_LIMIT = 1024 * 1024


def payload(model, question):
    return {"model": model, "input": [{"role": "user", "content": [
        {"type": "input_text", "text": question["prompt"]}]}], "stream": False,
        "store": False, "reasoning": {"effort": "low"}, "max_output_tokens": question["max_tokens"]}


def _snapshot(raw):
    text = raw.decode("utf-8-sig").strip()
    if not text.startswith(("data:", "event:", ":")):
        return json.loads(text)
    # Some relays stream despite stream=false. Only a single matching final snapshot is evidence.
    final = None
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        chunk = line[5:].strip()
        if chunk == "[DONE]":
            if final is None:
                raise ValueError("missing terminal")
            continue
        event = json.loads(chunk)
        if not isinstance(event, dict) or final is not None or event.get("error"):
            raise ValueError("invalid event")
        kind = event.get("type")
        if kind == "error":
            raise ValueError("upstream error")
        if kind in {"response.completed", "response.failed", "response.incomplete"}:
            final = event.get("response")
            if not isinstance(final, dict) or final.get("status") != kind.split(".")[1]:
                raise ValueError("conflicting terminal")
    return final


def _content(data, protocol):
    if data.get("error"):
        return "upstream_error", ""
    if protocol == "openai":
        choice, = data["choices"]
        message = choice["message"]
        if message.get("role", "assistant") != "assistant" or message.get("tool_calls"):
            return "unexpected_output", ""
        if message.get("refusal") or choice.get("finish_reason") == "content_filter":
            return "refused", ""
        text = engine._text_value(message.get("content"))
        if choice.get("finish_reason") == "length":
            return "truncated", text
        return ("completed" if choice.get("finish_reason") == "stop" else "incomplete"), text
    if protocol == "anthropic":
        if data.get("role") != "assistant" or data.get("type", "message") != "message":
            return "invalid_response", ""
        text = "".join(block["text"] for block in data["content"] if block["type"] == "text")
        if data.get("stop_reason") == "refusal":
            return "refused", text
        if data.get("stop_reason") == "max_tokens":
            return "truncated", text
        return ("completed" if data.get("stop_reason") in {"end_turn", "stop_sequence"} else "incomplete"), text
    if protocol == "gemini":
        choice, = data["candidates"]
        if choice.get("finishReason") == "SAFETY":
            return "refused", ""
        if choice["content"].get("role", "model") != "model":
            return "invalid_response", ""
        text = "".join(p.get("text", "") for p in choice["content"]["parts"] if not p.get("thought"))
        if choice.get("finishReason") == "MAX_TOKENS":
            return "truncated", text
        return ("completed" if choice.get("finishReason") == "STOP" else "incomplete"), text
    if protocol != "responses" or data.get("status") not in {"completed", "incomplete", "failed"}:
        return "invalid_response", ""
    if data["status"] == "failed":
        return "upstream_error", ""
    text, refused = response_output(data)
    details = data.get("incomplete_details")
    if data["status"] == "incomplete" and isinstance(details, dict) and details.get("reason") == "max_output_tokens":
        return "truncated", text
    if data["status"] == "incomplete" or data.get("incomplete_details"):
        return "incomplete", text
    if refused or data.get("refusal"):
        return "refused", text
    if any(item.get("type") not in ("message", "reasoning") for item in data.get("output", [])):
        return "unexpected_output", text
    return "completed", text


def parse(raw, secrets, protocol="responses"):
    try:
        data = _snapshot(raw)
        if not isinstance(data, dict):
            return "invalid_response", ""
        state, text = _content(data, protocol)
        answer = SECRET_PATTERN.sub("[REDACTED]", scrub(text or "", secrets))
        answer.encode("utf-8")
        if state == "completed" and not answer.strip():
            return "empty_response", ""
        return state, answer
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return "invalid_response", ""


def _endpoint(config):
    url = engine.endpoint_url(config)
    if config.protocol == "gemini":
        return url.removesuffix(":streamGenerateContent?alt=sse") + ":generateContent"
    return url


def wire_key(registry, channel):
    """Deduplicate effective requests without changing the frozen raw connection identity."""
    config = engine.EndpointConfig(**channel)
    try:
        url = str(httpx.URL(_endpoint(config)))
    except (ValueError, httpx.InvalidURL, UnicodeError):
        raise RegistryError("模型请求地址无效，请检查渠道配置") from None
    connection = registry.connection_fingerprint({"base_url": url, "api_key": config.api_key})
    return domain.fingerprint([connection, config.model])


def request_parts(channel, question):
    config = engine.EndpointConfig(**channel)
    if config.protocol != channel["protocol"]:
        raise ValueError("模型与协议不匹配")
    url = _endpoint(config)
    headers = {**engine.build_headers(config), "Accept": "application/json", "Accept-Encoding": "identity"}
    if config.protocol == "responses":
        return url, headers, payload(config.model, question)
    # All checks are stand-alone, with no extra system prompt.
    body = engine.build_payload(config, {**question, "difficulty": "drawing"})
    if config.protocol != "gemini":
        body["stream"] = False
        body.pop("stream_options", None)
        if question.get("difficulty") == "modeltrace":
            body["max_tokens"] = question["max_tokens"]
    return url, headers, body


async def send(channel, question, before_send):
    url, request_headers, body = request_parts(channel, question)
    try:
        await validate_url(url)
        async with httpx.AsyncClient(transport=guarded_transport(), trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(domain.timeout_seconds(question), connect=10)) as client:
            before_send()
            async with client.stream("POST", url, headers=request_headers, json=body) as response:
                if response.status_code != 200:
                    return f"http_{response.status_code}", ""
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    return "unsupported_encoding", ""
                raw = bytearray()
                async for part in response.aiter_raw():
                    if len(raw) + len(part) > BODY_LIMIT:
                        return "response_too_large", ""
                    raw.extend(part)
                return parse(raw, [channel["api_key"]], channel["protocol"])
    except EgressDenied as exc:
        # The shared preflight wraps a transient lookup failure in the same
        # exception as a policy block. Only the former is safe to retry.
        reason = exc.__cause__
        if isinstance(reason, socket.gaierror) and reason.errno == socket.EAI_AGAIN:
            return "network_error", ""
        return "egress_denied", ""
    except SocketEgressDenied:
        return "egress_denied", ""
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return "timeout", ""
    except httpx.HTTPError as exc:
        if socket_egress_denied(exc):
            return "egress_denied", ""
        if isinstance(exc, (httpx.NetworkError, httpx.RemoteProtocolError)):
            return "network_error", ""
        return "invalid_response", ""
