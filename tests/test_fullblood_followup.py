"""End-to-end queue, durable one-shot, signed synthetic card and independent Base projections."""
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, AsyncMock, Mock
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from features import ai_api
from features.admission import api as admission, main
from features.admission.jobs import AdmissionManager
from features.fullblood import bitable, domain, feishu, service
from shared.registry import Registry, Conflict, RegistryError
from workbench import create_app

SECRET = "temporary-synthetic-candidate-913"
GROUP = "1" * 32
COLLECTION = "b" * 32
ART = '<svg viewBox="0 0 100 90"><rect x="0" width="100" height="40"/></svg>'
CFG = feishu.Config(app_id="cli_synthetic", secret="synthetic-app-secret", chat="oc_synthetic",
    encrypt="synthetic-encryption", verification="synthetic-verify", reviewers=frozenset({"ou_reviewer"}),
    origin="https://workbench.invalid", base="syntheticBase", summary="tblSummary", detail="tblDetail")


def encrypted(payload, now):
    stamp, nonce = str(int(now)), "synthetic"
    pad = padding.PKCS7(128).padder()
    iv = b"\x01"*16
    encryptor = Cipher(algorithms.AES(hashlib.sha256(CFG.encrypt.encode()).digest()),modes.CBC(iv)).encryptor()
    ciphertext = encryptor.update(pad.update(json.dumps(payload).encode()) + pad.finalize()) + encryptor.finalize()
    raw = json.dumps({"encrypt":base64.b64encode(iv + ciphertext).decode()}).encode()
    return raw, {"x-lark-request-timestamp":stamp,"x-lark-request-nonce":nonce,
                 "x-lark-signature":hashlib.sha256((stamp + nonce + CFG.encrypt).encode() + raw).hexdigest()}


def event(key, verdict="pass", operator="ou_reviewer"):
    return {"schema":"2.0","header":{"event_type":"card.action.trigger","token":CFG.verification,
            "app_id":CFG.app_id,"event_id":"evt_fixture"},"event":{"operator":{"open_id":operator},
            "context":{"open_chat_id":CFG.chat,"open_message_id":"om_fixture"},
            "action":{"tag":"button","value":{"recheck":str(key),"verdict":verdict}}}}


class FollowupFixture:
    def activate(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.registry = Registry(self.root / "registry")
        self.now = time.time()
        self.sent, self.probes, self.cards = [], [], []
        self.manager = AdmissionManager(self.root / "admission/history.db", self.registry,
                                        transport=httpx.MockTransport(self.upstream))
        await self.manager.start()
        self.addAsyncCleanup(self.manager.stop)
        self.activate(patch.object(admission.app.state, "admission_manager", self.manager))
        self.activate(patch.object(admission, "_manager", return_value=self.manager))
        self.activate(patch.object(main, "wait_between_questions", new=AsyncMock()))
        self.activate(patch.object(feishu.Config, "load", return_value=CFG))
        self.activate(patch.object(service, "get_registry",return_value=self.registry))
        self.activate(patch.object(service, "_service",None))
        self.s = service.FullBlood(self.registry, clock=lambda:self.now, sender=self.send)
        service._service = self.s
        self.addAsyncCleanup(self.s.stop)
        self.r = self.s.rechecks
        self.r.notifier = self.notify
        self.activate(patch.dict(os.environ, PLATFORM_USERNAME="synthetic",PLATFORM_PASSWORD="synthetic-login"))
        self.app = create_app("all")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
            base_url="http://testserver/api/fullblood/", auth=("synthetic","synthetic-login"))
        self.addAsyncCleanup(self.client.aclose)
        self.registration = {"collection":COLLECTION,"origin":"https://fixture.invalid","label":"合成渠道",
            "groups":[{"uid":GROUP,"group":"A","provider":"mock","multiplier":0.8},
                      {"uid":"2"*32,"group":"B","provider":"mock","multiplier":1.0}],"confirm_register":True}
        self.submission = dict(base_url="https://fixture.invalid/v1", collection=COLLECTION, model="sample",
            protocol="openai", confirm_live=True, offer_recheck=True, drawing_probe=True,
            drawing_max_output_tokens=32768, rounds=1,
            idempotency_key="batchA", candidates=[dict(stock_id=GROUP,name="Eval-Test-A-0.8x",api_key=SECRET)])

    def upstream(self, request):
        value = json.loads(request.content)
        self.sent.append(value)
        answer = ART if value["max_tokens"] == 32768 else "synthetic"
        def frame(part):
            return "data: "+json.dumps(part)+"\n\n"
        body = frame({"choices":[{"delta":{"content":answer}}]}) + frame(
            {"choices":[{"delta":{},"finish_reason":"stop"}]}) + "data: [DONE]\n\n"
        return httpx.Response(200,content=body.encode())

    async def send(self, channel, question, before):
        self.assertEqual(channel["api_key"],SECRET)
        before()
        self.probes.append(question["id"])
        return "completed", ART

    async def notify(self, report):
        self.cards.append(feishu.make_card(CFG,report))
        return domain.fingerprint("om_fixture")

    async def registered(self):
        response = await self.client.post("ledger/groups",json=self.registration)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),{"registered":2,"configured":True})

    async def submitted(self, **options):
        await self.registered()
        response = await self.client.post("http://testserver/api/ai/v1/admission/temporary",json={**self.submission,**options})
        self.assertEqual(response.status_code,202)
        task = response.json()["items"][0]["task_id"]
        async def wait_terminal():
            while self.manager.store.queue.get(task)["state"] not in ("succeeded","failed","cancelled") or task in self.manager._active:
                await asyncio.sleep(.01)
        await asyncio.wait_for(wait_terminal(),timeout=5)
        self.assertEqual(self.manager.store.queue.get(task)["state"],"succeeded")
        self.s.ledger.refresh(self.manager.store)
        return task

    async def scheduled(self, *, registry=False):
        if registry:
            self.registry.save(dict(base_url=self.submission["base_url"],api_key=SECRET,name="Approved"))
        task = await self.submitted()
        preview = self.r.offer(self.manager,task)
        record = self.r.schedule(self.manager,task,fingerprint=preview["fingerprint"],confirm_live=True)
        self.assertEqual(record["due"], self.now+1800)
        self.assertEqual(bool(record["registry_id"]),registry)
        self.assertFalse(self.manager.offered_key(task))
        return record["id"]

    async def finish(self, key):
        self.now = self.r.get(key)["due"]
        self.r.tick(self.now)
        self.r.tick(self.now)
        await self.r.workers[key]
        self.r.tick(self.now)
        if self.r.delivery_worker:
            await self.r.delivery_worker
        self.r.tick(self.now)


