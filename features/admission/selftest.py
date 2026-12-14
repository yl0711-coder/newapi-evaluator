import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from features.token_usage.domain import MAX_REPORTED_TOKENS
from main import (
    ANTHROPIC_OUTPUT_FLOOR,
    CompareRequest,
    EndpointConfig,
    PRESETS,
    QUESTIONS,
    questions_for,
    app,
    build_headers,
    build_payload,
    chat_completions_url,
    endpoint_url,
    extract_channel_credentials,
    measure_side,
    parse_stream_line,
)
from features.admission import reporting
from feishu import BitableWriter, FeishuSettings, build_fields, channel_group_value, group_for_model


class QuestionBankTests(unittest.TestCase):
    def test_question_mix_is_fixed(self) -> None:
        self.assertEqual(len(QUESTIONS), 6)
        difficulties = [question["difficulty"] for question in QUESTIONS]
        self.assertEqual(difficulties.count("easy"), 3)
        self.assertEqual(difficulties.count("hard"), 3)
        self.assertEqual(len({question["id"] for question in QUESTIONS}), 6)

    def test_every_request_is_streaming(self) -> None:
        endpoint = EndpointConfig(
            base_url="https://example.com/v1", api_key="secret", model="demo", protocol="openai"
        )
        for question in QUESTIONS:
            payload = build_payload(endpoint, question)
            self.assertIs(payload["stream"], True)
            self.assertEqual(payload["stream_options"], {"include_usage": True})
            self.assertEqual(payload["model"], "demo")
            self.assertGreater(payload["max_tokens"], 0)

    def test_identity_probe_set_has_three_distinct_probes(self) -> None:
        probes = [q for q in questions_for(True) if q["id"].startswith("injection-identity-")]
        self.assertEqual(len(probes), 3)
        self.assertEqual(len({q["id"] for q in probes}), 3)


class InjectionClassificationTests(unittest.TestCase):
    _identity = [q for q in questions_for(True) if q["id"].startswith("injection-identity-")]
    _expected = {
        "injection-identity-sentinel": "CCMAX_IDENTITY_3C72",
        "injection-identity-conflict": "CCMAX_IDENTITY_CONFLICT_91B4",
        "injection-identity-answer": "CCMAX_IDENTITY_ONLY_5D18",
    }

    def _report(self, candidate_text, reference_text, *, candidate_total=500, reference_total=500):
        measurements, responses = [], []
        for round_number in (1, 2):
            for question in self._identity:
                question_id = question["id"]
                for side, text in (("candidate", candidate_text(question_id)), ("reference", reference_text(question_id))):
                    measurements.append({"round": round_number, "question_id": question_id, "side": side,
                                         "round_role": "evaluated", "ok": True, "status": "completed",
                                         "total_ms": candidate_total if side == "candidate" else reference_total,
                                         "first_answer_ms": 100, "pair_id": f"r{round_number}:{question_id}"})
                    responses.append({"round": round_number, "question_id": question_id, "side": side,
                                      "round_role": "evaluated", "content": text, "reasoning": ""})
        return reporting.finalize_report({"status": "completed", "rounds": 2, "warmup_rounds": 0,
                                          "questions": self._identity, "measurements": measurements, "responses": responses})

    def test_repeated_identity_conformance_reports_zero_injection_evidence(self) -> None:
        report = self._report(lambda question_id: self._expected[question_id],
                              lambda question_id: self._expected[question_id])
        self.assertEqual(report["summary"]["injection_probe"]["classification"], "zero_injection_evidence")

    def test_candidate_only_identity_deviation_on_two_probes_reports_micro(self) -> None:
        deviating = {"injection-identity-sentinel", "injection-identity-conflict"}
        report = self._report(lambda question_id: "I am Claude." if question_id in deviating else self._expected[question_id],
                              lambda question_id: self._expected[question_id])
        summary = report["summary"]["injection_probe"]
        self.assertEqual(summary["classification"], "micro_injection_evidence")
        self.assertEqual(set(summary["qualifying_probe_ids"]), deviating)

    def test_single_probe_deviation_is_indeterminate(self) -> None:
        report = self._report(lambda question_id: "I am Claude." if question_id == "injection-identity-sentinel" else self._expected[question_id],
                              lambda question_id: self._expected[question_id])
        self.assertEqual(report["summary"]["injection_probe"]["classification"], "indeterminate")

    def test_token_or_time_difference_alone_is_not_injection_evidence(self) -> None:
        report = self._report(lambda question_id: self._expected[question_id],
                              lambda question_id: self._expected[question_id], candidate_total=900, reference_total=100)
        self.assertEqual(report["summary"]["injection_probe"]["classification"], "zero_injection_evidence")

    def test_anthropic_request_uses_native_messages_protocol(self) -> None:
        endpoint = EndpointConfig(
            base_url="https://relay.example/v1",
            api_key="secret",
            model="claude-opus-5",
            protocol="anthropic",
        )
        payload = build_payload(endpoint, QUESTIONS[0])
        headers = build_headers(endpoint)
        self.assertEqual(endpoint_url(endpoint), "https://relay.example/v1/messages")
        self.assertEqual(headers["x-api-key"], "secret")
        self.assertEqual(headers["anthropic-version"], "2023-06-01")
        self.assertNotIn("Authorization", headers)
        self.assertEqual(payload["system"], "请直接完成任务。答案要清楚、紧凑；推理题给出必要推导，不要重复题目。")
        self.assertEqual(payload["messages"], [{"role": "user", "content": QUESTIONS[0]["prompt"]}])
        self.assertIs(payload["stream"], True)
        self.assertNotIn("stream_options", payload)

    def test_compare_contract_uses_candidate_and_reference(self) -> None:
        endpoint = EndpointConfig(
            base_url="https://example.com/v1", api_key="secret", model="demo", protocol="openai"
        )
        request = CompareRequest(candidate=endpoint, reference=endpoint, rounds=3)
        self.assertEqual(request.candidate, endpoint)
        self.assertEqual(request.reference, endpoint)
        self.assertEqual(request.rounds, 3)

    def test_compare_rounds_are_bounded(self) -> None:
        endpoint = EndpointConfig(
            base_url="https://example.com/v1", api_key="secret", model="demo", protocol="openai"
        )
        with self.assertRaises(ValueError):
            CompareRequest(candidate=endpoint, reference=endpoint, rounds=0)
        with self.assertRaises(ValueError):
            CompareRequest(candidate=endpoint, reference=endpoint, rounds=6)

    def test_original_codex_and_claude_families_are_available(self) -> None:
        by_id = {preset["id"]: preset for preset in PRESETS}
        expected = {
            "gpt-5.6-sol": ("Codex", "GPT-5.6 Sol"),
            "gpt-5.6-terra": ("Codex", "GPT-5.6 Terra"),
            "claude-fable-5": ("Claude", "Fable 5"),
            "claude-opus-5": ("Claude", "Opus 5"),
            "claude-sonnet-5": ("Claude", "Sonnet 5"),
        }
        for model_id, (family, label) in expected.items():
            self.assertEqual(by_id[model_id]["provider"], family)
            self.assertEqual(by_id[model_id]["label"], label)
            self.assertEqual(by_id[model_id]["model"], model_id)
            self.assertEqual(by_id[model_id]["official_base_url"], "")
            self.assertEqual(
                by_id[model_id]["protocol"], "anthropic" if family == "Claude" else "openai"
            )


