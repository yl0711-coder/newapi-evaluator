"""Conservative closed-set behavioral conclusions, never identity authentication."""
import math


def conclusion(methods):
    def unknown(reason, state="review"):
        return {"label": "无法判定：" + reason, "state": state, "model": None,
                "identity_authenticated": False, "calibration_status": "unvalidated"}
    ability_items = [methods.get(method, {}) for method in ("modeltrace", "nerfed")]
    if any((item.get("score", {}).get("strategy_id", "").startswith("ability-")) for item in ability_items):
        if any(item.get("state") in {"waiting", "sampling"} for item in ability_items):
            return unknown("采样尚未完成", next(item["state"] for item in ability_items if item.get("state") in {"waiting", "sampling"}))
        if any(item.get("status") != "completed" or item.get("unknown") or item.get("not_run")
               or item.get("request_errors") or item.get("valid", 0) < 2 for item in ability_items):
            return unknown("有效样本不足或连接异常", "incomplete")
        scores = [item.get("score", {}) for item in ability_items]
        if any(not score.get("outcomes") or score.get("status") in {"incomplete", "invalid_comparison"}
               for score in scores):
            return unknown("能力题结果不完整")
        comparisons = [score.get("comparison") for score in scores]
        if all(score.get("status") == "current_only" and comparison is None for score, comparison in zip(scores, comparisons)):
            return {"label": "能力题已完成，等待历史基线", "state": "reference_missing", "model": None,
                    "identity_authenticated": False, "calibration_status": "unvalidated"}
        if any(score.get("status") not in {"degraded", "no_detected_degradation"} for score in scores):
            return unknown("基线条件不一致或比较证据不足")
        if any(score.get("status") == "degraded" for score in scores):
            return {"label": "疑似能力下降", "state": "degraded", "model": None,
                    "identity_authenticated": False, "calibration_status": "unvalidated"}
        return {"label": "未检出能力下降", "state": "observed", "model": None,
                "identity_authenticated": False, "calibration_status": "unvalidated"}

    predictions, conditions = [], []
    for method in ("modeltrace", "nerfed"):
        item = methods.get(method, {})
        if item.get("state") in {"waiting", "sampling"}:
            return unknown("采样尚未完成", item["state"])
        if (item.get("status") != "completed" or item.get("unknown") or item.get("not_run")
                or item.get("request_errors") or item.get("valid", 0) < 2):
            return unknown("有效样本不足或连接异常", "incomplete")
        score = item.get("score", {})
        rows = score.get("results", [])
        if score.get("status") != "scored" or len(rows) < 2:
            return unknown("指纹证据不足")
        top, second = rows[:2]
        values = [top.get("probability"), top.get("score"), second.get("score")]
        if any(type(v) not in {int, float} or not math.isfinite(v) for v in values):
            return unknown("指纹证据无效")
        if top["probability"] < .8 or top["score"] - second["score"] < .5:
            return unknown("候选模型区分不充分")
        if not isinstance(top.get("model"), str) or score.get("prediction") != top["model"]:
            return unknown("候选模型证据无效")
        current = score.get("conditions", {})
        parameters = current.get("parameters", {})
        if (parameters.get("reasoning_effort") != "low" or parameters.get("stream") is not False
                or parameters.get("retry_policy") != "connection-retries-v1"):
            return unknown("采样条件无法核实")
        conditions.append(tuple(current.get(k) for k in ("provider", "model", "protocol")))
        predictions.append(top["model"])
    if conditions[0] != conditions[1] or any(v is None for v in conditions[0]):
        return unknown("MT 与 Nerfed 采样条件发生变化")
    if predictions[0] != predictions[1]:
        return unknown("MT 与 Nerfed 结果不一致")
    model = predictions[0]
    return {"label": "更接近 " + ("Astra" if model == "gpt-6-astra" else model),
            "state": "observed", "model": model, "identity_authenticated": False,
            "calibration_status": "unvalidated"}
