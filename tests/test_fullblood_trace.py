"""Offline conformance, a synthetic signed review and bounded retry/recovery in the real queue."""
import asyncio
import json
import random
import socket
import unittest
from unittest.mock import patch, AsyncMock

import httpx

from features.admission import main
from features.fullblood import bitable, domain, modeltrace as mt, transport
from shared.registry import Conflict
from tests.test_fullblood_followup import FollowupFixture, ART, SECRET

SOL = "gpt-6.2-sol"
ASTRA = "gpt-6.2-astra"
LENGTHS = (310, 320, 330)


def synthetic(weighted=True):
    rng = random.Random(1 if weighted else 123)
    if weighted:
        weights = mt._assets()["models"][11]["counts"]
        return [rng.choices(range(1, 356), weights=weights, k=n) for n in LENGTHS]
    return [[rng.randrange(1, 356) for _ in range(n)] for n in LENGTHS]


class Offline(unittest.TestCase):
    def test_pinned_assets_and_upstream_strict_reference(self):
        # Constant values generated with the unmodified upstream Python implementation.
        self.assertEqual(len(mt.models()), 22)
        self.assertEqual(mt.models()[11], SOL)
        samples = synthetic()
        match = mt.classify(samples, SOL)
        self.assertEqual((match["state"], match["predicted"]), ("match", SOL))
        self.assertAlmostEqual(match["absolute_probability"], .9949700633962261, places=8)
        self.assertAlmostEqual(match["unknown_probability"], .005022181753100295, places=8)
        self.assertEqual(mt.classify(samples[::-1], ASTRA)["state"], "mismatch")
        unknown = mt.classify(synthetic(False), SOL)
        self.assertEqual((unknown["state"], unknown["reason"]), ("inconclusive", "low_confidence"))
        self.assertAlmostEqual(unknown["unknown_probability"], .997021689379083, places=8)
        self.assertNotIn("predicted", unknown)

    def test_profiles_exact_models_and_no_extra_cost_for_unlisted(self):
        for name in ("gpt-6.3-astra", "gateway/" + SOL, SOL + "-low", "sample"):
            offer = mt.offer(name, "responses")
            self.assertEqual((offer["trace_requests"], offer["requests"], offer["max_requests"],
                              offer["max_output_limit"]), (0, 2, 2, 65536))
        self.assertEqual(mt.offer("claude-opus-4.7", "anthropic")["trace_model"], "claude-opus-4-7")
        self.assertFalse(mt.offer(SOL, "gemini")["trace_requests"])
        self.assertEqual(mt.offer(ASTRA, "responses")["max_output_limit"], 83968)

    def test_prompts_are_distinct_and_payload_budget_is_exact(self):
        questions = mt.prepare()
        self.assertEqual(len({q["id"] for q in questions}), 3)
        self.assertEqual(len({q["prompt"] for q in questions}), 3)
        self.assertEqual(len({q["expected_count"] for q in questions}), 3)
        for protocol in ("openai", "responses", "anthropic"):
            for q in questions:
                self.assertTrue(308 <= q["expected_count"] <= 342)
                self.assertIn(str(q["expected_count"]), q["prompt"])
                channel = dict(protocol=protocol, model=SOL, api_key="synthetic-only",
                               base_url="https://fixture.invalid")
                _, _, body = transport.request_parts(channel, q)
                self.assertIs(body["stream"], False)
                self.assertFalse(body.keys() & {"system", "instructions", "tools", "stream_options"})
                self.assertEqual(body.get("max_tokens", body.get("max_output_tokens")), 2048)
                self.assertIn(q["prompt"], json.dumps(body, ensure_ascii=False))

    def test_partial_or_repeated_samples_are_never_mismatches(self):
        rows = synthetic()
        for values in ([], rows[:2], [rows[0]] * 3, [rows[0], rows[1], rows[1] + [45]]):
            self.assertEqual(mt.classify(values, ASTRA)["state"], "inconclusive")
        numbers = ",".join(map(str, rows[0]))
        self.assertEqual(mt.sequence(numbers, 310), rows[0])
        for broken in (numbers[:600], "1 " * 310, "0," + numbers, "356 " + numbers, "OK\n" + numbers,
                       "-" + numbers, "1" * 20000, numbers + ".12", " ".join(map(str, range(1, 311)))):
            self.assertIsNone(mt.sequence(broken, 310))

    def test_nonfinite_output_and_malformed_bank_do_not_pass(self):
        with patch.dict(mt.ASSETS, {"bank.json": "0" * 64}):
            with self.assertRaises(ValueError):
                mt._assets()
        with patch("features.fullblood.modeltrace.v6_portable.score_v6_portable_packet",
                   return_value={"absolute_probability": float("nan"), "unknown_probability": .02,
                                 "runner_up_probability": .01}):
            self.assertEqual(mt.classify(synthetic(), ASTRA)["reason"], "scoring_error")


