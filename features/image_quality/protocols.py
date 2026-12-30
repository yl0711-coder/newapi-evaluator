"""Wire contracts for one non-streaming image request, independent of model names."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

import httpx

from shared.channel_protocol import SECRET_PATTERN


# Suggestions only. The first entry is the default for clients omitting the model.
MODELS = {
    "openai-images": (
        "gpt-image-2", "gpt-image-2.6-flare", "gpt-image-2.6-sunburst",
        "gpt-image-2.5-flare", "gpt-image-2.5-sunburst", "gpt-image-1.5",
        "gpt-image-1", "gpt-image-1-mini",
    ),
    "gemini": (
        "gemini-3.1-flash-image", "gemini-nano-banana-3", "gemini-nano-banana-2.1", "gemini-3-pro-image",
        "gemini-3.1-flash-lite-image", "gemini-2.5-flash-image",
        "gemini-3.1-flash-image-preview", "gemini-3-pro-image-preview",
    ),
}
ASPECT_RATIOS = ("1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9",
                 "1:4", "4:1", "1:8", "8:1")
IMAGE_SIZES = ("512", "1K", "2K", "4K")


class InvalidImage(ValueError):
    """Only fixed, public error codes may cross the response boundary."""


@dataclass(frozen=True)
class ImageSource:
    kind: str
    value: str = field(repr=False)
    mime_type: str | None = None

    @property
    def is_link(self):
        return self.kind in ("url", "fileData")


def model_id(value: str, protocol: str) -> str:
    value = value.strip()
    if protocol == "gemini":
        value = value.removeprefix("models/")
        # This identifier is a single path component. It may never change the route.
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", value):
            raise ValueError("请填写 Gemini 模型 ID，可带 models/ 前缀")
    elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,159}", value):
        raise ValueError("请填写有效的模型 ID，最多 160 个字符")
    if (SECRET_PATTERN.search(value) or "://" in value
            or re.search(r"(?i)(?:^|[/@:])(?:sk-|bearer|AIza|api[_-]?key|password|secret|token[:_-])", value)):
        raise ValueError("模型 ID 不能包含凭据或地址")
    return value


def endpoint_url(value: str, protocol="openai-images", model=None, url_mode="auto") -> str:
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ValueError("接口地址格式无效") from None
    if (parts.scheme not in {"http", "https"} or not parts.hostname
            or parts.username is not None or parts.password is not None
            or re.search(r"[\s\x00-\x1f\\?#\x7f\ud800-\udfff]", value) or re.search(r"[{}%]", parts.netloc)):
        raise ValueError("接口仅接受 HTTP(S) 地址，不能含凭据、查询参数或片段")
    if port == 0:
        raise ValueError("端口必须在 1 至 65535 之间")
    path = parts.path if url_mode == "exact" else parts.path.rstrip("/")
    if re.search(r"(?:^|/)(?:\.|%2[eE]){1,2}(?:/|$)", path):
        raise ValueError("接口地址不能含相对路径")
    if protocol == "openai-images":
        if re.search(r"[{}]|:(?:streamG|g)enerateContent/?$", path):
            raise ValueError("请填写 GPT Images 接口地址")
        if url_mode == "auto" and not path.endswith("/images/generations"):
            path = (path or "/v1") + "/images/generations"
    elif protocol == "gemini":
        resource = model_id(model if model is not None else MODELS[protocol][0], protocol)
        if path.rstrip("/").endswith(("/images/generations", ":streamGenerateContent")):
            raise ValueError("请填写 Gemini 非流式生图接口地址")
        native = re.search(r"/models/([^/]+):generateContent/?$", path)
        if native and native[1] not in (resource, "{model}"):
            raise ValueError("地址中的模型与所选模型不同，请使用根地址或 {model} 占位符")
        if "{model}" in path:
            if path.count("{model}") != 1:
                raise ValueError("接口路径只能包含一个 {model} 占位符")
            path = path.replace("{model}", resource)
        elif not native:
            if url_mode == "exact" or path.endswith(":generateContent"):
                raise ValueError("Gemini 完整地址应包含 /models/模型 ID:generateContent 或 {model} 占位符")
            prefix = (path or "/v1beta").removesuffix("/models")
            path = f"{prefix}/models/{resource}:generateContent"
        if "{" in path or "}" in path:
            raise ValueError("接口路径仅支持 {model} 占位符")
    else:
        raise ValueError("未知生图协议")
    try:
        return str(httpx.URL(urlunsplit((parts.scheme, parts.netloc, path, "", ""))))
    except (httpx.InvalidURL, UnicodeError):
        raise ValueError("接口主机或路径格式无效") from None


def request_parts(body, key):
    if body.protocol == "openai-images":
        return {"Authorization": "Bearer " + key}, {
            "model": body.model, "prompt": body.prompt, "n": 1, "size": body.size,
            "quality": body.quality, "output_format": "png",
        }
    config = {}
    if body.aspect_ratio:
        config["aspectRatio"] = body.aspect_ratio
    if body.image_size:
        config["imageSize"] = body.image_size
    generation = {"responseModalities": ["TEXT", "IMAGE"]}
    if config:
        generation["imageConfig"] = config
    return {"x-goog-api-key": key}, {
        "contents": [{"role": "user", "parts": [{"text": body.prompt}]}],
        "generationConfig": generation,
    }


def upstream_evidence(data, gemini):
    """Only known field names and bounded scalar observations. No links or free text."""
    fields = (("candidates", "modelVersion", "responseId", "usageMetadata", "promptFeedback", "error")
              if gemini else ("created", "model", "size", "quality", "background", "data",
                              "output_format", "usage", "taskIds", "error"))
    evidence = {"fields": [key for key in fields if key in data]}
    if gemini:
        candidates = data.get("candidates")
        if isinstance(candidates, list):
            evidence["candidate_count"] = len(candidates)
            if len(candidates) == 1 and isinstance(candidates[0], dict):
                reason = candidates[0].get("finishReason")
                if reason in ("STOP", "MAX_TOKENS", "NO_IMAGE", "OTHER", "IMAGE_OTHER", *FILTER_REASONS):
                    evidence["finish_reason"] = reason
                content = candidates[0].get("content")
                parts = content.get("parts") if isinstance(content, dict) else None
                if isinstance(parts, list):
                    known = ("text", "inlineData", "fileData", "inline_data", "file_data", "thought")
                    evidence["part_fields"] = [k for k in known if any(isinstance(p, dict) and k in p for p in parts)]
        return evidence
    images = data.get("data")
    if isinstance(images, list):
        evidence["item_count"] = len(images)
        if len(images) == 1 and isinstance(images[0], dict):
            item = images[0]
            evidence["image_fields"] = [k for k in ("b64_json", "url", "width", "height", "revised_prompt") if k in item]
            for key in ("width", "height"):
                if type(item.get(key)) is int and 0 < item[key] <= 100_000:
                    evidence[key] = item[key]
    if isinstance(data.get("taskIds"), list):
        evidence["task_count"] = len(data["taskIds"])
    if type(data.get("created")) is int and 0 <= data["created"] <= 10**12:
        evidence["created"] = data["created"]
    if isinstance(data.get("size"), str) and re.fullmatch(r"[1-9]\d{0,4}x[1-9]\d{0,4}", data["size"]):
        evidence["size"] = data["size"]
    for key, allowed in (("quality", ("low", "medium", "high", "xhigh", "max", "auto")),
                         ("output_format", ("png", "jpeg", "webp")),
                         ("background", ("opaque", "transparent", "auto"))):
        if data.get(key) in allowed:
            evidence[key] = data[key]
    return evidence


def openai_image(data):
    images = data.get("data")
    if not isinstance(images, list) or len(images) != 1 or not isinstance(images[0], dict):
        raise InvalidImage("missing_image")
    item = images[0]
    if not item.get("b64_json") and isinstance(item.get("url"), str) and item["url"]:
        return ImageSource("url", item["url"])
    if not isinstance(item.get("b64_json"), str) or not item["b64_json"]:
        raise InvalidImage("missing_image")
    mime = "image/jpeg" if data.get("output_format") == "jpeg" else "image/png"
    return ImageSource("b64_json", item["b64_json"], mime)


FILTER_REASONS = ("SAFETY", "IMAGE_SAFETY", "RECITATION", "IMAGE_RECITATION", "BLOCKLIST",
                  "PROHIBITED_CONTENT", "IMAGE_PROHIBITED_CONTENT", "SPII")


def gemini_image(data):
    feedback = data.get("promptFeedback")
    if isinstance(feedback, dict) and feedback.get("blockReason"):
        raise InvalidImage("generation_blocked")
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or len(candidates) != 1 or not isinstance(candidates[0], dict):
        raise InvalidImage("missing_image")
    candidate = candidates[0]
    finish = candidate.get("finishReason")
    if finish in FILTER_REASONS:
        raise InvalidImage("generation_blocked")
    if finish == "NO_IMAGE":
        raise InvalidImage("missing_image")
    if finish not in (None, "STOP"):
        raise InvalidImage("generation_incomplete")
    content = candidate.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        raise InvalidImage("missing_image")
    image = None
    for part in parts:
        if not isinstance(part, dict):
            raise InvalidImage("invalid_response")
        if part.get("thought") is True:
            continue
        for key in ("inlineData", "inline_data", "fileData", "file_data"):
            if key not in part:
                continue
            if image is not None:
                raise InvalidImage("missing_image")
            blob = part[key]
            if not isinstance(blob, dict):
                raise InvalidImage("invalid_response")
            media_type = blob.get("mimeType", blob.get("mime_type"))
            linked = key in ("fileData", "file_data")
            if media_type not in ("image/png", "image/jpeg") and not (linked and media_type is None):
                raise InvalidImage("unexpected_image_format")
            value = blob.get("fileUri", blob.get("file_uri")) if linked else blob.get("data")
            if not isinstance(value, str) or not value:
                raise InvalidImage("missing_image")
            image = ImageSource("fileData" if linked else "inlineData", value, media_type)
    if image is None:
        raise InvalidImage("missing_image")
    return image
