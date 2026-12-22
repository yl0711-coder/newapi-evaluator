"""Pure contracts for the one-click admission control plane.

This module deliberately contains no network, subprocess, credential, or notification
side effects.  It is the first implementation phase for the one-click admission flow.
The existing six-question admission engine remains the compatibility path until a
later phase wires an executor and an official grader to these contracts.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping, Protocol, Sequence
from urllib.parse import urlsplit, urlunsplit


CONTROL_PLANE_SCHEMA_VERSION = "admission-run/v1"
MANIFEST_SCHEMA_VERSION = "admission-manifest/v1"
TASK_SET_VERSION = "terminal-bench-admission/v1"
SCORER_VERSION = "official-grader/v1"
MAX_INFRA_RETRIES = 1
TERMINAL_BENCH_CONCURRENCY = 1

MAIN_TASK_IDS = (
    "cancel-async-tasks",
    "path-tracing-reverse",
    "regex-chess",
)
CONTROL_TASK_POOL = (
    "control-all-pass-01",
    "control-all-pass-02",
    "control-all-pass-03",
    "control-all-pass-04",
    "control-all-pass-05",
)


class ControlPlaneError(ValueError):
    """Invalid run contract or illegal state transition."""


class RunState(str, Enum):
    CREATED = "created"
    PREFLIGHT_RUNNING = "preflight_running"
    PREFLIGHT_FAILED = "preflight_failed"
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    CANCELLING = "cancelling"
    OBSERVING = "observing"
    CONCLUDING = "concluding"
    PASSED = "passed"
    FAILED = "failed"
    INCOMPLETE = "incomplete"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"
    TIMEOUT = "timeout"
    INFRASTRUCTURE_ERROR = "infrastructure_error"


class StepState(str, Enum):
    NOT_STARTED = "not_started"
    RUNNING = "running"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"
    TIMEOUT = "timeout"
    INFRASTRUCTURE_ERROR = "infrastructure_error"


class AttemptStatus(str, Enum):
    PLANNED = "planned"
    LEASED = "leased"
    SENDING = "sending"
    PASSED = "passed"
    MODEL_FAILED = "model_failed"
    TIMEOUT = "timeout"
    INFRASTRUCTURE_ERROR = "infrastructure_error"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"
    NOT_SENT = "not_sent"


class TaskKind(str, Enum):
    MAIN = "main"
    CONTROL = "control"


class ModelFamily(str, Enum):
    GPT = "gpt"
    CLAUDE = "claude"
    GEMINI = "gemini"
    UNKNOWN = "unknown"


class ProtocolName(str, Enum):
    OPENAI_CHAT = "openai_chat"
    OPENAI_RESPONSES = "openai_responses"
    ANTHROPIC_MESSAGES = "anthropic_messages"
    GEMINI_NATIVE = "gemini_native"
    GEMINI_OPENAI = "gemini_openai"


class ConclusionDecision(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    INCOMPLETE = "incomplete"
    BLOCKED = "blocked"


class PreflightStatus(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    BLOCKED = "blocked"
    UNKNOWN = "unknown"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def fingerprint_secret(secret: str) -> str:
    """Return a non-reversible correlation value.  The secret is never persisted."""
    if not isinstance(secret, str) or not secret:
        raise ControlPlaneError("API Key 不能为空")
    return "sha256:" + hashlib.sha256(secret.encode("utf-8")).hexdigest()[:24]


def _redact(value: Any, secrets: Sequence[str] = ()) -> Any:
    secret_values = tuple(item for item in secrets if item)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, child in value.items():
            normalized = str(key).casefold().replace("-", "_")
            if normalized in {"api_key", "apikey", "authorization", "cookie", "password", "secret", "token"}:
                result[str(key)] = "[redacted]"
            else:
                result[str(key)] = _redact(child, secret_values)
        return result
    if isinstance(value, list):
        return [_redact(item, secret_values) for item in value]
    if isinstance(value, tuple):
        return [_redact(item, secret_values) for item in value]
    if isinstance(value, str):
        output = value
        for secret in secret_values:
            output = output.replace(secret, "[redacted]")
        output = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [redacted]", output)
        output = re.sub(r"(?i)(api[_-]?key|token|secret|password)=([^&\s]+)", r"\1=[redacted]", output)
        return output
    return value


@dataclass(frozen=True)
class TargetSpec:
    """Persistable target identity with only a Key fingerprint, never the Key."""

    url: str
    model: str
    family: ModelFamily
    protocol_hint: ProtocolName | None
    key_fingerprint: str
    credential_ref: str

    @classmethod
    def from_input(cls, url: str, api_key: str, model: str, *, family: ModelFamily | None = None,
                   protocol_hint: ProtocolName | None = None, credential_ref: str = "memory") -> "TargetSpec":
        normalized = normalize_target_url(url)
        model_value = model.strip()
        if not model_value or len(model_value) > 160:
            raise ControlPlaneError("模型名称无效")
        if (not isinstance(credential_ref, str) or not 1 <= len(credential_ref) <= 160
                or credential_ref == api_key or re.search(r"(?i)(?:api[_-]?key|token|secret|password|bearer|https?://)", credential_ref)):
            raise ControlPlaneError("凭据引用无效")
        if family is None:
            family = infer_model_family(model_value)
        return cls(normalized, model_value, family, protocol_hint, fingerprint_secret(api_key), credential_ref)

    def public_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "model": self.model,
            "family": self.family.value,
            "protocol_hint": self.protocol_hint.value if self.protocol_hint else None,
            "key_fingerprint": self.key_fingerprint,
            "credential_ref": self.credential_ref,
        }


def normalize_target_url(value: str) -> str:
    if not isinstance(value, str):
        raise ControlPlaneError("URL 必须是字符串")
    raw = value.strip()
    parsed = urlsplit(raw)
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
        raise ControlPlaneError("URL 必须是完整的 http:// 或 https:// 地址")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ControlPlaneError("URL 不得包含用户名、密码、查询参数或片段")
    if any(ord(char) < 32 for char in raw) or len(raw) > 1000:
        raise ControlPlaneError("URL 格式无效")
    host = parsed.hostname.casefold()
    netloc = host
    try:
        port = parsed.port
    except ValueError as exc:
        raise ControlPlaneError("URL 端口无效") from exc
    if port is not None:
        if not 1 <= port <= 65535:
            raise ControlPlaneError("URL 端口无效")
        netloc = f"{host}:{port}"
    return urlunsplit((parsed.scheme.casefold(), netloc, parsed.path.rstrip("/"), "", ""))


def infer_model_family(model: str) -> ModelFamily:
    value = model.strip().casefold().rsplit("/", 1)[-1]
    if value.startswith(("gpt-", "o1", "o3", "o4", "codex")):
        return ModelFamily.GPT
    if value.startswith(("claude-", "anthropic/")):
        return ModelFamily.CLAUDE
    if value.startswith(("gemini-", "google/")):
        return ModelFamily.GEMINI
    return ModelFamily.UNKNOWN


@dataclass(frozen=True)
class ResourceLimits:
    cpu_count: int = 2
    memory_mib: int = 4096
    disk_mib: int = 8192
    task_timeout_seconds: int = 900
    run_timeout_seconds: int = 3600
    observation_seconds: int = 1800
    terminal_bench_concurrency: int = TERMINAL_BENCH_CONCURRENCY

    def __post_init__(self) -> None:
        if self.cpu_count != 2 or self.memory_mib != 4096:
            raise ControlPlaneError("准入资源合同固定为 2 CPU 和 4 GiB")
        if self.disk_mib <= 0 or self.task_timeout_seconds <= 0 or self.run_timeout_seconds <= 0:
            raise ControlPlaneError("资源与超时必须为正数")
        if self.terminal_bench_concurrency != TERMINAL_BENCH_CONCURRENCY:
            raise ControlPlaneError("Terminal-Bench 必须串行执行")


@dataclass(frozen=True)
class AdmissionThresholds:
    min_main_pass_rate: float = 1.0
    min_control_pass_rate: float = 1.0
    max_error_rate: float = 0.0
    max_p95_latency_ms: int = 120_000
    min_stability_success_rate: float = 0.99
    max_consecutive_failures: int = 1
    min_cache_hit_rate: float = 0.90
    min_cache_samples: int = 3

    def __post_init__(self) -> None:
        for name in ("min_main_pass_rate", "min_control_pass_rate", "max_error_rate", "min_stability_success_rate", "min_cache_hit_rate"):
            value = getattr(self, name)
            if not 0 <= value <= 1:
                raise ControlPlaneError(f"{name} 必须在 0 到 1 之间")
        if self.max_p95_latency_ms <= 0 or self.max_consecutive_failures < 0 or self.min_cache_samples <= 0:
            raise ControlPlaneError("延迟和连续失败阈值无效")


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    kind: TaskKind
    version: str
    scorer_version: str = SCORER_VERSION
    timeout_seconds: int = 900
    expected: str = "pass"

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,100}", self.task_id):
            raise ControlPlaneError("任务 ID 无效")
        if not self.version or not self.scorer_version or self.timeout_seconds <= 0:
            raise ControlPlaneError("任务版本、判分器版本和超时必须存在")


def select_control_task_ids(seed: str) -> tuple[str, str]:
    """Select two stable pseudo-random controls from the fixed all-pass pool."""
    if not isinstance(seed, str) or not seed:
        raise ControlPlaneError("控制题随机种子不能为空")
    ranked = sorted(CONTROL_TASK_POOL, key=lambda item: hashlib.sha256(f"{seed}:{item}".encode()).hexdigest())
    return ranked[0], ranked[1]


def default_task_specs(*, control_task_ids: Sequence[str] | None = None, seed: str | None = None) -> tuple[TaskSpec, ...]:
    controls = tuple(control_task_ids) if control_task_ids is not None else (select_control_task_ids(seed) if seed else CONTROL_TASK_POOL[:2])
    if len(controls) != 2 or any(item not in CONTROL_TASK_POOL for item in controls) or len(set(controls)) != 2:
        raise ControlPlaneError("必须从固定全通过题池选择两道不同控制题")
    return tuple(TaskSpec(task_id=task_id, kind=TaskKind.MAIN, version=TASK_SET_VERSION) for task_id in MAIN_TASK_IDS) + tuple(
        TaskSpec(task_id=task_id, kind=TaskKind.CONTROL, version=TASK_SET_VERSION) for task_id in controls
    )


@dataclass(frozen=True)
class RunManifest:
    run_id: str
    idempotency_key: str
    created_at: str
    target: TargetSpec
    tasks: tuple[TaskSpec, ...] = field(default_factory=default_task_specs)
    resources: ResourceLimits = field(default_factory=ResourceLimits)
    thresholds: AdmissionThresholds = field(default_factory=AdmissionThresholds)
    task_set_version: str = TASK_SET_VERSION
    scorer_version: str = SCORER_VERSION
    live_authorized: bool = False
    safety_gate_id: str = "mock-only"

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}", self.run_id):
            raise ControlPlaneError("run_id 无效")
        if not self.idempotency_key or len(self.idempotency_key) > 200:
            raise ControlPlaneError("幂等键无效")
        if len(self.tasks) != 5:
            raise ControlPlaneError("准入 run 必须包含 3 道主任务和 2 道控制题")
        if tuple(item.task_id for item in self.tasks[:3]) != MAIN_TASK_IDS:
            raise ControlPlaneError("主任务顺序或集合不符合固定合同")
        if any(item.kind is not TaskKind.MAIN for item in self.tasks[:3]) or any(item.kind is not TaskKind.CONTROL for item in self.tasks[3:]):
            raise ControlPlaneError("任务类型与任务位置不一致")
        control_ids = tuple(item.task_id for item in self.tasks[3:])
        if len(set(control_ids)) != 2 or any(item not in CONTROL_TASK_POOL for item in control_ids):
            raise ControlPlaneError("控制题必须来自固定全通过题池且不能重复")
        if self.task_set_version != TASK_SET_VERSION or self.scorer_version != SCORER_VERSION:
            raise ControlPlaneError("任务集或判分器版本不符合当前准入合同")
        if self.live_authorized and self.safety_gate_id == "mock-only":
            raise ControlPlaneError("真实请求必须绑定明确的安全门禁")

    def public_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["target"] = self.target.public_dict()
        value["tasks"] = [{**asdict(item), "kind": item.kind.value} for item in self.tasks]
        value["resources"] = asdict(self.resources)
        value["thresholds"] = asdict(self.thresholds)
        value["schema_version"] = MANIFEST_SCHEMA_VERSION
        value["live_authorized"] = bool(self.live_authorized)
        return _redact(value)

    @property
    def manifest_hash(self) -> str:
        encoded = json.dumps(self.public_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()


@dataclass
class RunStep:
    run_id: str
    step_id: str
    kind: str
    ordinal: int
    state: StepState = StepState.NOT_STARTED
    attempt_count: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    error_code: str | None = None


@dataclass
class RunAttempt:
    run_id: str
    step_id: str
    attempt_id: str
    retry_index: int = 0
    status: AttemptStatus = AttemptStatus.PLANNED
    started_at: str | None = None
    finished_at: str | None = None
    result_ref: str | None = None
    error_code: str | None = None

    def can_retry(self) -> bool:
        return self.status is AttemptStatus.INFRASTRUCTURE_ERROR and self.retry_index < MAX_INFRA_RETRIES


@dataclass(frozen=True)
class MetricSample:
    run_id: str
    step_id: str
    attempt_id: str
    status: str
    latency_ms: int | None = None
    ttft_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_hit_tokens: int | None = None
    cache_total_tokens: int | None = None
    observed_at: str = field(default_factory=utc_now)


@dataclass(frozen=True)
class RunEvent:
    run_id: str
    sequence: int
    event_type: str
    created_at: str = field(default_factory=utc_now)
    actor: str = "system"
    payload: Mapping[str, Any] = field(default_factory=dict)
    secrets: tuple[str, ...] = ()

    def public_dict(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "sequence": self.sequence, "event_type": self.event_type,
                "created_at": self.created_at, "actor": self.actor, "payload": _redact(self.payload, self.secrets)}


@dataclass(frozen=True)
class PreflightResult:
    status: PreflightStatus
    normalized_url: str
    detected_family: ModelFamily
    detected_protocol: ProtocolName | None
    target_fingerprint: str
    checks: tuple[str, ...] = ()
    error_code: str | None = None


@dataclass(frozen=True)
class GradeResult:
    task_id: str
    verdict: str
    score: float | None
    scorer_version: str
    evidence_ref: str | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class AdmissionConclusion:
    decision: ConclusionDecision
    reasons: tuple[str, ...]
    main_passed: int
    main_total: int
    control_passed: int
    control_total: int
    stability_success_rate: float | None = None
    p95_latency_ms: int | None = None


def conclude_run(*, preflight_ok: bool, grades: Sequence[GradeResult], attempt_statuses: Sequence[AttemptStatus],
                stability_success_rate: float | None, p95_latency_ms: int | None,
                thresholds: AdmissionThresholds, cache_hit_rate: float | None = None,
                cache_samples: int = 0, error_rate: float | None = None,
                control_task_ids: Sequence[str] = CONTROL_TASK_POOL[:2],
                 scorer_version: str = SCORER_VERSION,
                 consecutive_failures: int | None = None) -> AdmissionConclusion:
    """Apply the hard admission gate without turning missing data into success."""
    expected_controls = tuple(control_task_ids)
    main = [item for item in grades if item.task_id in MAIN_TASK_IDS]
    controls = [item for item in grades if item.task_id in expected_controls]
    reasons: list[str] = []
    if not preflight_ok:
        reasons.append("preflight_failed")
    if len(expected_controls) != 2 or len(set(expected_controls)) != 2 or any(item not in CONTROL_TASK_POOL for item in expected_controls):
        reasons.append("control_task_contract_invalid")
    if len(main) != 3 or len(controls) != 2:
        reasons.append("required_grade_missing")
    if len({item.task_id for item in grades}) != len(grades):
        reasons.append("duplicate_grade")
    if any(item.task_id not in MAIN_TASK_IDS and item.task_id not in expected_controls for item in grades):
        reasons.append("unexpected_grade")
    if any(item.scorer_version != scorer_version for item in grades):
        reasons.append("scorer_version_mismatch")
    main_passed = sum(item.verdict == "passed" for item in main)
    control_passed = sum(item.verdict == "passed" for item in controls)
    if main and main_passed / len(main) < thresholds.min_main_pass_rate:
        reasons.append("main_pass_rate_threshold_failed")
    if controls and control_passed / len(controls) < thresholds.min_control_pass_rate:
        reasons.append("control_pass_rate_threshold_failed")
    if main and main_passed != len(main):
        reasons.append("main_task_failed")
    if controls and control_passed != len(controls):
        reasons.append("control_task_failed")
    if any(item.verdict in {"failed", "error"} for item in grades):
        reasons.append("official_grader_failed")
    disqualifying = {AttemptStatus.UNKNOWN, AttemptStatus.TIMEOUT, AttemptStatus.INFRASTRUCTURE_ERROR}
    if any(status in disqualifying for status in attempt_statuses):
        reasons.append("unresolved_non_pass_status")
    if any(status is AttemptStatus.MODEL_FAILED for status in attempt_statuses):
        reasons.append("model_failure")
    if any(status in {AttemptStatus.CANCELLED, AttemptStatus.NOT_SENT, AttemptStatus.PLANNED,
                      AttemptStatus.LEASED, AttemptStatus.SENDING} for status in attempt_statuses):
        reasons.append("required_attempt_incomplete")
    if cache_hit_rate is None or cache_samples < thresholds.min_cache_samples:
        reasons.append("cache_evidence_missing")
    elif cache_hit_rate < thresholds.min_cache_hit_rate:
        reasons.append("cache_threshold_failed")
    if error_rate is None:
        reasons.append("error_rate_missing")
    elif error_rate > thresholds.max_error_rate:
        reasons.append("error_rate_threshold_failed")
    if stability_success_rate is None:
        reasons.append("stability_evidence_missing")
    elif stability_success_rate < thresholds.min_stability_success_rate:
        reasons.append("stability_threshold_failed")
    if consecutive_failures is None:
        reasons.append("consecutive_failure_evidence_missing")
    elif consecutive_failures < 0:
        reasons.append("consecutive_failure_evidence_invalid")
    elif consecutive_failures > thresholds.max_consecutive_failures:
        reasons.append("consecutive_failure_threshold_failed")
    if p95_latency_ms is None:
        reasons.append("latency_evidence_missing")
    elif p95_latency_ms > thresholds.max_p95_latency_ms:
        reasons.append("latency_threshold_failed")
    if reasons:
        hard_failures = {"main_task_failed", "control_task_failed", "official_grader_failed", "model_failure",
                         "stability_threshold_failed", "latency_threshold_failed", "cache_threshold_failed",
                         "error_rate_threshold_failed", "main_pass_rate_threshold_failed",
                         "control_pass_rate_threshold_failed", "consecutive_failure_threshold_failed",
                         "consecutive_failure_evidence_invalid", "control_task_contract_invalid",
                         "duplicate_grade", "unexpected_grade", "scorer_version_mismatch"}
        decision = ConclusionDecision.BLOCKED if not preflight_ok else (
            ConclusionDecision.FAILED if any(reason in hard_failures for reason in reasons) else ConclusionDecision.INCOMPLETE
        )
    else:
        decision = ConclusionDecision.PASSED
    return AdmissionConclusion(decision, tuple(dict.fromkeys(reasons)), main_passed, len(main), control_passed, len(controls),
                               stability_success_rate, p95_latency_ms)


_TRANSITIONS: dict[RunState, set[RunState]] = {
    RunState.CREATED: {RunState.PREFLIGHT_RUNNING},
    RunState.PREFLIGHT_RUNNING: {RunState.PREFLIGHT_FAILED, RunState.QUEUED},
    RunState.QUEUED: {RunState.RUNNING, RunState.CANCELLED},
    RunState.RUNNING: {RunState.PAUSED, RunState.CANCELLING, RunState.OBSERVING, RunState.CONCLUDING,
                       RunState.FAILED, RunState.UNKNOWN, RunState.TIMEOUT, RunState.INFRASTRUCTURE_ERROR},
    RunState.PAUSED: {RunState.RUNNING, RunState.CANCELLING, RunState.CANCELLED},
    RunState.CANCELLING: {RunState.CANCELLED, RunState.UNKNOWN},
    RunState.OBSERVING: {RunState.PAUSED, RunState.CANCELLING, RunState.CONCLUDING, RunState.FAILED,
                         RunState.UNKNOWN, RunState.TIMEOUT, RunState.INFRASTRUCTURE_ERROR},
    RunState.CONCLUDING: {RunState.PASSED, RunState.FAILED, RunState.INCOMPLETE, RunState.UNKNOWN,
                          RunState.TIMEOUT, RunState.INFRASTRUCTURE_ERROR},
}


class AdmissionStateMachine:
    def __init__(self, state: RunState = RunState.CREATED):
        self.state = state

    def transition(self, target: RunState) -> RunState:
        if self.state in {RunState.PREFLIGHT_FAILED, RunState.PASSED, RunState.FAILED, RunState.INCOMPLETE,
                          RunState.CANCELLED, RunState.UNKNOWN, RunState.TIMEOUT, RunState.INFRASTRUCTURE_ERROR}:
            raise ControlPlaneError(f"终态 {self.state.value} 不可继续转换")
        if target not in _TRANSITIONS.get(self.state, set()):
            raise ControlPlaneError(f"不允许从 {self.state.value} 转到 {target.value}")
        self.state = target
        return self.state


class ProtocolAdapter(Protocol):
    family: ModelFamily
    protocol: ProtocolName

    def build_request(self, target: TargetSpec, prompt: str, *, stream: bool, max_output_tokens: int) -> Mapping[str, Any]: ...

    def parse_response(self, response: Any) -> Mapping[str, Any]: ...

    def classify_error(self, response_or_error: Any) -> str: ...


class TerminalBenchExecutor(Protocol):
    async def prepare(self, manifest: RunManifest) -> str: ...

    async def execute(self, task: TaskSpec, *, run_id: str, sandbox_ref: str, timeout_seconds: int) -> Mapping[str, Any]: ...

    async def cancel(self, run_id: str, *, sandbox_ref: str) -> None: ...

    async def cleanup(self, run_id: str, *, sandbox_ref: str) -> None: ...


class OfficialGrader(Protocol):
    async def grade(self, task: TaskSpec, execution: Mapping[str, Any], *, run_id: str) -> GradeResult: ...


class NotificationSink(Protocol):
    async def publish(self, run: RunManifest, conclusion: AdmissionConclusion, *, event_id: str) -> str: ...


def control_plane_meta() -> dict[str, Any]:
    return {
        "schema_version": CONTROL_PLANE_SCHEMA_VERSION,
        "manifest_schema_version": MANIFEST_SCHEMA_VERSION,
        "task_set_version": TASK_SET_VERSION,
        "scorer_version": SCORER_VERSION,
        "main_tasks": list(MAIN_TASK_IDS),
        "control_task_pool": list(CONTROL_TASK_POOL),
        "control_task_count": 2,
        "terminal_bench_concurrency": TERMINAL_BENCH_CONCURRENCY,
        "max_infrastructure_retries": MAX_INFRA_RETRIES,
        "live_default": False,
        "supported_families": [item.value for item in ModelFamily if item is not ModelFamily.UNKNOWN],
        "supported_protocols": [item.value for item in ProtocolName],
        "states": [item.value for item in RunState],
        "attempt_statuses": [item.value for item in AttemptStatus],
        "metrics": ["cache_hit_rate", "p50_latency_ms", "p95_latency_ms", "error_rate", "stability_success_rate"],
    }