class Precheck(FollowupFixture, unittest.IsolatedAsyncioTestCase):
    async def start_trace(self, model=SOL):
        task = await self.submitted(model=model)
        preview = self.r.offer(self.manager, task)
        self.assertEqual([preview[k] for k in ("trace_requests", "requests", "max_requests",
                                             "output_limit", "max_output_limit")], [3, 5, 11, 71680, 83968])
        record = self.r.schedule(self.manager, task, fingerprint=preview["fingerprint"], confirm_live=True)
        self.assertFalse(self.manager.offered_key(task))
        self.assertEqual(record["window_seconds"], 960)
        return record["id"]

    def provide(self, responses, weighted=True):
        samples = iter(synthetic(weighted))
        async def sender(channel, question, permit):
            if question.get("difficulty") != "modeltrace":
                return await self.send(channel, question, permit)
            self.assertEqual(channel["api_key"], SECRET)
            permit()
            self.probes.append(question["id"])
            state = responses.pop(0) if responses else "completed"
            if state == "raise_timeout":
                raise asyncio.TimeoutError
            if state == "invalid":
                return "completed", "42"
            if state != "completed":
                return state, "partial synthetic"
            return state, ",".join(map(str, next(samples)))
        self.r.sender = sender

    async def test_disconnect_retry_same_probe_bounded_11_then_draw(self):
        self.activate(patch.object(mt, "BACKOFF", (0, 0)))
        key = await self.start_trace()
        self.provide(["network_error", "raise_timeout", "completed"] * 3)
        await self.finish(key)
        row = self.r.get(key)
        trace = row["trace"]
        self.assertEqual((trace["state"], trace["requests"], trace["valid"]), ("match", 9, 3))
        self.assertEqual(self.probes[-2:], ["drawing-pelican", "drawing-random"])
        self.assertEqual(len(self.probes), 11)
        self.assertEqual(len(set(self.probes[:9])), 3)
        for i in range(3):
            self.assertEqual(len(set(self.probes[i*3:i*3+3])), 1)
            self.assertEqual([a["status"] for a in trace["samples"][i]["attempts"]],
                             ["network_error", "timeout", "valid"])
        self.assertNotIn("partial synthetic", json.dumps(row))
        self.assertFalse(self.r.secrets)
        self.r.recover()
        self.r.tick(self.now)
        self.assertFalse(self.r.workers)
        self.assertEqual(len(self.cards), 1)

    async def test_strict_mismatch_no_drawing_pass_or_sync(self):
        key = await self.start_trace(ASTRA)
        self.provide([])
        await self.finish(key)
        row = self.r.get(key)
        self.assertEqual((row["state"], row["trace"]["predicted"], row["review"]), ("mismatch", SOL, "pending"))
        self.assertTrue(all(r["attempts"] == 0 and r["state"] == "skipped" for r in row["results"]))
        self.assertEqual(len(self.probes), 3)
        self.assertFalse(self.r.secrets)
        self.assertFalse(self.registry.list())
        self.assertEqual(len(self.cards), 1)
        card = json.dumps(self.cards[0], ensure_ascii=False)
        self.assertIn("已停止绘图", card)
        self.assertIn(SOL, card)
        self.assertNotIn(SECRET, card)
        self.assertNotIn('"pass"', card)
        self.assertNotIn("prompt", card)
        with self.assertRaises(Conflict):
            self.r.review(key, "pass", "工作台")
        self.r.review(key, "concern", "工作台")
        for kind in ("summary", "detail"):
            row = self.s.ledger.rows(kind, scope="tested")[0]
            fields = bitable.fields(row, "mock")
            self.assertEqual((fields["指纹候选"], fields["指纹有效样本"], fields["指纹请求数"],
                              fields["人工审核"]), (SOL, "3", "3", "存疑"))
            self.assertIn("偏离", fields["ModelTrace v6"])

    async def test_ambiguous_three_samples_still_draw(self):
        key = await self.start_trace()
        self.provide([], weighted=False)
        await self.finish(key)
        row = self.r.get(key)
        self.assertEqual((row["trace"]["state"], row["trace"]["reason"]), ("inconclusive", "low_confidence"))
        self.assertEqual(len(self.probes), 5)
        self.assertEqual([p["answer"] for p in row["results"]], [ART, ART])

    async def test_exhausted_network_retries_never_score_or_suppress_drawings(self):
        self.activate(patch.object(mt, "BACKOFF", (0, 0)))
        key = await self.start_trace()
        self.provide(["network_error"] * 3)
        with patch.object(mt, "classify") as score:
            await self.finish(key)
            score.assert_not_called()
        trace = self.r.get(key)["trace"]
        self.assertEqual((trace["state"], trace["reason"], trace["requests"]), ("inconclusive", "network_error", 3))
        self.assertEqual([s["state"] for s in trace["samples"]], ["network_error", "skipped", "skipped"])
        self.assertEqual(len(self.probes), 5)

    async def test_invalid_answer_not_retried(self):
        key = await self.start_trace()
        self.provide(["invalid"])
        await self.finish(key)
        trace = self.r.get(key)["trace"]
        self.assertEqual((trace["state"], trace["reason"], trace["requests"]), ("inconclusive", "invalid_sample", 1))
        self.assertEqual(len(self.probes), 3)

    async def test_http_error_never_retried(self):
        key = await self.start_trace()
        self.provide(["http_429"])
        await self.finish(key)
        trace = self.r.get(key)["trace"]
        self.assertEqual((trace["state"], trace["reason"], trace["requests"]), ("inconclusive", "http_429", 1))
        self.assertEqual(len(self.probes), 3)

    async def test_interruption_after_permit_fails_closed_across_restart(self):
        key = await self.start_trace()
        waiting = asyncio.Event()
        async def interrupted(channel, question, permit):
            permit()
            self.probes.append(question["id"])
            waiting.set()
            await asyncio.Event().wait()
        self.r.sender = interrupted
        self.now = self.r.get(key)["due"]
        self.r.tick(self.now)
        await asyncio.wait_for(waiting.wait(), 4)
        self.r.recover()
        await self.r.stop()
        self.r.recover()
        self.r.tick(self.now)
        row = self.r.get(key)
        self.assertEqual(row["state"], "unknown")
        self.assertEqual(row["trace"]["samples"][0]["attempts"], [{"sent": True, "status": "unknown"}])
        self.assertEqual(row["trace"]["state"], "unknown")
        self.assertFalse(self.r.workers)
        self.assertEqual(len(self.probes), 1)
        self.assertFalse(self.r.secrets)

    async def test_legacy_record_keeps_two_requests_without_implicit_upgrade(self):
        key = await self.start_trace()
        limits = []
        async def old_send(channel, q, before):
            limits.append(q["max_tokens"])
            return await self.send(channel, q, before)
        self.r.sender = old_send
        with self.r.store.connect(True) as db:
            db.execute("UPDATE rechecks SET trace='', contract=? WHERE id=?",
                       (domain.fingerprint(domain.contract(legacy=True)), key))
        await self.finish(key)
        self.assertEqual(self.probes, ["drawing-pelican", "drawing-random"])
        self.assertIsNone(self.r.get(key)["trace"])
        self.assertEqual(self.r.get(key)["window_seconds"], 600)
        self.assertEqual(limits, [8192,8192])

    async def test_v212_confirmation_preserves_original_budget_with_trace(self):
        key = await self.start_trace()
        with self.r.store.connect(True) as db:
            db.execute("UPDATE rechecks SET contract=? WHERE id=?",
                       ("0dc8d6b67a5b550b23df82efb06cd564a9c3256a8ff9c1864830103ae5283ec1", key))
        self.provide([])
        original = self.r.sender
        limits = []
        async def record(channel, q, permit):
            limits.append(q["max_tokens"])
            return await original(channel,q,permit)
        self.r.sender = record
        await self.finish(key)
        self.assertEqual(limits, [2048,2048,2048,8192,8192])
        self.assertEqual(self.r.get(key)["window_seconds"], 960)

    async def test_changed_policy_invalidates_confirmation_and_queued_run(self):
        task = await self.submitted(model=SOL)
        digest = self.r.offer(self.manager, task)["fingerprint"]
        with patch.object(mt, "BACKOFF", (1, 2, 3)):
            with self.assertRaises(Conflict):
                self.r.schedule(self.manager, task, fingerprint=digest, confirm_live=True)
        key = self.r.schedule(self.manager, task, fingerprint=digest, confirm_live=True)["id"]
        with patch.object(mt, "TOKENS", 4096):
            await self.finish(key)
        self.assertEqual(self.r.get(key)["state"], "target_changed")
        self.assertFalse(self.probes)


    async def test_target_change_between_retry_and_send_forbids_any_later_permit(self):
        self.activate(patch.object(mt, "BACKOFF", (0, 0)))
        self.registry.save(dict(base_url=self.submission["base_url"], api_key=SECRET, name="Approved"))
        key = await self.start_trace()
        async def changed(channel, question, permit):
            permit()
            self.probes.append(question["id"])
            row = self.registry.get(1)
            self.registry.save({**row, "api_key": "rotated-synthetic"}, 1, row["version"])
            return "network_error", ""
        self.r.sender = changed
        await self.finish(key)
        self.assertEqual(len(self.probes), 1)
        self.assertEqual(self.r.get(key)["state"], "target_changed")

    async def test_connection_abort_at_transport_retries_same_input_with_one_permit_per_post(self):
        self.activate(patch.object(mt, "BACKOFF", (0, 0)))
        key = await self.start_trace()
        sent, samples = [], iter(synthetic())
        def reply(request):
            body = json.loads(request.content)
            sent.append(body["messages"][0]["content"])
            if len(sent) == 1:
                raise httpx.RemoteProtocolError("synthetic disconnect")
            text = ",".join(map(str, next(samples))) if body["max_tokens"] == 2048 else ART
            data = {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}
            return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))
        self.r.sender = transport.send
        with patch.object(transport, "validate_url", new=AsyncMock()), patch.object(
                transport, "guarded_transport", side_effect=lambda: httpx.MockTransport(reply)):
            await self.finish(key)
        row = self.r.get(key)
        self.assertEqual(len(sent), 6)
        self.assertEqual(sent[0], sent[1])
        self.assertEqual(len(set(sent[:4])), 3)
        self.assertEqual(sent[-2:], [domain.PELICAN, domain.RANDOM])
        self.assertEqual((row["trace"]["state"], row["trace"]["requests"]), ("match", 4))
        self.assertEqual([x["attempts"] for x in row["results"]], [1, 1])

    async def test_expired_trace_window_sends_no_fingerprint_and_reserves_time_for_slow_drawings(self):
        key = await self.start_trace()
        self.provide([])
        self.now = self.r.get(key)["due"] + mt.WINDOW + 1
        self.r.tick(self.now)
        await self.r.workers[key]
        row = self.r.get(key)
        self.assertEqual((row["trace"]["reason"], row["trace"]["requests"]), ("deadline", 0))
        self.assertEqual(self.probes, ["drawing-pelican", "drawing-random"])

    async def test_pre_send_dns_failure_does_not_consume_paid_permit(self):
        self.activate(patch.object(mt, "BACKOFF", (0, 0)))
        key = await self.start_trace()
        sent, samples = [], iter(synthetic())
        def reply(request):
            body = json.loads(request.content)
            sent.append(body["max_tokens"])
            text = ",".join(map(str, next(samples))) if body["max_tokens"] == 2048 else ART
            payload = {"choices":[{"message":{"role":"assistant","content":text},"finish_reason":"stop"}]}
            return httpx.Response(200,stream=httpx.ByteStream(json.dumps(payload).encode()))
        self.r.sender = transport.send
        answers = [(socket.AF_INET,socket.SOCK_STREAM,6,"",("8.8.8.8",443))]
        with patch.object(socket, "getaddrinfo", side_effect=[
                socket.gaierror(socket.EAI_AGAIN,"synthetic temporary outage"), *[answers]*5]) as dns, patch.object(
                transport, "guarded_transport", side_effect=lambda: httpx.MockTransport(reply)):
            await self.finish(key)
        self.assertEqual(dns.call_count,6)
        self.assertEqual(sent,[2048]*3+[32768]*2)
        row = self.r.get(key)
        self.assertEqual((row["trace"]["state"], row["trace"]["requests"]), ("match", 3))
        self.assertFalse(row["trace"]["samples"][0]["attempts"][0]["sent"])

    async def test_preflight_denied_never_retries_or_sends(self):
        key = await self.start_trace()
        self.r.sender = transport.send
        blocked = [(socket.AF_INET,socket.SOCK_STREAM,6,"",("192.0.2.1",443))]
        with patch.object(socket, "getaddrinfo",return_value=blocked) as dns, patch.object(
                transport, "guarded_transport") as create:
            await self.finish(key)
        info = self.r.get(key)["trace"]
        self.assertEqual((info["requests"],len(info["samples"][0]["attempts"])),(0,1))
        self.assertEqual(info["samples"][0]["attempts"][0]["status"],"egress_denied")
        self.assertLessEqual(dns.call_count,3)
        create.assert_not_called()


