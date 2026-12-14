"""Responses continuation-cache acceptance primitives.

This module is deliberately independent from the ordinary admission report.  It
only accepts native Responses terminal events and never treats an incomplete
stream as a zero cache hit.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .evidence import (cache_usage, previous_response_identity, response_identity, response_output,
                       successful_evidence, valid_cache_counts)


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
        return (self.status == TERMINAL_OK and self.usage_status == "reported"
                and valid_cache_counts(self.input_tokens, self.cached_tokens, self.cache_write_tokens))

    @property
    def abnormal_zero(self) -> bool:
        return self.kind == "continuation" and self.valid and self.cached_tokens == 0


def parse_completed_event(event: dict[str, Any], turn_index: int, kind: str) -> UsageSample:
    """Reconcile the native event and optional projection before accepting any counts."""
    def reject(reason: str, state: str = "invalid") -> UsageSample:
        return UsageSample(turn_index, kind, "incomplete", None, None, None, state, reason)

    if not isinstance(event, dict):
        return reject("missing_terminal", "not_reported")
    projected = event.get("cache_metrics")
    response = event.get("response")
    if any(field in event and event[field] != "response.completed" for field in ("type", "wire_type")):
        return reject("conflicting_terminal" if projected is not None else "missing_terminal")
    if not successful_evidence(event) or response_identity(event) is None:
        return reject("conflicting_terminal")
    for field in ("response_status", "finish_reason"):
        if field in event and event[field] != TERMINAL_OK:
            return reject("conflicting_terminal")
    # The stream parser uses None for an omitted output snapshot. An explicit
    # empty projection must not turn a rejected native answer into a pass.
    final_content = event.get("final_content")
    if final_content is not None and (not isinstance(final_content, str) or not final_content.strip()):
        return reject("unusable_output")
    native = "response" in event
    if native:
        if (event.get("type") != "response.completed" or not isinstance(response, dict)
                or response.get("status") != TERMINAL_OK or response.get("error")
                or response.get("incomplete_details") is not None):
            return reject("conflicting_terminal")
        try:
            answer, refused = response_output(response)
        except ValueError:
            return reject("invalid_output")
        if refused or (answer is not None and not answer.strip()):
            return reject("unusable_output")
        if answer is not None and final_content is not None and final_content != answer:
            return reject("conflicting_output")
        metrics = cache_usage(response.get("usage"), "responses")
    elif (isinstance(projected, dict) and
          (event.get("response_status") == TERMINAL_OK or event.get("finish_reason") == TERMINAL_OK)):
        metrics = projected
    else:
        return reject("missing_terminal", "not_reported")

    total, hit = metrics.get("input_tokens"), metrics.get("cache_hit_input_tokens")
    status = metrics.get("cache_status")
    write = metrics.get("cache_write_input_tokens")
    if projected is not None:
        if not isinstance(projected, dict):
            return reject("invalid_projection")
        if native and (projected.get("cache_status") != status or
                       not _same_json([total, hit], [projected.get("input_tokens"), projected.get("cache_hit_input_tokens")])
                       or ("cache_write_input_tokens" in projected and not _same_json(write, projected["cache_write_input_tokens"]))):
            return reject("conflicting_usage")
    expected = {"input_tokens": total, "cache_hit_input_tokens": hit, "cache_status": status,
                "cache_total_input_tokens": total, "cache_write_input_tokens": write,
                "cache_request_hit": hit > 0 if type(hit) is int else None}
    for source in (event, projected):
        if source is not None and any(key in source and not _same_json(value, source[key])
                                      for key, value in expected.items()):
            return reject("conflicting_usage")
    if status in ("not_reported", "unavailable") and hit is None:
        return UsageSample(turn_index, kind, TERMINAL_OK, total if type(total) is int and total > 0 else None,
                           None, None, status, "missing_usage" if status == "not_reported" else "missing_cached_tokens")
    if status != "reported" or not valid_cache_counts(total, hit, write):
        return reject("invalid_usage")
    return UsageSample(turn_index, kind, TERMINAL_OK, total, hit, write, "reported")


def _same_json(left: Any, right: Any) -> bool:
    # Preserve object order and JSON types. Python equality conflates 0, False and 0.0.
    try:
        return json.dumps(left, allow_nan=False) == json.dumps(right, allow_nan=False)
    except (ValueError, TypeError):
        return False


def validate_prefix(previous_input: list[Any], current_input: list[Any], *, fixed_fingerprint: str, previous_fingerprint: str) -> tuple[bool, str | None]:
    if not isinstance(previous_input, list) or not isinstance(current_input, list):
        return False, "input_prefix_invalid"
    if not isinstance(fixed_fingerprint, str) or not isinstance(previous_fingerprint, str):
        return False, "fixed_configuration_invalid"
    if not _same_json(current_input[: len(previous_input)], previous_input):
        return False, "input_prefix_mismatch"
    if not fixed_fingerprint.strip() or fixed_fingerprint != previous_fingerprint:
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
        if not isinstance(row, dict):
            return False
        key = (row.get("side"), row.get("session_index"), row.get("turn_index"))
        if not isinstance(key[0], str) or any(type(value) is not int for value in key[1:]) or key in items:
            return False
        items[key] = row
    event_ids, session_ids, configurations = set(), set(), set()
    for side, sessions in sessions_by_side.items():
        for i, session in enumerate(sessions):
            prior_id, prior_input = None, None
            session_id = session[0].get("session_id") if session else None
            if not isinstance(session_id, str) or not session_id.strip() or session_id in session_ids:
                return False
            session_ids.add(session_id)
            for j, event in enumerate(session):
                response_id = response_identity(event)
                if not response_id or response_id in event_ids or event.get("session_id") != session_id:
                    return False
                if any(field in event and not _same_json(event[field], expected)
                       for field, expected in (("side", side), ("session_index", i), ("turn_index", j))):
                    return False
                previous_id = previous_response_identity(event)
                if previous_id is not None and previous_id != prior_id:
                    return False
                event_ids.add(response_id)
                if j:
                    row = items.pop((side, i, j), None)
                    if (row is None or row.get("response_id") != response_id or row.get("previous_response_id") != prior_id
                            or row.get("session_id", session_id) != session_id):
                        return False
                    previous, current = row.get("previous_input"), row.get("current_input")
                    if not previous or (prior_input is not None and not _same_json(previous, prior_input)):
                        return False
                    if not validate_session_prefixes([row], 1) or len(current) <= len(previous):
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
    complete = shape_complete and prefix_ok and all(sample.valid for sample in candidate + reference)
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
    plan = build_plan(mode)
    return {"mode": mode, "label": label, "continuation_rate": rate, "valid_continuations": len(valid),
            "admitted_continuation_rate": rate if enough else None, "observed_continuations": len(continuation),
            "planned_continuations": plan["candidate_requests"] - plan["candidate_sessions"], "abnormal_zero_hits": zero,
            "session_rates": session_rates, "reference_ok": reference_ok, "complete": complete, "prefix_ok": prefix_ok}
