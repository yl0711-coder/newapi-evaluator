"""Pure contract tests for the one-click admission control plane."""
from __future__ import annotations

import unittest

from features.admission.control_plane import (
    AdmissionStateMachine,
    AdmissionThresholds,
    AttemptStatus,
    ControlPlaneError,
    ConclusionDecision,
    GradeResult,
    ModelFamily,
    RunState,
    TargetSpec,
    control_plane_meta,
    conclude_run,
    default_task_specs,
    select_control_task_ids,
)


class AdmissionControlPlaneTests(unittest.TestCase):
    def target(self):
        return TargetSpec.from_input("https://synthetic.example/v1", "synthetic-key", "gpt-6-astra")

    def test_manifest_has_three_main_and_two_control_tasks_without_key(self):
        from features.admission.control_plane import RunManifest, utc_now

        manifest = RunManifest("run-12345678", "idempotency-1", utc_now(), self.target())
        public = manifest.public_dict()
        self.assertEqual([item["task_id"] for item in public["tasks"][:3]], [
            "cancel-async-tasks", "path-tracing-reverse", "regex-chess"
        ])
        self.assertEqual(len(public["tasks"]), 5)
        self.assertEqual(public["target"]["family"], ModelFamily.GPT.value)
        self.assertNotIn("synthetic-key", str(public))
        self.assertEqual(len(manifest.manifest_hash), 64)

    def test_target_url_rejects_credentials_query_and_fragment(self):
        for url in (
            "https://user" + ":" + "pass@synthetic.example/v1",
            "https://synthetic.example/v1?x=1",
            "https://synthetic.example/v1#frag",
        ):
            with self.assertRaises(ControlPlaneError):
                TargetSpec.from_input(url, "synthetic-key", "claude-sonnet-5")
        with self.assertRaises(ControlPlaneError):
            TargetSpec.from_input("https://synthetic.example/v1", "synthetic-key", "claude-sonnet-5",
                                  credential_ref="api_key=synthetic-key")

    def test_state_machine_requires_preflight_and_is_terminal(self):
        machine = AdmissionStateMachine()
        machine.transition(RunState.PREFLIGHT_RUNNING)
        machine.transition(RunState.QUEUED)
        machine.transition(RunState.RUNNING)
        machine.transition(RunState.OBSERVING)
        machine.transition(RunState.CONCLUDING)
        machine.transition(RunState.PASSED)
        with self.assertRaises(ControlPlaneError):
            machine.transition(RunState.RUNNING)

    def test_infrastructure_retry_is_bounded(self):
        from features.admission.control_plane import RunAttempt

        attempt = RunAttempt("run-12345678", "task", "attempt-1", retry_index=0,
                             status=AttemptStatus.INFRASTRUCTURE_ERROR)
        self.assertTrue(attempt.can_retry())
        attempt.retry_index = 1
        self.assertFalse(attempt.can_retry())

    def test_unknown_timeout_and_infrastructure_never_pass(self):
        grades = tuple(GradeResult(task_id=task_id, verdict="passed", score=1.0, scorer_version="official-grader/v1")
                       for task_id in (
                           "cancel-async-tasks", "path-tracing-reverse", "regex-chess",
                           "control-all-pass-01", "control-all-pass-02"))
        result = conclude_run(preflight_ok=True, grades=grades,
                              attempt_statuses=(AttemptStatus.PASSED, AttemptStatus.TIMEOUT),
                              stability_success_rate=1.0, p95_latency_ms=100,
                              thresholds=AdmissionThresholds())
        self.assertNotEqual(result.decision, ConclusionDecision.PASSED)
        self.assertIn("unresolved_non_pass_status", result.reasons)

    def test_model_failure_is_a_failed_conclusion_and_not_infrastructure(self):
        grades = tuple(GradeResult(task_id=task_id, verdict="passed", score=1.0, scorer_version="official-grader/v1")
                       for task_id in ("cancel-async-tasks", "path-tracing-reverse", "regex-chess",
                                       "control-all-pass-01", "control-all-pass-02"))
        result = conclude_run(preflight_ok=True, grades=grades,
                              attempt_statuses=(AttemptStatus.MODEL_FAILED,), stability_success_rate=1.0,
                              p95_latency_ms=100, cache_hit_rate=0.95, cache_samples=3, error_rate=0.0,
                              thresholds=AdmissionThresholds())
        self.assertEqual(result.decision, ConclusionDecision.FAILED)
        self.assertIn("model_failure", result.reasons)

    def test_conclusion_rejects_unexpected_control_and_scorer_version(self):
        grades = tuple(GradeResult(task_id=task_id, verdict="passed", score=1.0,
                                   scorer_version="wrong-version") for task_id in (
                                       "cancel-async-tasks", "path-tracing-reverse", "regex-chess",
                                       "not-a-control-task", "control-all-pass-01"))
        result = conclude_run(preflight_ok=True, grades=grades,
                              attempt_statuses=(AttemptStatus.PASSED,), stability_success_rate=1.0,
                              p95_latency_ms=100, cache_hit_rate=0.95, cache_samples=3, error_rate=0.0,
                              thresholds=AdmissionThresholds(),
                              control_task_ids=("control-all-pass-01", "control-all-pass-02"))
        self.assertEqual(result.decision, ConclusionDecision.FAILED)
        self.assertIn("required_grade_missing", result.reasons)
        self.assertIn("unexpected_grade", result.reasons)
        self.assertIn("scorer_version_mismatch", result.reasons)

    def test_meta_is_side_effect_free_contract(self):
        meta = control_plane_meta()
        self.assertFalse(meta["live_default"])
        self.assertEqual(meta["terminal_bench_concurrency"], 1)
        self.assertEqual(meta["max_infrastructure_retries"], 1)
        self.assertEqual(meta["main_tasks"], ["cancel-async-tasks", "path-tracing-reverse", "regex-chess"])

    def test_control_task_selection_is_fixed_and_distinct(self):
        with self.assertRaises(ControlPlaneError):
            default_task_specs(control_task_ids=("control-all-pass-01", "control-all-pass-01"))
        self.assertEqual(len(default_task_specs(control_task_ids=("control-all-pass-03", "control-all-pass-05"))), 5)
        self.assertEqual(select_control_task_ids("run-12345678"), select_control_task_ids("run-12345678"))

    def test_live_manifest_requires_a_non_mock_safety_gate(self):
        from features.admission.control_plane import RunManifest, utc_now

        with self.assertRaises(ControlPlaneError):
            RunManifest("run-12345678", "idempotency-1", utc_now(), self.target(), live_authorized=True)

    def test_all_required_evidence_is_needed_for_pass(self):
        from features.admission.control_plane import RunManifest, utc_now

        manifest = RunManifest("run-12345678", "idempotency-1", utc_now(), self.target())
        grades = tuple(GradeResult(task_id=item.task_id, verdict="passed", score=1.0,
                                   scorer_version="official-grader/v1") for item in manifest.tasks)
        result = conclude_run(preflight_ok=True, grades=grades,
                              attempt_statuses=(AttemptStatus.PASSED,), stability_success_rate=1.0,
                              p95_latency_ms=100, cache_hit_rate=0.95, cache_samples=3, error_rate=0.0,
                              thresholds=AdmissionThresholds(), consecutive_failures=0)
        self.assertEqual(result.decision, ConclusionDecision.PASSED)

    def test_conclusion_enforces_pass_rates_and_consecutive_failures(self):
        from features.admission.control_plane import RunManifest, utc_now

        manifest = RunManifest("run-12345678", "idempotency-1", utc_now(), self.target())
        grades = tuple(GradeResult(task_id=item.task_id, verdict="passed", score=1.0,
                                   scorer_version="official-grader/v1") for item in manifest.tasks)
        result = conclude_run(preflight_ok=True, grades=grades,
                              attempt_statuses=(AttemptStatus.PASSED,), stability_success_rate=1.0,
                              p95_latency_ms=100, cache_hit_rate=0.95, cache_samples=3, error_rate=0.0,
                              thresholds=AdmissionThresholds(max_consecutive_failures=1),
                              consecutive_failures=2)
        self.assertEqual(result.decision, ConclusionDecision.FAILED)
        self.assertIn("consecutive_failure_threshold_failed", result.reasons)

    def test_conclusion_requires_consecutive_failure_evidence(self):
        from features.admission.control_plane import RunManifest, utc_now

        manifest = RunManifest("run-12345678", "idempotency-1", utc_now(), self.target())
        grades = tuple(GradeResult(task_id=item.task_id, verdict="passed", score=1.0,
                                   scorer_version="official-grader/v1") for item in manifest.tasks)
        result = conclude_run(preflight_ok=True, grades=grades,
                              attempt_statuses=(AttemptStatus.PASSED,), stability_success_rate=1.0,
                              p95_latency_ms=100, cache_hit_rate=0.95, cache_samples=3, error_rate=0.0,
                              thresholds=AdmissionThresholds())
        self.assertEqual(result.decision, ConclusionDecision.INCOMPLETE)
        self.assertIn("consecutive_failure_evidence_missing", result.reasons)


if __name__ == "__main__":
    unittest.main()