class Followup(FollowupFixture, unittest.IsolatedAsyncioTestCase):
    async def test_patrol_approval_requires_the_displayed_per_drawing_limit(self):
        channel = self.registry.save(dict(base_url="https://patrol.invalid", api_key="synthetic-reference", name="Patrol"))
        plan = dict(channel_ids=[channel["id"]], models=["gpt-6-astra"])
        preview = (await self.client.post("preview", json=plan)).json()
        self.assertEqual(preview["targets"][0]["drawing_max_output_tokens"], 32768)
        enabled = dict(plan, confirm_live=True, fingerprint=preview["fingerprint"])
        for changed in [{}, {"drawing_max_output_tokens":8192}, {"drawing_max_output_tokens":"32768"}]:
            self.assertEqual((await self.client.post("enable", json={**enabled, **changed})).status_code, 422)
        self.assertEqual((await self.client.post("enable", json=dict(enabled, drawing_max_output_tokens=32768))).status_code, 200)
        self.assertFalse(self.probes)

    async def test_new_group_untested_then_admission_recheck_review_and_sync(self):
        await self.registered()
        self.assertEqual(len(self.s.ledger.rows(scope="untested")),2)
        self.assertFalse(self.s.ledger.rows("detail"))
        task = await self.submitted()
        self.assertEqual(len(self.sent),8)
        self.assertEqual([i["messages"][0]["content"] for i in self.sent[-2:]],[domain.PELICAN,domain.RANDOM])
        self.assertTrue(self.manager.offered_key(task))
        self.assertEqual(len(self.s.ledger.rows(scope="untested")),1)
        self.assertEqual(self.s.ledger.rows(scope="untested")[0]["model"],"sample")
        row = self.s.ledger.rows(scope="tested")[0]
        self.assertEqual((row["ok"],row["planned"]),(8,8))
        offer = (await self.client.get(f"admissions/{task}/offer")).json()
        self.assertEqual(offer["delivery"],"app")
        self.assertFalse(offer["needs_credentials"])
        data = dict(fingerprint=offer["fingerprint"],confirm_live=True)
        url = f"admissions/{task}/recheck"
        self.assertEqual(offer["drawing_max_output_tokens"],32768)
        self.assertEqual((await self.client.post(url,json=data)).status_code,422)
        self.assertEqual((await self.client.post(url,json=dict(data,drawing_max_output_tokens=8192))).status_code,422)
        self.assertFalse(self.r.recent(2**63-1))
        data["drawing_max_output_tokens"] = offer["drawing_max_output_tokens"]
        self.assertEqual((await self.client.post(url,json={**data,"confirm_live":False})).status_code,422)
        self.assertEqual((await self.client.post(url,json={**data,"fingerprint":"e"*64})).status_code,409)
        first, second = await asyncio.gather(*[self.client.post(url,json=data) for _ in range(2)])
        key = first.json()["id"]
        self.assertEqual(second.json()["id"],key)
        self.assertFalse(self.manager.offered_key(task))
        self.r.tick(self.now+1799)
        self.assertFalse(self.probes)
        await self.finish(key)
        self.assertEqual(self.probes,["drawing-pelican","drawing-random"])
        self.assertEqual(len(self.cards),1)
        self.assertNotIn(SECRET,json.dumps(self.cards))
        self.assertNotIn("fixture.invalid",json.dumps(self.cards))
        self.assertNotIn(ART,json.dumps(self.cards))
        self.assertFalse(self.r.secrets)
        self.assertEqual(self.r.get(key)["notice"],"sent")
        self.assertEqual((await self.client.post(f"rechecks/{key}/review",json={"verdict":"pass"})).status_code,200)
        self.assertEqual(self.registry.list(),[])
        self.assertEqual(len(self.s.ledger.rows(scope="approved")),1)
        channel = self.registry.save(dict(base_url=self.submission["base_url"],name="Manual",api_key=SECRET,
                                         multiplier=0.8,scope="a",status="online"))
        reply = await self.client.post(f"ledger/groups/{GROUP}/synced",json={"channel_id":channel["id"]})
        self.assertEqual(reply.status_code,200)
        self.assertEqual(self.s.ledger.rows(scope="synced")[0]["channel_id"],channel["id"])
        detail = (await self.client.get("ledger?kind=detail")).json()["rows"]
        self.assertEqual((len(detail),detail[0]["review"],detail[0]["first"],detail[0]["channel_id"]),
                         (1,"pass","generated",channel["id"]))
        self.assertNotIn(SECRET,json.dumps(detail))
        for path in self.root.rglob("*.db*"):
            self.assertFalse(SECRET.encode() in path.read_bytes(), path.name)

    async def test_multiple_attempts_models_and_late_approval_do_not_regress_summary(self):
        first = await self.scheduled()
        await self.finish(first)
        latest = await self.submitted(idempotency_key="batchB",drawing_probe=False,drawing_max_output_tokens=None)
        self.r.review(first,"pass","工作台")
        self.assertEqual(self.s.ledger.rows(scope="tested")[0]["task_id"], latest)
        self.assertFalse(self.s.ledger.rows(scope="approved"))
        await self.submitted(idempotency_key="batchC",model="sample-2")
        self.assertEqual(len(self.s.ledger.rows()),4)
        self.assertEqual(len(self.s.ledger.rows("detail")),3)
        self.assertEqual(len(self.s.ledger.rows(scope="untested")),2)
        self.assertEqual(len(self.s.ledger.rows(q="sample-2")),2)
        self.assertEqual(len(self.s.ledger.rows("detail",scope="approved")),1)
        self.now += domain.RETENTION+100
        self.r.prune(self.now)
        with self.assertRaises(KeyError):
            self.r.get(first)
        self.assertEqual(len(self.s.ledger.rows("detail")),3)
        self.assertFalse(self.s.ledger.rows("detail")[-1]["recheck_available"])

    async def test_decline_default_and_expiration_release(self):
        task = await self.submitted()
        self.assertIn(task,self.manager._offers)
        self.assertLessEqual(self.manager._offers[task][1].when()-asyncio.get_running_loop().time(),1800)
        await self.client.post(f"admissions/{task}/decline")
        self.assertFalse(self.manager.offered_key(task))
        self.assertTrue(self.r.offer(self.manager,task)["needs_credentials"])
        other = await self.submitted(idempotency_key="batchC",offer_recheck=False)
        self.assertFalse(self.manager.offered_key(other))
        self.assertFalse(self.r.recent(100))

    async def test_restart_temporary_only_original_can_resume_and_deadline_does_not_move(self):
        key = await self.scheduled()
        due = self.r.get(key)["due"]
        await self.r.stop()
        self.assertFalse(self.r.secrets)
        self.assertEqual(self.r.get(key)["state"],"waiting_credentials")
        with self.assertRaises(Conflict):
            self.r.supply(key,"wrong-synthetic")
        self.now = due+1
        self.r.tick(self.now)
        self.assertFalse(self.probes)
        self.assertEqual(self.r.supply(key,SECRET)["due"],due)
        self.r.tick(self.now)
        await self.r.workers[key]
        self.assertEqual(len(self.probes),2)
        self.r.recover()
        self.r.tick(self.now)
        self.assertEqual(len(self.probes),2)

    async def test_public_connection_restart_and_rotation(self):
        key = await self.scheduled(registry=True)
        self.assertFalse(self.r.secrets)
        self.r.recover()
        self.assertEqual(self.r.get(key)["state"],"scheduled")
        row = self.registry.get(1)
        self.registry.save({**row, "api_key":"new-synthetic"},1,row["version"])
        await self.finish(key)
        self.assertEqual(self.r.get(key)["state"],"target_changed")
        self.assertFalse(self.probes)

    async def test_expiration_without_catchup(self):
        key = await self.scheduled()
        self.now += domain.INTERVAL + domain.RECHECK_WINDOW
        self.r.tick(self.now)
        self.assertEqual(self.r.get(key)["state"],"expired")
        self.assertFalse(self.r.secrets)
        self.assertFalse(self.probes)
        self.assertFalse(self.r.workers)

    async def test_alias_recheck_dedup_even_while_original_key_is_missing(self):
        key = await self.scheduled()
        self.r._release(key)
        self.r.recover()
        self.assertEqual(self.r.get(key)["state"], "waiting_credentials")
        for i, url in enumerate(("https://fixture.invalid", "https://FIXTURE.invalid:443/v1/chat/completions")):
            task = await self.submitted(idempotency_key=f"alias{i}", base_url=url)
            preview = self.r.offer(self.manager, task)
            with self.assertRaises(Conflict):
                self.r.schedule(self.manager, task, fingerprint=preview["fingerprint"], confirm_live=True)
        self.r.cancel(key)
        new = self.r.schedule(self.manager, task, fingerprint=preview["fingerprint"], confirm_live=True)
        self.assertNotEqual(new["id"], key)

    async def test_ledger_uses_actual_forced_protocol(self):
        task = await self.submitted(model="gpt-6-astra", protocol="openai")
        config = self.manager.store.get(task)["configuration"]
        self.assertEqual(config["candidate"]["protocol"], "responses")
        for view in ("summary", "detail"):
            rows = self.s.ledger.rows(view, scope="tested")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["protocol"], "responses")
            self.assertIn("responses", bitable.fields(rows[0],"synthetic").values())

    async def test_cancel_and_repeated_plan(self):
        key = await self.scheduled()
        task = await self.submitted(idempotency_key="batchB")
        offer = self.r.offer(self.manager,task)
        with self.assertRaises(Conflict):
            self.r.schedule(self.manager,task,fingerprint=offer["fingerprint"],confirm_live=True)
        self.r.cancel(key)
        self.assertEqual(self.r.get(key)["state"],"cancelled")
        self.r.tick(self.now+1801)
        self.assertFalse(self.probes)
        self.assertFalse(self.r.secrets)

    async def test_interrupted_permit_no_duplicate_request_or_notification(self):
        key = await self.scheduled()
        ready = asyncio.Event()
        async def stall(channel, q, permit):
            await self.send(channel,q,permit)
            ready.set()
            await asyncio.Event().wait()
        self.r.sender = stall
        self.now += 1800
        self.r.tick(self.now)
        await asyncio.wait_for(ready.wait(),2)
        await self.r.stop()
        self.r.recover()
        self.r.tick(self.now)
        await self.r.delivery_worker
        self.r.tick(self.now)
        self.assertEqual(len(self.probes),1)
        row = self.r.get(key)
        self.assertEqual([x["state"] for x in row["results"]],["unknown","skipped"])
        self.assertEqual(len(self.cards),1)
        with self.assertRaises(Conflict):
            self.r.review(key,"pass","工作台")

    async def test_all_groups_keep_case_and_localized_punctuation(self):
        form = {**self.registration, "groups":[
            {"uid":str(i)*32,"group":name,"provider":"mock","multiplier":i}
            for i,name in enumerate(("Fast","fast","二组（备用）"),1)]}
        for _ in range(2):
            result = await self.client.post("ledger/groups",json=form)
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()["registered"],3)
        rows = self.s.ledger.rows()
        self.assertCountEqual([(r["group_name"],r["state"]) for r in rows],
                              [(g["group"],"untested") for g in form["groups"]])
        self.assertEqual(len({r["row_id"] for r in rows}),3)
        for bad in ("https://fake.invalid","用户@example.invalid","test:api_key:sample","正文\\n"):
            bad_group = dict(form["groups"][0],group=bad,uid="5"*32)
            reply = await self.client.post("ledger/groups",json={**form,"collection":"a"*32,"groups":[bad_group]})
            self.assertEqual(reply.status_code,422)
        self.assertEqual(len(self.s.ledger.rows()),3)
        self.assertFalse(self.sent)

    async def test_no_registry_credential_in_group_or_publication(self):
        marker = "mock" + os.urandom(14).hex()
        ref = self.registry.save(dict(base_url="https://reference.invalid", api_key=marker, name="Ref"))
        for field in ("label", "group", "provider"):
            form = {**self.registration,"groups":[dict(g) for g in self.registration["groups"]]}
            target = form if field=="label" else form["groups"][-1]
            target[field] = "prefix" + marker
            reply = await self.client.post("ledger/groups", json=form)
            self.assertEqual(reply.status_code, 422)
            self.assertNotIn(marker, reply.text)
        with self.s.store.connect() as db:
            for table in ("inventory", "progress", "publications"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        await self.registered()
        with self.s.store.connect() as db:
            before = [tuple(r) for r in db.execute("SELECT * FROM publications ORDER BY item")]
        for reference in (None, ref["id"]):
            body = {**self.submission, "model":"x-"+marker, "reference_channel_id":reference}
            reply = await self.client.post("http://testserver/api/ai/v1/admission/temporary",json=body)
            self.assertEqual(reply.status_code,422)
            self.assertNotIn(marker, reply.text)
        self.assertFalse(self.sent)
        self.assertFalse(self.s.ledger.rows("detail"))
        self.assertTrue(all(not row["model"] for row in self.s.ledger.rows()))
        with self.s.store.connect() as db:
            self.assertEqual(before, [tuple(r) for r in db.execute("SELECT * FROM publications ORDER BY item")])
        # Reuse of the original key with valid public fields must still work.
        await self.submitted()

    async def test_notice_retention_race_and_worker_failure_do_not_stop_patrol(self):
        key = await self.scheduled()
        await self.finish(key)
        created = self.r.get(key)["created"]
        with self.s.store.connect(True) as db:
            db.execute("UPDATE rechecks SET notice='pending' WHERE id=?", (key,))
        self.now = created+domain.RETENTION
        self.r.tick(self.now)
        self.assertIsNotNone(self.r.delivery_worker)
        self.now += .01
        await self.r.delivery_worker
        self.assertEqual(len(self.cards),1)
        self.r.tick(self.now)
        self.assertIsNone(self.r.delivery_worker)
        ch = self.registry.save(dict(base_url="https://patrol.invalid", api_key="synthetic-reference", name="Patrol"))
        self.s.started = True
        plan = self.s.configure([ch["id"]],["gpt-6-astra"])
        self.s.configure([ch["id"]],["gpt-6-astra"],preview=plan["fingerprint"],confirm_live=True)
        failed = asyncio.get_running_loop().create_future()
        failed.set_exception(RuntimeError("fixture"))
        self.r.delivery_worker = failed
        self.s.ledger.destination = lambda:""
        self.s.sender = AsyncMock(return_value=("completed", ART))
        self.now = plan["next_due"]
        await self.s.tick(self.now)
        self.assertEqual(self.s.last_error, "notice_failed")
        self.assertIsNone(self.r.delivery_worker)
        await self.s.worker
        self.assertEqual(self.s.sender.await_count,3)
        await self.s.tick(self.now)
        self.assertFalse(self.s.last_error)
        self.assertEqual(len(self.cards),1)

    async def test_delivery_unconfirmed_not_resent_and_destination_is_bound(self):
        key = await self.scheduled()
        self.r.notifier = AsyncMock(side_effect=TimeoutError)
        await self.finish(key)
        self.r.recover()
        self.r.tick(self.now)
        self.assertEqual(self.r.get(key)["notice"],"unknown")
        self.r.notifier.assert_awaited_once()
        self.assertEqual(len(self.probes),2)

    async def test_new_registration_replaces_only_summary_on_base_change(self):
        from dataclasses import replace
        old_task = await self.submitted()
        new_cfg = replace(CFG,base="newBase")
        self.s.ledger.destination = new_cfg.table_destination
        writer = bitable.Publisher(self.s.ledger,feishu.Client(new_cfg))
        self.assertIsNone(writer.claim())
        form = {**self.registration,"collection":"9"*32,"label":"新渠道",
                "groups":[dict(g,uid=str(i)*32) for i,g in enumerate(self.registration["groups"],3)]}
        result = await self.client.post("ledger/groups",json=form)
        self.assertEqual(result.status_code,200)
        self.assertTrue(result.json()["configured"])
        rows = self.s.ledger.rows()
        self.assertEqual([(x["model"],x["state"]) for x in rows],[("","untested")]*2)
        self.assertEqual(self.s.ledger.rows("detail")[0]["task_id"],old_task)
        batch = dict(self.submission,collection=form["collection"],model="new-model",idempotency_key="batchB",
                     candidates=[dict(self.submission["candidates"][0],stock_id="3"*32)])
        result = await self.client.post("http://testserver/api/ai/v1/admission/temporary",json=batch)
        self.assertEqual(result.status_code,202)
        claims = [writer.claim() for _ in range(3)]
        self.assertCountEqual([job["kind"] for job,row in claims],["summary","summary","detail"])
        self.assertEqual({row["model"] for job,row in claims},{"new-model"})
        self.assertTrue(all(row["channel"]=="新渠道" and not job["record_id"] for job,row in claims))
        self.assertIsNone(writer.claim())
        self.assertEqual(self.s.ledger.status()["counts"]["unbound"],1)
        self.assertEqual(len(self.s.ledger.rows("detail")),2)

    async def test_mismatched_group_missing_confirmation_and_sync_wrong_key(self):
        self.assertEqual((await self.client.post("ledger/groups",json={
            **self.registration,"confirm_register":False})).status_code,422)
        await self.registered()
        bad = {**self.registration,"label":"https://fixture.invalid"}
        self.assertEqual((await self.client.post("ledger/groups",json=bad)).status_code,422)
        bad = {**self.submission,"base_url":"https://other.invalid"}
        self.assertEqual((await self.client.post("http://testserver/api/ai/v1/admission/temporary",json=bad)).status_code,409)
        self.assertFalse(self.sent)
        # Validation failed before reserving the idempotency key.
        await self.submitted()
        self.registry.save(dict(name="Fixture",api_key="synthetic-wrong",base_url=self.submission["base_url"],
                                scope="A",multiplier=0.8,status="online"))
        with self.assertRaises(Conflict):
            self.s.ledger.synced(self.registry,GROUP,1)
        self.assertFalse(self.s.ledger.rows(scope="synced"))

    async def test_signed_callback_only_specific_message_operator_and_path(self):
        key = await self.scheduled()
        await self.finish(key)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url="http://testserver") as visitor:
            callback = "/api/fullblood/feishu/callback"
            async def post(value, clock=None, path=callback):
                body, headers = encrypted(value,clock or self.now)
                return await visitor.post(path,headers=headers,content=body)
            self.assertEqual((await visitor.get(callback)).status_code,401)
            self.assertEqual((await visitor.post(callback,content=b"{}")).status_code,403)
            self.assertEqual((await visitor.get("/api/fullblood/ledger")).status_code,401)
            self.assertEqual((await post(event(key),path=callback+"/")).status_code,401)
            self.assertEqual((await post(event(key),path=callback+"?v=1")).status_code,401)
            self.assertEqual((await post(event(key),self.now-301)).status_code,403)
            self.assertEqual((await post(event(key,operator="ou_unknown"))).status_code,403)
            wrong = event(key)
            wrong["event"]["context"]["open_message_id"] = "om_wrong"
            self.assertEqual((await post(wrong)).status_code,403)
            with patch.object(asyncio, "timeout", None, create=True):
                challenge = await post({"type":"url_verification","token":CFG.verification,"challenge":"fixture"})
            self.assertEqual(challenge.json(),{"challenge":"fixture"})
            verify = {"type":"url_verification","token":CFG.verification,"challenge":"unsigned"}
            async def unsigned(value):
                raw,_ = encrypted(value,self.now)
                return await visitor.post(callback,content=raw)
            self.assertEqual((await unsigned(verify)).json(),{"challenge":"unsigned"})
            self.assertEqual((await unsigned({**verify,"token":"wrong"})).status_code,403)
            self.assertEqual((await unsigned(event(key))).status_code,403)
            self.assertEqual(self.r.get(key)["review"],"pending")
            self.assertEqual((await post(event(key))).status_code,200)
            self.assertEqual((await post(event(key))).status_code,200)
            self.assertEqual((await post(event(key,"reject"))).status_code,403)
            self.assertEqual(self.s.ledger.rows("detail")[0]["review"],"pass")
            self.assertEqual(self.registry.list(),[])