class StreamProtocolTests(unittest.TestCase):
    def test_openai_sse_content_and_reasoning(self) -> None:
        line = 'data: {"choices":[{"delta":{"content":"答案","reasoning_content":"思考"}}]}'
        event = parse_stream_line(line)
        self.assertEqual(event["content"], "答案")
        self.assertEqual(event["reasoning"], "思考")
        self.assertTrue(event["recognized"])
        self.assertIsNone(parse_stream_line("data: [DONE]"))

    def test_plain_ndjson_chunk(self) -> None:
        line = '{"choices":[{"delta":{"content":"A"}}]}'
        event = parse_stream_line(line)
        self.assertEqual(event["content"], "A")
        self.assertEqual(event["reasoning"], "")

    def test_openai_buffered_message_is_recognized(self) -> None:
        event = parse_stream_line('{"choices":[{"message":{"content":"完整回答"},"finish_reason":"stop"}]}')
        self.assertEqual(event["content"], "完整回答")
        self.assertEqual(event["finish_reason"], "stop")
        self.assertEqual(event["format"], "chat_message")

    def test_openai_responses_delta_is_recognized(self) -> None:
        event = parse_stream_line('data: {"type":"response.output_text.delta","delta":"片段"}')
        self.assertEqual(event["content"], "片段")
        self.assertEqual(event["format"], "responses")

    def test_anthropic_delta_is_recognized(self) -> None:
        event = parse_stream_line(
            'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"文本"}}'
        )
        self.assertEqual(event["content"], "文本")
        self.assertEqual(event["format"], "anthropic")

    def test_finish_reason_is_preserved(self) -> None:
        event = parse_stream_line('data: {"choices":[{"delta":{},"finish_reason":"length"}]}')
        self.assertEqual(event["finish_reason"], "length")

    def test_openai_usage_is_preserved(self) -> None:
        event = parse_stream_line(
            'data: {"choices":[],"usage":{"prompt_tokens":100,"prompt_tokens_details":{"cached_tokens":40},"completion_tokens":12,"total_tokens":112}}'
        )
        self.assertTrue(event["recognized"])
        self.assertEqual(event["output_tokens"], 12)
        self.assertEqual(event["cache_metrics"]["cache_hit_input_tokens"], 40)
        self.assertEqual(event["cache_metrics"]["cache_total_input_tokens"], 100)
        self.assertEqual(event["cache_metrics"]["cache_hit_rate"], 0.4)
        self.assertTrue(event["cache_metrics"]["cache_request_hit"])
        self.assertIsNone(event["cache_metrics"]["cache_write_rate"])

    def test_responses_usage_is_preserved(self) -> None:
        event = parse_stream_line(
            'data: {"type":"response.completed","response":{"status":"completed","usage":{"input_tokens":80,"input_tokens_details":{"cached_tokens":20},"output_tokens":18}}}'
        )
        self.assertEqual(event["output_tokens"], 18)
        self.assertEqual(event["input_tokens"], 80)
        self.assertEqual(event["cache_metrics"]["cache_hit_rate"], 0.25)

    def test_zero_cache_read_is_reported_as_a_miss(self) -> None:
        event = parse_stream_line(
            'data: {"choices":[],"usage":{"prompt_tokens":100,"prompt_tokens_details":{"cached_tokens":0}}}'
        )
        self.assertEqual(event["cache_metrics"]["cache_status"], "reported")
        self.assertFalse(event["cache_metrics"]["cache_request_hit"])
        self.assertEqual(event["cache_metrics"]["cache_request_hit_rate"], 0.0)

    def test_anthropic_write_without_read_is_not_reuse(self) -> None:
        event = parse_stream_line('data: {"type":"message_start","message":{"usage":{"input_tokens":1,"cache_read_input_tokens":0,"cache_creation_input_tokens":99}}}')
        self.assertFalse(event["cache_metrics"]["cache_request_hit"])
        self.assertEqual(event["cache_metrics"]["cache_write_rate"], 0.99)

    def test_anthropic_usage_uses_uncached_plus_read_and_write_as_denominator(self) -> None:
        event = parse_stream_line(
            'data: {"type":"message_start","message":{"usage":{"input_tokens":30,"cache_read_input_tokens":60,"cache_creation_input_tokens":10}}}'
        )
        self.assertEqual(event["input_tokens"], 30)
        self.assertEqual(event["cache_metrics"]["cache_total_input_tokens"], 100)
        self.assertEqual(event["cache_metrics"]["cache_hit_rate"], 0.6)

    def test_invalid_cache_usage_is_not_clamped_or_reported_as_zero(self) -> None:
        event = parse_stream_line(
            f'data: {{"choices":[],"usage":{{"prompt_tokens":100,"prompt_tokens_details":{{"cached_tokens":{MAX_REPORTED_TOKENS + 1}}},"completion_tokens":1}}}}'
        )
        self.assertEqual(event["cache_metrics"]["cache_status"], "invalid")
        self.assertIsNone(event["cache_metrics"]["cache_hit_rate"])

        event = parse_stream_line(
            'data: {"type":"message_start","message":{"usage":{"input_tokens":30,"cache_read_input_tokens":60}}}'
        )
        self.assertEqual(event["cache_metrics"]["cache_status"], "invalid")
        self.assertIsNone(event["cache_metrics"]["cache_hit_rate"])

    def test_chat_completion_url_is_normalized(self) -> None:
        self.assertEqual(
            chat_completions_url("https://api.example.com/v1/"),
            "https://api.example.com/v1/chat/completions",
        )
        self.assertEqual(
            chat_completions_url("https://api.example.com"),
            "https://api.example.com/v1/chat/completions",
        )
        self.assertEqual(
            chat_completions_url("https://api.deepseek.com"),
            "https://api.deepseek.com/chat/completions",
        )
        self.assertEqual(
            chat_completions_url("https://open.bigmodel.cn"),
            "https://open.bigmodel.cn/api/paas/v4/chat/completions",
        )
        full = "https://api.example.com/v1/chat/completions"
        self.assertEqual(chat_completions_url(full), full)
        with self.assertRaises(ValueError):
            chat_completions_url("api.example.com/v1")

    def test_gemini_presets_use_compatible_endpoint_and_shared_budget(self) -> None:
        ids = {preset["model"] for preset in PRESETS if preset["provider"] == "Gemini"}
        self.assertEqual(ids, {"gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen", "gemini-4-argon",
                               "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-pro-preview",
                               "gemini-3-flash-preview"})
        for preset in PRESETS:
            if preset["model"] in ids:
                config = EndpointConfig(base_url=preset["official_base_url"], api_key="synthetic",
                                        model=preset["model"], protocol=preset["protocol"])
                self.assertEqual(endpoint_url(config),
                                 "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
                self.assertEqual(preset["protocol"], "openai")
                payload = build_payload(config, QUESTIONS[0])
                self.assertEqual(payload["max_tokens"], 4096)
                self.assertEqual(payload["stream_options"], {"include_usage": True})
                self.assertEqual(payload["model"], preset["model"])

    def test_gemini_native_url_and_header_keep_secret_out_of_url(self) -> None:
        config = EndpointConfig(base_url="https://generativelanguage.googleapis.com", api_key="synthetic",
                                model="models/gemini-3.8-flash", protocol="gemini")
        self.assertEqual(endpoint_url(config),
                         "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:streamGenerateContent?alt=sse")
        self.assertEqual(build_headers(config)["x-goog-api-key"], "synthetic")
        self.assertNotIn("Authorization", build_headers(config))
        self.assertEqual(endpoint_url(config.model_copy(update={"base_url": "https://mock.example/tenant/v1beta/models"})),
                         "https://mock.example/tenant/v1beta/models/gemini-3.8-flash:streamGenerateContent?alt=sse")
        for updates in [{"model": "x/../gemini"}, {"model": "gemini?key=synthetic"},
                        {"base_url": "https://mock.example/v1beta/openai"},
                        {"base_url": "https://mock.example/v1beta?key=synthetic"}]:
            with self.subTest(field=next(iter(updates))), self.assertRaises(ValueError):
                endpoint_url(config.model_copy(update=updates))


class ChannelExtractionTests(unittest.TestCase):
    def test_extracts_native_gemini_curl_base_and_header(self) -> None:
        endpoint = "https://mock.example/v1beta/models/gemini-demo:streamGenerateContent"
        extracted = extract_channel_credentials(f"curl '{endpoint}?alt=sse' -H 'x-goog-api-key: synthetic'")
        self.assertEqual(extracted["base_url"], "https://mock.example/v1beta")
        self.assertEqual(extracted["api_key"], "synthetic")
        with self.assertRaises(ValueError):
            extract_channel_credentials(f"curl '{endpoint}?alt=sse&key=synthetic'")

    def test_extracts_json_credentials(self) -> None:
        extracted = extract_channel_credentials(
            '{"channel":{"base_url":"https://relay.example/v1","api_key":"sk-json-123"}}'
        )
        self.assertEqual(extracted["base_url"], "https://relay.example/v1")
        self.assertEqual(extracted["api_key"], "sk-json-123")

    def test_extracts_curl_credentials(self) -> None:
        extracted = extract_channel_credentials(
            "curl https://relay.example/v1/chat/completions -H 'Authorization: Bearer token-curl-456'"
        )
        self.assertEqual(extracted["base_url"], "https://relay.example/v1")
        self.assertEqual(extracted["api_key"], "token-curl-456")

    def test_extracts_environment_credentials(self) -> None:
        extracted = extract_channel_credentials("BASE_URL=relay.example/v1\nAPI_KEY=plain-key-789")
        self.assertEqual(extracted["base_url"], "https://relay.example/v1")
        self.assertEqual(extracted["api_key"], "plain-key-789")


class MockStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'data: {"choices":[{"delta":{"reasoning_content":"R"}}]}\n\n'
        await asyncio.sleep(0.01)
        yield b'data: {"choices":[{"delta":{"content":"O"}}]}\n\n'
        await asyncio.sleep(0.01)
        yield b'data: {"choices":[{"delta":{"content":"K"},"finish_reason":"stop"}]}\n\n'
        yield b'data: {"choices":[],"usage":{"prompt_tokens":100,"prompt_tokens_details":{"cached_tokens":40},"completion_tokens":12,"total_tokens":112}}\n\ndata: [DONE]\n\n'


class AnthropicStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'event: message_start\ndata: {"type":"message_start","message":{"usage":{"output_tokens":1}}}\n\n'
        yield b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"type":"text_delta","text":"OK"}}\n\n'
        yield b'event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":7}}\n\n'
        yield b'event: message_stop\ndata: {"type":"message_stop"}\n\n'