class SlowDrawing(unittest.IsolatedAsyncioTestCase):
    async def test_only_drawings_extend_deadline_on_each_protocol(self):
        self.assertEqual((domain.DRAWING_TIMEOUT, domain.TIMEOUT, main.RESPONSES_TOTAL_TIMEOUT_SECONDS),
                         (300, 135, 240))
        self.assertEqual(domain.timeout_seconds(domain.QUESTIONS[-1]), 135)
        self.assertEqual(domain.RECHECK_WINDOW, 960)
        self.assertGreaterEqual(domain.RECHECK_WINDOW, 2 * domain.DRAWING_TIMEOUT + mt.WINDOW)
        self.assertGreaterEqual(domain.WINDOW, 2 * (2 * domain.DRAWING_TIMEOUT + domain.TIMEOUT))
        for protocol in ("openai", "anthropic", "responses", "gemini"):
            config = main.EndpointConfig(api_key="synthetic", base_url="https://fixture.invalid",
                                         model="mock", protocol=protocol)
            for q in domain.DRAWINGS:
                queue = asyncio.Queue()
                self.assertEqual(domain.timeout_seconds(q), 300)
                with patch.object(main, "_measure_side", new=AsyncMock()), patch.object(
                        asyncio, "wait_for", wraps=asyncio.wait_for) as wait:
                    await main.measure_side("candidate", config, q, queue, None)
                    self.assertEqual(wait.await_args.kwargs["timeout"], 300)
            with patch.object(main, "_measure_side", new=AsyncMock()), patch.object(
                    asyncio, "wait_for", wraps=asyncio.wait_for) as wait:
                await main.measure_side("candidate", config, main.QUESTIONS[0], asyncio.Queue(), None)
                if protocol in {"responses", "gemini"}:
                    self.assertEqual(wait.await_args.kwargs["timeout"], 240)
                else:
                    wait.assert_not_called()

    async def test_chat_slow_draw_timeout_closes_heartbeat_once_without_retry(self):
        closed = asyncio.Event()
        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                while True:
                    yield b": event\n\n"
                    await asyncio.sleep(.003)
            async def aclose(self):
                closed.set()
        limits = []
        def reply(request):
            limits.append(request.extensions["timeout"]["read"])
            return httpx.Response(200, stream=Stream())
        config = main.EndpointConfig(api_key="synthetic", base_url="https://fixture.invalid",
                                     model="mock", protocol="openai")
        queue = asyncio.Queue()
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            with patch.object(main, "DRAWING_TIMEOUT", .03):
                await main.measure_side("candidate", config, domain.DRAWINGS[0], queue, client)
        self.assertEqual(limits, [.03])
        self.assertTrue(closed.is_set())
        events = [queue.get_nowait() for _ in range(queue.qsize())]
        self.assertEqual([e["error_category"] for e in events if e["type"] == "side_finished"], ["total_timeout"])
