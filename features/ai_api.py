"""Small, authenticated tool surface for the full workbench."""
from __future__ import annotations

import asyncio
import hashlib
import json
from collections import Counter
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from features.admission import api as admission, reporting
from features.channel_monitor.domain import candy_probe, grade_candy
from features.integrity.execution import resolve_registry_target
from features.integrity.transport import send_probe
from features.model_coverage.catalog import Catalog
from features.protocol_admission.models import PlanInput, StartInput, ModelTarget
from features.stability.app import main as stability
from shared.registry import Conflict, RegistryError, get_registry, normalize

PREFIX = "/api/ai/v1"
Id = Annotated[int, Field(gt=0, strict=True, le=2**63 - 1)]
Model = Annotated[str, Field(min_length=1, max_length=160)]
Kind = Literal["admission", "protocol", "stability"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class Live(Input):
    confirm_live: bool = Field(description="须用户明确同意本次真实调用，可能产生费用")

    def model_post_init(self, context):
        if not self.confirm_live:
            raise ValueError("需要确认")


class Candy(Live):
    channel_id: Id
    model: Model
    protocol: Literal["responses", "openai", "anthropic"] = "responses"


class Admission(Live, admission.DrawingBudget):
    channel_id: Id
    reference_channel_id: Id
    model: Model
    protocol: admission.engine.AdmissionProtocol
    reference_protocol: admission.engine.AdmissionProtocol | None = None
    rounds: int = Field(default=2, ge=1, le=admission.MAX_ADMISSION_ROUNDS)
    drawing_probe: bool = Field(default=False, strict=True, exclude_if=lambda value: not value, description="每轮追加鹈鹕和随机骑乘绘图，单端各多两次请求")
    idempotency_key: str = Field(min_length=1, max_length=128, description="同一提交重试时保持不变")


class Batch(Live, admission.DrawingBudget):
    reference_channel_id: Id | None = Field(default=None, description="候选模式下指定固定参照，开启双端对照")
    reference_protocol: admission.engine.AdmissionProtocol | None = None
    target_side: Literal["candidate", "reference"] = Field(default="candidate", description="reference 只测参照，候选不发送")
    expected_channels: Id | None = Field(default=None, description="名单数量不符时整批拒绝，不发送")
    channel_ids: Literal["all", "online"] | list[Id] = Field(description="online 仅上线且启用，all 全部启用，或指定 ID 列表")
    model: Model
    protocol: admission.engine.AdmissionProtocol = "responses"
    rounds: int = Field(default=2, ge=1, le=admission.MAX_ADMISSION_ROUNDS)
    drawing_probe: bool = Field(default=False, strict=True, exclude_if=lambda value: not value, description="每轮追加鹈鹕和随机骑乘绘图，单端各多两次请求")
    concurrency: Literal["all"] | Id = Field(default=4, description="同时运行的目标渠道数，all 表示全部")
    idempotency_key: str = Field(min_length=1, max_length=128, description="每批唯一，重试不变")


StockId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class TemporaryCandidate(Input):
    stock_id: StockId | None = None
    name: str = Field(min_length=1, max_length=160)
    api_key: SecretStr = Field(min_length=1, max_length=4096)


class TemporaryBatch(Live, admission.DrawingBudget):
    collection: StockId | None = None
    offer_recheck: bool = Field(False, strict=True)
    base_url: str = Field(min_length=1, max_length=1000)
    candidates: list[TemporaryCandidate] = Field(min_length=1, max_length=100)
    model: Model
    protocol: admission.engine.AdmissionProtocol = "responses"
    rounds: int = Field(default=2, ge=1, le=admission.MAX_ADMISSION_ROUNDS)
    drawing_probe: bool = Field(default=False, strict=True, exclude_if=lambda value: not value, description="每轮追加鹈鹕和随机骑乘绘图，单端各多两次请求")
    concurrency: Literal["all"] | Id = 4
    reference_channel_id: Id | None = Field(default=None, description="留空时参照占位，不发送")
    idempotency_key: str = Field(min_length=1, max_length=128)


class TemporaryCompare(Input, admission.DrawingBudget):
    offer_recheck: bool = False
    candidate: admission.CandidateInput
    reference: admission.AdmissionSelection | None
    rounds: int
    injection_probe: Literal[False] = False
    drawing_probe: bool = False


class BatchItem(BaseModel):
    channel_id: int
    task_id: int | None
    state: str
    report_id: int | None = None
    report_removed: bool = Field(default=False, description="报告正文已移除时不再打开链接，仍可使用逐题指标")
    metrics: dict | None = None


class BatchResult(BaseModel):
    batch_id: str
    concurrency: int
    counts: dict[str, int]
    done: bool
    items: list[BatchItem]


def batch_result(store, batch_id):
    snapshot = store.batch(batch_id)
    items = {item["channel_id"]: item for item in snapshot["items"]}
    rows = [items.get(key, {"channel_id": key, "task_id": None, "state": "not_submitted"})
            for key in snapshot["channel_ids"]]
    counts = Counter(item["state"] for item in rows)
    return BatchResult(batch_id=batch_id, concurrency=snapshot["concurrency"], counts=dict(counts),
                       done=all(state in {"succeeded", "failed", "cancelled", "rejected"} for state in counts),
                       items=rows)


async def submit_batch(body):
    manager = await admission._manager()
    registry, store = manager.registry, manager.store
    batch_id = hashlib.sha256(("batch:" + body.idempotency_key).encode()).hexdigest()[:32]
    # Keep the exact v2.1.1 digest for retries of existing six-question batches.
    digest = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    if body.target_side == "reference" and (body.reference_channel_id or body.reference_protocol):
        raise HTTPException(422, "仅测参照时通过 channel_ids 和 protocol 指定目标，不填写固定参照")
    if body.reference_protocol and not body.reference_channel_id:
        raise HTTPException(422, "参照协议需要参照渠道")
    try:
        reserved = store.batch(batch_id, digest=digest)
        ids = reserved["channel_ids"]
    except KeyError:
        reserved = None
        ids = body.channel_ids
        if isinstance(ids, str):
            ids = [c["id"] for c in registry.list() if c["enabled"] and c["id"] != body.reference_channel_id
                   and (body.channel_ids == "all" or c["status"] == "online")]
    if body.expected_channels is not None and len(ids) != body.expected_channels:
        raise HTTPException(409, f"目标数量不符，实际选中 {len(ids)} 条渠道")
    if not ids or len(ids) != len(set(ids)):
        raise HTTPException(422, "请提供非空且不重复的渠道列表")
    limit = len(ids) if body.concurrency == "all" else min(body.concurrency, len(ids))
    if not reserved and manager.batch_limit and limit > manager.batch_limit:
        raise HTTPException(422, f"超出服务并发上限 {manager.batch_limit}")
    if body.reference_channel_id and body.reference_channel_id in ids:
        raise HTTPException(422, "参照渠道不能同时作为本批候选")
    ids = store.reserve_batch(batch_id, digest, ids, limit)
    previous = {item["channel_id"] for item in store.batch(batch_id)["items"]}
    for key in ids:
        if key in previous:
            continue
        try:
            channel = registry.resolve(key, require_online=body.channel_ids == "online")
            candidate = admission.CandidateInput(**select(channel, "base_url", "api_key", "name"),
                                                 model=body.model, protocol=body.protocol)
            selection = admission.CompareInput(candidate=candidate, rounds=body.rounds, drawing_probe=body.drawing_probe,
                drawing_max_output_tokens=body.drawing_max_output_tokens,
                reference=admission.AdmissionSelection(channel_id=body.reference_channel_id or key, model=body.model,
                                                       protocol=body.reference_protocol or body.protocol))
            await manager.enqueue(selection, idempotency_key=f"batch:{batch_id}:{key}",
                                  batch={"id": batch_id, "channel_id": key, "require_online": body.channel_ids == "online",
                                         "single_side": None if body.reference_channel_id else body.target_side})
        except (KeyError, RegistryError, ValueError):
            store.reject_batch_channel(batch_id, key)
    return batch_result(store, batch_id)


async def submit_temporary(body: TemporaryBatch) -> BatchResult:
    manager = await admission._manager()
    registry, store = manager.registry, manager.store
    count = len(body.candidates)
    limit = count if body.concurrency == "all" else min(body.concurrency, count)
    if not body.base_url.startswith("https://"):
        raise RegistryError("临时渠道需要 HTTPS")
    candidates, fingerprints = [], []
    public_fields = [body.model, body.base_url, *(item.name for item in body.candidates)]
    for item in body.candidates:
        clean = normalize({"base_url": body.base_url, "api_key": item.api_key.get_secret_value()})
        if any(clean["api_key"] in field for field in public_fields):
            raise RegistryError("展示字段不能包含凭据")
        candidates.append(admission.CandidateInput(name=item.name, base_url=clean["base_url"],
                          api_key=clean["api_key"], model=body.model, protocol=body.protocol))
        fingerprints.append(registry.connection_fingerprint(clean))
    if len(set(fingerprints)) != count or len({c.name for c in candidates}) != count:
        raise RegistryError("临时候选重复")
    # SecretStr serializes as a mask. Bind the actual connections without storing plaintext.
    payload = body.model_dump(mode="json")
    for field in ("drawing_probe", "offer_recheck", "collection"):
        if not payload.get(field):
            payload.pop(field, None)
    for item in payload["candidates"]:
        if not item["stock_id"]:
            item.pop("stock_id")
    if any(bool(c.stock_id) != bool(body.collection) for c in body.candidates):
        raise RegistryError("请核对台账分组与批次")
    digest = hashlib.sha256(json.dumps([payload, fingerprints],
                                        sort_keys=True).encode()).hexdigest()
    batch_id = hashlib.sha256(("temporary:" + body.idempotency_key).encode()).hexdigest()[:32]
    try:
        reserved = store.batch(batch_id, digest=digest)
    except KeyError:
        reserved = None
    if not reserved and manager.batch_limit and limit > manager.batch_limit:
        raise HTTPException(422, f"超出服务并发上限 {manager.batch_limit}")
    reference = None
    if body.reference_channel_id is not None and (not reserved or len(reserved["items"]) < count):
        registry.resolve(body.reference_channel_id)
        reference = admission.AdmissionSelection(channel_id=body.reference_channel_id,
                                                  model=body.model, protocol=body.protocol)
    # Negative ordinals are batch-local, never registry IDs.
    def reserve(*, require_existing=False):
        if require_existing and not reserved:
            raise Conflict("原准入批次不可用")
        return store.reserve_batch(batch_id, digest, list(range(-1, -count-1, -1)), limit)

    ledger = None
    if body.collection:
        from features.fullblood.service import get_service
        ledger = get_service().ledger
        # Keep the original idempotency digest, but record the effective protocol sent on the wire.
        effective = body.model_copy(update={"protocol": candidates[0].protocol})
        ids = ledger.prepare(effective, batch_id, fingerprints, reserve)
    else:
        ids = reserve()
    previous = {item["channel_id"]: item for item in store.batch(batch_id)["items"]}
    for key, candidate in zip(ids, candidates, strict=True):
        if key in previous:
            if previous[key]["state"] == "waiting_credentials":
                manager.supply(previous[key]["task_id"], candidate.api_key.get_secret_value())
                if body.offer_recheck:
                    manager.offer_after_completion(previous[key]["task_id"])
            continue
        try:
            await manager.enqueue(TemporaryCompare(candidate=candidate, reference=reference, rounds=body.rounds,
                drawing_max_output_tokens=body.drawing_max_output_tokens,
                drawing_probe=body.drawing_probe, offer_recheck=body.offer_recheck),
                idempotency_key=f"temporary:{batch_id}:{key}",
                batch={"id": batch_id, "temporary": True, "channel_id": key,
                       "single_side": None if reference else "candidate"})
        except (KeyError, RegistryError, ValueError):
            store.reject_batch_channel(batch_id, key)
    if ledger:
        ledger.refresh(store, batch_id)
    return batch_result(store, batch_id)


class ProtocolPlan(Input):
    channel_id: Id | None = None
    models: list[Model] = Field(min_length=1, max_length=5)

    def plan(self):
        return PlanInput(channel_id=self.channel_id, models=[ModelTarget(model=m) for m in self.models])


class ProtocolRun(ProtocolPlan):
    preview_fingerprint: str = Field(pattern="^[0-9a-f]{64}$")
    mode: Literal["mock", "live"] = "mock"
    confirm_live: bool = False


class Stability(Live):
    schedule_id: Id


class Run(BaseModel):
    kind: Kind
    run_id: str
    state: str
    progress: dict | None = None
    result: dict | None = None


def select(row, *keys):
    return {key: row[key] for key in keys if key in row}


def admission_run(job, detail=False):
    result = None
    if detail and job.get("report"):
        report = reporting.public_report(job["report"])
        if side := job.get("single_side"):
            result = {"single_side": side, "questions": [
                select(row, "round", "question_id", "variant_id", "ok", "status", "error_category",
                       "finish_reason", "first_answer_ms", "total_ms")
                for row in job["report"]["measurements"] if row["side"] == side
                and row["round"] > report["warmup_rounds"]]}
        else:
            result = select(report, "summary", "pairs", "warmup_rounds", "token_usage")
    return Run(kind="admission", run_id=str(job["id"]), state=job["state"],
               progress=select(job, "progress", "queue_position", "needs_credentials", "report_id", "report_removed"),
               result=result)


def identifier(kind, run_id):
    if kind == "protocol":
        if len(run_id) == 32 and all(c in "0123456789abcdef" for c in run_id):
            return run_id
    elif run_id.isascii() and run_id.isdigit() and len(run_id) <= 19 and 0 < int(run_id) < 2**63:
        return int(run_id)
    raise HTTPException(422, "任务编号格式不正确")


def protocol_manager():
    return admission.protocol_app.state.manager


def create_api():
    api = FastAPI(title="Eval AI", version="1.0.0", docs_url=None, redoc_url=None,
                  servers=[{"url": PREFIX}], root_path_in_servers=False,
                  description="先查目录。仅明确授权后确认真实调用。除准入外，提交超时请勿自动重试。")

    @api.exception_handler(RequestValidationError)
    @api.exception_handler(ValueError)
    @api.exception_handler(KeyError)
    async def invalid(request: Request, exc):
        if isinstance(exc, KeyError):
            return JSONResponse({"detail": "渠道或任务不存在"}, 404)
        if isinstance(exc, Conflict):
            return JSONResponse({"detail": "请求与已有任务冲突"}, 409)
        if isinstance(exc, RequestValidationError):
            return JSONResponse({"detail": "请检查参数和授权", "errors": [e["type"] for e in exc.errors()]}, 422)
        return JSONResponse({"detail": "请检查渠道、模型、协议、任务状态或重新预览"}, 422)

    @api.get("/catalog", operation_id="getEvalCatalog")
    async def catalog() -> dict:
        """列出可用渠道、登记模型和已有计划。登记不保证上游支持。"""
        registry = get_registry()
        return {"channels": [select(c, "id", "name", "status") for c in registry.list() if c["enabled"]],
                "models": [select(m, "model", "protocol") for m in Catalog(registry).models()],
                "schedules": [select(s, "id", "name", "enabled", "plan_version", "timezone")
                              for s in stability.storage.list_schedules()]}

    @api.post("/candy", operation_id="testCandy")
    async def candy(body: Candy) -> dict:
        """同步测一次糖果题，不重试、不执行 ModelTrace。answer_correct 为空表示无法判定。"""
        target = resolve_registry_target(get_registry(), body.channel_id, body.model, body.protocol)
        probe = candy_probe()
        if body.protocol == "anthropic":
            probe.pop("reasoning_effort", None)
        raw = await send_probe(target.channel, probe)
        valid = raw.get("status") == "completed" and raw.get("valid") is True
        return {"kind": "candy", "model": target.channel["model"],
                "answer_correct": grade_candy(raw.get("text")) if valid else None,
                **select(raw, "status", "latency_ms", "input_tokens_reported", "output_tokens_reported")}

    @api.post("/admission/temporary", operation_id="startTemporaryAdmission", status_code=202)
    async def start_temporary(body: TemporaryBatch) -> BatchResult:
        """临时分组准入，不写渠道库。默认仅发候选，channel_id 为 -1、-2 等输入顺序编号。使用批次接口查询与取消。"""
        return await submit_temporary(body)

    @api.post("/admission/batches", operation_id="startAdmissionBatch", status_code=202)
    async def start_batch(body: Batch) -> BatchResult:
        """新模型批量准入。每轮默认六题，勾选绘图专项后八题，默认只测候选。target_side=reference 时只测参照。指定参照后每个候选独立双端测试，可能触发 Token 专项。批量不写飞书。"""
        return await submit_batch(body)

    @api.get("/admission/batches/{batch_id}", operation_id="getAdmissionBatch")
    async def read_batch(batch_id: str) -> BatchResult:
        """汇总各渠道正式轮指标。ok 是请求成功数，不表示答案正确。"""
        return batch_result((await admission._manager()).store, batch_id)

    @api.post("/admission/batches/{batch_id}/cancel", operation_id="cancelAdmissionBatch")
    async def cancel_batch(batch_id: str) -> BatchResult:
        """停止本批未完成任务，保留已经产生的结果。"""
        manager = await admission._manager()
        manager.store.seal_batch(batch_id)
        batch = batch_result(manager.store, batch_id)
        await asyncio.shield(asyncio.gather(*(manager.cancel(row.task_id) for row in batch.items
                             if row.task_id and row.state in {"queued", "running", "waiting_credentials"})))
        return batch_result(manager.store, batch_id)

    @api.post("/admission", operation_id="startAdmission", status_code=202)
    async def start_admission(body: Admission) -> Run:
        """双端准入，按原流程登记飞书记录。两轮时首轮预热。"""
        candidate = get_registry().resolve(body.channel_id)
        selection = admission.CompareInput(
            candidate=admission.CandidateInput(**select(candidate, "base_url", "api_key", "name"),
                                               model=body.model, protocol=body.protocol),
            reference=admission.AdmissionSelection(channel_id=body.reference_channel_id, model=body.model,
                                                   protocol=body.reference_protocol or body.protocol),
            rounds=body.rounds, drawing_probe=body.drawing_probe,
            drawing_max_output_tokens=body.drawing_max_output_tokens)
        manager = await admission._manager()
        return admission_run(await manager.enqueue(selection, idempotency_key="ai:" + body.idempotency_key))

    @api.post("/protocol/preview", operation_id="previewProtocol")
    async def preview(body: ProtocolPlan) -> dict:
        """预览协议探测数量。无渠道仅可 Mock，将 fingerprint 传给 preview_fingerprint。"""
        return select(protocol_manager().preview(body.plan()), "fingerprint", "request_count", "maximum_seconds")

    @api.post("/protocol", operation_id="startProtocol", status_code=202)
    async def start_protocol(body: ProtocolRun) -> Run:
        """按预览启动，默认 Mock。live 需要渠道及本次明确确认。"""
        if body.mode == "live" and not (body.channel_id and body.confirm_live):
            raise HTTPException(422, "真实协议测试需要渠道和确认")
        data = await protocol_manager().start(StartInput(**body.plan().model_dump(), mode=body.mode,
            confirm_live=body.confirm_live, preview_fingerprint=body.preview_fingerprint))
        return Run(kind="protocol", run_id=data["id"], state=data["state"], progress={"mode": body.mode})

    @api.post("/stability", operation_id="startStability", status_code=202)
    async def start_stability(body: Stability) -> Run:
        """触发已有计划，分层计划处理今日时段，可能发送已配置的通知。不会创建新计划。"""
        data = json.loads((await stability.run_schedule(body.schedule_id)).body)
        return Run(kind="stability", run_id=str(data["run_id"]), state=data["status"], progress=select(data, "scope"))

    @api.get("/runs/{kind}/{run_id}", operation_id="getEvalRun")
    async def get_run(kind: Kind, run_id: str, detail: bool = False) -> Run:
        """轮询原生状态，detail=true 取评测摘要。任务结束不代表测试通过。"""
        key = identifier(kind, run_id)
        if kind == "admission":
            return admission_run((await admission._manager()).public(key, include_report=detail), detail)
        if kind == "protocol":
            report = protocol_manager().report(key)
            return Run(kind=kind, run_id=run_id, state=report["state"], progress={"mode": report["config"]["mode"]},
                       result=select(report, "capabilities", "warnings", "freshness") if detail else None)
        data = json.loads((await stability.run_detail(key)).body)
        return Run(kind=kind, run_id=run_id, state=data["status"], progress=select(data, "notify_status"),
                   result=select(data, "summary", "table_report") if detail else None)

    @api.post("/runs/{kind}/{run_id}/cancel", operation_id="cancelEvalRun")
    async def cancel(kind: Kind, run_id: str) -> Run:
        """请求停止后回读状态。稳定性仅支持可取消的分层计划。"""
        key = identifier(kind, run_id)
        if kind == "admission":
            await admission.cancel_job(key)
        elif kind == "protocol":
            await protocol_manager().stop(key)
        else:
            await stability.cancel_run(key)
        return await get_run(kind, run_id)

    schema = api.openapi()
    schema.setdefault("components", {})["securitySchemes"] = {"workbench": {"type": "http", "scheme": "basic"}}
    schema["security"] = [{"workbench": []}]
    return api
