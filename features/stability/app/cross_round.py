"""Persisted cross-round grading shared by reports and Feishu cards."""

def compare(current, previous):
    if not previous or current.get("state") not in {"observed", "review"}:
        return {"status": "unavailable", "baseline_due": None}
    if (current.get("manifest_hash") and previous.get("manifest_hash")
            and current["manifest_hash"] != previous["manifest_hash"]):
        return {"status": "unavailable", "baseline_due": previous.get("scheduled_at_utc"),
                "reason": "manifest_changed"}
    if (current.get("target_identity") and previous.get("target_identity")
            and current["target_identity"] != previous["target_identity"]):
        return {"status": "unavailable", "baseline_due": previous.get("scheduled_at_utc"),
                "reason": "target_changed"}
    old, new = previous.get("question_result") or {}, current.get("question_result") or {}
    if not old.get("valid") or not new.get("valid"):
        return {"status": "unavailable", "baseline_due": previous.get("scheduled_at_utc")}
    candy = new.get("probe_id") == "candy-anchor"
    old_pass = old.get("correct") is True and (not candy or old.get("candy_total") == 21)
    new_pass = new.get("correct") is True and (not candy or new.get("candy_total") == 21)
    status = "degraded" if old_pass and not new_pass else "stable" if old_pass and new_pass else "changed"
    return {"status": status, "baseline_due": previous.get("scheduled_at_utc"),
            "baseline_pass": old_pass, "current_pass": new_pass}
