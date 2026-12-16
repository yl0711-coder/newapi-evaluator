"""Shared product questions and evidence rules for the three-step scheduled check."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from hashlib import sha256
from html.parser import HTMLParser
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


class _DrawingMarkup(HTMLParser):
    """Find candidate SVG spans, ignoring page chrome, scripts and definition-only sprites."""
    _void = set("area base br col embed hr img input link meta param source track wbr".split())
    _ignore = set(("header footer button nav form template iframe object defs symbol clippath mask pattern "
                   "marker foreignobject").split())
    _shapes = set("path rect circle ellipse line use polyline polygon text".split())

    def __init__(self, text):
        super().__init__()
        self.lines = [0] + [m.end() for m in re.finditer("\n", text)]
        self.stack = []
        self.start = None
        self.has_shape = self.drawn = self.invalid = self.script = self.scene = False
        self.in_html = self.html_drawn = self.mismatched = False
        self.canvases = 0
        self.text = text

    def _offset(self):
        line, column = self.getpos()
        return self.lines[line-1] + column

    def handle_starttag(self, tag, attrs):
        if tag in self._void:
            return
        if len(self.stack) >= 80:
            raise ValueError("layout depth")
        a = {k:v or "" for k,v in attrs}
        hidden = (self.stack and self.stack[-1][1]) or tag in self._ignore or "hidden" in a or (
            a.get("role") in {"banner","toolbar","navigation","button"} or
            a.get("display") == "none" or a.get("visibility") == "hidden" or
            re.search(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", a.get("style",""), re.I))
        if self.start is None:
            if tag in {"html", "body", "main", "div", "figure", "section", "article"}:
                self.in_html = True
            hidden = hidden or re.search(r"(?:^|[\s_-])(?:icon|logo|brand|avatar|toolbar|sprite)(?:[\s_-]|$)",
                                         a.get("id","") + " " + a.get("class",""), re.I)
            if tag in {"svg","canvas"}:
                self.canvases += 1
            if tag == "svg" and not hidden:
                self.start = self._offset()
                self.scene = True
                self.has_shape = False
                self.mismatched = False
        if tag == "script" and not hidden:
            self.script = True
        if self.start is not None and not hidden and tag in self._shapes:
            self.has_shape = True
        self.stack.append((tag, bool(hidden)))

    def handle_endtag(self, tag):
        if tag in self._void:
            return
        if self.start is not None and self.stack[-1][0] != tag:
            self.mismatched = True
        for i in range(len(self.stack)-1, -1, -1):
            if self.stack[i][0] != tag:
                continue
            del self.stack[i:]
            if self.start is not None and not any(t == "svg" for t, _ in self.stack):
                end = self.text.find(">", self._offset())
                try:
                    ElementTree.fromstring(self.text[self.start:end+1])
                    self.drawn |= self.has_shape
                except (ElementTree.ParseError, ValueError):
                    # Inline SVG uses HTML parsing. Unquoted attributes, named HTML entities
                    # and implicit xlink bindings can render even when XML rejects them.
                    if self.in_html and self.has_shape and tag == "svg" and not self.mismatched:
                        self.html_drawn = True
                    else:
                        self.invalid = True
                self.start = None
            break


def _drawing(text):
    markup = _DrawingMarkup(text)
    try:
        markup.feed(text)
        markup.close()
    except (ValueError, AssertionError):
        return "generation_failed", "SVG 结构不完整"
    if any(tag == "script" for tag, _ in markup.stack):
        return "generation_failed", "脚本结构不完整"
    if markup.drawn:
        if markup.canvases > 1:
            return "review", "包含多个画布，主画作待核"
        return "generated", "识别到 SVG"
    if markup.html_drawn:
        return "review", "内嵌 SVG 按网页语法解析，画作待核"
    if markup.invalid or markup.start is not None:
        return "generation_failed", "SVG 结构不完整"
    if markup.script and (markup.scene or re.search(r"createElement(?:NS)?\s*\([^)]*['\"]svg['\"]", text, re.I)):
        return "review", "脚本绘图待预览"
    return "generation_failed", "未识别完整 SVG"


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
