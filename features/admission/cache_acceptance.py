"""Responses continuation-cache acceptance primitives.

This module is deliberately independent from the ordinary admission report.  It
only accepts native Responses terminal events and never treats an incomplete
stream as a zero cache hit.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


MODES = {"quick", "formal", "fixed_account"}
TERMINAL_OK = "completed"


@dataclass(frozen=True)
class UsageSample:
    turn_index: int
    kind: str
    status: str
    input_tokens: int | None
    cached_tokens: int | None
    cache_write_tokens: int | None
    usage_status: str
    error: str | None = None

    @property
    def valid(self) -> bool:
        return self.status == TERMINAL_OK and self.usage_status == "reported" and self.input_tokens is not None

    @property
    def abnormal_zero(self) -> bool:
        return self.kind == "continuation" and self.valid and self.cached_tokens == 0


def parse_completed_event(event: dict[str, Any], turn_index: int, kind: str) -> UsageSample:
    """Parse one final ``response.completed`` event without clamping values."""
    if not isinstance(event, dict) or (event.get("type") != "response.completed" and not isinstance(event.get("cache_metrics"), dict)):
        return UsageSample(turn_index, kind, "incomplete", None, None, None, "missing", "missing_terminal")
    response = event.get("response")
    projected = event.get("cache_metrics")
    if isinstance(projected, dict) and event.get("response_status", event.get("finish_reason")) == TERMINAL_OK:
        total = projected.get("input_tokens")
        cached = projected.get("cache_hit_input_tokens")
        if type(total) is int and total > 0 and type(cached) is int and 0 <= cached <= total:
            return UsageSample(turn_index, kind, TERMINAL_OK, total, cached,
                               _nonnegative_int(projected.get("cache_write_input_tokens")), "reported")
        if type(total) is int and total > 0 and projected.get("cache_status") == "unavailable":
            return UsageSample(turn_index, kind, TERMINAL_OK, total, None, None, "missing", "missing_cached_tokens")
    if not isinstance(response, dict):
        return UsageSample(turn_index, kind, "incomplete", None, None, None, "missing", "invalid_response")
    status = response.get("status")
    if status != TERMINAL_OK:
        return UsageSample(turn_index, kind, str(status or "failed"), None, None, None, "unavailable", "non_completed")
    # Accept both the native terminal event and the redacted event projection
    # emitted by Eval's existing Responses parser.
    if isinstance(projected, dict) and (event.get("finish_reason") == TERMINAL_OK or event.get("response_status") == TERMINAL_OK):
        total = projected.get("input_tokens")
        cached = projected.get("cache_hit_input_tokens")
        if type(total) is int and total > 0 and type(cached) is int and 0 <= cached <= total:
            return UsageSample(turn_index, kind, TERMINAL_OK, total, cached,
                               _nonnegative_int(projected.get("cache_write_input_tokens")), "reported")
        if type(total) is int and total > 0 and projected.get("cache_status") == "unavailable":
            return UsageSample(turn_index, kind, TERMINAL_OK, total, None, None, "missing", "missing_cached_tokens")
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return UsageSample(turn_index, kind, status, None, None, None, "missing", "missing_usage")
    total = usage.get("input_tokens")
    details = usage.get("input_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    written = usage.get("input_tokens_details", {}).get("cache_write_tokens") if isinstance(usage.get("input_tokens_details"), dict) else None
    if type(total) is not int or total <= 0:
        return UsageSample(turn_index, kind, status, None, None, _nonnegative_int(written), "invalid", "invalid_input_tokens")
    if cached is None:
        return UsageSample(turn_index, kind, status, total, None, _nonnegative_int(written), "missing", "missing_cached_tokens")
    if type(cached) is not int or cached < 0 or cached > total:
        return UsageSample(turn_index, kind, status, total, None, _nonnegative_int(written), "invalid", "invalid_cached_tokens")
    return UsageSample(turn_index, kind, status, total, cached, _nonnegative_int(written), "reported")


def _nonnegative_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def validate_prefix(previous_input: list[Any], current_input: list[Any], *, fixed_fingerprint: str, previous_fingerprint: str) -> tuple[bool, str | None]:
    if current_input[: len(previous_input)] != previous_input:
        return False, "input_prefix_mismatch"
    if fixed_fingerprint != previous_fingerprint:
        return False, "fixed_configuration_changed"
    return True, None


def weighted_rate(samples: list[UsageSample], *, kind: str = "continuation") -> float | None:
    valid = [s for s in samples if s.kind == kind and s.valid and s.cached_tokens is not None]
    denominator = sum(s.input_tokens for s in valid if s.input_tokens is not None)
    if not valid or denominator <= 0:
        return None
    return sum(s.cached_tokens for s in valid if s.cached_tokens is not None) / denominator


def build_plan(mode: str) -> dict[str, Any]:
    if mode not in MODES:
        raise ValueError("unsupported cache acceptance mode")
    if mode == "quick":
        return {"candidate_sessions": 1, "candidate_turns": 4, "reference_sessions": 1, "reference_turns": 4,
                "candidate_requests": 4, "reference_requests": 4, "minimum_requests": 8, "interval_seconds": 5}
    if mode == "formal":
        return {"candidate_sessions": 3, "candidate_turns": 9, "reference_sessions": 2, "reference_turns": 4,
                "candidate_requests": 27, "reference_requests": 8, "minimum_requests": 35, "interval_seconds": 5}
    return {"candidate_sessions": 1, "candidate_turns": 4, "reference_sessions": 0, "reference_turns": 0,
            "candidate_requests": 4, "reference_requests": 0, "minimum_requests": 4, "interval_seconds": 5}


def conclude(*, mode: str, candidate: list[UsageSample], reference_ok: bool, complete: bool, prefix_ok: bool = True) -> dict[str, Any]:
    continuation = [s for s in candidate if s.kind == "continuation"]
    rate = weighted_rate(continuation)
    valid = [s for s in continuation if s.valid and s.cached_tokens is not None]
    zero = sum(s.abnormal_zero for s in continuation)
    sessions: dict[int, list[UsageSample]] = {}
    for sample in continuation:
        sessions.setdefault(sample.turn_index // 1000, []).append(sample)
    session_rates = [weighted_rate(rows) for rows in sessions.values() if weighted_rate(rows) is not None]
    enough = complete and prefix_ok and reference_ok and rate is not None
    high = enough and rate >= 0.95 and zero == 0 and all(value >= 0.90 for value in session_rates)
    ordinary = enough and rate >= 0.90 and zero <= 1
    if not enough:
        label = "待复测"
    elif high:
        label = "高缓存档通过"
    elif ordinary:
        label = "普通档通过"
    else:
        label = "对应档位未通过"
    return {"mode": mode, "label": label, "continuation_rate": rate, "valid_continuations": len(valid),
            "planned_continuations": len(continuation), "abnormal_zero_hits": zero,
            "session_rates": session_rates, "reference_ok": reference_ok, "complete": complete, "prefix_ok": prefix_ok}
