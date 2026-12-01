import json
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .config import DATA_DIR
from .registry import Conflict, RegistryError, get_registry
from .importer import extract
from .channel_protocol import ProtocolProfile, UPSTREAM_TYPES, CHANNEL_TYPES, SOURCE_TYPES

router = APIRouter(prefix="/api/registry")


class ChannelInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=160)
    base_url: str = Field(min_length=1, max_length=1000)
    api_key: str = Field(default="", max_length=4096, repr=False)
    scope: str = Field(default="", max_length=80)
    multiplier: float = Field(gt=0, le=1000, allow_inf_nan=False)
    note: str = Field(default="", max_length=2000)
    enabled: bool = True
    status: Literal["recorded", "online"] = "recorded"
    version: int | None = None
    protocol_profile: ProtocolProfile | None = None


class ImportInput(BaseModel):
    text: str = Field(min_length=1, max_length=1_000_000, repr=False)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    channel_id: int = Field(ge=1)
    model: str = Field(min_length=1, max_length=160)
    protocol: Literal["openai", "anthropic"]


def resolve(selection: Selection) -> dict:
    try:
        channel = get_registry().resolve(selection.channel_id)
    except KeyError as exc:
        raise HTTPException(404, "公共渠道不存在") from exc
    except RegistryError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"base_url": channel["base_url"], "api_key": channel["api_key"],
            "model": selection.model, "protocol": selection.protocol}


@router.get("/protocol-options")
async def protocol_options():
    return {"upstream_types": UPSTREAM_TYPES, "channel_types": CHANNEL_TYPES, "source_types": SOURCE_TYPES}


class InventoryGroup(BaseModel):
    name: str
    family: str = ""
    source_id: int
    multiplier: float | None = Field(gt=0, allow_inf_nan=False)


class InventoryChannel(BaseModel):
    id: int
    name: str
    base_url: str
    groups: list[InventoryGroup]
    source_ids: list[int] = []

    @field_validator("base_url")
    @classmethod
    def validate_public_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None or parts.query or parts.fragment):
            raise ValueError("无效的渠道地址")
        return value


class SourceInventory(BaseModel):
    updated_at: str | None
    channels: list[InventoryChannel]


@router.get("/source-inventory", response_model=SourceInventory)
async def source_inventory():
    """Read the locally refreshed metadata snapshot without contacting the source."""
    try:
        with (DATA_DIR / "source-inventory.json").open(encoding="utf-8") as handle:
            return SourceInventory.model_validate(json.load(handle))
    except FileNotFoundError:
        return {"updated_at": None, "channels": []}
    except (ValueError, OSError):
        raise HTTPException(503, "从库清单读取失败，请检查快照") from None


@router.get("/channels")
async def channels():
    return {"channels": get_registry().list()}


@router.post("/channels")
async def add_channel(body: ChannelInput):
    try:
        return get_registry().save(body.model_dump(mode="json"))
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except RegistryError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ValueError:
        raise HTTPException(400, "协议资料格式无效或包含凭据") from None


@router.put("/channels/{channel_id}")
async def update_channel(channel_id: int, body: ChannelInput):
    try:
        return get_registry().save(body.model_dump(mode="json"), channel_id, body.version)
    except KeyError as exc:
        raise HTTPException(404, "公共渠道不存在") from exc
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except RegistryError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ValueError:
        raise HTTPException(400, "协议资料格式无效或包含凭据") from None


@router.post("/import")
async def import_channels(body: ImportInput):
    try:
        records = extract(body.text)
        if not records:
            raise RegistryError("未识别到包含地址、密钥和倍率的记录，请使用手动新增或检查源文本")
        result = get_registry().import_records(records)
        return {**result, "channels": get_registry().list()}
    except (RegistryError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
