"""Pinned offline ModelTrace v6. Only the opt-in one-time recheck may use this profile."""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import threading

from features.daily_checks.domain import MT_ALIASES

from .. import domain

ROOT = Path(__file__).parent
REVISION = "09a0ae5009d943aa6cb5dd3c914b83b7e70826ac"
ASSETS = {
    "bank.json": "77e3a4b469ffdd8de4a546cc790cf71b72caf6e3de777ccb82e2ce9d39b697f7",
    "v6_portable.py": "cf2369603747d69a8b838468bf0d812b9d5e3b4f7b17ad23f366ce863883b3bd",
    "challenges.py": "6d235d855ce5caa17614863be19d36d8e21fd13be9c0f4874bc1132dc099020d",
    "LICENSE": "238afb57e498990742f84b9ce6167b4e256ac06104a9938ce953bc41c14bea51",
}
THRESHOLDS = {"tau_abs": .60, "dom_rival": 3.50, "dom_u": 2.0}
SAMPLES, TOKENS, TIMEOUT, WINDOW = 3, 2048, 30, 300
BACKOFF = (2, 5)
RETRYABLE = {"network_error", "timeout"}
LABELS = {"queued": "待采样", "sampling": "采样中", "match": "行为相符", "mismatch": "行为偏离，已停止绘图",
          "unsupported": "未收录，无法判定", "inconclusive": "无法判定", "unknown": "请求结果未确认",
          "skipped": "未测"}
_LOCK = threading.Lock()


def _assets():
    blobs = {}
    for name, digest in ASSETS.items():
        path = ROOT / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("缺少 ModelTrace 资产")
        data = path.read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError("ModelTrace 资产已变化")
        blobs[name] = data
    return json.loads(blobs["bank.json"])


@lru_cache(maxsize=1)
def models():
    bank = _assets()
    labels = tuple(row["id"] for row in bank["models"])
    if (bank["schema"] != "absolute-dominance-v6-bank" or len(set(labels)) != 22
            or labels != tuple(bank["v6_portable"]["present_sources"])):
        raise ValueError("ModelTrace 型号表不匹配")
    return labels


def profile(model, protocol):
    canonical = MT_ALIASES.get(model, model)
    recognized = protocol in domain.contract()["protocols"] and canonical in models()
    return {"version": "v6", "expected": canonical if recognized else "", "revision": REVISION,
            "assets": ASSETS, "strict": THRESHOLDS, "samples": SAMPLES if recognized else 0,
            "max_tokens": TOKENS, "timeout": TIMEOUT, "window": WINDOW, "backoff": BACKOFF,
            "validation": "complete-numeric-90-110-v1"}


def offer(model, protocol):
    plan = profile(model, protocol)
    base = domain.contract()["recheck"]
    probes = plan["samples"]
    maximum = probes * (1 + len(BACKOFF))
    return {**base, "trace_model": plan["expected"], "trace_version": plan["version"],
            "trace_retries": len(BACKOFF) if probes else 0, "trace_requests": probes,
            "requests": base["requests"] + probes, "max_requests": base["requests"] + maximum,
            "output_limit": base["output_limit"] + probes * TOKENS,
            "max_output_limit": base["output_limit"] + maximum * TOKENS}


def initial(plan):
    return {"version": plan["version"], "expected": plan["expected"], "predicted": "",
            "state": "queued" if plan["samples"] else "unsupported", "valid": 0, "requests": 0,
            "reason": "", "samples": [{"state": "queued", "attempts": []} for _ in range(plan["samples"])]}


def finish(trace, state):
    for sample in trace.get("samples", []):
        if sample["state"] == "running":
            sample["attempts"][-1]["status"] = sample["state"] = "unknown"
            trace["state"] = state = "unknown"
        elif sample["state"] in {"queued", "retry"}:
            sample["state"] = "skipped"
    if trace.get("state") in {"queued", "sampling"}:
        trace.update(state="skipped", reason=state)
    return state


def sequence(text, expected):
    # Conservative automatic gating. A valid HTTP terminal alone cannot establish sample quality.
    if not 308 <= expected <= 342 or len(text) > 8192:
        return None
    body = text.strip()
    if body.startswith("[") and body.endswith("]"):
        body = body[1:-1].strip()
    if not re.fullmatch(r"[0-9]{1,3}(?:[\s,，、;；]+[0-9]{1,3})*", body):
        return None
    values = [int(number) for number in re.findall("[0-9]+", body)]
    if not .9 * expected <= len(values) <= 1.1 * expected or not all(1 <= n <= 355 for n in values):
        return None
    if len(set(values)) < 40 or all(abs(a - b) == 1 for a, b in zip(values, values[1:])):
        return None
    return values


@lru_cache(maxsize=1)
def _decoded():
    bank = _assets()
    from . import v6_portable
    if any(v6_portable.OPERATING_POINTS["strict"][k] != value for k, value in THRESHOLDS.items()):
        raise ValueError("ModelTrace 阈值不匹配")
    return v6_portable.decode_portable_bank(bank["v6_portable"])


def prepare():
    with _LOCK:
        _decoded()
        from .challenges import generate_challenges
        return [dict(q, max_tokens=TOKENS, difficulty="modeltrace") for q in generate_challenges(SAMPLES)]


def classify(sequences, expected):
    if (expected not in models() or len(sequences) != SAMPLES
            or len({tuple(seq[:80]) for seq in sequences}) != SAMPLES):
        return {"state": "inconclusive", "reason": "insufficient_samples"}
    with _LOCK:
        decoded = _decoded()
        from . import v6_portable
        result = v6_portable.score_v6_portable_packet(sequences, decoded, **THRESHOLDS)
    values = {k: float(result[k]) for k in ("absolute_probability", "unknown_probability", "runner_up_probability")}
    if any(not math.isfinite(v) or not 0 <= v <= 1 for v in values.values()):
        return {"state": "inconclusive", "reason": "scoring_error"}
    p = values["absolute_probability"]
    predicted = result["predicted_source"]
    if (result["decision"] != "accept" or predicted not in models() or p < THRESHOLDS["tau_abs"]
            or p < THRESHOLDS["dom_rival"] * values["runner_up_probability"]
            or p < THRESHOLDS["dom_u"] * values["unknown_probability"]):
        return {**values, "state": "inconclusive", "reason": "low_confidence"}
    return {**values, "state": "match" if expected == predicted else "mismatch", "predicted": predicted}
