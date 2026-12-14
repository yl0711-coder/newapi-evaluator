"""Request-level evidence shared by live admission, history and continuation checks."""
from typing import Any

from features.token_usage.domain import normalize_usage, tokens


def empty_cache_metrics() -> dict[str, Any]:
    return {
        "input_tokens": None,
        "cache_hit_input_tokens": None,
        "cache_write_input_tokens": None,
        "cache_total_input_tokens": None,
        "cache_hit_rate": None,
        "cache_request_hit": None,
        "cache_request_hit_rate": None,
        "cache_write_rate": None,
        "cache_status": "not_reported",
        "cache_rate_basis": "",
    }


def cache_usage(usage: Any, protocol: str) -> dict[str, Any]:
    """Normalize one observation. Missing, invalid and explicitly zero are distinct."""
    result = empty_cache_metrics()
    if usage is None:
        return result
    if not isinstance(usage, dict):
        return {**result, "cache_status": "invalid"}
    counts = normalize_usage(usage, protocol)
    anthropic = protocol == "anthropic"
    key = "input_tokens_details" if protocol == "responses" else "prompt_tokens_details"
    details = usage.get(key)
    # Some Responses gateways report a write count beside cached_tokens.
    # It is already part of the input total, never an extra denominator.
    response_write = (details.get("cache_write_tokens")
                      if protocol == "responses" and isinstance(details, dict) else None)
    has_cache = (any(k in usage for k in ("cache_read_input_tokens", "cache_creation_input_tokens"))
                 if anthropic else isinstance(details, dict) and "cached_tokens" in details)
    malformed = not anthropic and key in usage and details is not None and not isinstance(details, dict)
    if counts is None:
        if malformed or has_cache or response_write is not None:
            result["cache_status"] = "invalid"
        return result
    result["input_tokens"] = counts["input_tokens"]
    total = counts["normalized_input_tokens"]
    if malformed or counts["invalid"] or not total:
        return {**result, "cache_status": "invalid"}
    result.update(cache_total_input_tokens=total, cache_status="unavailable",
                  cache_rate_basis="total_input_tokens" if anthropic else "total_input_tokens_includes_cached_tokens")
    hit = counts["cache_read_input_tokens"] if anthropic else counts["cached_tokens"]
    write = counts["cache_creation_input_tokens"] if anthropic else response_write
    if write is not None:
        if tokens(write) is None or write > total or (hit is not None and hit + write > total):
            return {**result, "cache_status": "invalid"}
        result.update(cache_write_input_tokens=write, cache_write_rate=round(write / total, 6))
    if not has_cache:
        return result
    if anthropic:
        result["cache_rate_basis"] = "uncached_input_plus_cache_read_and_write"
    result.update(cache_hit_input_tokens=hit, cache_hit_rate=round(hit / total, 6),
                  cache_request_hit=hit > 0, cache_request_hit_rate=1.0 if hit > 0 else 0.0,
                  cache_status="reported")
    return result


def valid_cache_counts(total, hit, write=None) -> bool:
    return (tokens(total) is not None and total > 0 and tokens(hit) is not None and hit <= total
            and (write is None or (tokens(write) is not None and write + hit <= total)))


def successful_evidence(row: dict) -> bool:
    """Older projections may lack transport flags, but contradictory evidence always vetoes."""
    return (row.get("status", "completed") == "completed" and row.get("ok", True) is True
            and row.get("http_status", 200) == 200 and row.get("transport_completed", True) is True
            and row.get("protocol_completed", True) is True and not row.get("protocol_error")
            and row.get("response_status", "completed") == "completed" and not row.get("cache_usage_conflict")
            and not row.get("upstream_error_code") and not row.get("upstream_error_message")
            and not row.get("error") and not row.get("error_category") and not row.get("refused")
            and not row.get("truncated") and not row.get("stream_break"))


def response_output(response: dict) -> tuple[str | None, bool]:
    """Read an optional Responses output snapshot without overriding a partial item."""
    if "output" not in response:
        return None, False
    output = response["output"]
    if not isinstance(output, list):
        raise ValueError("invalid_output")
    text, refused = [], False
    for item in output:
        if not isinstance(item, dict):
            raise ValueError("invalid_output_item")
        if item.get("type") != "message":
            continue
        if response.get("status") == "completed" and item.get("status", "completed") != "completed":
            raise ValueError("inconsistent_message_status")
        if not isinstance(item.get("content"), list):
            raise ValueError("invalid_message")
        for part in item["content"]:
            if not isinstance(part, dict):
                raise ValueError("invalid_content")
            kind = part.get("type")
            if kind not in ("output_text", "refusal"):
                continue
            value = part.get("text" if kind == "output_text" else "refusal")
            if not isinstance(value, str):
                raise ValueError("invalid_text")
            text.append(value)
            refused |= kind == "refusal"
    return "".join(text), refused


def response_identity(event: dict) -> str | None:
    """An omitted ID is compatible with older gateways. None signals a malformed/conflicting ID."""
    response = event.get("response")
    values = [obj[key] for obj, key in ((event, "response_id"), (response, "id"))
              if isinstance(obj, dict) and key in obj]
    if any(not isinstance(value, str) or not value.strip() for value in values) or len(set(values)) > 1:
        return None
    return values[0] if values else ""


def previous_response_identity(event: dict) -> str | None:
    """Null is a valid omitted optional link. Preserve invalid links as an unmatchable blank ID."""
    values = [obj["previous_response_id"] for obj in (event, event.get("response"))
              if isinstance(obj, dict) and obj.get("previous_response_id") is not None]
    if not values:
        return None
    if any(not isinstance(value, str) or not value.strip() or value != values[0] for value in values):
        return ""
    return values[0]