class FeishuProjection(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = time.time()
        self.calls, self.remote, self.unknown = [], {}, False
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.registry = Registry(Path(temp.name))
        with patch.object(feishu.Config, "load", return_value=CFG):
            self.s = service.FullBlood(self.registry, clock=lambda:self.now)
        self.addAsyncCleanup(self.s.stop)
        self.client = feishu.Client(CFG, httpx.MockTransport(self.send))
        self.writer = bitable.Publisher(self.s.ledger,self.client)
        self.group = {"uid":GROUP,"group":"alpha","provider":"Synthetic","multiplier":1}

    def register(self):
        self.s.ledger.register(COLLECTION, "https://fixture.invalid", "合成渠道", [self.group])

    def send(self, request):
        self.assertEqual(str(request.url.host),"open.feishu.cn")
        path, body = request.url.path, json.loads(request.content)
        self.calls.append((request.method, path, body))
        if path.endswith("/tenant_access_token/internal"):
            return httpx.Response(200,json={"code":0,"tenant_access_token":"synthetic-access","expire":3600})
        self.assertEqual(request.headers["authorization"],"Bearer synthetic-access")
        if path.endswith("/search"):
            marker = body["filter"]["conditions"][0]["value"][0]
            data = {"items":[{"record_id":v[0]} for k,v in self.remote.items() if k == marker],"has_more":False}
        elif path.endswith("/records"):
            marker = body["fields"]["记录标识"]
            self.assertEqual(request.url.params["client_token"], marker)
            self.assertNotIn(marker,self.remote)
            self.remote[marker] = ("recTest",body["fields"])
            if self.unknown:
                self.unknown = False
                raise httpx.ReadTimeout("synthetic timeout")
            data = {"record":{"record_id":"recTest"}}
        elif path.endswith("/records/recTest"):
            self.assertEqual(request.method,"PUT")
            self.remote[body["fields"]["记录标识"]] = ("recTest",body["fields"])
            data = {"record":{"record_id":"recTest"}}
        elif path.endswith("/messages"):
            self.assertEqual(body["receive_id"],CFG.chat)
            self.assertEqual(request.url.params["receive_id_type"],"chat_id")
            self.assertEqual(body["msg_type"],"interactive")
            data = {"message_id":"om_fixture"}
        elif path.endswith("/apps"):
            data = {"app":{"app_token":"syntheticBase"}}
        elif path.endswith("/tables"):
            data = {"table_id":"tbl"+str(len(self.calls))}
        else:
            raise AssertionError("unexpected Feishu path")
        return httpx.Response(200,json={"code":0,"data":data})

    async def test_independent_base_two_text_tables_no_sensitive_columns(self):
        saved = []
        await bitable.create_tables(self.client, lambda v:saved.append(dict(v)))
        self.assertEqual([len(s) for s in saved],[1,2,3])
        self.assertNotEqual(saved[-1]["SUMMARY_TABLE"],saved[-1]["DETAIL_TABLE"])
        definitions = [x[2]["table"] for x in self.calls if x[1].endswith("/tables")]
        self.assertEqual([d["name"] for d in definitions],["渠道进度","测试明细"])
        for definition in definitions:
            self.assertEqual(definition["fields"][0]["field_name"],"记录标识")
            self.assertTrue(all(f["type"]==1 for f in definition["fields"]))
            self.assertFalse({"密钥","API Key","回答","请求正文","题面","地址"} &
                             {f["field_name"] for f in definition["fields"]})

    async def test_setup_requires_new_private_target_and_saves_confirmed_ids(self):
        from dataclasses import replace
        from scripts.setup_fullblood_base import create, preview
        self.assertEqual(preview()["requests_sent"],0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"target.env"
            with self.assertRaises(ValueError):
                await create(path,self.client)
            self.assertFalse(path.exists())
            client = feishu.Client(replace(CFG,base="",summary="",detail=""),httpx.MockTransport(self.send))
            with self.assertRaises(ValueError):
                await create(Path(__file__).parent/"should-never-exist.env",client)
            self.assertFalse(self.calls)
            await create(path,client,folder="syntheticFolder")
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            self.assertEqual(self.calls[1][2]["folder_token"],"syntheticFolder")
            self.assertEqual(path.read_text().count("EVAL_FULLBLOOD_"),3)
            self.assertNotIn(CFG.secret,path.read_text())
            self.assertTrue(path.read_text().endswith("# complete\n"))
            with self.assertRaises(FileExistsError):
                await create(path,client)
            self.assertEqual(len(self.calls),4)

    async def test_setup_partial_receipt_blocks_duplicate_create(self):
        from dataclasses import replace
        from scripts.setup_fullblood_base import create
        client = Mock(config=replace(CFG,base="",summary="",detail=""))
        client.api = AsyncMock(side_effect=[{"app":{"app_token":"fixtureBase"}},TimeoutError()])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"target.env"
            with self.assertRaises(TimeoutError):
                await create(path,client)
            self.assertIn("EVAL_FULLBLOOD_BASE_TOKEN=fixtureBase",path.read_text())
            self.assertNotIn("# complete",path.read_text())
            with self.assertRaises(FileExistsError):
                await create(path,client)
            self.assertEqual(client.api.await_count,2)

    async def test_uncertain_create_recovers_and_updates_instead_of_duplicating(self):
        self.register()
        self.unknown = True
        await self.writer.drain()
        self.assertEqual(len(self.remote),1)
        self.assertEqual(self.s.ledger.status()["counts"],{"failed":1})
        self.now += 31
        await self.writer.drain()
        self.assertEqual(self.s.ledger.status()["counts"],{"sent":1})
        self.assertEqual(len(self.remote),1)
        self.assertEqual([x[0] for x in self.calls if "/records" in x[1]],["POST","POST","POST","PUT"])
        row = next(iter(self.remote.values()))[1]
        self.assertEqual(row["准入"],"未测")
        self.assertEqual(row["渠道编号"],"")
        self.assertNotIn("fixture.invalid",json.dumps(row))
        self.register()
        self.assertIsNone(self.writer.claim())

    async def test_rotated_destination_and_sending_recovery(self):
        self.register()
        self.assertTrue(self.writer.claim())
        self.assertFalse(self.writer.claim())
        self.writer.recover()
        old = self.client.config
        self.client.config = feishu.Config(app_id=old.app_id,secret=old.secret,base="other",summary="s",detail="d")
        self.assertFalse(self.writer.claim())
        self.client.config = old
        self.assertTrue(self.writer.claim())
        self.assertFalse(self.calls)

    async def test_configured_after_local_only_and_inflight_switch(self):
        from dataclasses import replace
        for previous in ("",CFG.table_destination()):
            with self.subTest(local=not previous):
                self.s.ledger.destination = lambda:previous
                code = "3" if not previous else "4"
                group = dict(self.group,uid=code*32,group="Group"+code)
                origin = "https://fixture.invalid"
                self.s.ledger.register(code*32,origin,"旧登记",[group])
                original = self.writer.claim()
                self.assertEqual(bool(original),bool(previous))
                cfg = replace(CFG,base="replacement"+code)
                self.s.ledger.destination = cfg.table_destination
                writer = bitable.Publisher(self.s.ledger,feishu.Client(cfg))
                self.assertIsNone(writer.claim())
                replacement = dict(group,uid="a"+code*31)
                self.s.ledger.register("a"+code*31,origin,"新登记",[replacement])
                if original:
                    old,_ = original
                    with self.s.store.connect(True) as db:
                        self.assertEqual(db.execute("""UPDATE publications SET record_id='old'
                            WHERE kind='summary' AND item=?""",(old["item"],)).rowcount,0)
                job,row = writer.claim()
                self.assertEqual((job["kind"],row["channel"],row["state"]),("summary","新登记","untested"))
                self.assertIsNone(job["record_id"])
                self.assertIsNone(writer.claim())
                self.assertIsNone(self.writer.claim())
                if original:
                    self.assertNotEqual(old["external_id"],job["external_id"])
                    with self.s.store.connect(True) as db:
                        self.s.ledger._publish(db,"summary",old["item"])
                    self.assertIsNone(writer.claim())

    async def test_card_content_and_fixed_destination(self):
        report = {"id":17,"task_id":13,"results":[dict(q,state="generated",answer=ART) for q in domain.DRAWINGS]}
        with patch.object(asyncio, "timeout", None, create=True):
            message = await self.client.notify(report)
        self.assertEqual(message,domain.fingerprint("om_fixture"))
        card = json.loads(self.calls[-1][2]["content"])
        self.assertEqual(len(card["elements"][1]["actions"]),4)
        self.assertIn("#recheck=17",json.dumps(card))
        self.assertNotIn(domain.RANDOM,json.dumps(card,ensure_ascii=False))
        self.assertNotIn(ART,json.dumps(card,ensure_ascii=False))
        self.assertEqual(feishu.Config(origin="http://fixture.invalid").delivery(),("",""))
        self.assertEqual(feishu.Config(origin="https://synthetic@fixture.invalid").delivery(),("",""))

    async def test_webhook_only_link_no_action_callback(self):
        config = feishu.Config(origin="https://workbench.invalid",webhook="https://open.feishu.cn/open-apis/bot/v2/hook/synthetic")
        report = {"id":17,"task_id":13,"results":[]}
        self.assertEqual(config.delivery()[0],"webhook")
        with patch.object(feishu,"send_card",new=AsyncMock()) as send:
            await feishu.Client(config).notify(report)
            send.assert_awaited_once()
            card = send.await_args.args[1]
            self.assertEqual(len(card["elements"][1]["actions"]),1)
            self.assertNotIn("value",card["elements"][1]["actions"][0])
        raw, headers = encrypted(event(17),self.now)
        with self.assertRaises(ValueError):
            feishu.callback(config,headers,raw,self.now,Mock())
        with self.assertRaises(ValueError):
            feishu.callback(CFG,headers,raw+b" ",self.now,Mock())
