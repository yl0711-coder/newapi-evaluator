import unittest
from features.admission.cache_acceptance import *

def ev(total=100,cached=99,status='completed'):
 return {'type':'response.completed','response':{'status':status,'usage':{'input_tokens':total,'input_tokens_details':{'cached_tokens':cached}}}}
class CacheAcceptanceTests(unittest.TestCase):
 def test_plans(self):
  self.assertEqual(build_plan('quick')['minimum_requests'],8); self.assertEqual(build_plan('formal')['candidate_requests'],27)
 def test_weighted(self):
  rows=[parse_completed_event(ev(100,90),1,'continuation'),parse_completed_event(ev(20,10),2,'continuation')]
  self.assertAlmostEqual(weighted_rate(rows),100/120)
 def test_missing_terminal_is_not_zero(self):
  row=parse_completed_event({'type':'response.output_text.done'},1,'continuation'); self.assertFalse(row.valid); self.assertIsNone(weighted_rate([row]))
 def test_eval_projection_preserves_cache_hit(self):
  row=parse_completed_event({'finish_reason':'completed','cache_metrics':{'input_tokens':4125,'cache_hit_input_tokens':3968,'cache_status':'reported','cache_write_input_tokens':0}},1,'continuation')
  self.assertTrue(row.valid); self.assertEqual(row.cached_tokens,3968); self.assertAlmostEqual(row.cached_tokens/row.input_tokens,3968/4125)
 def test_conclusions(self):
  rows=[parse_completed_event(ev(100,99),1000+i,'continuation') for i in range(3)]
  self.assertEqual(conclude(mode='quick',candidate=rows,reference_ok=True,complete=True)['label'],'高缓存档通过')
  bad=rows[:1]+[parse_completed_event(ev(100,0),1001,'continuation')]+rows[2:]
  self.assertEqual(conclude(mode='quick',candidate=bad,reference_ok=True,complete=True)['label'],'对应档位未通过')
 def test_formal_requires_sessions_and_reference(self):
  e=lambda c:{'type':'response.completed','response':{'status':'completed','usage':{'input_tokens':100,'input_tokens_details':{'cached_tokens':c}}}}
  from features.admission.cache_acceptance import evaluate_sessions
  bad=evaluate_sessions('formal',[[e(0),e(99)]],[],reference_ok=True,prefix_ok=True)
  self.assertEqual(bad['label'],'待复测'); self.assertFalse(bad['evidence_complete'])
 def test_formal_excludes_each_session_cold_start(self):
  e=lambda c:{'type':'response.completed','response':{'status':'completed','usage':{'input_tokens':100,'input_tokens_details':{'cached_tokens':c}}}}
  from features.admission.cache_acceptance import evaluate_sessions
  candidate=[[e(0)]+[e(98)]*8 for _ in range(3)]; reference=[[e(0)]+[e(98)]*3 for _ in range(2)]
  result=evaluate_sessions('formal',candidate,reference,reference_ok=True,prefix_ok=True)
  self.assertEqual(result['valid_continuations'],24); self.assertAlmostEqual(result['continuation_rate'],.98)
 def test_prefix_evidence_is_structurally_checked(self):
  from features.admission.cache_acceptance import validate_session_prefixes
  evidence = [{"previous_input": ["system", "user"], "current_input": ["system", "user", "assistant"],
               "fixed_fingerprint": "same", "previous_fingerprint": "same"}]
  self.assertTrue(validate_session_prefixes(evidence, 1))
  evidence[0]["current_input"] = ["user"]
  self.assertFalse(validate_session_prefixes(evidence, 1))

class EvidenceAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_wrong_output_role_cannot_pass_native_or_projected_continuation(self):
        import json
        from features.admission.main import parse_stream_line

        for role in ("assistant", "user", "system", "tool", None):
            with self.subTest(role=role):
                payload = self.evidence("quick")
                session = payload["candidate_sessions"][0]
                event = session[1]
                event["response"]["output"] = [{"type": "message", "role": role,
                                                 "content": [{"type": "output_text", "text": "fixture"}]}]
                native = await self.evaluate(payload)
                session[1] = dict(parse_stream_line(json.dumps(event), "responses"), session_id=event["session_id"])
                parsed = await self.evaluate(payload)
                for result in (native, parsed):
                    self.assertEqual(result["valid_continuations"], 3 if role == "assistant" else 2)
                    self.assertEqual(result["admitted_continuation_rate"], .98 if role == "assistant" else None)

    def test_native_output_and_projected_counts_must_not_contradict_a_success(self):
        for output in ([], [{"type": "message", "content": [{"type": "refusal", "refusal": "test"}]}],
                       [{"type": "message", "status": "incomplete",
                         "content": [{"type": "output_text", "text": "partial"}]}],
                       [{"type": "message", "content": [{"type": "output_text", "text": "  "}]}]):
            with self.subTest(output=output):
                item = ev()
                item["response"]["output"] = output
                self.assertFalse(parse_completed_event(item, 1, "continuation").valid)
        for extra in ({"input_tokens": 10}, {"cache_hit_input_tokens": 0}, {"cache_total_input_tokens": False},
                      {"cache_status": "invalid"}, {"cache_request_hit": False}):
            with self.subTest(extra=extra):
                self.assertFalse(parse_completed_event(dict(ev(), **extra), 1, "continuation").valid)
        projected = dict(finish_reason="completed", input_tokens=500,
                         cache_metrics=dict(input_tokens=100, cache_hit_input_tokens=99, cache_status="reported"))
        self.assertFalse(parse_completed_event(projected, 1, "continuation").valid)

    async def test_parsed_terminal_answer_must_agree_with_native_eligibility(self):
        import json
        from features.admission.main import parse_stream_line

        for text, expected in ((None, True), ("fixture", True), ("", False), ("   ", False)):
            with self.subTest(text=text):
                payload = self.evidence("quick")
                session = payload["candidate_sessions"][0]
                event = session[1]
                if text is not None:
                    event["response"]["output"] = [{"type": "message", "content": [
                        {"type": "output_text", "text": text}]}]
                native = await self.evaluate(payload)
                projection = parse_stream_line(json.dumps(event), "responses")
                session[1] = dict(projection, session_id=event["session_id"])
                parsed = await self.evaluate(payload)
                for value in (native, parsed):
                    self.assertEqual(value["valid_continuations"], 3 if expected else 2)
                    self.assertEqual(value["admitted_continuation_rate"], .98 if expected else None)
                    self.assertEqual(value["label"], "高缓存档通过" if expected else "待复测")

        native = ev()
        native["response"]["output"] = [{"type": "message", "content": [
            {"type": "output_text", "text": "fixture"}]}]
        for conflict in ("other", [], False):
            with self.subTest(conflict=conflict):
                sample = parse_completed_event(dict(native, final_content=conflict), 1, "continuation")
                self.assertFalse(sample.valid)
        self.assertTrue(parse_completed_event(dict(native, final_content="fixture"), 1, "continuation").valid)

    def test_responses_optional_writes_survive_projection_and_share_the_input_total(self):
        import json
        from features.admission.main import parse_stream_line

        for write, eligible in ((None, True), (0, True), (20, True), (21, False),
                                (-1, False), (False, False), ("1", False), (1.5, False)):
            with self.subTest(write=write):
                event = ev(100, 80)
                event["response"]["usage"]["input_tokens_details"]["cache_write_tokens"] = write
                parsed = parse_stream_line(json.dumps(event), "responses")
                metrics = parsed["cache_metrics"]
                for source in (event, parsed, {**event, **parsed}):
                    sample = parse_completed_event(source, 1, "continuation")
                    self.assertEqual(sample.valid, eligible)
                    self.assertEqual(sample.cache_write_tokens, write if eligible else None)
                    self.assertEqual(weighted_rate([sample]), .8 if eligible else None)
                if eligible:
                    self.assertEqual(metrics["cache_total_input_tokens"], 100)
                    self.assertEqual(metrics["cache_write_rate"], write / 100 if write is not None else None)
                else:
                    self.assertEqual(metrics["cache_status"], "invalid")

    def test_projection_cannot_override_a_failed_or_conflicting_native_event(self):
        metrics = dict(input_tokens=100, cache_hit_input_tokens=99, cache_status="reported")
        for change in ({"type": "response.failed"}, {"type": "response.in_progress"},
                       {"finish_reason": "failed"}, {"protocol_completed": False},
                       {"transport_completed": False}, {"protocol_error": "protocol_error"},
                       {"response": {"status": "completed", "error": {"code": "synthetic"}}},
                       {"response": {"status": "completed"}}, {"response": ev(100, 0)["response"]},
                       {"cache_metrics": dict(metrics, cache_status="invalid")}):
            with self.subTest(fields=list(change)):
                item = dict(ev(), response_status="completed", cache_metrics=metrics)
                item.update(change)
                self.assertFalse(parse_completed_event(item, 1, "continuation").valid)

    async def test_session_and_response_evidence_must_agree_without_type_coercion(self):
        for case in ("id", "previous_id", "session", "prefix_type", "prefix_order", "turn", "blank"):
            with self.subTest(case=case):
                payload = self.evidence("quick")
                item = payload["candidate_sessions"][0][1]
                row = payload["prefix_evidence"][0]
                if case == "id":
                    item["response_id"] = "different"
                elif case == "previous_id":
                    item["response"]["previous_response_id"] = "different"
                elif case == "session":
                    row["session_id"] = "different"
                elif case == "prefix_type":
                    row["current_input"] = [row["current_input"][0], False]
                elif case == "prefix_order":
                    payload["prefix_evidence"][2].update(
                        previous_input=[{"a": 1, "b": 2}], current_input=[{"b": 2, "a": 1}, 3])
                    self.assertFalse(validate_session_prefixes([payload["prefix_evidence"][2]], 1))
                elif case == "turn":
                    item["turn_index"] = 2
                else:
                    for entry in payload["prefix_evidence"]:
                        entry.update(fixed_fingerprint=" ", previous_fingerprint=" ")
                result = await self.evaluate(payload)
                self.assertEqual(result["label"], "待复测")
                self.assertFalse(result["evidence_complete"])
                self.assertIsNone(result["admitted_continuation_rate"])

    async def test_previous_response_link_survives_terminal_projection(self):
        import json
        from features.admission.main import parse_stream_line

        prior = "candidate-0-0"
        for outer, nested, valid in (
            (None, None, True), (None, prior, True), (prior, None, True), (prior, prior, True),
            ("unrelated", None, False), (None, "unrelated", False), (prior, "unrelated", False),
            (None, [], False), (False, prior, False), ("", None, False), (None, " ", False),
        ):
            with self.subTest(outer=outer, nested=nested):
                payload = self.evidence("quick")
                session = payload["candidate_sessions"][0]
                event = session[1]
                event["previous_response_id"] = outer
                event["response"]["previous_response_id"] = nested
                native = await self.evaluate(payload)
                parsed = parse_stream_line(json.dumps(event), "responses")
                session[1] = dict(parsed, session_id=event["session_id"])
                projection = await self.evaluate(payload)
                for result in (native, projection):
                    self.assertEqual(result["evidence_complete"], valid)
                    self.assertEqual(result["admitted_continuation_rate"], .98 if valid else None)
                    self.assertEqual(result["label"], "高缓存档通过" if valid else "待复测")

    def test_explicit_zero_missing_and_invalid_are_distinct(self):
        for usage, expected in (({}, "not_reported"), ({"input_tokens": 10}, "unavailable"),
                                ({"input_tokens": 10, "input_tokens_details": []}, "invalid"),
                                ({"input_tokens": 10, "input_tokens_details": {"cached_tokens": None}}, "invalid"),
                                ({"input_tokens": 10, "input_tokens_details": {"cached_tokens": 0}}, "reported")):
            sample = parse_completed_event({"type": "response.completed", "response": {
                "status": "completed", "usage": usage}}, 1, "continuation")
            self.assertEqual(sample.usage_status, expected)
            self.assertEqual(sample.abnormal_zero, expected == "reported")

    def evidence(self, mode):
        plan = build_plan(mode)
        payload = {'mode': mode, 'prefix_evidence': [], 'reference_ok': True}
        for side in ('candidate', 'reference'):
            sessions = payload[side + '_sessions'] = []
            for i in range(plan[side + '_sessions']):
                turns, previous_id, previous = [], None, None
                session = f'{side}-{i}'
                for j in range(plan[side + '_turns']):
                    identity = f'{session}-{j}'
                    event = ev(10000, 9800 if j else 0)
                    event['response']['id'] = identity
                    event['session_id'] = session
                    turns.append(event)
                    inp = [session] + list(range(j))
                    if j:
                        payload['prefix_evidence'].append(dict(
                            side=side, session_index=i, turn_index=j, response_id=identity,
                            previous_response_id=previous_id, previous_input=previous, current_input=inp,
                            fixed_fingerprint='synthetic-configuration', previous_fingerprint='synthetic-configuration'))
                    previous, previous_id = inp, identity
                sessions.append(turns)
        return payload

    async def evaluate(self, body):
        import httpx
        from features.admission.api import app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver') as client:
            response = await client.post('/api/cache-acceptance/evaluate', json=body)
        self.assertEqual(response.status_code, 200)
        return response.json()

    async def test_all_modes_require_linked_evidence_without_breaking_reference_details(self):
        for mode, valid in [('quick', 3), ('formal', 24), ('fixed_account', 3)]:
            with self.subTest(mode=mode):
                body = self.evidence(mode)
                result = await self.evaluate(body)
                self.assertEqual(result['label'], '高缓存档通过')
                self.assertAlmostEqual(result['continuation_rate'], .98)
                self.assertAlmostEqual(result['admitted_continuation_rate'], .98)
                self.assertEqual(result['valid_continuations'], valid)
                self.assertIsInstance(result['reference_samples'], list)
                self.assertEqual(result['reference_sample_count'], build_plan(mode)['reference_requests'])
                body['prefix_evidence'].pop(0)
                self.assertEqual((await self.evaluate(body))['label'], '待复测')
                flat = await self.evaluate(dict(mode=mode, candidate_events=[ev(), ev()], complete=True, reference_ok=True))
                self.assertEqual(flat['label'], '待复测')
                self.assertIsNone(flat['admitted_continuation_rate'])
                self.assertEqual(flat['observed_continuations'], 1)
                self.assertEqual(flat['planned_continuations'], valid)

    async def test_bad_control_and_disconnected_turn_are_not_passes(self):
        body = self.evidence('formal')
        for session in body['reference_sessions']:
            for item in session:
                item['response']['usage']['input_tokens_details']['cached_tokens'] = 0
        self.assertEqual((await self.evaluate(body))['label'], '待复测')
        body = self.evidence('formal')
        body['prefix_evidence'][5]['previous_response_id'] = 'unrelated-response'
        self.assertEqual((await self.evaluate(body))['label'], '待复测')

    def test_conflicting_terminal_never_participates_in_usage(self):
        event = ev(status='failed')
        event.update(response_status='completed', cache_metrics={'input_tokens': 100, 'cache_hit_input_tokens': 99})
        answer = parse_completed_event(event, 1, 'continuation')
        self.assertFalse(answer.valid)
        self.assertEqual(answer.error, 'conflicting_terminal')


if __name__=='__main__':unittest.main()
