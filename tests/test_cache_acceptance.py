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
if __name__=='__main__':unittest.main()
