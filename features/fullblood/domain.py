"""Shared product questions and evidence rules for the three-step scheduled check."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from xml.etree import ElementTree

INTERVAL = 1800
WINDOW = 1590
RETENTION = 7 * 86400
ATTEMPTS = 1
LEGACY_RECHECK_WINDOW = 600
RECHECK_WINDOW = 960
TIMEOUT = 135
DRAWING_TIMEOUT = 300
DRAWING_OUTPUT = 32768
CANDY_OUTPUT = 8192
V2_DRAWING_OUTPUT = 8192
DEFAULT_MODELS = ("gpt-6.3-astra", "gpt-6.2-sol")
ZONE = timezone(timedelta(hours=8))
QUESTION_FILE = Path(__file__).with_name("questions.json")
PELICAN, RANDOM, CANDY = json.loads(QUESTION_FILE.read_text(encoding="utf-8"))
DRAWINGS = [
    {"id": "drawing-pelican", "title": "鹈鹕骑自行车", "difficulty": "drawing",
     "max_tokens": DRAWING_OUTPUT, "prompt": PELICAN},
    {"id": "drawing-random", "title": "随机骑乘", "difficulty": "drawing",
     "max_tokens": DRAWING_OUTPUT, "prompt": RANDOM},
]
QUESTIONS = [*DRAWINGS, {"id": "candy", "title": "糖果题", "difficulty": "hard",
                         "max_tokens": CANDY_OUTPUT, "prompt": CANDY}]


def timeout_seconds(question):
    return DRAWING_TIMEOUT if question.get("difficulty") == "drawing" else TIMEOUT


def contract(*, legacy=False, previous=False):
    # Keep both historical hashes exact. Already confirmed requests must never inherit a higher cap.
    old = legacy or previous
    limit = V2_DRAWING_OUTPUT if old else DRAWING_OUTPUT
    return {"version": 2 if old else 3, "interval_seconds": INTERVAL, "window_seconds": WINDOW,
            "retention_days": RETENTION // 86400, "max_attempts": ATTEMPTS,
            "max_retries_per_channel": 0, "timeout_seconds": TIMEOUT,
            **({} if legacy else {"drawing_timeout_seconds": DRAWING_TIMEOUT}),
            "models": DEFAULT_MODELS, "protocols": ["responses", "openai", "anthropic"],
            "recheck": {"after_seconds": INTERVAL, "window_seconds": LEGACY_RECHECK_WINDOW if legacy else RECHECK_WINDOW,
                        "requests": len(DRAWINGS), "output_limit": limit * len(DRAWINGS)},
            "reasoning_effort": "low", "max_output_tokens": limit,
            **({} if old else {"candy_max_output_tokens": CANDY_OUTPUT,
                                "output_limit_per_day": sum(q["max_tokens"] for q in QUESTIONS) * (86400 // INTERVAL)}),
            "questions": [{"id": q["id"], "title": q["title"],
                           "sha256": sha256(q["prompt"].encode()).hexdigest()} for q in QUESTIONS]}


def fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def next_slot(now):
    return (int(now) // INTERVAL + 1) * INTERVAL


def period(now, date=None):
    """Exactly 48 half-hour slots, including the current one, even on a slot boundary."""
    if not date:
        return next_slot(now) - 86400, now
    start = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=ZONE).timestamp()
    if start > now or start + 86400 <= now - RETENTION:
        raise ValueError("日期不在保留范围")
    return max(start, now - RETENTION), min(start + 86400 - 1, now)


def _drawing(text):
    # A complete logo in an HTML page does not establish that the scene was drawn.
    match = re.search(r"<svg\b", text, re.I)
    creates_svg = re.search(r"<script\b", text, re.I) and (
        match or re.search(r"createElement(?:NS)?\s*\([^)]*['\"]svg['\"]", text, re.I))
    failure = ("review", "脚本绘图待预览") if creates_svg else ("generation_failed", "未识别完整 SVG")
    if not match:
        return failure
    multiple = re.search(r"<svg\b", text[match.end():], re.I) or re.search(r"<canvas\b", text, re.I)
    xml = ElementTree.XMLPullParser(events=("start", "end"))
    depth = 0
    try:
        xml.feed(text[match.start():])
        for event, node in xml.read_events():
            depth += 1 if event == "start" else -1
            if depth == 0:
                shapes = {"path", "rect", "circle", "ellipse", "line", "use", "polyline", "polygon", "text"}
                if not any(item.tag.split("}")[-1] in shapes for item in node.iter()):
                    return failure
                if multiple:
                    return "review", "包含多个画布，主画作待核"
                return "generated", "识别到 SVG"
    except (ElementTree.ParseError, ValueError):
        return "generation_failed", "SVG 结构不完整"
    return failure


def grade(question_id, answer):
    if question_id != "candy":
        return _drawing(answer)
    lines = answer.strip().splitlines()
    match = re.fullmatch(r"(?:答案\s*[:：]\s*)?([0-9]+)", lines[-1].strip()) if lines else None
    if not match:
        return "review", "末行待核"
    return ("correct" if match[1] == "21" else "wrong"), match[1][:32]


def outcome(question_id, state, answer, permitted):
    if state == "completed":
        return grade(question_id, answer) if permitted else ("skipped", "not_sent")
    if state in {"timeout", "network_error", "unknown"}:
        return state, state
    if state in {"empty_response", "refused", "incomplete", "truncated", "unexpected_output", "invalid_response"}:
        return "generation_failed", state
    return "error", state
