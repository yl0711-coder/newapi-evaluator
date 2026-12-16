"""Authenticated plan control and read-only reports. There is deliberately no run-now route."""
import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from shared.registry import Conflict, RegistryError

from . import domain, feishu
from .service import get_service

router = APIRouter(prefix="/api/fullblood")
Id = Annotated[int, Field(gt=0, le=2**63 - 1)]
Model = Annotated[str, Field(min_length=1, max_length=160)]
DrawingConfirmation = Annotated[int, Field(strict=True, ge=domain.DRAWING_OUTPUT, le=domain.DRAWING_OUTPUT)]


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    channel_ids: list[Id] = Field(min_length=1, max_length=100)
    models: list[Model] = Field(min_length=1, max_length=8)


class Enable(Plan):
    drawing_max_output_tokens: DrawingConfirmation
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm_live: bool = False


class Pause(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: Id


@router.get("/meta")
async def meta():
    return get_service().metadata()


@router.get("/history")
async def history(date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
    try:
        return get_service().history(date)
    except (ValueError, OverflowError):
        raise HTTPException(422, "请选择保留期内的北京时间日期") from None


@router.get("/samples/{sample_id}")
async def detail(sample_id: Id):
    service = get_service()
    try:
        return service.store.detail(sample_id, service.clock())
    except KeyError:
        raise HTTPException(404, "记录不存在或已过期") from None


def _configure(body, **options):
    try:
        return get_service().configure(body.channel_ids, body.models, **options)
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from None
    except (RegistryError, KeyError):
        raise HTTPException(422, "请核对渠道启用状态、模型映射及请求确认，单次最多 100 个组合") from None


@router.post("/preview")
async def preview(body: Plan):
    return _configure(body)


@router.post("/enable")
async def enable(body: Enable):
    return _configure(body, preview=body.fingerprint, confirm_live=body.confirm_live)


@router.post("/targets/{target_id}/pause")
async def pause(target_id: Id, body: Pause):
    service = get_service()
    try:
        service.store.pause(target_id, body.revision, service.clock())
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from None
    return {"paused": True}


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)


class Decision(Strict):
    drawing_max_output_tokens: DrawingConfirmation
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm_live: bool = False
    confirm_local: bool = False
    api_key: SecretStr | None = Field(None, min_length=1, max_length=4096)


class Supply(Strict):
    api_key: SecretStr = Field(min_length=1, max_length=4096)


class Review(Strict):
    verdict: Literal["pass", "concern", "reject"]


UID = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class NewGroup(Strict):
    uid: UID
    group: str = Field(min_length=1, max_length=80)
    provider: str = Field("", max_length=80)
    multiplier: float = Field(gt=0, le=1000, allow_inf_nan=False)


class Registration(Strict):
    collection: UID
    origin: str = Field(max_length=1000)
    label: str = Field("", max_length=64)
    groups: list[NewGroup] = Field(min_length=1, max_length=100)
    confirm_register: bool = False


class Registered(Strict):
    channel_id: Id


def _call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except KeyError:
        raise HTTPException(404, "找不到记录或已过保留期") from None
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from None
    except (RegistryError, ValueError):
        raise HTTPException(422, "请核对来源、分组、候选端凭据与确认信息") from None


def _admission():
    from features.admission import api as admission
    manager = admission.app.state.admission_manager
    if not manager or manager.registry is not get_service().registry or not manager.running:
        raise HTTPException(409, "请在完整工作台操作准入复测")
    return manager


@router.get("/admissions/{task_id}/offer")
async def offer(task_id: Id):
    return _call(get_service().rechecks.offer, _admission(), task_id)


@router.post("/admissions/{task_id}/decline")
async def decline(task_id: Id):
    _admission().release_offer(task_id)
    return {"released": True}


@router.post("/admissions/{task_id}/recheck")
async def schedule(task_id: Id, body: Decision):
    return _call(get_service().rechecks.schedule, _admission(), task_id,
                 fingerprint=body.fingerprint, confirm_live=body.confirm_live, confirm_local=body.confirm_local,
                 secret=body.api_key.get_secret_value() if body.api_key else None)


@router.get("/rechecks")
async def rechecks(before: Id = 2**63-1):
    return {"items": get_service().rechecks.recent(before), "delivery": feishu.current().delivery()[0] or "none"}


@router.get("/rechecks/{key}")
async def recheck(key: Id):
    return _call(get_service().rechecks.get, key)


@router.post("/rechecks/{key}/credentials")
async def supply(key: Id, body: Supply):
    return _call(get_service().rechecks.supply, key, body.api_key.get_secret_value())


@router.post("/rechecks/{key}/cancel")
async def cancel(key: Id):
    return _call(get_service().rechecks.cancel, key)


@router.post("/rechecks/{key}/review")
async def review(key: Id, body: Review):
    return _call(get_service().rechecks.review, key, body.verdict, "工作台")


@router.post("/ledger/groups")
async def register(body: Registration):
    if not body.confirm_register:
        raise HTTPException(422, "请确认登记全部新建分组")
    return _call(get_service().ledger.register, body.collection, body.origin, body.label,
                 [item.model_dump() for item in body.groups])


@router.post("/ledger/groups/{uid}/synced")
async def synced(uid: UID, body: Registered):
    service = get_service()
    return _call(service.ledger.synced, service.registry, uid, body.channel_id)


@router.get("/ledger")
async def ledger(kind: Literal["summary", "detail"] = "summary", before: Id = 2**63-1,
                 q: str = Query("", max_length=160),
                 scope: Literal["", "untested", "tested", "pending", "approved", "synced"] = ""):
    tracked = get_service().ledger
    rows = tracked.rows(kind, before, q=q, scope=scope)
    if any(r["report_id"] for r in rows):
        from features.admission import api as admission
        manager = admission.app.state.admission_manager
        reports = set()
        if manager:
            with manager.store.connect() as db:
                reports = {row[0] for row in db.execute("SELECT id FROM reports")}
        for r in rows:
            r["report_removed"] = bool(r["report_id"] and r["report_id"] not in reports)
    return {"rows": rows, **tracked.status()}


@router.post("/feishu/callback")
async def callback(request: Request):
    try:
        config = feishu.Config.load()
        if not config.interactive():
            raise ValueError()

        async def read_body():
            raw = bytearray()
            async for part in request.stream():
                if len(raw) + len(part) > 65536:
                    raise ValueError()
                raw.extend(part)
            return bytes(raw)

        raw = await asyncio.wait_for(read_body(), timeout=3)
        service = get_service()
        return feishu.callback(config, request.headers, raw, service.clock(), service.rechecks.review)
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, RecursionError, asyncio.TimeoutError):
        raise HTTPException(403, "回调未通过校验或审核状态已变化") from None
