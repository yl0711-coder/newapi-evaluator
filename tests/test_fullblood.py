"""Synthetic, isolated schedule, drawing, retry and protocol contracts."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, AsyncMock

import httpx

from features.admission import main as engine
from features.fullblood import domain, transport
from features.fullblood.service import FullBlood
from features.fullblood.storage import Store
from shared.registry import Conflict, Registry, RegistryError

ART = '<svg xmlns="http://www.w3.org/2000/svg"><circle r="10"/></svg>'


def response(text, status="completed"):
    return {"status": status, "output": [{"type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": text}]}]}


class ProductContracts(unittest.TestCase):
    def test_base_six_identical_and_optional_probes_compose(self):
        self.assertEqual(engine.configured_questions({}), engine.QUESTIONS)
        self.assertEqual(len(engine.QUESTIONS), 6)
        enabled = engine.questions_for(False, True)
        self.assertEqual(len(enabled), 8)
        self.assertEqual(enabled[:6], engine.QUESTIONS)
        self.assertEqual(engine.questions_for(True, True), enabled + engine.INJECTION_PROBES)
        self.assertEqual([q["max_tokens"] for q in enabled[6:]], [32768, 32768])
        self.assertEqual(domain.QUESTIONS[-1]["max_tokens"], 8192)
        self.assertEqual(domain.contract()["output_limit_per_day"], 3538944)
        self.assertEqual(domain.fingerprint(domain.contract(previous=True)),
                         "ea944b540902b46ec30e7243dcf59c872c1e308aaeb44dd240349a06eac047c6")
        self.assertEqual(domain.fingerprint(domain.contract(legacy=True)),
                         "e7f8b6732f5f0849c19054b1e71726bb5f6840e6eeb6c8b6315e440cf4f8637c")
        self.assertEqual(domain.PELICAN,
            "请用 SVG 绘制一只骑自行车的鹈鹕。\n只输出完整、可独立渲染的 SVG 代码，不要解释，不要调用图像生成工具。")
        self.assertEqual(hashlib.sha256(domain.RANDOM.encode()).hexdigest(), "e0bc380236fb70e68933e7f596c33b2043f9ba4090541e9a1b15a11248227845")
        for q in domain.DRAWINGS:
            self.assertEqual(engine.select_question_variant(q, "synthetic")["prompt"], q["prompt"])

    def test_payloads_have_no_extra_instructions(self):
        for protocol in ("openai", "responses", "gemini", "anthropic"):
            channel = dict(protocol=protocol, api_key="synthetic-model-key", base_url="https://fixture.invalid",
                           model="gemini-synthetic" if protocol == "gemini" else "synthetic-model")
            for q in domain.DRAWINGS:
                body = engine.build_payload(engine.EndpointConfig(**channel), q)
                metrics = engine._request_metrics(engine.EndpointConfig(**channel), body, drawing=True)
                self.assertEqual(metrics["max_output_tokens"], 32768)
                url, headers, followup = transport.request_parts(channel, q)
                for data in (body, followup):
                    self.assertFalse({"instructions","system","systemInstruction"} & data.keys())
                    self.assertNotIn("system", json.dumps(data))
                    self.assertEqual(json.dumps(data,ensure_ascii=False).count(json.dumps(q["prompt"],ensure_ascii=False)), 1)
                    cap = (data["generationConfig"]["maxOutputTokens"] if protocol == "gemini" else
                           data["max_output_tokens"] if protocol == "responses" else data["max_tokens"])
                    self.assertEqual(cap, 32768)
                self.assertFalse(followup.get("stream"))
                self.assertNotIn("stream_options", followup)
                self.assertNotIn("synthetic-model-key", url)
                if protocol == "gemini":
                    self.assertTrue(url.endswith(":generateContent"))
                self.assertEqual(headers["Accept"], "application/json")

    def test_grade_separates_shape_structure_and_answer(self):
        self.assertEqual(domain.grade("drawing-pelican", ART)[0], "generated")
        self.assertEqual(domain.grade("drawing-random", "<html>"+ART+"</html>")[0], "generated")
        header = '<style>header svg{width:24px;height:24px}</style><header>'+ART+'</header>'
        sprite = '<svg viewBox="0 0 2000 2000"><defs><path d="M0 0"/></defs></svg>'
        for scene in ("", "<svg><g/></svg>", "<canvas></canvas>", sprite,
                      '<div hidden>'+ART+'</div>', '<div style="display: none">'+ART+'</div>'):
            self.assertEqual(domain.grade("drawing-random", header+scene)[0], "generation_failed")
        for scene in (sprite, header, "<svg/>", "<svg><path></svg>", "<div hidden>"+ART+"</div>"):
            self.assertEqual(domain.grade("drawing-random", scene+"<main>"+ART+"</main>")[0], "review")
        self.assertEqual(domain.grade("drawing-random", sprite)[0], "generation_failed")
        self.assertEqual(domain.grade("drawing-random", ART+"<script>unfinished")[0], "generation_failed")
        self.assertEqual(domain.grade("drawing-random", header+'<svg><g/></svg><script>draw()</script>')[0], "review")
        self.assertEqual(domain.grade("drawing-random", '<svg><defs><path id="p"/></defs><use href="#p"/></svg>')[0],
                         "generated")
        for contents in ('<rect width=280 height=180 fill=blue />', '<text>A&nbsp;B</text>',
                         '<rect id="a"/><use xlink:href="#a"/>'):
            html = '<main><svg viewBox="0 0 300 200">'+contents+'</svg></main>'
            self.assertEqual(domain.grade("drawing-random", html)[0], "review")
        for broken in ("<svg><path></svg>", "<svg><rect width=200 />", "<svg><rect></g></svg>",
                       ART+'<script>let a=1</script><script>unfinished'):
            self.assertEqual(domain.grade("drawing-random", "<main>"+broken+"</main>")[0], "generation_failed")
        for value in ("", "<svg/>", "<svg><path></svg>", "hello"):
            self.assertEqual(domain.grade("drawing-random", value)[0], "generation_failed")
        self.assertEqual(domain.grade("drawing-random", "<script>f()</script>")[0], "generation_failed")
        self.assertEqual(domain.grade("drawing-random", "<script>document.createElementNS(ns,'svg')</script>")[0],
                         "review")
        self.assertEqual(domain.grade("candy", "合成的错误论证\n答案：21"), ("correct","21"))
        self.assertEqual(domain.grade("candy", "21\n答案：20"), ("wrong","20"))
        self.assertEqual(domain.grade("candy", "答案：21或20")[0], "review")
        self.assertEqual(domain.outcome("candy", "network_error", "21", True)[0], "network_error")
        self.assertEqual(domain.outcome("candy", "timeout", "21", True)[0], "timeout")
        self.assertEqual(domain.outcome("candy", "completed", "21", False)[0], "skipped")

    def test_slots_dates_and_retention_boundary(self):
        now = datetime(2026,12,15,13,0,tzinfo=domain.ZONE).timestamp()
        for offset in (0,1,1799.999,1800):
            start, end = domain.period(now + offset)
            self.assertEqual((int(end)-start)//1800 + 1,48)
        self.assertEqual(domain.period(now, "2026-12-14")[0], now-37*3600)
        with self.assertRaises(ValueError):
            domain.period(now,"2026-12-07")
        with self.assertRaises(ValueError):
            domain.period(now,"2026-12-16")

    def test_terminal_parsing_and_redaction(self):
        secret = "synthetic-hidden-value"
        def parse(data, protocol="responses"):
            return transport.parse(json.dumps(data).encode(), [secret], protocol)
        self.assertEqual(parse(response(ART)), ("completed", ART))
        self.assertNotIn(secret, parse(response(ART+secret))[1])
        self.assertEqual(parse(response("partial","incomplete")), ("incomplete","partial"))
        for protocol, data in (
            ("responses", {**response(ART, "incomplete"), "incomplete_details": {"reason":"max_output_tokens"}}),
            ("openai", {"choices":[{"message":{"content":ART}, "finish_reason":"length"}]}),
            ("anthropic", {"role":"assistant","content":[{"type":"text","text":ART}],"stop_reason":"max_tokens"}),
            ("gemini", {"candidates":[{"content":{"parts":[{"text":ART}]},"finishReason":"MAX_TOKENS"}]}),
        ):
            state, text = parse(data, protocol)
            self.assertEqual((state, text), ("truncated", ART))
            self.assertEqual(domain.outcome("drawing-random", state, text, True), ("generation_failed", "truncated"))
        bad = response(ART)
        bad["output"][0]["role"] = "user"
        self.assertEqual(parse(bad)[0], "invalid_response")
        self.assertEqual(parse({"choices":[{"message":{"content":ART},"finish_reason":"stop"}]}, "openai"),
                         ("completed",ART))
        self.assertEqual(parse({"role":"assistant","content":[{"type":"thinking","thinking":"secret"},
            {"type":"text","text":ART}],"stop_reason":"end_turn"}, "anthropic"), ("completed",ART))
        self.assertEqual(parse({"candidates":[{"content":{"parts":[{"thought":True,"text":"secret"},
            {"text":ART}]},"finishReason":"STOP"}]}, "gemini"), ("completed",ART))
        for raw in (b"invalid", b"null", b"data: [DONE]\n", b'{"status":"completed","output":"bad"}'):
            self.assertNotEqual(transport.parse(raw, [secret])[0],"completed")
        final = "data: " + json.dumps({"type":"response.completed","response":response(ART)}) + "\n"
        self.assertEqual(transport.parse(final.encode(), [secret]), ("completed",ART))
        self.assertEqual(transport.parse((final+final).encode(), [secret])[0],"invalid_response")


class Scheduling(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.registry = Registry(Path(temp.name))
        self.channel = self.registry.save(dict(name="Synthetic A", base_url="https://synthetic.invalid/v1",
                                                api_key="sample-synthetic-only"))
        self.now = 1800*1000 + 60
        self.calls = []
        self.service = FullBlood(self.registry, clock=lambda:self.now, sender=self.send)
        self.addAsyncCleanup(self.service.stop)

    async def send(self, channel, q, before):
        before()
        self.calls.append((channel["model"], q["id"]))
        return "completed", ("合成论证\n答案：21" if q["id"] == "candy" else ART)

    def enable(self, models=None, ids=None):
        args = ids or [self.channel["id"]], models or ["gpt-6-astra"]
        plan = self.service.configure(*args)
        return self.service.configure(*args, preview=plan["fingerprint"],confirm_live=True)

    async def cycle(self):
        await self.service.tick(self.now)
        if self.service.worker:
            await self.service.worker
        return self.service.history()["targets"]

    async def test_existing_schedule_only_changes_drawing_budget_after_confirmation(self):
        service = self.service
        limits = []
        async def record(channel, q, before):
            limits.append(q["max_tokens"])
            return await self.send(channel, q, before)
        service.sender = record
        with self.registry.connect() as conn:
            target = service._resolve(self.channel["id"], "gpt-6-astra", conn)
            old, _ = service._binding(self.channel["id"], "gpt-6-astra", conn)
        old["identity"] = domain.fingerprint([target.snapshot, target.channel["status"], domain.contract(previous=True)])
        self.now = service.store.enable([{**old,"revision":0}],self.now)
        preview = service.configure([1], ["gpt-6-astra"])
        self.assertEqual(preview["targets"][0]["action"], "rebind")
        self.assertEqual(preview["output_limit_per_target_per_day"], 3538944)
        await self.cycle()
        self.assertEqual(limits, [8192,8192,8192])
        self.now = self.enable()["next_due"]
        await self.cycle()
        self.assertEqual(limits[3:], [32768,32768,8192])

    async def test_request_math_order_and_no_double_debit(self):
        s = self.service
        args = [1], ["gpt-6-astra","claude-opus-5"]
        p = s.configure(*args)
        self.assertEqual([p["first_requests"],p["max_requests"],p["additional_per_day"]],[6,6,288])
        self.assertEqual([t["protocol"] for t in p["targets"]],["responses","anthropic"])
        self.assertNotIn("identity", json.dumps(p))
        with self.assertRaises(RegistryError):
            s.configure(*args,preview=p["fingerprint"])
        self.assertFalse(s.history()["targets"])
        self.enable(args[1])
        with self.assertRaises(Conflict):
            s.configure(*args,preview=p["fingerprint"],confirm_live=True)
        self.assertEqual(self.enable(args[1])["additional_per_day"],0)
        self.now = p["next_due"]-1
        await self.cycle()
        self.assertFalse(self.calls)
        self.now += 1
        await asyncio.gather(*(s.tick(self.now) for _ in range(3)))
        await s.worker
        rows = await self.cycle()
        self.assertEqual(self.calls, [(m, q["id"]) for m in args[1] for q in domain.QUESTIONS])
        self.assertEqual([len(t["samples"]) for t in rows],[3,3])
        first = rows[0]["samples"]
        self.assertEqual([i["state"] for i in first],["generated","generated","correct"])
        self.assertNotIn("answer",first[0])
        detail = s.store.detail(first[2]["id"],self.now)
        self.assertEqual(detail["answer"],"合成论证\n答案：21")
        self.assertEqual(detail["prompt"],domain.CANDY)
        self.assertNotIn("sample-synthetic-only",json.dumps(rows))

    async def test_wire_aliases_rejected_across_plans_even_with_default_port(self):
        s = self.service
        ids = [self.channel["id"]]
        for n, url in enumerate(("https://synthetic.invalid", "https://SYNTHETIC.invalid:443/v1/responses")):
            ids.append(self.registry.save(dict(name=f"Alias {n}", base_url=url,
                                               api_key="sample-synthetic-only"))["id"])
        with self.assertRaises(Conflict):
            s.configure(ids, ["gpt-6-astra"])
        self.assertFalse(s.store.targets())
        self.now = self.enable()["next_due"]
        for alias in ids[1:]:
            with self.assertRaises(Conflict):
                self.enable(ids=[alias])
        # A different credential is a distinct customer-selected target on the same URL.
        other = self.registry.save(dict(name="Different key",base_url="https://synthetic.invalid",
                                        api_key="other-synthetic-key"))
        self.enable(ids=[other["id"]])
        await self.cycle()
        self.assertEqual(len(self.calls),3)
        self.now += domain.INTERVAL
        await self.cycle()
        self.assertEqual(len(self.calls),9)
        self.assertNotIn("wire_key",json.dumps(s.history()))

    async def test_permit_blocks_same_wire_from_older_alias_plans(self):
        s = self.service
        alias = self.registry.save(dict(name="Older alias",base_url="https://synthetic.invalid/v1/responses",
                                        api_key="sample-synthetic-only"))
        self.now = self.enable()["next_due"]
        # Simulate two different raw target identities already accepted by a previous checkout.
        with self.registry.connect() as conn:
            old,_ = s._binding(alias["id"],"gpt-6-astra",conn)
        s.store.enable([{**old,"revision":0}],self.now-1)
        targets = await self.cycle()
        self.assertEqual(len(targets),2)
        self.assertEqual(len(self.calls),3)
        self.assertEqual(sorted(q for _,q in self.calls),sorted(q["id"] for q in domain.QUESTIONS))
        self.assertEqual(sum(x["attempts"] for t in targets for x in t["samples"]),3)

    async def test_duplicate_aliases_and_mapping_change(self):
        s = self.service
        ids = {m["model"]:m["id"] for m in s.catalog.models()}
        s.catalog.bind(1,ids["gpt-5.5"],"alias","openai")
        s.catalog.bind(1,ids["gpt-5.6-sol"],"alias","openai")
        with self.assertRaises(Conflict):
            s.configure([1],["gpt-5.5","gpt-5.6-sol"])
        self.now = self.enable(["gpt-5.5"])["next_due"]
        with self.assertRaises(Conflict):
            self.enable(["gpt-5.6-sol"])
        s.catalog.bind(1,ids["gpt-5.5"],"new-alias","openai")
        targets = await self.cycle()
        self.assertFalse(self.calls)
        self.assertEqual({i["reason"] for i in targets[0]["samples"]},{"target_changed"})

    async def test_history_keeps_frozen_channel_and_wire_model_after_rebind(self):
        s = self.service
        model = "gpt-5.5"
        entry = next(row for row in s.catalog.models() if row["model"]==model)
        s.catalog.bind(1,entry["id"],"before","openai")
        self.now = self.enable([model])["next_due"]
        old = (await self.cycle())[0]
        self.registry.save(dict(name="Synthetic B",base_url="https://synthetic.invalid/v1"),
                           self.channel["id"], self.channel["version"])
        s.catalog.bind(1,entry["id"],"after","responses")
        self.enable([model])
        current = s.history()["targets"][0]
        self.assertEqual((current["name"],current["wire_model"],current["protocol"]),
                         ("Synthetic B","after","responses"))
        self.assertEqual(len(current["samples"]),3)
        self.assertEqual(current["samples"],old["samples"])
        for sample in current["samples"]:
            self.assertEqual((sample["name"],sample["wire_model"],sample["protocol"]),
                             ("Synthetic A","before","openai"))
            self.assertNotIn("answer",sample)
            self.assertNotIn("prompt",sample)
            self.assertNotIn("wire_key",sample)

    async def test_pause_mid_round_and_resume_requires_preview(self):
        s = self.service
        self.now = self.enable()["next_due"]
        start, finish = asyncio.Event(), asyncio.Event()
        async def hold(channel, q, permit):
            result = await self.send(channel,q,permit)
            start.set()
            await finish.wait()
            return result
        s.sender = hold
        await s.tick(self.now)
        await asyncio.wait_for(start.wait(),2)
        s.store.pause(1,1,self.now)
        with self.assertRaises(Conflict):
            s.store.pause(1,1,self.now)
        finish.set()
        await s.worker
        self.now += 1800
        rows = await self.cycle()
        self.assertEqual(len(self.calls),1)
        self.assertEqual([i["state"] for i in rows[0]["samples"]],["generated"]+["paused"]*5)
        self.now = self.enable()["next_due"]
        await self.cycle()
        self.assertEqual(len(self.calls),4)

    async def test_concurrent_claim_restart_unknown_and_prune(self):
        s = self.service
        self.now = self.enable()["next_due"]
        with ThreadPoolExecutor(4) as pool:
            rows = sum(pool.map(lambda _:s.store.claim(self.now),range(4)),[])
        self.assertEqual(len(rows),3)
        key = rows[0]["sample_id"]
        self.assertTrue(s.store.permit(key,self.now,"synthetic-wire"))
        self.assertFalse(s.store.permit(key,self.now,"synthetic-wire"))
        restored = Store(self.registry.directory)
        restored.recover(self.now)
        self.assertEqual(restored.detail(key,self.now)["state"],"unknown")
        self.assertEqual(restored.claim(self.now),[])
        self.now += domain.RETENTION+1
        with self.assertRaises(KeyError):
            restored.detail(key,self.now)
        restored.prune(self.now)
        with restored.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM samples").fetchone()[0],0)
        self.assertEqual(len(restored.claim(self.now)),3)

    async def test_missed_window_and_invalid_confirmation(self):
        self.now = self.enable()["next_due"] + domain.WINDOW
        rows = await self.cycle()
        self.assertFalse(self.calls)
        self.assertTrue(all(i["attempts"] == 0 for i in rows[0]["samples"]))
        with self.assertRaises(RegistryError):
            self.service.configure([1,1],["gpt-6-astra"])

    async def test_no_retry_after_network_timeout_or_bad_drawing(self):
        self.now = self.enable()["next_due"]
        outcomes = iter([("network_error",""),("timeout",""),("completed","答案：13")])
        async def sender(channel,q,permit):
            permit()
            return next(outcomes)
        self.service.sender = sender
        rows = await self.cycle()
        self.assertEqual([(i["state"],i["attempts"]) for i in rows[0]["samples"]],
                         [("network_error",1),("timeout",1),("wrong",1)])

    async def test_transport_has_egress_before_permit_and_bounded_single_post(self):
        calls = []
        channel = dict(model="synthetic",protocol="responses",base_url="https://fixture.invalid",
                       api_key="synthetic-fixture-api-value")
        def request(req):
            calls.append(req.method)
            return httpx.Response(200,stream=httpx.ByteStream(b"a"*(transport.BODY_LIMIT+1)))
        with patch.object(transport,"validate_url",new=AsyncMock(side_effect=transport.EgressDenied("fixture"))):
            result = await transport.send(channel,domain.DRAWINGS[0],lambda:calls.append("permit"))
            self.assertEqual(result[0],"egress_denied")
            self.assertFalse(calls)
        with patch.object(transport,"validate_url",new=AsyncMock()), patch.object(
                transport,"guarded_transport",return_value=httpx.MockTransport(request)):
            result = await transport.send(channel,domain.DRAWINGS[0],lambda:calls.append("permit"))
            self.assertEqual(result[0],"response_too_large")
            self.assertEqual(calls,["permit","POST"])
