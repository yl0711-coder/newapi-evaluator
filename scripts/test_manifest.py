"""Authoritative read-only manifests for the repository verification plans.

The manifest contains suite identity, executable command, timeout and result
classification.  It does not execute commands or read runtime data.
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence


@dataclass(frozen=True)
class SuiteSpec:
    suite_id: str
    command: tuple[str, ...]
    timeout_seconds: int
    kind: str
    expected_modules: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "suite_id": self.suite_id,
            "command": list(self.command),
            "timeout_seconds": self.timeout_seconds,
            "kind": self.kind,
            "expected_modules": list(self.expected_modules),
        }


def _python(python: str, *parts: str) -> tuple[str, ...]:
    return (python, *parts)


def _output_arg(output: Path, name: str) -> str:
    return str(output / name)


def _validate(suites: Sequence[SuiteSpec]) -> list[SuiteSpec]:
    ids = [suite.suite_id for suite in suites]
    if len(ids) != len(set(ids)):
        raise ValueError("verification suite IDs must be unique")
    for suite in suites:
        if not suite.suite_id or suite.timeout_seconds <= 0 or not suite.command:
            raise ValueError(f"invalid verification suite: {suite!r}")
    return list(suites)


def admission(python: str, output: Path, *, sha: str | None = None) -> list[SuiteSpec]:
    """Return the registered admission/workbench verification suites."""
    suites = [
        SuiteSpec("drawing-inspect", _python(python, "scripts/inspect_admission.py", "--protocol", "responses", "--drawing-probe"), 60, "inspect"),
        SuiteSpec("fullblood-inspect", _python(python, "scripts/inspect_fullblood.py"), 60, "inspect"),
        SuiteSpec("fullblood-browser", ("node", "scripts/fullblood_ui.cjs"), 240, "browser"),
        SuiteSpec("edge-key-browser", ("node", "scripts/edge_key_ui.cjs"), 120, "browser"),
        SuiteSpec("volcengine-admission-inspect", _python(python, "scripts/inspect_volcengine_admission.py"), 60, "inspect"),
        SuiteSpec("volcengine-admission-browser", ("node", "scripts/volcengine_admission_ui.cjs"), 300, "browser"),
        SuiteSpec("feishu-channels-inspect", _python(python, "scripts/inspect_feishu_channels.py"), 60, "inspect"),
        SuiteSpec("feishu-channels-browser", ("node", "scripts/feishu_channels_ui.cjs"), 180, "browser"),
        SuiteSpec("token-usage-inspect", _python(python, "-m", "features.token_usage", "inspect-config"), 60, "inspect"),
        SuiteSpec("token-usage-browser", ("node", "scripts/token_usage_ui.cjs"), 300, "browser"),
        SuiteSpec("token-usage-browser-off", ("node", "scripts/token_usage_ui.cjs", "--active-off"), 300, "browser"),
        SuiteSpec("admission-queue-browser", ("node", "scripts/admission_queue_ui.cjs"), 300, "browser"),
        SuiteSpec("protocol-inspect", _python(python, "scripts/inspect_protocol_admission.py"), 60, "inspect"),
        SuiteSpec("protocol-browser", ("node", "scripts/protocol_admission_ui.cjs"), 300, "browser"),
        SuiteSpec("admission-inspect", _python(python, "scripts/inspect_admission.py", "--protocol", "openai"), 60, "inspect"),
        SuiteSpec("workbench-python", _python(python, "scripts/test_all.py", "--output", _output_arg(output, "workbench-python")), 900, "python", (
            "tests.test_token_usage", "tests.test_token_usage_service", "tests.test_token_usage_remediation",
            "tests.test_fullblood", "tests.test_fullblood_followup", "tests.test_fullblood_trace",
            "tests.test_ai_api", "tests.test_admission_queue", "tests.test_admission_reporting", "tests.test_admission_raw_response",
            "tests.test_cache_acceptance", "tests.test_admission_responses", "tests.test_admission_regressions", "tests.test_stability_responses",
            "tests.test_request_fidelity",
            "tests.test_unified_integrity",
            "tests.test_feishu_channels",
            "tests.test_daily_checks",
            "tests.test_channel_monitor",
            "tests.test_volcengine_admission",
        )),
        SuiteSpec("workbench-web", ("node", "scripts/test_web.js"), 120, "web"),
        SuiteSpec("workbench-security", _python(python, "scripts/repo_security_scan.py", "."), 120, "security"),
        SuiteSpec("syntax", _python(python, "scripts/diagnosis_syntax.py"), 300, "json"),
        SuiteSpec("workbench-e2e", _python(python, "scripts/e2e.py", "--output", _output_arg(output, "e2e")), 600, "e2e"),
        SuiteSpec("workbench-browser", ("node", "scripts/ui_smoke.cjs"), 600, "browser"),
        SuiteSpec("diagnosis-browser", ("node", "scripts/diagnosis_ui.cjs"), 300, "json"),
        SuiteSpec("diagnosis-inspect", _python(python, "-m", "features.diagnosis.inspect", "--data-dir", _output_arg(output, "platform")), 60, "inspect"),
        SuiteSpec("image-inspect", _python(python, "-m", "features.image_quality", "inspect-config", "--config", "tests/fixtures/image_quality/config.json"), 60, "image-inspect"),
        SuiteSpec("model-coverage-inspect", _python(python, "scripts/inspect_model_coverage.py"), 60, "inspect"),
        SuiteSpec("model-coverage-browser", ("node", "scripts/model_coverage_ui.cjs"), 300, "browser"),
    ]
    if sha is not None:
        suites.append(SuiteSpec(
            "legacy-acceptance",
            _python(python, "scripts/acceptance.py", "--sha", sha, "--output", _output_arg(output, "legacy")),
            1200,
            "legacy",
        ))
    return _validate(suites)


def diagnosis(python: str, output: Path, *, sha: str | None = None) -> list[SuiteSpec]:
    """Return the registered request-diagnosis verification suites."""
    suites = [
        SuiteSpec("workbench-python", _python(python, "scripts/test_all.py", "--output", _output_arg(output, "workbench-python")), 900, "python"),
        SuiteSpec("workbench-web", ("node", "scripts/test_web.js"), 120, "web"),
        SuiteSpec("workbench-security", _python(python, "scripts/repo_security_scan.py", "."), 120, "security"),
        SuiteSpec("syntax", _python(python, "scripts/diagnosis_syntax.py"), 300, "json"),
        SuiteSpec("workbench-e2e", _python(python, "scripts/e2e.py", "--output", _output_arg(output, "e2e")), 600, "e2e"),
        SuiteSpec("workbench-browser", ("node", "scripts/ui_smoke.cjs"), 600, "browser"),
        SuiteSpec("diagnosis-browser", ("node", "scripts/diagnosis_ui.cjs"), 300, "json"),
        SuiteSpec("diagnosis-inspect", _python(python, "-m", "features.diagnosis.inspect", "--data-dir", _output_arg(output, "platform")), 60, "inspect"),
        SuiteSpec("build-container", _python(python, "scripts/diagnosis_container.py", "--output", _output_arg(output, "container")), 900, "json"),
    ]
    if sha is not None:
        suites.append(SuiteSpec(
            "legacy-acceptance",
            _python(python, "scripts/acceptance.py", "--sha", sha, "--output", _output_arg(output, "legacy")),
            1200,
            "legacy",
        ))
    return _validate(suites)


def image_quality(python: str, output: Path) -> list[SuiteSpec]:
    """Return the registered image-quality integration suites."""
    suites = [
        SuiteSpec("syntax", _python(python, "scripts/verify_image_quality.py", "--syntax-only"), 300, "syntax"),
        SuiteSpec("image-inspect", _python(python, "-m", "features.image_quality", "inspect-config", "--config", "tests/fixtures/image_quality/config.json"), 60, "inspect"),
        SuiteSpec("workbench-python", _python(python, "scripts/test_all.py", "--output", _output_arg(output, "workbench-python")), 900, "unittest"),
        SuiteSpec("workbench-web", ("node", "scripts/test_web.js"), 120, "web"),
        SuiteSpec("workbench-security", _python(python, "scripts/repo_security_scan.py", "."), 120, "security"),
        SuiteSpec("workbench-e2e", _python(python, "scripts/e2e.py", "--output", _output_arg(output, "e2e")), 600, "e2e"),
        SuiteSpec("workbench-browser", ("node", "scripts/ui_smoke.cjs"), 600, "browser"),
        SuiteSpec("build-container", _python(python, "scripts/image_quality_container.py", "--output", _output_arg(output, "container")), 900, "container"),
    ]
    return _validate(suites)


def workflow_control_plane(python: str, output: Path) -> list[SuiteSpec]:
    """Register the control-plane contracts, execution regressions and UI checks."""
    return _validate([
        SuiteSpec("workflow-python", _python(python, "scripts/verify_workflow_control_plane.py", "--python-tests"),
                  900, "workflow-unittest", (
                      "tests.test_model_coverage", "tests.test_monitor_internal",
                      "tests.test_monitor_execution", "tests.test_monitor_transport",
                      "tests.test_workflow_control_plane", "tests.test_test_all",
                      "tests.test_test_manifest",
                  )),
        SuiteSpec("workflow-syntax", _python(python, "scripts/diagnosis_syntax.py"), 300, "syntax"),
        SuiteSpec("workflow-security", _python(python, "scripts/repo_security_scan.py", "."), 120, "security"),
        SuiteSpec("workflow-web", ("node", "scripts/test_web.js"), 120, "web"),
        SuiteSpec("workflow-browser", ("node", "scripts/model_coverage_ui.cjs"), 300, "browser"),
        SuiteSpec("monitor-control-browser", ("node", "scripts/monitor_control_plane_ui.cjs"), 300, "browser"),
    ])


def integrity(python: str, output: Path, *, sha: str | None = None) -> list[SuiteSpec]:
    """Layered integrity changes exercise the whole workbench and new consumers."""
    suites = admission(python, output, sha=sha)
    suites.extend([
        SuiteSpec("channel-monitor-inspect", _python(python, "-m", "features.channel_monitor", "inspect-config"), 60, "inspect"),
        SuiteSpec("channel-monitor-browser", ("node", "scripts/channel_monitor_ui.cjs"), 180, "browser"),
        SuiteSpec("daily-checks-inspect", _python(python, "scripts/inspect_daily_checks.py"), 60, "inspect"),
        SuiteSpec("daily-checks-browser", ("node", "scripts/daily_checks_ui.cjs"), 180, "browser"),
        SuiteSpec("integrity-inspect", _python(python, "scripts/inspect_integrity.py"), 60, "inspect"),
        SuiteSpec("integrity-browser", ("node", "scripts/integrity_ui.cjs"), 600, "browser"),
        SuiteSpec("integrity-timetable-browser", ("node", "scripts/integrity_timetable_ui.cjs"), 600, "browser"),
        SuiteSpec("monitor-control-browser", ("node", "scripts/monitor_control_plane_ui.cjs"), 300, "browser"),
        SuiteSpec("build-container", _python(python, "scripts/image_quality_container.py", "--output", _output_arg(output, "container")), 900, "container"),
    ])
    return _validate(suites)


def manifest_dict(suites: Iterable[SuiteSpec], *, plan: str, rules_version: str = "1.0") -> dict:
    """Create the stable, JSON-serialisable inspection representation."""
    rows = [suite.as_dict() for suite in suites]
    return {"plan": plan, "rules_version": rules_version, "suite_count": len(rows), "suites": rows}
