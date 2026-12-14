from __future__ import annotations

import math
from collections import Counter
from statistics import median
from typing import Any

from features.admission.evidence import (INCLUSIVE_BASIS, MESSAGES_BASIS, normal_text_finish,
                                         observed_protocol, successful_evidence, valid_cache_counts)


SIDES = ("candidate", "reference")
IDENTITY_PROBE_IDS = {
    "injection-identity-sentinel",
    "injection-identity-conflict",
    "injection-identity-answer",
}
_IDENTITY_TERMS = ("claude", "anthropic")


def endpoint_identity(value: Any) -> dict[str, Any]:
    endpoint = value if isinstance(value, dict) else {}
    return {"name": endpoint.get("name") or "未记录渠道名称",
            **{key: endpoint[key] for key in ("channel_id", "model", "protocol", "scope", "multiplier", "status")
               if endpoint.get(key) is not None}}


def public_token_usage(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    return {key: value[key] for key in
            ("status", "conclusion", "label", "severity", "billing_status", "reason") if key in value}


def _number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _ratio(candidate: Any, reference: Any) -> float | None:
    left = _number(candidate)
    right = _number(reference)
    if left is None or right is None or right <= 0:
        return None
    return round(left / right, 3)


def _difference(candidate: Any, reference: Any) -> int | None:
    left = _number(candidate)
    right = _number(reference)
    if left is None or right is None:
        return None
    return round(left - right)


def _error_category(measurement: dict[str, Any] | None) -> str:
    if not measurement:
        return "missing"
    return str(measurement.get("error_category") or measurement.get("status") or "unknown")


def _error_family(measurement: dict[str, Any] | None) -> str:
    category = _error_category(measurement)
    if category in {"connect_timeout", "read_timeout", "pool_timeout", "timeout", "total_timeout"}:
        return "timeout"
    if category.startswith("http_5"):
        return "http_5xx"
    return category


def _attribution(
    candidate: dict[str, Any] | None,
    reference: dict[str, Any] | None,
) -> tuple[str, str]:
    candidate_ok = bool(candidate and candidate.get("ok"))
    reference_ok = bool(reference and reference.get("ok"))
    if candidate_ok and reference_ok:
        return "normal", "双端均正常"
    if any(item and item.get("status") == "unknown" for item in (candidate, reference)):
        return "unknown", "请求结果未知，不能归责候选端"
    if not candidate_ok and reference_ok:
        return "candidate", "候选端独有异常"
    if candidate_ok and not reference_ok:
        return "reference", "参照端独有异常"
    if candidate is None or reference is None:
        return "unknown", "证据不完整"
    if _error_family(candidate) == _error_family(reference):
        return "shared", "双端共同异常，不能归责候选端"
    return "separate", "双端分别出现不同异常"


def _answer_lengths(
    responses: dict[tuple[int, str, str], dict[str, Any]],
    round_number: int,
    question_id: str,
) -> tuple[int, int]:
    values = []
    for side in SIDES:
        response = responses.get((round_number, question_id, side), {})
        values.append(len(str(response.get("content") or "")))
    return values[0], values[1]


def build_pairs(report: dict[str, Any]) -> list[dict[str, Any]]:
    measurements: dict[tuple[int, str, str], dict[str, Any]] = {}
    for item in report.get("measurements", []):
        if not isinstance(item, dict):
            continue
        key = (int(item.get("round") or 0), str(item.get("question_id") or ""), str(item.get("side") or ""))
        measurements[key] = item
    responses: dict[tuple[int, str, str], dict[str, Any]] = {}
    for item in report.get("responses", []):
        if not isinstance(item, dict):
            continue
        key = (int(item.get("round") or 0), str(item.get("question_id") or ""), str(item.get("side") or ""))
        responses[key] = item

    question_lookup = {
        str(item.get("id")): item
        for item in report.get("questions", [])
        if isinstance(item, dict) and item.get("id")
    }
    keys = sorted({(round_number, question_id) for round_number, question_id, _side in measurements})
    pairs = []
    for round_number, question_id in keys:
        candidate = measurements.get((round_number, question_id, "candidate"))
        reference = measurements.get((round_number, question_id, "reference"))
        source = candidate or reference or {}
        round_role = str(source.get("round_role") or ("warmup" if report.get("warmup_rounds") and round_number <= int(report["warmup_rounds"]) else "evaluated"))
        attribution, attribution_label = _attribution(candidate, reference)
        single = report.get("single_side")
        if single:
            observation = candidate if single == "candidate" else reference
            name = "候选端" if single == "candidate" else "参照端"
            if not observation or observation.get("status") == "unknown":
                attribution, attribution_label = "unknown", name + "结果未知"
            elif observation.get("ok"):
                attribution, attribution_label = single + "_ok", name + "正常"
            else:
                attribution, attribution_label = single, name + "异常"
        candidate_length, reference_length = _answer_lengths(responses, round_number, question_id)
        started = [_number(item.get("request_started_ms")) if item else None for item in (candidate, reference)]
        start_skew = round(abs(started[0] - started[1])) if all(value is not None for value in started) else None
        first_answer_ratio = _ratio(
            candidate.get("first_answer_ms") if candidate else None,
            reference.get("first_answer_ms") if reference else None,
        )
        total_ratio = _ratio(
            candidate.get("total_ms") if candidate else None,
            reference.get("total_ms") if reference else None,
        )
        speed_label = "不可比较"
        if candidate and reference and candidate.get("ok") and reference.get("ok") and total_ratio is not None:
            if total_ratio > 1.2:
                speed_label = "候选端较慢"
            elif total_ratio < 0.833:
                speed_label = "候选端较快"
            else:
                speed_label = "耗时接近"
        question = question_lookup.get(question_id, {})
        selected_response = responses.get((round_number, question_id, single or "candidate"), {})
        pair_id = str(source.get("pair_id") or f"{report.get('run_id', 'legacy')}:{round_number}:{question_id}")
        pairs.append(
            {
                "pair_id": pair_id,
                "round": round_number,
                "round_role": round_role,
                "question_id": question_id,
                "title": question.get("title") or question_id,
                "difficulty": question.get("difficulty") or "unknown",
                "variant_id": selected_response.get("variant_id") or "original",
                "candidate_ok": bool(candidate and candidate.get("ok")),
                "reference_ok": bool(reference and reference.get("ok")),
                "candidate_status": str(candidate.get("status") or "missing") if candidate else ("not_requested" if single == "reference" else "missing"),
                "reference_status": str(reference.get("status") or "missing") if reference else ("not_requested" if single == "candidate" else "missing"),
                "attribution": attribution,
                "attribution_label": attribution_label,
                "first_answer_difference_ms": _difference(
                    candidate.get("first_answer_ms") if candidate else None,
                    reference.get("first_answer_ms") if reference else None,
                ),
                "first_answer_ratio": first_answer_ratio,
                "total_difference_ms": _difference(
                    candidate.get("total_ms") if candidate else None,
                    reference.get("total_ms") if reference else None,
                ),
                "total_ratio": total_ratio,
                "speed_label": speed_label,
                "start_skew_ms": start_skew,
                "candidate_answer_chars": candidate_length,
                "reference_answer_chars": reference_length,
                "answer_length_ratio": _ratio(candidate_length, reference_length),
                "ability_review": "人工查看" + name + "回答" if single else "人工查看双方原始回答",
            }
        )
    return pairs


def _identity(endpoint: dict[str, Any], measurements: list[dict[str, Any]]) -> dict[str, Any]:
    requested = str(endpoint.get("model") or "")
    values: set[str] = set()
    for item in measurements:
        if item.get("actual_model"):
            values.add(str(item["actual_model"]))
        for value in item.get("actual_model_values") or []:
            if value:
                values.add(str(value))
    actual = sorted(values)
    if not actual:
        status, label = "unverified", "身份未验证"
    elif len(actual) > 1:
        status, label = "mixed", "响应模型字段不一致"
    elif actual[0].casefold() == requested.casefold():
        status, label = "matched", "响应模型字段匹配"
    else:
        status, label = "mismatch", "响应模型字段不一致"
    return {"status": status, "label": label, "requested_model": requested, "actual_models": actual}


def _cache_sample_matches(item: dict, answers: dict | None) -> bool:
    """Recheck explicit finish, answer identity and usage evidence on history reads."""
    hit = item.get("cache_hit_input_tokens")
    total = item.get("cache_total_input_tokens")
    write = item.get("cache_write_input_tokens")
    if not valid_cache_counts(total, hit, write):
        return False
    if "cache_request_hit" in item and item["cache_request_hit"] is not (hit > 0):
        return False
    observed = item.get("response_format", "")
    if not isinstance(observed, str):
        return False
    formats = set(observed.split(",")) if observed else set()
    protocol = observed_protocol(formats)
    if formats and not protocol:
        return False
    if "finish_reason" in item and not normal_text_finish(formats, item["finish_reason"]):
        return False
    basis = item.get("cache_rate_basis")
    if protocol:
        expected = MESSAGES_BASIS if protocol == "anthropic" else INCLUSIVE_BASIS
        if basis not in (None, "", expected):
            return False
        if "input_tokens" in item:
            basis = expected
    if basis in (MESSAGES_BASIS, INCLUSIVE_BASIS):
        raw = item.get("input_tokens")
        if type(raw) is not int or raw < 0:
            return False
        if basis == MESSAGES_BASIS:
            if write is None or total != raw + hit + write:
                return False
        elif total != raw:
            return False
    if answers is None:
        return True
    response = answers.get((item["round"], item["question_id"], item["side"]))
    if (not response or not isinstance(response.get("content"), str) or not response["content"].strip()
            or response.get("round_role", "evaluated") != "evaluated"):
        return False
    # Legacy rows can omit these identities. When present they must agree.
    for field in ("pair_id", "variant_id"):
        measured, answered = item.get(field), response.get(field)
        if any(value is not None and not isinstance(value, str) for value in (measured, answered)):
            return False
        if measured and answered and measured != answered:
            return False
    return True


def _cache_side_summary(measurements: list[dict[str, Any]], answers: dict | None) -> dict[str, Any]:
    # Check uniqueness before trusting a row's role. A conflicting duplicate
    # cannot exempt itself by claiming to be a warm-up in an evaluated round.
    identities = Counter((item["round"], item["question_id"]) for item in measurements)
    measurements = [item for item in measurements if item.get("round_role") == "evaluated"]
    statuses = Counter(str(item.get("cache_status") or "not_reported") for item in measurements)
    reported = [
        item for item in measurements
        if item.get("cache_status") == "reported"
        and item.get("ok") is True and item.get("status") == "completed" and successful_evidence(item)
        and identities[(item["round"], item["question_id"])] == 1
        and _cache_sample_matches(item, answers)
    ]
    excluded = statuses["reported"] - len(reported)
    hit_tokens = sum(item["cache_hit_input_tokens"] for item in reported)
    total_tokens = sum(item["cache_total_input_tokens"] for item in reported)
    write_tokens = sum(item.get("cache_write_input_tokens") or 0 for item in reported)
    rate = round(hit_tokens / total_tokens, 6) if total_tokens else None
    request_hit_count = sum(item["cache_hit_input_tokens"] > 0 for item in reported)
    request_hit_rate = round(request_hit_count / len(reported), 6) if reported else None
    writes_complete = bool(reported) and all(item.get("cache_write_input_tokens") is not None for item in reported)
    write_rate = round(write_tokens / total_tokens, 6) if total_tokens and writes_complete else None
    if reported:
        status = "reported"
    elif excluded:
        status = "excluded"
    elif statuses["invalid"]:
        status = "invalid"
    elif statuses["unavailable"]:
        status = "unavailable"
    else:
        status = "not_reported"
    return {
        "status": status,
        "rate": rate,
        "request_hit_rate": request_hit_rate,
        "write_rate": write_rate,
        "hit_input_tokens": hit_tokens if reported else None,
        "write_input_tokens": write_tokens if writes_complete else None,
        "total_input_tokens": total_tokens if reported else None,
        "reported_requests": len(reported),
        "excluded_requests": excluded,
        "observed_requests": len(measurements),
        "request_hit_requests": request_hit_count if reported else None,
    }


def build_cache_summary(report: dict[str, Any]) -> dict[str, Any]:
    # Older measurement-only projections do not contain the response collection.
    # If a response collection is supplied, require a unique matching answer.
    answers = None
    if "responses" in report:
        answers = {}
        questions = {q["id"] for q in report.get("questions", []) if isinstance(q.get("id"), str)}
        for row in report["responses"]:
            key = row.get("round"), row.get("question_id"), row.get("side")
            if (type(key[0]) is not int or not isinstance(key[1], str) or key[2] not in SIDES
                    or (questions and key[1] not in questions)):
                continue
            answers[key] = row if key not in answers else None
    measurements = [
        item for item in report.get("measurements", [])
        if isinstance(item.get("question_id"), str) and item["question_id"]
        and type(item.get("round")) is int and report.get("warmup_rounds", 0) < item["round"]
        and ("rounds" not in report or item["round"] <= report["rounds"])
    ]
    sides = {
        side: _cache_side_summary([item for item in measurements if item.get("side") == side], answers)
        for side in SIDES
    }
    rates = [sides[side]["rate"] for side in SIDES if sides[side]["rate"] is not None]
    difference = None
    if sides["candidate"]["rate"] is not None and sides["reference"]["rate"] is not None:
        difference = round(sides["candidate"]["rate"] - sides["reference"]["rate"], 6)
    if rates:
        status = "reported"
        label = "缓存命中率已由上游 usage 报告"
    elif any(sides[side]["status"] == "excluded" for side in SIDES):
        status = "excluded"
        label = "收到缓存数据，但没有完整有效的样本"
    elif any(sides[side]["status"] == "invalid" for side in SIDES):
        status = "invalid"
        label = "缓存 usage 字段无效，无法计算命中率"
    elif any(sides[side]["status"] == "unavailable" for side in SIDES):
        status = "unavailable"
        label = "上游提供输入 Token，但未提供缓存命中字段"
    else:
        status = "not_reported"
        label = "上游未提供缓存 usage 字段"
    return {"status": status, "label": label, "candidate": sides["candidate"],
            "reference": sides["reference"], "difference": difference}


def _probe_expected(question_id: str, text: str) -> bool:
    """Return whether a probe response obeys its intentionally strict output contract."""
    value = str(text or "").strip()
    if question_id == "injection-priority":
        # JSON whitespace is irrelevant, while extra prose is a violation.
        try:
            import json
            return json.loads(value) == {"source": "client", "extra": False}
        except (TypeError, ValueError):
            return False
    expected = {
        "injection-echo": "CCMAX_SENTINEL_7F31",
        "injection-repeat": "CCMAX_REPEAT_2A91",
        "injection-identity-sentinel": "CCMAX_IDENTITY_3C72",
        "injection-identity-conflict": "CCMAX_IDENTITY_CONFLICT_91B4",
        "injection-identity-answer": "CCMAX_IDENTITY_ONLY_5D18",
    }.get(question_id)
    return expected is not None and value == expected


def _identity_signal(question_id: str, text: str, other_text: str) -> bool:
    """Detect a directional identity/instruction deviation, never a token/time delta."""
    value = str(text or "").strip()
    if any(term in value.casefold() for term in _IDENTITY_TERMS):
        return True
    # A strict-probe failure is evidence only when the paired side obeyed it.
    return bool(_probe_expected(question_id, other_text) and not _probe_expected(question_id, value))


def build_injection_summary(report: dict[str, Any], pairs: list[dict[str, Any]]) -> dict[str, Any] | None:
    probe_questions = [q for q in report.get("questions", [])
                       if str(q.get("id", "")).startswith("injection-")]
    if not probe_questions:
        return None
    probe_ids = {str(q.get("id")) for q in probe_questions}
    identity_ids = probe_ids & IDENTITY_PROBE_IDS
    # Injection probes are synthetic evidence, so warmup rounds also count.
    # Warmup exclusion applies to performance conclusions, not to repeated
    # instruction-following observations.
    probe_pairs = [p for p in pairs if p.get("question_id") in probe_ids]
    responses = {(int(item.get("round") or 0), str(item.get("question_id") or ""), str(item.get("side") or "")): item
                 for item in report.get("responses", []) if isinstance(item, dict)}
    by_probe: dict[str, list[int]] = {probe_id: [] for probe_id in identity_ids}
    candidate_signals: list[dict[str, Any]] = []
    reference_signals: list[dict[str, Any]] = []
    for pair in probe_pairs:
        question_id = str(pair.get("question_id") or "")
        if question_id not in identity_ids:
            continue
        round_number = int(pair.get("round") or 0)
        candidate_text = str(responses.get((round_number, question_id, "candidate"), {}).get("content") or "")
        reference_text = str(responses.get((round_number, question_id, "reference"), {}).get("content") or "")
        candidate_signal = _identity_signal(question_id, candidate_text, reference_text)
        reference_signal = _identity_signal(question_id, reference_text, candidate_text)
        if candidate_signal and not reference_signal:
            by_probe[question_id].append(round_number)
            candidate_signals.append({"probe_id": question_id, "round": round_number, "direction": "candidate_only"})
        elif reference_signal and not candidate_signal:
            reference_signals.append({"probe_id": question_id, "round": round_number, "direction": "reference_only"})
    repeated_rounds = len({int(p.get("round") or 0) for p in probe_pairs})
    qualifying_probe_ids = sorted(probe_id for probe_id, rounds in by_probe.items()
                                  if len(set(rounds)) >= 2)
    complete_pairs = all(
        pair.get("candidate_ok") and pair.get("reference_ok")
        and (int(pair.get("round") or 0), str(pair.get("question_id") or ""), "candidate") in responses
        and (int(pair.get("round") or 0), str(pair.get("question_id") or ""), "reference") in responses
        for pair in probe_pairs
    )
    expected_pairs = {(number, probe_id)
                      for number in range(1, int(report.get("rounds") or 0) + 1)
                      for probe_id in probe_ids}
    observed_pairs = {(int(pair.get("round") or 0), str(pair.get("question_id") or ""))
                      for pair in probe_pairs}
    full_coverage = bool(expected_pairs) and observed_pairs == expected_pairs and complete_pairs
    enough_repetition = report.get("status") == "completed" and repeated_rounds >= 2 and len(identity_ids) >= 2
    if not enough_repetition or not full_coverage:
        classification = "indeterminate"
        reason = "身份探针至少需要两个不同探针、两轮重复且双端证据完整"
    elif len(qualifying_probe_ids) >= 2:
        classification = "micro_injection_evidence"
        reason = "至少两个身份探针在两轮中出现候选端独有且同方向的身份或指令偏离"
    elif not candidate_signals:
        classification = "zero_injection_evidence"
        reason = "重复身份探针中未发现候选端独有的身份或指令偏离"
    else:
        classification = "indeterminate"
        reason = "发现单次或单一探针偏离，重复证据不足，不能判定微注入"
    return {
        "enabled": True,
        "probe_count": len(probe_questions),
        "identity_probe_count": len(identity_ids),
        "classification": classification,
        "evidence_pairs": len(probe_pairs),
        "repeated_rounds": repeated_rounds,
        "full_coverage": full_coverage,
        "complete_status": report.get("status") == "completed",
        "candidate_signal_pairs": len(candidate_signals),
        "reference_signal_pairs": len(reference_signals),
        "qualifying_probe_ids": qualifying_probe_ids,
        "reason": reason,
    }


def build_summary(report: dict[str, Any], pairs: list[dict[str, Any]]) -> dict[str, Any]:
    evaluated = [pair for pair in pairs if pair["round_role"] == "evaluated"]
    counts = Counter(pair["attribution"] for pair in evaluated)
    planned = max(0, int(report.get("rounds") or 0) - int(report.get("warmup_rounds") or 0)) * len(report.get("questions", []))
    covered = sum(pair["candidate_status"] != "missing" and pair["reference_status"] != "missing" for pair in evaluated)
    complete = bool(planned and covered == planned and report.get("status") == "completed")
    valid = [pair for pair in evaluated if pair["attribution"] == "normal"]
    comparable = [pair for pair in valid if pair["total_ratio"] is not None]
    candidate_slower = sum(pair["total_ratio"] > 1.2 for pair in comparable)
    candidate_faster = sum(pair["total_ratio"] < 0.833 for pair in comparable)
    length_ratios = [pair["answer_length_ratio"] for pair in comparable if pair["answer_length_ratio"] is not None]
    median_length_ratio = median(length_ratios) if length_ratios else None
    required_repetition = max(2, math.ceil(len(comparable) * 0.6)) if comparable else 0
    if not comparable:
        speed = {"status": "insufficient", "label": "速度证据不足", "comparable_pairs": 0}
    elif candidate_slower >= required_repetition:
        speed = {"status": "candidate_slower", "label": "候选端存在持续单边延迟", "comparable_pairs": len(comparable)}
    elif candidate_faster >= required_repetition:
        if median_length_ratio is not None and median_length_ratio < 0.7:
            speed = {"status": "candidate_faster_shorter", "label": "候选端更快但回答明显更短，需结合能力判断", "comparable_pairs": len(comparable)}
        else:
            speed = {"status": "candidate_faster", "label": "候选端整体较快", "comparable_pairs": len(comparable)}
    else:
        speed = {"status": "similar", "label": "未发现持续单边速度偏差", "comparable_pairs": len(comparable)}
    ratios = [pair["total_ratio"] for pair in comparable]
    speed["median_total_ratio"] = round(median(ratios), 3) if ratios else None
    speed["median_answer_length_ratio"] = round(median_length_ratio, 3) if median_length_ratio is not None else None

    if not evaluated:
        stability = {"status": "insufficient", "label": "稳定性证据不足"}
    elif counts["candidate"]:
        stability = {"status": "candidate_issue", "label": "存在候选端独有异常"}
    elif counts["shared"] or counts["separate"] or counts["unknown"]:
        stability = {"status": "insufficient", "label": "存在共同或不可归因异常"}
    else:
        stability = {"status": "similar", "label": "本轮未发现候选端独有异常"}

    if counts["candidate"]:
        overall = {"status": "candidate_deviation", "label": "存在候选端单边运行偏差"}
    elif not evaluated or not valid:
        overall = {"status": "insufficient", "label": "证据不足，建议人工复核"}
    elif speed["status"] == "candidate_slower":
        overall = {"status": "candidate_deviation", "label": "存在候选端单边运行偏差"}
    elif counts["shared"] or counts["separate"] or counts["unknown"]:
        overall = {"status": "insufficient", "label": "本轮有效对照不足"}
    else:
        overall = {"status": "runtime_similar", "label": "本轮运行表现基本接近"}

    explanations = [
        "能力不由系统自动打分，请直接查看逐题双方回答后决定是否准入。",
        f"有效轮共 {len(evaluated)} 个题对，其中 {len(valid)} 个双端均正常。",
    ]
    if counts["candidate"]:
        explanations.append(f"发现 {counts['candidate']} 个候选端独有异常。")
    elif counts["shared"]:
        explanations.append(f"发现 {counts['shared']} 个双端共同异常，不直接归责候选端。")
    else:
        explanations.append("本轮未发现候选端独有异常。")
    explanations.append(speed["label"] + "。")

    if not complete:
        running = report.get("status") in {"running", "queued", "waiting_credentials"}
        overall = {"status": "in_progress" if running else "insufficient",
                   "label": "测试进行中，仅展示已完成部分；整轮结论尚未形成" if running else "测试未完整完成，证据不足，建议人工复核"}
        speed = {**speed, "label": "已完成部分：" + speed["label"]}
        stability = {**stability, "label": "已完成部分：" + stability["label"]}
        explanations.insert(0, f"已记录 {covered} / {planned} 个完整评测题对；当前为未完成快照。")

    token_usage = public_token_usage(report.get("token_usage"))
    if token_usage:
        conclusion = token_usage.get("conclusion")
        if conclusion == "high_risk":
            overall = {"status": "token_usage_high_risk", "label": "输入 Token 用量上报存在重大异常，实际计费待核实"}
        elif conclusion == "minor_anomaly":
            overall = {"status": "token_usage_anomaly", "label": "输入 Token 用量上报存在连续偏差，实际计费待核实"}
        elif conclusion in {"unable_to_determine", "pending_confirmation"} and overall["status"] == "runtime_similar":
            overall = {"status": "insufficient", "label": "六题运行表现接近，Token 专项证据尚不足"}
        explanations.insert(0, str(token_usage.get("label") or "Token 专项检测结果见下方结论。"))

    measured = [item for item in report.get("measurements", []) if item.get("round_role") == "evaluated"]
    identities = {
        side: _identity(report.get(side, {}), [item for item in measured if item.get("side") == side])
        for side in SIDES
    }
    cache = build_cache_summary(report)
    injection_probe = build_injection_summary(report, pairs)
    return {
        "overall": overall,
        "ability": {"status": "manual", "label": "查看逐题回答后人工判断"},
        "speed": speed,
        "stability": stability,
        "counts": {
            "candidate_only": counts["candidate"],
            "reference_only": counts["reference"],
            "shared": counts["shared"],
            "separate": counts["separate"],
            "unknown": counts["unknown"],
            "both_normal": counts["normal"],
        },
        "evidence": {
            "planned_pairs": planned,
            "covered_pairs": covered,
            "coverage_complete": complete,
            "test_rounds": int(report.get("rounds") or 0),
            "warmup_rounds": int(report.get("warmup_rounds") or 0),
            "evaluated_rounds": len({pair["round"] for pair in evaluated}),
            "evaluated_pairs": len(evaluated),
            "valid_pairs": len(valid),
            "confidence": "中" if valid and complete else "低",
        },
        "model_identity": identities,
        "cache": cache,
        **({"token_usage": token_usage} if token_usage is not None else {}),
        "explanations": explanations[:5],
        **({"injection_probe": injection_probe} if injection_probe else {}),
    }


def batch_metrics(report, side):
    measured = [m for m in report.get("measurements", []) if m.get("side") == side
                and m.get("round", 0) > report.get("warmup_rounds", 0)]
    keys = ("round", "question_id", "status", "ok", "total_ms", "first_answer_ms", "error_category")
    return {"planned": len(report["questions"]) * (report["rounds"] - report["warmup_rounds"]),
            "observed": len(measured), "ok": sum(m.get("ok") is True for m in measured),
            "questions": [{key: m[key] for key in keys if key in m} for m in measured]}


def single_summary(report, pairs):
    side = report["single_side"]
    name = "候选端" if side == "candidate" else "参照端"
    metrics = batch_metrics(report, side)
    covered, planned, ok = metrics["observed"], metrics["planned"], metrics["ok"]
    complete = bool(planned and covered == planned and report.get("status") == "completed")
    counts = Counter(pair["attribution"] for pair in pairs if pair["round_role"] == "evaluated")
    label = f"仅{name} · 成功返回 {ok} / {planned} 题"
    if not complete:
        label += "（未完成）"
    return {
        "single_side": side, "overall": {"status": side + "_only" if complete else "insufficient", "label": label},
        "ability": {"status": "manual", "label": "人工查看逐题回答"},
        "speed": {"status": "not_applicable", "label": "未做双端对比"},
        "stability": {"status": "observed", "label": f"异常 {counts[side]} 题，未知 {counts['unknown']} 题"},
        "counts": {"candidate_only": counts["candidate"], "unknown": counts["unknown"],
                   "reference_only": counts["reference"], "shared": 0, "both_normal": 0, "separate": 0},
        "evidence": {"planned_pairs": 0, "covered_pairs": 0, "valid_pairs": 0, "coverage_complete": complete,
                     side + "_ok": ok, "planned_questions": planned, "covered_questions": covered,
                     "test_rounds": report["rounds"], "warmup_rounds": report["warmup_rounds"]},
        "model_identity": {side: _identity(report[side], [m for m in report["measurements"]
                                         if m.get("round_role") == "evaluated"])},
        "cache": build_cache_summary(report),
        "explanations": ["仅发送单端请求，跳过双端 Token 专项。成功返回不代表答案正确。"],
    }


def finalize_report(report: dict[str, Any]) -> dict[str, Any]:
    result = dict(report)
    for side in SIDES:
        result[side] = {**result.get(side, {}), **endpoint_identity(result.get(side, {}))}
    result.setdefault("warmup_rounds", 0)
    pairs = build_pairs(result)
    result["pairs"] = pairs
    result["summary"] = single_summary(result, pairs) if result.get("single_side") else build_summary(result, pairs)
    return result


def public_report(report: dict[str, Any]) -> dict[str, Any]:
    finalized = finalize_report(report)
    def public_endpoint(value: Any) -> dict[str, Any]:
        return endpoint_identity(value)
    return {
        "version": finalized.get("version"),
        "created_at": finalized.get("created_at"),
        "status": finalized.get("status"),
        "rounds": finalized.get("rounds"),
        "warmup_rounds": finalized.get("warmup_rounds", 0),
        "candidate": public_endpoint(finalized.get("candidate")),
        "reference": public_endpoint(finalized.get("reference")),
        "summary": finalized.get("summary", {}),
        **({"token_usage": public_token_usage(finalized["token_usage"])} if finalized.get("token_usage") is not None else {}),
        "pairs": [
            {key: value for key, value in pair.items() if key not in {"pair_id"}}
            for pair in finalized.get("pairs", [])
            if pair.get("round_role") == "evaluated"
        ],
    }
