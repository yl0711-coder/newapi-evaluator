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
    if isinstance(response, dict) and isinstance(projected, dict) and (
        event.get("response_status", event.get("finish_reason")) == TERMINAL_OK
        and response.get("status") not in (None, TERMINAL_OK)
    ):
        return UsageSample(turn_index, kind, "incomplete", None, None, None, "invalid", "conflicting_terminal")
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
    if not isinstance(previous_input, list) or not isinstance(current_input, list):
        return False, "input_prefix_invalid"
    if not isinstance(fixed_fingerprint, str) or not isinstance(previous_fingerprint, str):
        return False, "fixed_configuration_invalid"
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


def validate_session_prefixes(evidence: list[dict[str, Any]], expected_sessions: int) -> bool:
    if len(evidence) != expected_sessions:
        return False
    for item in evidence:
        if not isinstance(item, dict):
            return False
        try:
            valid, _ = validate_prefix(item["previous_input"], item["current_input"],
                                       fixed_fingerprint=item["fixed_fingerprint"],
                                       previous_fingerprint=item["previous_fingerprint"])
        except (KeyError, TypeError):
            return False
        if not valid:
            return False
    return True


def linked_prefixes(evidence, sessions_by_side):
    """Require one linked continuation per turn, not one assertion per session."""
    items = {}
    for row in evidence:
        key = (row.get("side"), row.get("session_index"), row.get("turn_index"))
        if not isinstance(key[0], str) or any(type(value) is not int for value in key[1:]) or key in items:
            return False
        items[key] = row
    event_ids, session_ids, configurations = set(), set(), set()
    for side, sessions in sessions_by_side.items():
        for i, session in enumerate(sessions):
            prior_id, prior_input = None, None
            session_id = session[0].get("session_id") if session else None
            if not isinstance(session_id, str) or not session_id or session_id in session_ids:
                return False
            session_ids.add(session_id)
            for j, event in enumerate(session):
                response = event.get("response")
                response_id = (response.get("id") if isinstance(response, dict) else None) or event.get("response_id")
                if not isinstance(response_id, str) or not response_id or response_id in event_ids or event.get("session_id") != session_id:
                    return False
                event_ids.add(response_id)
                if j:
                    row = items.pop((side, i, j), None)
                    if row is None or row.get("response_id") != response_id or row.get("previous_response_id") != prior_id:
                        return False
                    previous, current = row.get("previous_input"), row.get("current_input")
                    if not previous or (prior_input is not None and previous != prior_input):
                        return False
                    if not validate_session_prefixes([row], 1) or len(current) <= len(previous):
                        return False
                    if not row["fixed_fingerprint"]:
                        return False
                    configurations.add(row["fixed_fingerprint"])
                    prior_input = current
                prior_id = response_id
    return not items and len(configurations) == 1


def evaluate_sessions(mode: str, candidate_sessions: list[list[dict[str, Any]]], reference_sessions: list[list[dict[str, Any]]], *, reference_ok: bool, prefix_ok: bool, prefix_evidence: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    plan = build_plan(mode)
    expected_candidate = (plan["candidate_sessions"], plan["candidate_turns"])
    expected_reference = (plan["reference_sessions"], plan["reference_turns"])
    candidate = []
    reference = []
    shape_ok = len(candidate_sessions) == expected_candidate[0] and all(len(session) == expected_candidate[1] for session in candidate_sessions)
    ref_shape_ok = len(reference_sessions) == expected_reference[0] and all(len(session) == expected_reference[1] for session in reference_sessions)
    for session_index, session in enumerate(candidate_sessions):
        for turn_index, event in enumerate(session):
            sample = parse_completed_event(event, session_index * 1000 + turn_index, "cold_start" if turn_index == 0 else "continuation")
            candidate.append(sample)
    for session_index, session in enumerate(reference_sessions):
        for turn_index, event in enumerate(session):
            reference.append(parse_completed_event(event, session_index * 1000 + turn_index, "cold_start" if turn_index == 0 else "continuation"))
    reference_rate = weighted_rate(reference)
    usable_reference = mode == "fixed_account" or (
        ref_shape_ok and reference_ok and all(sample.valid for sample in reference)
        and reference_rate is not None and reference_rate >= 0.90
        and not any(sample.abnormal_zero for sample in reference))
    shape_complete = shape_ok and ref_shape_ok
    prefix_ok = prefix_ok and shape_complete and bool(prefix_evidence) and linked_prefixes(
        prefix_evidence, {"candidate": candidate_sessions, "reference": reference_sessions})
    complete = shape_complete and all(sample.valid for sample in candidate + reference)
    result = conclude(mode=mode, candidate=candidate, reference_ok=usable_reference, complete=complete, prefix_ok=prefix_ok)
    result.update(candidate_sessions=len(candidate_sessions), reference_sessions=len(reference_sessions),
                  candidate_samples=len(candidate), reference_samples=[s.__dict__ for s in reference],
                  reference_sample_count=len(reference), reference_continuation_rate=reference_rate,
                  expected_candidate_sessions=expected_candidate[0], expected_candidate_turns=expected_candidate[1],
                  expected_reference_sessions=expected_reference[0], expected_reference_turns=expected_reference[1],
                  evidence_complete=complete, reference_shape_ok=ref_shape_ok, candidate_shape_ok=shape_ok)
    return result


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
