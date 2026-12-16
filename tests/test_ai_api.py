"""Authenticated Eval HTTP operations with only synthetic local transports."""
import asyncio
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.responses import JSONResponse

from features import ai_api
from features.admission import api, main
from features.admission.jobs import AdmissionManager
from features.protocol_admission.service import Manager
from features.protocol_admission.storage import Store
from shared.registry import Registry
from workbench import create_app


class AITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.registry = Registry(root / "registry")
        self.ids = [self.registry.save({"name": f"sample-{n}", "base_url": f"https://c{n}.example/v1",
                    "api_key": f"synthetic-channel-{n}", "multiplier": 1})["id"] for n in range(3)]
        self.gate = asyncio.Event()
        self.sent = []
        self.manager = AdmissionManager(root / "admission/reports.db", self.registry,
                                        transport=httpx.MockTransport(self.upstream), token_check=AsyncMock())
        await self.manager.start()
        self.addAsyncCleanup(self.manager.stop)
        self.enterContext(patch.object(api, "_manager", return_value=self.manager))
        self.enterContext(patch.object(main, "wait_between_questions", new=AsyncMock()))
        self.enterContext(patch.object(ai_api, "get_registry", return_value=self.registry))
        self.enterContext(patch.dict(os.environ, PLATFORM_USERNAME="synthetic", PLATFORM_PASSWORD="synthetic-login"))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app("all")),
            base_url="http://testserver/api/ai/v1/", auth=("synthetic", "synthetic-login"))
        self.addAsyncCleanup(self.client.aclose)
        self.body = dict(model="synthetic-new", protocol="openai", rounds=1, concurrency=2,
                         channel_ids="all", confirm_live=True, idempotency_key="sample")

    async def upstream(self, request):
        self.sent.append((request.url.host, json.loads(request.content)))
        await self.gate.wait()
        return httpx.Response(200, content=b'data: {"choices":[{"delta":{"content":"sample"}}]}\n\ndata: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

    async def wait_sent(self, count):
        async with asyncio.timeout(5):
            while len(self.sent) < count:
                await asyncio.sleep(.01)

    async def submit(self):
        response = await self.client.post("admission/batches", json=self.body)
        self.assertEqual(response.status_code, 202, response.text)
        return "admission/batches/" + response.json()["batch_id"]

    async def test_parallel_limit_retry_metrics_and_candidates_only(self):
        url = await self.submit()
        await self.wait_sent(2)
        self.assertEqual(url, await self.submit())
        state = (await self.client.get(url)).json()
        self.assertEqual(state["counts"], {"running": 2, "queued": 1})
        self.assertEqual(len(set(host for host, _ in self.sent)), 2)
        self.assertEqual((await self.client.post("admission/batches", json={**self.body, "rounds": 2})).status_code, 409)
        self.gate.set()
        async with asyncio.timeout(10):
            while not (state := (await self.client.get(url)).json())["done"]:
                await asyncio.sleep(.02)
        self.assertEqual(state["counts"], {"succeeded": 3})
        self.assertEqual(Counter(host for host, _ in self.sent), {f"c{n}.example": 6 for n in range(3)})
        self.assertEqual([x["metrics"]["ok"] for x in state["items"]], [6]*3)
        self.manager.token_check.assert_not_awaited()
        self.assertNotIn("synthetic-channel", json.dumps(state))
        for item in state["items"]:
            summary = self.manager.public(item["task_id"])["report"]["summary"]
            self.assertTrue(summary["evidence"]["coverage_complete"])
            self.assertEqual(summary["evidence"]["candidate_ok"], 6)
            self.assertEqual(summary["counts"]["reference_only"], 0)
            response = await self.client.get(f"runs/admission/{item['task_id']}?detail=true")
            self.assertEqual(len(response.json()["result"]["questions"]), 6)

    async def test_all_cancel_and_mixed_invalid(self):
        self.body.update(concurrency="all", channel_ids=self.ids+[999])
        url = await self.submit()
        await self.wait_sent(3)
        self.assertEqual((await self.client.get(url)).json()["counts"], {"running": 3, "rejected": 1})
        stopped = (await self.client.post(url + "/cancel")).json()
        self.assertEqual(stopped["counts"], {"cancelled": 3, "rejected": 1})
        self.assertTrue(stopped["done"])

    async def test_boundaries(self):
        self.assertEqual((await self.client.get("catalog", auth=None)).status_code, 401)
        schema = (await self.client.get("openapi.json")).json()
        self.assertEqual(schema["security"], [{"workbench": []}])
        self.assertIn("/admission/batches", schema["paths"])
        self.assertIn("drawing_max_output_tokens", schema["components"]["schemas"]["TemporaryBatch"]["properties"])
        for override in ({"confirm_live": False}, {"confirm_live": 1}, {"channel_ids": []},
                         {"concurrency": 0}, {"channel_ids": [1,1]}, {"api_key": "synthetic-secret"}):
            result = await self.client.post("admission/batches", json={**self.body, **override})
            self.assertEqual(result.status_code, 422)
            self.assertNotIn("synthetic-secret", result.text)
        self.assertFalse(self.sent)

    async def test_protocol_mock_and_preview(self):
        manager = Manager(Store(self.manager.store.path.parent / "protocol"), self.registry)
        with patch.object(ai_api, "protocol_manager", return_value=manager):
            async with manager.lifespan():
                plan = {"models": ["synthetic-model"]}
                preview = (await self.client.post("protocol/preview", json=plan)).json()
                plan.update(preview_fingerprint=preview["fingerprint"])
                self.assertEqual((await self.client.post("protocol", json={**plan, "mode":"live"})).status_code, 422)
                result = (await self.client.post("protocol", json=plan)).json()
                await asyncio.wait_for(manager.task, 10)
                data = (await self.client.get("runs/protocol/" + result["run_id"] + "?detail=true")).json()
                self.assertEqual(data["progress"]["mode"], "mock")
                self.assertTrue(data["result"]["capabilities"])

    async def test_candy_and_stability(self):
        with patch.object(ai_api, "resolve_registry_target") as resolve, patch.object(ai_api, "send_probe",
                return_value={"status":"completed", "valid":True, "text":"21"}) as send:
            resolve.return_value.channel = {"model":"synthetic"}
            result = await self.client.post("candy", json=dict(channel_id=1, model="synthetic", confirm_live=True))
            self.assertIs(result.json()["answer_correct"], True)
            send.assert_awaited_once()
            from features.integrity.transport import payload
            resolve.return_value.channel.update(protocol="anthropic")
            await self.client.post("candy", json=dict(channel_id=1, model="synthetic", protocol="anthropic", confirm_live=True))
            self.assertIn("messages", payload(*send.await_args.args))
        with patch.object(ai_api.stability, "run_schedule", return_value=JSONResponse({"run_id":42, "status":"pending"})):
            result = await self.client.post("stability", json=dict(schedule_id=1, confirm_live=True))
            self.assertEqual(result.json()["run_id"], "42")

    async def test_cancel_one_and_global_limit(self):
        self.manager.batch_limit = 2
        self.body.update(concurrency="all")
        self.assertEqual((await self.client.post("admission/batches", json=self.body)).status_code, 422)
        self.body.update(concurrency=2, channel_ids=self.ids[:2])
        first = await self.submit()
        await self.wait_sent(2)
        self.body.update(idempotency_key="another", channel_ids=self.ids[2:])
        second = await self.submit()
        self.assertEqual((await self.client.get(second)).json()["counts"], {"queued": 1})
        key = (await self.client.get(first)).json()["items"][0]["task_id"]
        cancelled = await self.client.post(f"runs/admission/{key}/cancel")
        self.assertEqual(cancelled.json()["state"], "cancelled")
        await self.wait_sent(3)
        self.assertEqual((await self.client.get(first)).json()["counts"], {"running":1, "cancelled":1})

    async def test_restart_unknown_not_replayed(self):
        self.body.update(channel_ids=self.ids[:1])
        url = await self.submit()
        await self.wait_sent(1)
        await self.manager.stop()
        self.gate.set()
        await self.manager.start()
        async with asyncio.timeout(5):
            while not (state := (await self.client.get(url)).json())["done"]:
                await asyncio.sleep(.02)
        self.assertEqual(len(self.sent), 6)
        self.assertEqual(state["items"][0]["metrics"]["ok"], 5)
        self.assertEqual(state["items"][0]["metrics"]["questions"][0]["status"], "unknown")

    async def test_optional_paired_all_two_rounds_and_retention(self):
        self.body.update(reference_channel_id=self.ids[0], concurrency="all", rounds=2)
        self.gate.set()
        with patch.object(api.storage, "MAX_REPORTS", 1):
            url = await self.submit()
            async with asyncio.timeout(10):
                while not (state := (await self.client.get(url)).json())["done"]:
                    await asyncio.sleep(.02)
        self.assertEqual(state["counts"], {"succeeded": 2})
        self.assertEqual(Counter(host for host,_ in self.sent), {"c0.example":24,"c1.example":12,"c2.example":12})
        self.assertEqual(sum(self.manager.public(item["task_id"])["report_removed"] for item in state["items"]), 1)
        self.assertEqual(sum(item["report_removed"] for item in state["items"]), 1)
        listed = self.manager.list()
        self.assertEqual(len(listed), 2)
        for job in listed:
            self.assertEqual(job, self.manager.public(job["id"], include_report=False))
            self.assertNotIn("report", job)
            self.assertNotIn("request_contract", json.dumps(job))
        for item in state["items"]:
            self.assertEqual(item["metrics"]["ok"], 6)
            self.assertEqual(item["metrics"]["reference"]["ok"], 6)
            self.assertIsNone(self.manager.public(item["task_id"])["single_side"])
        for host in ("c1.example","c2.example"):
            self.assertEqual([body for channel,body in self.sent if channel == host],
                             [body for channel,body in self.sent if channel == "c1.example"])

    async def test_cancel_interrupted_reservation(self):
        model = ai_api.Batch(**self.body)
        key = hashlib.sha256(b"batch:sample").hexdigest()[:32]
        self.manager.store.reserve_batch(key, hashlib.sha256(model.model_dump_json().encode()).hexdigest(), self.ids, 2)
        result = await self.client.post(f"admission/batches/{key}/cancel")
        self.assertTrue(result.json()["done"])
        self.assertEqual((await self.client.get(await self.submit())).json()["counts"], {"rejected": 3})
        self.assertFalse(self.sent)

    async def test_drawing_reservations_keep_the_confirmed_cap_across_upgrade(self):
        await self.manager.stop()
        store = self.manager.store
        for temporary in (False, True):
            path = "admission/temporary" if temporary else "admission/batches"
            for submitted in (0, 1):
                with self.subTest(temporary=temporary, submitted=submitted):
                    token = f"old-{temporary}-{submitted}"
                    body = dict(self.temporary_body() if temporary else self.body,
                                idempotency_key=token, drawing_probe=True)
                    # Use the shipped unversioned reservation format, including the case
                    # where no first task exists from which to infer the original budget.
                    if temporary:
                        payload = ai_api.TemporaryBatch(**body).model_dump(mode="json")
                        for field in ("collection", "offer_recheck"):
                            payload.pop(field)
                        for item in payload["candidates"]:
                            item.pop("stock_id")
                        connections = [self.registry.connection_fingerprint(
                            dict(base_url=body["base_url"], api_key=c["api_key"])) for c in body["candidates"]]
                        original = json.dumps([payload, connections], sort_keys=True)
                        ids = [-1, -2]
                    else:
                        original = ai_api.Batch(**body).model_dump_json()
                        ids = self.ids
                    batch_id = hashlib.sha256((("temporary:" if temporary else "batch:")+token).encode()).hexdigest()[:32]
                    store.reserve_batch(batch_id, hashlib.sha256(original.encode()).hexdigest(), ids, 2)
                    if submitted:
                        enqueue = self.manager.enqueue
                        async def interrupted(*args, **kwargs):
                            if kwargs["batch"]["channel_id"] != ids[0]:
                                raise RuntimeError("interrupted before second item")
                            return await enqueue(*args, **kwargs)
                        with patch.object(self.manager, "enqueue", side_effect=interrupted):
                            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                                await self.client.post(path, json=body)
                    self.assertEqual(len(store.batch(batch_id)["items"]), submitted)
                    change = dict(body, drawing_max_output_tokens=32768)
                    self.assertEqual((await self.client.post(path, json=change)).status_code, 409)
                    self.assertEqual(len(store.batch(batch_id)["items"]), submitted)
                    result = await self.client.post(path, json=body)
                    self.assertEqual(result.status_code, 202)
                    first = result.json()["items"]
                    self.assertEqual(len(first), len(ids))
                    self.assertEqual((await self.client.post(path, json=body)).json()["items"], first)
                    self.assertEqual((await self.client.post(path, json=dict(body, rounds=2))).status_code, 409)
                    for item in first:
                        cfg = store.get(item["task_id"])["configuration"]
                        self.manager._verify_contract(cfg)
                        self.assertEqual([q["max_tokens"] for q in main.configured_questions(cfg)[-2:]], [8192,8192])
                        self.assertEqual([r["body"]["max_tokens"] for r in cfg["request_contract"]["requests"][-2:]],
                                         [8192,8192])
            for invalid in ("32768", 32768.0, True, 8192, 32769):
                invalid_body = dict(body, idempotency_key="bad-drawings", drawing_max_output_tokens=invalid)
                self.assertEqual((await self.client.post(path, json=invalid_body)).status_code, 422)
            legacy = dict(body, idempotency_key="old-client-first-use")
            response = await self.client.post(path, json=legacy)
            self.assertEqual(response.status_code, 202)
            for item in response.json()["items"]:
                cfg = store.get(item["task_id"])["configuration"]
                self.manager._verify_contract(cfg)
                self.assertEqual([q["max_tokens"] for q in main.configured_questions(cfg)[-2:]], [8192,8192])
            current = dict(body, idempotency_key="new-drawings", drawing_max_output_tokens=32768)
            self.assertEqual((await self.client.post(path, json=dict(current, drawing_probe=False))).status_code, 422)
            result = await self.client.post(path, json=current)
            self.assertEqual(result.status_code, 202)
            tasks = result.json()["items"]
            self.assertEqual((await self.client.post(path, json=current)).json()["items"], tasks)
            self.assertEqual((await self.client.post(path, json=dict(body, idempotency_key="new-drawings"))).status_code, 409)
            for item in tasks:
                cfg = store.get(item["task_id"])["configuration"]
                self.manager._verify_contract(cfg)
                self.assertEqual([q["max_tokens"] for q in main.configured_questions(cfg)[-2:]], [32768,32768])
        self.assertFalse(self.sent)

    async def test_ordinary_drawing_idempotency_recovers_only_an_exact_prior_request(self):
        await self.manager.stop()
        data = dict(channel_id=self.ids[0], reference_channel_id=self.ids[1], model="synthetic-new",
                    protocol="openai", confirm_live=True, idempotency_key="prior-pair", rounds=1, drawing_probe=True)
        with patch.object(main, "DRAWINGS", [dict(q, max_tokens=8192) for q in main.DRAWINGS]):
            original = await self.client.post("admission", json=data)
        self.assertEqual(original.status_code, 202)
        recovered = await self.client.post("admission", json=data)
        self.assertEqual(recovered.status_code, 202)
        self.assertEqual(recovered.json()["run_id"], original.json()["run_id"])
        for change in [dict(rounds=2), dict(drawing_probe=False), dict(channel_id=self.ids[2]),
                       dict(drawing_max_output_tokens=32768)]:
            self.assertEqual((await self.client.post("admission", json={**data, **change})).status_code, 409)
        self.assertEqual(len(self.manager.store.list()), 1)
        fresh = dict(data, idempotency_key="new-pair", drawing_max_output_tokens=32768)
        self.assertEqual((await self.client.post("admission", json=fresh)).status_code, 202)
        configs = [j["configuration"] for j in self.manager.store.list()]
        self.assertEqual(sorted([q["max_tokens"] for q in main.configured_questions(c)[-2:]] for c in configs),
                         [[8192,8192],[32768,32768]])
        self.assertFalse(self.sent)

    async def test_batch_counts_only_complete_answers_and_cache_samples(self):
        def frame(value):
            return ("data: " + json.dumps(value) + "\n\n").encode()
        text = frame({"choices": [{"delta": {"content": "synthetic"}}]})
        stop = frame({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        done = b"data: [DONE]\n\n"
        def usage(n):
            return frame({"choices": [], "usage": {"prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": n}}})
        cases = iter([text + stop + usage(0) + done, text + usage(5), text + stop + done,
                      text + stop + usage(11) + done, text + stop + usage(2) + usage(8) + done,
                      text + stop + usage(5) + done])
        self.manager.transport = httpx.MockTransport(lambda request: httpx.Response(200, content=next(cases)))
        self.body.update(channel_ids=self.ids[:1])
        url = await self.submit()
        async with asyncio.timeout(5):
            while not (state := (await self.client.get(url)).json())["done"]:
                await asyncio.sleep(.02)
        item = state["items"][0]
        self.assertEqual(item["state"], "succeeded")
        self.assertEqual(item["metrics"]["ok"], 5)
        self.assertEqual(item["metrics"]["questions"][1]["status"], "incomplete_stream")
        job = self.manager.public(item["task_id"])
        cache = job["report"]["summary"]["cache"]["candidate"]
        self.assertEqual((cache["reported_requests"], cache["observed_requests"]), (2, 6))
        self.assertEqual((cache["rate"], cache["request_hit_rate"]), (.25, .5))
        self.assertEqual(job["report"]["measurements"][4]["cache_hit_input_tokens"], 8)
        self.assertTrue(job["report"]["measurements"][4]["cache_usage_conflict"])

    async def test_cancel_intent_survives_exit_before_individual_workers_stop(self):
        self.body.update(concurrency=1)
        url = await self.submit()
        await self.wait_sent(1)
        self.manager.store.seal_batch(url.split("/")[-1])
        # Crash boundary after recording the batch cancellation, before draining workers.
        await self.manager.stop()
        await self.manager.start()
        state = (await self.client.get(url)).json()
        self.assertEqual(state["counts"], {"cancelled": 3})
        self.assertTrue(state["done"])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(state["items"][0]["metrics"]["questions"][0]["status"], "unknown")
        self.assertEqual((await self.client.post(url + "/cancel")).json(), state)

    async def test_retry_after_a_lower_server_limit_reads_existing_batch(self):
        url = await self.submit()
        await self.wait_sent(2)
        self.manager.batch_limit = 1
        self.assertEqual(await self.submit(), url)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual((await self.client.post("admission/batches", json={**self.body, "rounds": 2})).status_code, 409)

    async def test_retry_before_snapshot_recovers_only_never_sent_batch_item(self):
        self.body.update(channel_ids=self.ids[:1])
        with patch.object(self.manager.store, "create", side_effect=RuntimeError("simulated exit")):
            with self.assertRaises(RuntimeError):
                await ai_api.submit_batch(ai_api.Batch(**self.body))
        await self.manager.stop()
        await self.manager.start()
        self.assertEqual(self.sent, [])
        self.gate.set()
        url = await self.submit()
        async with asyncio.timeout(5):
            while not (state := (await self.client.get(url)).json())["done"]:
                await asyncio.sleep(.02)
        self.assertEqual(state["counts"], {"succeeded": 1})
        self.assertEqual(len(self.sent), 6)

    async def test_ordinary_fifo_independent(self):
        data = dict(channel_id=self.ids[0], reference_channel_id=self.ids[1], model="synthetic-new",
                    protocol="openai", confirm_live=True, idempotency_key="paired", rounds=1)
        job = (await self.client.post("admission", json=data)).json()
        await self.wait_sent(2)
        self.body.update(channel_ids=self.ids[2:])
        url = await self.submit()
        await self.wait_sent(3)
        self.assertEqual((await self.client.get(url)).json()["counts"], {"running":1})
        self.assertEqual((await self.client.get("runs/admission/" + job["run_id"])).json()["state"], "running")
        self.assertEqual(set(host for host,_ in self.sent), {"c0.example","c1.example","c2.example"})

    async def test_reference_only_online_39_parallel(self):
        for i in range(40):
            self.registry.save({"base_url": f"https://r{i}.example/v1", "api_key": f"synthetic-ref-{i}",
                                "multiplier":1, "status":"online", "enabled":i < 39})
        self.body.update(channel_ids="online", concurrency="all", target_side="reference", expected_channels=40)
        self.assertEqual((await self.client.post("admission/batches", json=self.body)).status_code, 409)
        self.assertFalse(self.sent)
        self.body["expected_channels"] = 39
        url = await self.submit()
        await self.wait_sent(39)
        self.assertEqual((await self.client.get(url)).json()["counts"], {"running":39})
        self.assertEqual(Counter(host for host,_ in self.sent), {f"r{i}.example":1 for i in range(39)})
        self.gate.set()
        async with asyncio.timeout(60):
            while not (state := (await self.client.get(url)).json())["done"]:
                await asyncio.sleep(.1)
        self.assertEqual(state["counts"], {"succeeded":39})
        self.assertEqual(Counter(host for host,_ in self.sent), {f"r{i}.example":6 for i in range(39)})
        self.manager.token_check.assert_not_awaited()
        retained = 0
        for item in state["items"]:
            self.assertEqual(item["metrics"]["side"], "reference")
            self.assertEqual(item["metrics"]["ok"], 6)
            job = self.manager.public(item["task_id"])
            self.assertEqual(job["single_side"], "reference")
            self.assertEqual(item["report_removed"], job["report_removed"])
            if job["report_removed"]:
                continue
            retained += 1
            report = job["report"]
            self.assertEqual({m["side"] for m in report["measurements"]}, {"reference"})
            self.assertEqual({m["side"] for m in report["responses"]}, {"reference"})
            self.assertEqual(report["summary"]["evidence"]["reference_ok"], 6)
            self.assertEqual({m["candidate_status"] for m in report["pairs"]}, {"not_requested"})
        self.assertEqual(retained,39)
        with patch.object(api.storage, "DB_PATH", self.manager.store.path):
            api.storage.close()
            try:
                for item in state["items"]:
                    detail = await api.report_detail(item["report_id"])
                    self.assertEqual(detail["reference"]["channel_id"], item["channel_id"])
                    self.assertEqual(detail["summary"]["evidence"]["reference_ok"], 6)
            finally:
                api.storage.close()

    async def test_reference_only_restart_revalidates_online(self):
        channel = self.registry.save({"base_url":"https://online.example/v1", "api_key":"synthetic-online",
                                      "status":"online", "multiplier":1})
        self.body.update(channel_ids="online", target_side="reference", expected_channels=1)
        url = await self.submit()
        await self.wait_sent(1)
        await self.manager.stop()
        self.registry.save({**channel, "status":"recorded"}, channel["id"], channel["version"])
        self.gate.set()
        await self.manager.start()
        self.assertEqual((await self.client.get(url)).json()["counts"], {"failed":1})
        self.assertEqual(len(self.sent),1)

    def temporary_body(self):
        return {**{k:v for k,v in self.body.items() if k != "channel_ids"},
                "base_url":"https://upstream.example/v1",
                "candidates":[{"name":f"group-{i}", "api_key":f"synthetic-tmp-secret-{i}"} for i in range(2)]}

    async def test_temporary_without_registry_parallel_and_no_reference(self):
        body = self.temporary_body()
        self.gate.set()
        before = self.registry.list()
        with patch.object(self.registry, "resolve", side_effect=AssertionError("unexpected registry lookup")):
            result = await self.client.post("admission/temporary", json=body)
            self.assertEqual(result.status_code, 202, result.text)
            url = "admission/batches/" + result.json()["batch_id"]
            async with asyncio.timeout(10):
                while not (state := (await self.client.get(url)).json())["done"]:
                    await asyncio.sleep(.02)
        self.assertEqual(state["counts"], {"succeeded":2})
        self.assertEqual([x["channel_id"] for x in state["items"]], [-1, -2])
        for item in state["items"]:
            job = self.manager.public(item["task_id"])
            self.assertNotIn("synthetic-tmp-secret", json.dumps(job))
            self.assertNotIn("channel_id", job["report"]["candidate"])
            self.assertEqual(job["report"]["reference"]["base_url"], "https://placeholder.invalid/v1")
            self.assertEqual(item["metrics"]["ok"], 6)
        self.assertEqual(self.registry.list(),before)
        self.assertEqual((await self.client.post("admission/temporary", json=body)).status_code, 202)
        body["candidates"][0]["api_key"] = "synthetic-changed-key"
        self.assertEqual((await self.client.post("admission/temporary", json=body)).status_code,409)
        self.assertEqual([h for h,_ in self.sent], ["upstream.example"]*12)
        self.manager.token_check.assert_not_awaited()
        self.assertNotIn(b"synthetic-tmp-secret", self.manager.store.path.read_bytes())

    async def test_temporary_confirmation_and_validation(self):
        body = self.temporary_body()
        for change in ({"confirm_live":False}, {"target_side":"reference"}, {"base_url":"http://example.org"},
                       {"channel_ids":"all"}, {"candidates":[]}, {"candidates":body["candidates"][:1]*2},
                       {"model":body["candidates"][1]["api_key"]}, {"rounds":6}, {"reference_channel_id":0}):
            response = await self.client.post("admission/temporary", json={**body, **change})
            self.assertEqual(response.status_code,422,response.text)
            self.assertNotIn("synthetic-tmp-secret",response.text)
        self.assertFalse(self.sent)

    async def test_temporary_real_reference_and_cancel(self):
        body = self.temporary_body()
        body.update(reference_channel_id=self.ids[0],concurrency=1)
        self.manager.token_check = None
        response = await self.client.post("admission/temporary",json=body)
        self.assertEqual(response.status_code,202)
        await self.wait_sent(2)
        self.assertEqual({h for h,_ in self.sent},{"upstream.example","c0.example"})
        url = "admission/batches/" + response.json()["batch_id"]
        self.assertEqual((await self.client.post(url+"/cancel")).json()["counts"],{"cancelled":2})
        before = len(self.sent)
        channel = self.registry.get(self.ids[0])
        self.registry.save({**channel, "enabled": False}, channel["id"], channel["version"])
        retry = await self.client.post("admission/temporary", json=body)
        self.assertEqual(retry.status_code, 202)
        self.assertEqual(retry.json()["counts"], {"cancelled":2})
        self.assertEqual(len(self.sent), before)
        changed = await self.client.post("admission/temporary", json={**body, "rounds": 2})
        self.assertEqual(changed.status_code, 409)

    async def test_temporary_restart_requires_original_credentials(self):
        body = self.temporary_body()
        response = await self.client.post("admission/temporary",json=body)
        await self.wait_sent(2)
        await self.manager.stop()
        await self.manager.start()
        url = "admission/batches/" + response.json()["batch_id"]
        self.assertEqual((await self.client.get(url)).json()["counts"],{"waiting_credentials":2})
        self.gate.set()
        self.assertEqual((await self.client.post("admission/temporary",json=body)).status_code,202)
        async with asyncio.timeout(10):
            while not (state := (await self.client.get(url)).json())["done"]:
                await asyncio.sleep(.02)
        self.assertEqual(state["counts"],{"succeeded":2})
        self.assertEqual(len(self.sent),12)
