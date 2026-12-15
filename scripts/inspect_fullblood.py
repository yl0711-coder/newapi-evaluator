"""Print the immutable schedule and drawing question digests without opening a data directory."""
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.fullblood import modeltrace
from features.fullblood.domain import contract, fingerprint
from features.fullblood.bitable import TABLES, fields


if __name__ == "__main__":
    value = contract()
    value["requests_per_target_per_day"] = len(value["questions"]) * (86400 // value["interval_seconds"])
    value["modeltrace"] = {**modeltrace.profile("gpt-6.2-sol", "responses"),
                           "models": modeltrace.models(), "applies_to": "new_one_shot_only",
                           "listed": modeltrace.offer("gpt-6.2-sol", "responses"),
                           "unlisted": modeltrace.offer("gpt-6.3-astra", "responses")}
    value["base"] = {"tables": TABLES, "text_fields": list(fields({}, "")), "automatic_channel_sync": False}
    value["notification"] = {"default": "off", "card_callback": "card.action.trigger",
                             "reviewer_allowlist_required": True, "sends_answer": False}
    print(json.dumps({**value, "fingerprint": fingerprint(value), "extracted_at": int(time.time()),
                      "masked_host": "registry-at-send", "requests_sent": 0, "plans_created": 0,
                      "credentials_read": False, "database_opened": False, "notifications_sent": 0},
                     ensure_ascii=False))
