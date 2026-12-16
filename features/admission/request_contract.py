"""Credential-free snapshot of the actual request constructors used by a run."""
import hashlib
import json

from . import main as engine


def snapshot(configuration, *, token_enabled, previous_drawings=False):
    batch = configuration.get("batch")
    single = batch and batch["single_side"]
    sides = (single,) if single else ("candidate", "reference")
    seed = batch["id"] if batch else configuration["run_id"]
    endpoints = {side: engine.EndpointConfig(base_url=configuration[side]["base_url"],
        model=configuration[side]["model"], protocol=configuration[side]["protocol"],
        api_key="contract-placeholder") for side in sides}
    requests = []
    questions = engine.configured_questions(configuration, previous_drawings=previous_drawings)
    for number in range(1, configuration["rounds"] + 1):
        for question in questions:
            selected = engine.select_question_variant(question, f"{seed}:{number}")
            for side, endpoint in endpoints.items():
                requests.append({"round": number, "question_id": question["id"], "side": side,
                    "variant_id": selected.get("variant_id", "original"),
                    **({"total_timeout_seconds": engine.DRAWING_TIMEOUT} if selected.get("difficulty") == "drawing" else {}),
                    "url": engine.endpoint_url(endpoint), "headers": engine.build_headers(endpoint),
                    "body": engine.build_payload(endpoint, selected)})
    token_requests = []
    if not single and token_enabled and engine.supports_token_check(endpoints["candidate"].protocol, endpoints["reference"].protocol):
        from features.token_usage import transport
        for side, endpoint in endpoints.items():
            value = endpoint.model_dump()
            value["protocol"] = transport.protocol(value["protocol"])
            parameters = transport.ASTRA_PARAMETERS if value["model"] == "gpt-6-astra" else transport.PARAMETERS
            token_requests.append({"side": side, "url": transport.endpoint_url(value["base_url"], value["protocol"]),
                "headers": transport.headers(value), "body": transport.payload(value, {"prompt": transport.FIXED_INPUT, **parameters})})
    return {"version": 1, "questions": questions, "injection_probe": bool(configuration.get("injection_probe", False)), "requests": requests, "token_requests": token_requests}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