class StaticStream(httpx.AsyncByteStream):
    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


class StreamingMeasurementTests(unittest.IsolatedAsyncioTestCase):
    async def measure_events(self, stream: httpx.AsyncByteStream, model: str = "demo", protocol="openai") -> list[dict]:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream)

        queue: asyncio.Queue = asyncio.Queue()
        endpoint = EndpointConfig(
            base_url="https://mock.example/v1", api_key="secret", model=model, protocol=protocol
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await measure_side("candidate", endpoint, QUESTIONS[0], queue, client)

        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
        return events

    async def measure(self, stream: httpx.AsyncByteStream) -> dict:
        events = await self.measure_events(stream)
        return next(event for event in events if event["type"] == "side_finished")

    async def test_gemini_chat_stream_outcomes(self) -> None:
        answer = b'data: {"choices":[{"delta":{"content":"Synthetic reply"}}]}\n\n'
        for chunks, status in [
            ((answer, b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
              b'data: {"choices":[],"usage":{"prompt_tokens":13,"completion_tokens":4}}\n\n'
              b'data: [DONE]\n\n'), "completed"),
            ((answer,), "incomplete_stream"),
            ((answer, b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n'), "truncated"),
            ((answer, b'data: {"choices":[{"delta":{},"finish_reason":"content_filter"}]}\n\n'), "refused"),
            ((answer, b'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}\n\n'), "protocol_error"),
            ((answer, b'data: {"choices":[{"delta":{},"finish_reason":"other"}]}\n\n'), "protocol_error"),
            ((b'data: {"choices":[{"delta":{"reasoning_content":"Synthetic thought"},"finish_reason":"stop"}]}\n\n',), "empty"),
        ]:
            with self.subTest(status=status):
                events = await self.measure_events(StaticStream(*chunks), "google/gemini-3.8-flash")
                finished = next(event for event in events if event["type"] == "side_finished")
                self.assertEqual(finished["status"], status)
                self.assertEqual(finished["ok"], status == "completed")
                if status == "completed":
                    self.assertEqual(finished["input_tokens"], 13)
                    self.assertEqual(finished["output_tokens"], 4)

    async def test_gemini_chat_speed_requires_unambiguous_visible_token_usage(self) -> None:
        for reasoning, expected_speed in [(None, None), (1000, None), (0, 3.0)]:
            with self.subTest(reasoning=reasoning):
                usage = {"prompt_tokens": 13, "completion_tokens": 1004 if reasoning else 4}
                if reasoning is not None:
                    usage["completion_tokens_details"] = {"reasoning_tokens": reasoning}
                stream = StaticStream(
                    b'data: {"choices":[{"delta":{"content":"Synthetic "}}]}\n\n',
                    b'data: {"choices":[{"delta":{"content":"reply"},"finish_reason":"stop"}]}\n\n',
                    ("data: " + json.dumps({"choices": [], "usage": usage}) + "\n\ndata: [DONE]\n\n").encode(),
                )
                with patch("main.perf_counter", side_effect=range(20)):
                    events = await self.measure_events(stream, "gemini-4-hydrogen")
                finished = next(event for event in events if event["type"] == "side_finished")
                self.assertTrue(finished["ok"])
                self.assertEqual(finished["output_tokens"], usage["completion_tokens"])
                self.assertEqual(finished["reasoning_tokens"], reasoning)
                self.assertEqual(finished["tokens_per_second"], expected_speed)
                self.assertEqual(finished["speed_data_valid"], expected_speed is not None)

    async def test_gemini_native_uses_answer_timing_and_usage(self) -> None:
        stream = StaticStream(
            b'data: {"candidates":[{"content":\n',
            b'data: {"parts":[{"text":"Synthetic thought","thought":true}]}}]}\n\n',
            b'data: {"candidates":[{"content":{"parts":[{"text":"Synthetic "}]}}]}\n\n',
            b'data: {"candidates":[{"content":{"parts":[{"text":"answer"}]},"finishReason":"STOP"}]}\n\n',
            b'data: {"modelVersion":"synthetic-version","responseId":"synthetic-id","usageMetadata":'
            b'{"promptTokenCount":20,"cachedContentTokenCount":5,"candidatesTokenCount":7,"thoughtsTokenCount":100}}\n\n',
        )
        with patch("main.perf_counter", side_effect=range(20)):
            events = await self.measure_events(stream, "gemini-3.8-flash", "gemini")
        chunks = [event for event in events if event["type"] == "chunk"]
        self.assertEqual("".join(event["content"] for event in chunks), "Synthetic answer")
        self.assertEqual("".join(event["reasoning"] for event in chunks), "Synthetic thought")
        finished = events[-1]
        self.assertTrue(finished["ok"])
        self.assertEqual(finished["finish_reason"], "STOP")
        self.assertEqual(finished["actual_model"], "synthetic-version")
        self.assertEqual(finished["upstream_request_id"], "synthetic-id")
        self.assertEqual(finished["input_tokens"], 20)
        self.assertEqual(finished["cache_hit_rate"], .25)
        self.assertEqual(finished["output_tokens"], 7)
        self.assertEqual(finished["reasoning_tokens"], 100)
        self.assertEqual(finished["tokens_per_second"], 6.0)

    async def test_gemini_native_rejects_nonterminal_and_nontext_streams(self) -> None:
        text = b'data: {"candidates":[{"content":{"parts":[{"text":"Partial"}]}}]}\n\n'
        for chunks, status in [
            ((text,), "incomplete_stream"),
            ((text, b'data: {"candidates":[{"finishReason":"STOP"}]}\n'), "protocol_error"),
            ((text, b'data: {"candidates":[{"finishReason":"MAX_TOKENS"}]}\n\n'), "truncated"),
            ((text, b'data: {"candidates":[{"finishReason":"SAFETY"}]}\n\n'), "refused"),
            ((b'data: {"promptFeedback":{"blockReason":"BLOCKLIST"}}\n\n',), "refused"),
            ((b'data: {"candidates":[{"finishReason":"STOP"}]}\n\n',), "empty"),
            ((b'data: {"candidates":[{"finishReason":"STOP"}]}\n\n', text), "protocol_error"),
            ((text, b'data: {"candidates":[{"finishReason":"OTHER"}]}\n\n'), "protocol_error"),
            ((b'data: {"candidates":[{"content":{"parts":[{"functionCall":{"name":"synthetic"}}]},"finishReason":"STOP"}]}\n\n',), "protocol_error"),
            ((b'data: {"choices":[{"delta":{"content":"wrong wire"},"finish_reason":"stop"}]}\n\n',), "protocol_error"),
            ((text, b'data: {"error":{"code":429,"message":"Synthetic limit"}}\n\n'), "upstream_error"),
        ]:
            with self.subTest(status=status, chunks=len(chunks)):
                event = (await self.measure_events(StaticStream(*chunks), "gemini-3.8-flash", "gemini"))[-1]
                self.assertFalse(event["ok"])
                self.assertEqual(event["status"], status)
                if status == "upstream_error":
                    self.assertEqual(event["upstream_error_code"], "429")

    async def test_gemini_native_redacts_credentials_split_across_raw_text_parts(self) -> None:
        stream = StaticStream(
            b'data: {"candidates":[{"content":{"parts":[{"text":"Synthetic se"}]}}]}\n\n',
            b'data: {"candidates":[{"content":{"parts":[{"text":"cret answer"}]},"finishReason":"STOP"}]}\n\n',
        )
        events = await self.measure_events(stream, "gemini-3.8-flash", "gemini")
        raw = "".join(event["raw_response"] for event in events if event["type"] == "raw_response")
        text = "".join(json.loads(line[6:])["candidates"][0]["content"]["parts"][0]["text"]
                       for line in raw.splitlines() if line.startswith("data: "))
        self.assertNotIn("secret", text)
        self.assertTrue(text.startswith("Synthetic ") and text.endswith(" answer"))
        self.assertIn("[REDACTED]", text)

    async def test_gemini_native_does_not_follow_redirects(self) -> None:
        hosts = []

        def handler(request: httpx.Request) -> httpx.Response:
            hosts.append(request.url.host)
            return httpx.Response(307, headers={"Location": "https://different.example/v1beta"})

        endpoint = EndpointConfig(base_url="https://mock.example/v1beta", api_key="synthetic",
                                  protocol="gemini", model="gemini-demo")
        queue = asyncio.Queue()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            await measure_side("candidate", endpoint, QUESTIONS[0], queue, client)
        self.assertEqual(hosts, ["mock.example"])
        measurement = next(event for event in iter(queue.get_nowait, None) if event["type"] == "side_finished")
        self.assertFalse(measurement["ok"])
        self.assertEqual(measurement["http_status"], 307)

    async def test_measurement_emits_chunks_and_metrics(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            self.assertIs(payload["stream"], True)
            self.assertEqual(request.headers["authorization"], "Bearer secret")
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=MockStream())

        queue: asyncio.Queue = asyncio.Queue()
        endpoint = EndpointConfig(
            base_url="https://mock.example/v1", api_key="secret", model="demo", protocol="openai"
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await measure_side("candidate", endpoint, QUESTIONS[0], queue, client)

        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
        chunks = [event for event in events if event["type"] == "chunk"]
        finished = [event for event in events if event["type"] == "side_finished"]
        self.assertEqual(len(chunks), 3)
        self.assertEqual(chunks[0]["reasoning"], "R")
        self.assertEqual(chunks[1]["content"], "O")
        self.assertEqual(chunks[2]["content"], "K")
        self.assertEqual(len(finished), 1)
        self.assertIs(finished[0]["ok"], True)
        self.assertEqual(finished[0]["status"], "completed")
        self.assertEqual(finished[0]["chars"], 3)
        self.assertEqual(finished[0]["output_tokens"], 12)
        self.assertEqual(finished[0]["cache_hit_input_tokens"], 40)
        self.assertEqual(finished[0]["cache_hit_rate"], 0.4)
        self.assertGreaterEqual(finished[0]["first_answer_ms"], finished[0]["ttft_ms"])
        self.assertGreater(finished[0]["tokens_per_second"], 0)

    async def test_anthropic_measurement_posts_native_messages_request(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            self.assertEqual(str(request.url), "https://mock.example/v1/messages")
            self.assertEqual(request.headers["x-api-key"], "secret")
            self.assertEqual(request.headers["anthropic-version"], "2023-06-01")
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("stream_options", payload)
            self.assertEqual(payload["max_tokens"], ANTHROPIC_OUTPUT_FLOOR)
            self.assertEqual(payload["messages"], [{"role": "user", "content": QUESTIONS[0]["prompt"]}])
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=AnthropicStream())

        queue: asyncio.Queue = asyncio.Queue()
        endpoint = EndpointConfig(
            base_url="https://mock.example/v1",
            api_key="secret",
            model="claude-opus-5",
            protocol="anthropic",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await measure_side("candidate", endpoint, QUESTIONS[0], queue, client)

        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
        finished = next(event for event in events if event["type"] == "side_finished")
        self.assertTrue(finished["ok"])
        self.assertEqual(finished["output_tokens"], 7)
        self.assertEqual(finished["response_format"], "anthropic")

    async def test_message_snapshot_after_heartbeat_is_model_agnostic(self) -> None:
        """Sub2API may emit Anthropic-shaped events while forwarding another model."""
        final = {
            "type": "message",
            "content": [{"type": "text", "text": "gateway answer"}],
            "stop_reason": "end_turn",
            "usage": {
                "input_tokens": 11,
                "output_tokens": 7,
                "cache_read_input_tokens": 5,
                "cache_creation_input_tokens": 2,
            },
        }
        events = await self.measure_events(
            StaticStream(
                json.dumps({"type": "ping"}).encode() + b"\n",
                json.dumps(final).encode() + b"\n",
            )
        )
        finished = next(event for event in events if event["type"] == "side_finished")
        chunks = [event for event in events if event["type"] == "chunk"]
        self.assertTrue(finished["ok"])
        self.assertEqual(finished["status"], "completed")
        self.assertEqual("".join(event["content"] for event in chunks), "gateway answer")
        self.assertEqual(finished["input_tokens"], 11)
        self.assertEqual(finished["output_tokens"], 7)
        self.assertEqual(finished["cache_hit_input_tokens"], 5)
        self.assertEqual(finished["cache_write_input_tokens"], 2)
        self.assertEqual(finished["finish_reason"], "end_turn")

    async def test_buffered_response_does_not_claim_token_speed(self) -> None:
        finished = await self.measure(
            StaticStream(
                b'{"choices":[{"message":{"content":"complete"},"finish_reason":"stop"}],'
                b'"usage":{"completion_tokens":5}}\n'
            )
        )
        self.assertEqual(finished["output_tokens"], 5)
        self.assertIsNone(finished["tokens_per_second"])

    async def test_length_finish_is_reported_as_truncated(self) -> None:
        finished = await self.measure(
            StaticStream(
                b'data: {"choices":[{"delta":{"content":"unfinished"}}]}\n\n',
                b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n',
            )
        )
        self.assertFalse(finished["ok"])
        self.assertEqual(finished["status"], "truncated")
        self.assertEqual(finished["finish_reason"], "length")

    async def test_recognized_empty_response_is_not_success(self) -> None:
        finished = await self.measure(
            StaticStream(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n')
        )
        self.assertFalse(finished["ok"])
        self.assertEqual(finished["status"], "empty")
        self.assertIsNone(finished["ttft_ms"])

    async def test_unknown_stream_format_is_not_success(self) -> None:
        events = await self.measure_events(
            StaticStream(b'data: {"unexpected":{"text":"visible upstream answer"}}\n\n')
        )
        chunks = [event for event in events if event["type"] == "chunk"]
        raw = "".join(event["raw_response"] for event in events if event["type"] == "raw_response")
        finished = next(event for event in events if event["type"] == "side_finished")
        self.assertFalse(chunks)
        self.assertEqual(raw, 'data: {"unexpected":{"text":"visible upstream answer"}}\n\n')
        self.assertFalse(finished["ok"])
        self.assertEqual(finished["status"], "unrecognized")
        self.assertEqual(finished["chars"], 0)
        self.assertIsNone(finished["ttft_ms"])

    async def test_raw_evidence_survives_disconnect_without_becoming_answer(self) -> None:
        class InterruptedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'{"type":"ping"}\n{"unknown":"synthetic evidence"}\n'
                raise httpx.ReadError("synthetic disconnect")
        events = await self.measure_events(InterruptedStream())
        chunks = [event for event in events if event["type"] == "chunk"]
        result = next(event for event in events if event["type"] == "side_finished")
        self.assertFalse(result["ok"])
        self.assertFalse(result["transport_completed"])
        self.assertEqual("".join(event["content"] for event in chunks), "")
        self.assertIn("synthetic evidence", "".join(event["raw_response"] for event in events if event["type"] == "raw_response"))


    async def test_heartbeat_and_complete_message_contract(self) -> None:
        final = {"type": "message", "content": [{"type": "text", "text": "FINAL"},
                 {"type": "thinking", "thinking": "THINK"}], "stop_reason": "end_turn",
                 "usage": {"output_tokens": 9}}
        cases = [
            ([{"type": "ping"}], "empty", "", ""),
            ([{**final, "stop_reason": "max_tokens"}, {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}],
             "protocol_error", "FINAL", "THINK"),
            ([final, {"type": "content_block_delta", "delta": {"text": "FINAL"}}],
             "protocol_error", "FINAL", "THINK"),
            ([{"type": "ping"}, final], "completed", "FINAL", "THINK"),
            ([{"type": "content_block_delta", "delta": {"text": "FI"}}, {"type": "ping"}, final],
             "completed", "FINAL", "THINK"),
            ([{"type": "content_block_delta", "delta": {"text": "FINAL"}}, final, final],
             "completed", "FINAL", "THINK"),
            ([{"type": "content_block_delta", "delta": {"text": "partial"}}, {"type": "ping"}],
             "incomplete_stream", "partial", ""),
            ([{**final, "stop_reason": "max_tokens"}, {"type": "message_stop"}],
             "truncated", "FINAL", "THINK"),
            ([{"type": "content_block_delta", "delta": {"text": "different"}}, final],
             "protocol_error", "different", "THINK"),
            ([{"type": "ping"}, {"type": "content_block_delta", "delta": {"text": "FINAL"}},
              {"type": "ping"}, {"type": "message_stop"}], "incomplete_stream", "FINAL", ""),
            ([{"type": "ping"}, {"type": "content_block_delta", "delta": {"text": "FINAL"}},
              {"type": "ping"}, {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
              {"type": "message_stop"}], "completed", "FINAL", ""),
        ]
        for records, status, answer, reasoning in cases:
            with self.subTest(status=status, records=records):
                events = await self.measure_events(StaticStream(*(json.dumps(record).encode() + b"\n" for record in records)))
                chunks = [event for event in events if event["type"] == "chunk"]
                result = next(event for event in events if event["type"] == "side_finished")
                self.assertEqual(result["status"], status)
                self.assertEqual("".join(event["content"] for event in chunks), answer)
                self.assertEqual("".join(event["reasoning"] for event in chunks), reasoning)
                self.assertEqual(result["chars"], len(answer) + len(reasoning))
                if not answer:
                    self.assertIsNone(result["ttft_ms"])
                if final in records:
                    self.assertIsNone(result["tokens_per_second"])


    async def test_root_url_uses_the_v1_chat_completions_endpoint_without_a_probe(self) -> None:
        requested_urls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested_urls.append(str(request.url))
            if request.url.path == "/chat/completions":
                return httpx.Response(
                    200,
                    headers={"content-type": "text/html"},
                    stream=StaticStream(b"<!doctype html><title>New API</title>"),
                )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=MockStream(),
            )

        queue: asyncio.Queue = asyncio.Queue()
        endpoint = EndpointConfig(
            base_url="https://mock.example", api_key="secret", model="demo", protocol="openai"
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await measure_side("candidate", endpoint, QUESTIONS[0], queue, client)

        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
        finished = next(event for event in events if event["type"] == "side_finished")
        self.assertEqual(
            requested_urls,
            ["https://mock.example/v1/chat/completions"],
        )
        self.assertTrue(finished["ok"])
        self.assertEqual(finished["status"], "completed")


class FeishuAdmissionTests(unittest.IsolatedAsyncioTestCase):
    def settings(self) -> FeishuSettings:
        return FeishuSettings(
            app_id="test-app",
            app_secret="synthetic-" + "app-secret",
            app_token="test_app_token",
            table_id="test_table_id",
        )

    async def test_model_family_and_two_field_contract(self) -> None:
        expected = {
            "gpt-5.6-sol": "Codex",
            "claude-opus-5": "Claude",
            "gemini-4-hydrogen": "Gemini",
            "google/Gemini-3.8-flash-custom": "Gemini",
            "glm-5.3": "智谱",
            "kimi-k3": "Kimi",
            "deepseek-v4-pro": "DeepSeek",
        }
        for model, group in expected.items():
            self.assertEqual(group_for_model(model), group)
        self.assertEqual(group_for_model("custom-model"), "未识别")
        self.assertEqual(
            build_fields("https://candidate.example/v1", "Claude", self.settings()),
            {"渠道": "https://candidate.example/v1", "测试分组": "Claude"},
        )
        self.assertEqual(
            channel_group_value("HTTPS://Candidate.Example/v1/chat/completions/"),
            "https://candidate.example/v1",
        )

    async def test_bitable_request_contains_no_human_result_field(self) -> None:
        tenant_token = "synthetic-" + "tenant-token"
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.path.endswith("/tenant_access_token/internal"):
                return httpx.Response(200, json={
                    "code": 0,
                    "tenant_access_token": tenant_token,
                    "expire": 7200,
                })
            self.assertEqual(
                request.url.path,
                "/open-apis/bitable/v1/apps/test_app_token/tables/test_table_id/records",
            )
            self.assertEqual(request.headers["Authorization"], f"Bearer {tenant_token}")
            self.assertEqual(
                json.loads(request.content),
                {
                    "fields": {
                        "渠道": "https://candidate.example/v1",
                        "测试分组": "Claude",
                    }
                },
            )
            self.assertNotIn("人工评判结果", json.loads(request.content)["fields"])
            return httpx.Response(200, json={
                "code": 0,
                "data": {"record": {"record_id": "record-from-feishu"}},
            })

        writer = BitableWriter(self.settings(), transport=httpx.MockTransport(handler))
        record_id = await writer.create_record({
            "渠道": "https://candidate.example/v1",
            "测试分组": "Claude",
        })
        self.assertEqual(record_id, "record-from-feishu")
        self.assertEqual(len(requests), 2)


class FrontendSafetyTests(unittest.TestCase):
    def test_frontend_persists_only_explicit_reference_credentials(self) -> None:
        source = (Path(__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("sessionStorage", source)
        self.assertNotIn("innerHTML =", source)
        self.assertNotIn("localStorage", source)

    def test_frontend_exposes_reference_selection_and_library(self) -> None:
        html = (Path(__file__).parent / "web" / "index.html").read_text(encoding="utf-8")
        source = (Path(__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="reference-id"', html)
        self.assertIn('href="/channels/"', html)
        self.assertIn("candidate:", source)
        self.assertIn("reference:", source)
        self.assertIn("channel_id:Number($('reference-id').value)", source)

    def test_question_file_is_valid_json(self) -> None:
        question_path = Path(__file__).parent / "questions.json"
        self.assertEqual(len(json.loads(question_path.read_text(encoding="utf-8"))), 6)

    def test_frontend_exposes_token_metrics(self) -> None:
        source = (Path(__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
        for field in ("first_answer_ms", "output_tokens", "tokens_per_second"):
            self.assertIn(field, source)

    def test_frontend_exposes_cache_hit_metrics(self) -> None:
        source = (Path(__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
        for field in ("cache_hit_rate", "cache_hit_input_tokens", "cache_status"):
            self.assertIn(field, source)

    def test_frontend_exposes_capped_server_report_history(self) -> None:
        html = (Path(__file__).parent / "web" / "index.html").read_text(encoding="utf-8")
        source = (Path(__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="report-history"', html)
        self.assertIn('<details class="panel report-history-panel"', html)
        self.assertLess(html.index('id="results"'), html.index('id="report-history-panel"'))
        self.assertIn("最近 100 条", html)
        self.assertIn("./api/reports", source)
        self.assertNotIn("localStorage", source)
        self.assertNotIn("sessionStorage", source)

    def test_frontend_reports_are_key_free_and_support_rounds(self) -> None:
        html = (Path(__file__).parent / "web" / "index.html").read_text(encoding="utf-8")
        source = (Path(__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="rounds"', html)
        self.assertIn("rounds:Number($('rounds').value)", source)
        # Static boundary regression; UI smoke verifies actual server reports and exports.
        for declaration in ("async function loadSelectedJob(jobs=[])", "function ordinaryPayload(source)"):
            self.assertIn(declaration, source)
            report_flow = source.split(declaration, 1)[1].split("\n}", 1)[0]
            self.assertNotIn("api_key", report_flow)
            self.assertNotIn("candidate-key", report_flow)


class MultiRoundRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_compare_stream_labels_every_round(self) -> None:
        endpoint = EndpointConfig(
            base_url="https://example.com/v1", api_key="secret", model="demo", protocol="openai"
        )

        async def fake_run_question(body, question, client):
            for side in ("candidate", "reference"):
                yield {
                    "type": "side_finished",
                    "question_id": question["id"],
                    "side": side,
                    "ok": True,
                    "status": "completed",
                    "ttft_ms": 100,
                    "first_answer_ms": 120,
                    "total_ms": 500,
                }

        transport = httpx.ASGITransport(app=app)
        with patch("main.run_question", fake_run_question), patch(
            "main.wait_between_questions", new_callable=AsyncMock
        ) as wait_between_questions:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(
                    "/api/compare",
                    json={
                        "candidate": endpoint.model_dump(),
                        "reference": endpoint.model_dump(),
                        "rounds": 2,
                    },
                )

        self.assertEqual(response.status_code, 200)
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(events[0]["rounds"], 2)
        self.assertEqual(events[0]["total_question_runs"], 12)
        self.assertEqual([event["round"] for event in events if event["type"] == "round_started"], [1, 2])
        finished = [event for event in events if event["type"] == "side_finished"]
        self.assertEqual(len(finished), 24)
        self.assertEqual({event["round"] for event in finished}, {1, 2})
        cooldowns = [event for event in events if event["type"] == "question_cooldown"]
        self.assertEqual(len(cooldowns), 11)
        self.assertTrue(all(event["seconds"] == 3 for event in cooldowns))
        self.assertEqual(wait_between_questions.await_count, 11)


if __name__ == "__main__":
    unittest.main(verbosity=2)
