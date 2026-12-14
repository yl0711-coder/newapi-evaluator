import unittest

from features.admission import reporting


def measurement(round_number, question_id, side, *, ok=True, status="completed", total=1000, category="", model="demo"):
    return {
        "type": "side_finished",
        "round": round_number,
        "round_role": "warmup" if round_number == 1 else "evaluated",
        "pair_id": f"run:{round_number}:{question_id}",
        "question_id": question_id,
        "side": side,
        "ok": ok,
        "status": status,
        "error_category": category,
        "request_started_ms": 1000 if side == "candidate" else 1004,
        "first_answer_ms": total // 2,
        "total_ms": total,
        "actual_model": model,
    }


def base_report():
    return {
        "version": 2,
        "run_id": "run",
        "created_at": "2026-09-13T00:00:00Z",
        "status": "completed",
        "rounds": 2,
        "warmup_rounds": 1,
        "candidate": {"base_url": "https://candidate.example/v1", "model": "demo", "protocol": "openai"},
        "reference": {"base_url": "https://reference.example/v1", "model": "demo", "protocol": "openai"},
        "questions": [{"id": "q1", "title": "题一", "difficulty": "easy", "prompt": ""}],
        "measurements": [],
        "responses": [],
    }


class AdmissionReportingTests(unittest.TestCase):
    def test_duplicates_cannot_hide_behind_missing_or_wrong_round_roles(self):
        report = base_report()
        report["responses"] = [dict(round=2, question_id="q1", side=side, content="fixture")
                               for side in reporting.SIDES]
        first = dict(measurement(2, "q1", "candidate"), cache_status="reported",
                     cache_total_input_tokens=100, cache_hit_input_tokens=98)
        reference = dict(first, side="reference", cache_hit_input_tokens=0)
        extra = dict(first, cache_hit_input_tokens=0)
        extra.pop("round_role")
        for duplicate in (extra, dict(extra, round_role="warmup"), dict(extra, round_role="evaluated")):
            for order in ([first, duplicate], [duplicate, first]):
                with self.subTest(role=duplicate.get("round_role"), reversed=order[0] is duplicate):
                    report["measurements"] = [*order, reference]
                    for build in (reporting.finalize_report, reporting.public_report):
                        cache = build(report)["summary"]["cache"]
                        self.assertEqual(cache["candidate"]["reported_requests"], 0)
                        self.assertIsNone(cache["candidate"]["rate"])
                        self.assertEqual(cache["reference"]["reported_requests"], 1)
                        self.assertEqual(cache["reference"]["rate"], 0.0)

    def test_actual_wire_format_constrains_historical_input_totals(self):
        report = base_report()
        report["responses"] = [dict(round=2, question_id="q1", side="candidate", content="synthetic")]
        row = dict(measurement(2, "q1", "candidate"), cache_status="reported",
                   cache_total_input_tokens=100, cache_hit_input_tokens=98, cache_write_input_tokens=0)
        inclusive = "total_input_tokens_includes_cached_tokens"
        separate = "uncached_input_plus_cache_read_and_write"
        for observed, reason, raw, expected, wrong in (
            ("anthropic", "end_turn", 2, separate, inclusive),
            ("responses", "completed", 100, inclusive, separate),
            ("chat_delta,usage", "stop", 100, inclusive, separate),
            ("gemini", "STOP", 100, inclusive, separate),
        ):
            for fields, valid in (({}, True), ({"cache_rate_basis": expected}, True),
                                  ({"cache_rate_basis": wrong}, False),
                                  ({"input_tokens": 102 - raw}, False),
                                  ({"cache_rate_basis": wrong, "input_tokens": 102 - raw}, False)):
                with self.subTest(observed=observed, fields=fields):
                    current = dict(row, response_format=observed, finish_reason=reason, input_tokens=raw)
                    report["measurements"] = [{**current, **fields}]
                    for build in (reporting.finalize_report, reporting.public_report):
                        sample = build(report)["summary"]["cache"]["candidate"]
                        self.assertEqual(sample["reported_requests"], int(valid))
                        self.assertEqual(sample["rate"], .98 if valid else None)

    def test_history_checks_the_observed_format_instead_of_the_requested_protocol(self):
        report = base_report()  # An OpenAI-compatible route can return native Messages.
        row = dict(measurement(2, "q1", "candidate"), cache_status="reported",
                   cache_hit_input_tokens=50, cache_total_input_tokens=100)
        report["responses"] = [dict(round=2, question_id="q1", side="candidate", content="synthetic")]
        for observed, reason, eligible in (
            ("anthropic", "stop", False),  # v2.1.0 synthesized this from message_stop.
            ("anthropic", "end_turn", True), ("anthropic,usage", "stop_sequence", True),
            ("chat_delta,usage", "stop", True), ("chat_message", "end_turn", False),
            ("responses", "completed", True), ("responses", "stop", False),
            ("gemini", "STOP", True), ("gemini", "stop", False),
            ("anthropic,chat_delta", "stop", False), (["chat_delta"], "stop", False),
            (None, "stop", True), (None, "end_turn", True),
        ):
            with self.subTest(observed=observed, reason=reason):
                current = dict(row, finish_reason=reason)
                if observed is not None:
                    current["response_format"] = observed
                report["measurements"] = [current]
                for build in (reporting.finalize_report, reporting.public_report):
                    cache = build(report)["summary"]["cache"]["candidate"]
                    self.assertEqual(cache["observed_requests"], 1)
                    self.assertEqual(cache["reported_requests"], int(eligible))
                    self.assertEqual(cache["rate"], .5 if eligible else None)
                self.assertEqual(current["finish_reason"], reason)

    def test_history_does_not_count_contradictory_evidence_or_blank_answers(self):
        report = base_report()
        row = dict(measurement(2, "q1", "candidate"), cache_status="reported",
                   cache_hit_input_tokens=10, cache_total_input_tokens=100, input_tokens=100,
                   cache_rate_basis="total_input_tokens_includes_cached_tokens", finish_reason="stop")
        answer = dict(round=2, question_id="q1", side="candidate", content="synthetic", pair_id=row["pair_id"])
        for changes, answers in (
            ({"finish_reason": "content_filter"}, [answer]), ({"finish_reason": ""}, [answer]),
            ({"input_tokens": 11}, [answer]), ({"cache_request_hit": False}, [answer]),
            ({"pair_id": "unrelated"}, [answer]), ({}, [dict(answer, content="  ")]),
            ({}, [answer, answer]), ({}, [dict(answer, side="reference")]),
            ({"question_id": "unrelated"}, [dict(answer, question_id="unrelated")]),
        ):
            with self.subTest(changes=changes, count=len(answers)):
                report.update(measurements=[dict(row, **changes)], responses=answers)
                cache = reporting.finalize_report(report)["summary"]["cache"]["candidate"]
                self.assertEqual(cache["reported_requests"], 0)
                self.assertIsNone(cache["rate"])
        report.update(measurements=[row], responses=[answer])
        self.assertEqual(reporting.finalize_report(report)["summary"]["cache"]["candidate"]["rate"], .1)

    def test_answer_role_and_question_variant_must_match_the_measured_request(self):
        report = base_report()
        row = dict(measurement(2, "q1", "candidate"), variant_id="v1",
                   cache_status="reported", cache_hit_input_tokens=90, cache_total_input_tokens=100)
        answer = dict(round=2, question_id="q1", side="candidate", pair_id=row["pair_id"], content="synthetic")
        for extra, eligible in (({}, True), ({"round_role": "evaluated", "variant_id": "v1"}, True),
                                ({"round_role": "warmup"}, False), ({"variant_id": "v2"}, False),
                                ({"variant_id": False}, False), ({"pair_id": 0}, False)):
            with self.subTest(extra=extra):
                report.update(measurements=[row], responses=[dict(answer, **extra)])
                for build in (reporting.finalize_report, reporting.public_report):
                    cache = build(report)["summary"]["cache"]["candidate"]
                    self.assertEqual(cache["observed_requests"], 1)
                    self.assertEqual(cache["reported_requests"], int(eligible))
                    self.assertEqual(cache["excluded_requests"], int(not eligible))
                    self.assertEqual(cache["rate"], .9 if eligible else None)

    def test_incomplete_or_impossible_usage_does_not_change_any_denominator(self):
        report = {"rounds": 2, "warmup_rounds": 1}
        good = dict(measurement(2, "ok", "candidate"), cache_status="reported", cache_hit_input_tokens=0,
                    cache_total_input_tokens=100, cache_write_input_tokens=0)
        bad = dict(good, cache_hit_input_tokens=90, cache_write_input_tokens=10)
        changes = [{"transport_completed": False}, {"protocol_completed": False}, {"http_status": 302},
                   {"status": "unknown"}, {"ok": False, "status": "protocol_error"}, {"cache_hit_input_tokens": True},
                   {"cache_hit_input_tokens": 101}, {"cache_hit_input_tokens": -1}, {"cache_total_input_tokens": 200.5},
                   {"cache_write_input_tokens": 11}, {"cache_hit_input_tokens": 1.5}]
        report["measurements"] = [good] + [dict(bad, question_id=str(i), **change) for i, change in enumerate(changes)]
        value = reporting.build_cache_summary(report)["candidate"]
        self.assertEqual(value["observed_requests"], 1 + len(changes))
        self.assertEqual(value["reported_requests"], 1)
        self.assertEqual(value["total_input_tokens"], 100)
        for key in ("rate", "request_hit_rate", "write_rate"):
            self.assertEqual(value[key], 0.0)

    def test_conflicting_duplicates_and_warmup_mislabeled_as_evaluated_are_excluded(self):
        report = base_report()
        report["responses"] = [dict(round=2, question_id="q1", side="candidate", content="synthetic")]
        good = dict(measurement(2, "q1", "candidate"), cache_status="reported", cache_hit_input_tokens=10,
                    cache_total_input_tokens=100)
        report["measurements"] = [dict(good, round=1), good, dict(good, cache_hit_input_tokens=30)]
        cache = reporting.build_cache_summary(report)["candidate"]
        self.assertIsNone(cache["rate"])
        self.assertEqual(cache["reported_requests"], 0)

    def test_remediation_running_one_pair_never_claims_final_similarity(self):
        report = base_report()
        report["status"] = "running"
        report["questions"] += [{"id": "q2", "title": "题二", "difficulty": "hard", "prompt": ""}]
        report["measurements"] = [measurement(2, "q1", side) for side in reporting.SIDES]
        summary = reporting.finalize_report(report)["summary"]
        self.assertEqual(summary["overall"]["status"], "in_progress")
        self.assertEqual(summary["evidence"]["planned_pairs"], 2)
        self.assertFalse(summary["evidence"]["coverage_complete"])

    def test_warmup_is_excluded_and_candidate_failure_is_attributed(self):
        report = base_report()
        report["measurements"] = [
            measurement(1, "q1", "candidate"), measurement(1, "q1", "reference"),
            measurement(2, "q1", "candidate", ok=False, status="error", category="read_timeout"),
            measurement(2, "q1", "reference"),
        ]
        result = reporting.finalize_report(report)
        self.assertEqual(len(result["pairs"]), 2)
        self.assertEqual(result["summary"]["counts"]["candidate_only"], 1)
        self.assertEqual(result["summary"]["evidence"]["evaluated_pairs"], 1)
        self.assertEqual(result["summary"]["overall"]["status"], "candidate_deviation")

    def test_matching_failures_are_shared_not_candidate_faults(self):
        report = base_report()
        report["measurements"] = [
            measurement(2, "q1", "candidate", ok=False, status="error", category="http_429"),
            measurement(2, "q1", "reference", ok=False, status="error", category="http_429"),
        ]
        result = reporting.finalize_report(report)
        self.assertEqual(result["pairs"][0]["attribution"], "shared")
        self.assertEqual(result["summary"]["counts"]["candidate_only"], 0)
        self.assertEqual(result["summary"]["counts"]["shared"], 1)

    def test_response_model_mismatch_is_visible_without_proving_identity(self):
        report = base_report()
        report["measurements"] = [
            measurement(2, "q1", "candidate", model="different"),
            measurement(2, "q1", "reference", model="demo"),
        ]
        result = reporting.finalize_report(report)
        self.assertEqual(result["summary"]["model_identity"]["candidate"]["status"], "mismatch")
        self.assertEqual(result["summary"]["model_identity"]["reference"]["status"], "matched")

    def test_faster_but_shorter_answers_are_not_presented_as_a_plain_speed_win(self):
        report = base_report()
        report["questions"].append({"id":"q2","title":"题二","difficulty":"hard","prompt":""})
        for question_id in ("q1", "q2"):
            report["measurements"].extend([
                measurement(2, question_id, "candidate", total=500),
                measurement(2, question_id, "reference", total=1000),
            ])
            report["responses"].extend([
                {"round":2,"question_id":question_id,"side":"candidate","content":"短答"},
                {"round":2,"question_id":question_id,"side":"reference","content":"较完整的参照端回答内容"},
            ])
        result = reporting.finalize_report(report)
        self.assertEqual(result["summary"]["speed"]["status"], "candidate_faster_shorter")

    def test_ordinary_report_excludes_raw_answers_prompts_and_urls(self):
        report = base_report()
        report["measurements"] = [measurement(2, "q1", side) for side in reporting.SIDES]
        report["responses"] = [
            {"round": 2, "question_id": "q1", "side": side, "content": "raw", "reasoning": "trace"}
            for side in reporting.SIDES
        ]
        public = reporting.public_report(report)
        self.assertNotIn("responses", public)
        self.assertNotIn("questions", public)
        self.assertNotIn("base_url", public["candidate"])
        self.assertNotIn("base_url", public["reference"])

    def test_token_high_risk_remains_visible_when_all_question_pairs_are_normal(self):
        report = base_report()
        report["measurements"] = [measurement(2, "q1", side) for side in reporting.SIDES]
        report["token_usage"] = {
            "conclusion": "high_risk", "severity": "high_risk", "billing_status": "unverified",
            "label": "输入 Token 用量上报显著偏高；实际计费待核实", "status": "pending",
            "candidate_input_tokens": 126000, "reference_input_tokens": 9000,
            "pairs": [{"ratio": 14}],
        }
        technical = reporting.finalize_report(report)
        self.assertEqual(technical["summary"]["overall"]["status"], "token_usage_high_risk")
        self.assertEqual(technical["token_usage"]["candidate_input_tokens"], 126000)
        public = reporting.public_report(report)
        self.assertEqual(public["token_usage"]["conclusion"], "high_risk")
        self.assertEqual(public["token_usage"]["billing_status"], "unverified")
        self.assertNotIn("pairs", public["token_usage"])
        self.assertNotIn("candidate_input_tokens", public["summary"]["token_usage"])

    def test_missing_token_evidence_does_not_become_runtime_equivalence(self):
        report = base_report()
        report["measurements"] = [measurement(2, "q1", side) for side in reporting.SIDES]
        report["token_usage"] = {"conclusion": "unable_to_determine", "label": "Token 检测无法判定"}
        self.assertEqual(reporting.finalize_report(report)["summary"]["overall"]["status"], "insufficient")
        report["token_usage"]["conclusion"] = "pending_confirmation"
        self.assertEqual(reporting.finalize_report(report)["summary"]["overall"]["status"], "insufficient")

    def test_old_report_without_token_evidence_preserves_its_summary(self):
        report = base_report()
        report["measurements"] = [measurement(2, "q1", side) for side in reporting.SIDES]
        public = reporting.public_report(report)
        self.assertEqual(public["summary"]["overall"]["status"], "runtime_similar")
        self.assertNotIn("token_usage", public)

    def test_cache_summary_is_weighted_and_does_not_turn_missing_usage_into_zero(self):
        report = base_report()
        report["responses"] = [dict(round=2, question_id="q1", side=side, content="synthetic") for side in reporting.SIDES]
        report["measurements"] = [measurement(2, "q1", side) for side in reporting.SIDES]
        report["measurements"][0].update(
            cache_status="reported", cache_hit_input_tokens=40, cache_total_input_tokens=100,
            cache_write_input_tokens=10, cache_hit_rate=0.4,
        )
        report["measurements"][1].update(
            cache_status="reported", cache_hit_input_tokens=10, cache_total_input_tokens=100,
            cache_write_input_tokens=0, cache_hit_rate=0.1,
        )
        result = reporting.finalize_report(report)
        cache = result["summary"]["cache"]
        self.assertEqual(cache["candidate"]["rate"], 0.4)
        self.assertEqual(cache["reference"]["rate"], 0.1)
        self.assertEqual(cache["difference"], 0.3)
        self.assertEqual(cache["candidate"]["hit_input_tokens"], 40)
        self.assertEqual(cache["candidate"]["request_hit_requests"], 1)
        self.assertEqual(cache["candidate"]["request_hit_rate"], 1.0)
        self.assertEqual(cache["candidate"]["write_rate"], 0.1)

        report["measurements"][0].update(cache_status="unavailable", cache_hit_input_tokens=None, cache_hit_rate=None)
        report["measurements"][1].update(cache_status="not_reported", cache_hit_input_tokens=None, cache_hit_rate=None)
        unavailable = reporting.finalize_report(report)["summary"]["cache"]
        self.assertEqual(unavailable["status"], "unavailable")
        self.assertIsNone(unavailable["candidate"]["rate"])

    def test_cache_summary_distinguishes_zero_hit_from_missing_and_counts_writes(self):
        report = base_report()
        report["responses"] = [dict(round=2, question_id="q1", side=side, content="synthetic") for side in reporting.SIDES]
        report["measurements"] = [measurement(2, "q1", "candidate"), measurement(2, "q1", "reference")]
        report["measurements"][0].update(
            cache_status="reported", cache_hit_input_tokens=0, cache_write_input_tokens=50,
            cache_total_input_tokens=100, cache_hit_rate=0, cache_request_hit=False,
        )
        report["measurements"][1].update(
            cache_status="not_reported", cache_hit_input_tokens=None, cache_total_input_tokens=None,
        )
        cache = reporting.finalize_report(report)["summary"]["cache"]
        self.assertEqual(cache["candidate"]["request_hit_rate"], 0.0)
        self.assertEqual(cache["candidate"]["request_hit_requests"], 0)
        self.assertEqual(cache["candidate"]["write_rate"], 0.5)
        self.assertIsNone(cache["reference"]["request_hit_rate"])

    def test_reuse_and_token_rates_have_distinct_denominators(self):
        report = {"rounds": 2, "warmup_rounds": 1}
        rows = []
        for index, (hit, total, write) in enumerate(((90, 100, 10), (0, 900, 800))):
            row = measurement(2, str(index), "candidate")
            row.update(cache_status="reported", cache_hit_input_tokens=hit,
                       cache_total_input_tokens=total, cache_write_input_tokens=write)
            rows.append(row)
        rows.append(measurement(2, "missing", "candidate"))
        report["measurements"] = rows
        value = reporting.build_cache_summary(report)["candidate"]
        self.assertEqual(value["rate"], 0.09)
        self.assertEqual(value["request_hit_rate"], 0.5)
        self.assertEqual(value["write_rate"], 0.81)
        self.assertEqual((value["reported_requests"], value["observed_requests"]), (2, 3))
        rows[0]["cache_write_input_tokens"] = None
        value = reporting.build_cache_summary(report)["candidate"]
        self.assertIsNone(value["write_rate"])
        self.assertIsNone(value["write_input_tokens"])


if __name__ == "__main__":
    unittest.main()
