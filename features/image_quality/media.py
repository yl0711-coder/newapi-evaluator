"""Read a single, explicitly permitted image link without generation credentials."""
from __future__ import annotations

import ipaddress
import logging
import re
from contextvars import ContextVar
from urllib.parse import unquote, urlsplit

import httpx

from shared.network import guarded_transport, public_address, socket_egress_denied
from .protocols import ImageSource, InvalidImage

PRIVATE_HTTP = ContextVar("image_quality_private_http", default=False)


class _PrivateHTTPFilter(logging.Filter):
    def filter(self, record):
        return not PRIVATE_HTTP.get()


# Client INFO includes the URL. Core DEBUG can include signed response headers.
# The filter affects only the current image request's async context.
for _name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2"):
    logging.getLogger(_name).addFilter(_PrivateHTTPFilter())


def image_url(value, key, prompt):
    if (not isinstance(value, str) or len(value) > 8192
            or re.search(r"[\s\x00-\x1f\x7f\ud800-\udfff\\#]", value)):
        raise InvalidImage("image_url_rejected")
    # Signed queries are allowed, but never relay echoed caller credentials or text.
    decoded = value
    for _ in range(5):
        if any(item in decoded or item in decoded.replace("+", " ") for item in (key, prompt)):
            raise InvalidImage("image_url_rejected")
        expanded = unquote(decoded)
        if expanded == decoded:
            break
        decoded = expanded
    else:
        raise InvalidImage("image_url_rejected")
    try:
        parts = urlsplit(value)
        url = httpx.URL(value)
        if (parts.scheme != "https" or parts.port not in (None, 443)
                or not parts.hostname or parts.username is not None or "%" in parts.netloc
                or not url.host or url.userinfo or url.port not in (None, 443)):
            raise ValueError
    except (httpx.InvalidURL, ValueError, UnicodeError):
        raise InvalidImage("image_url_rejected") from None
    host = url.host.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        raise InvalidImage("image_url_rejected")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # All DNS answers are checked and pinned by the socket backend at connect.
        return url
    if not public_address(address):
        raise InvalidImage("image_url_rejected")
    return url


async def download_image(source: ImageSource, body, diagnostics, transport=None):
    if not body.fetch_image_url:
        raise InvalidImage("image_url_only")
    url = image_url(source.value, body.api_key.get_secret_value(), body.prompt)
    diagnostics.update(phase="fetching_image", media_received_bytes=0, media_http_status=None)
    # Never reuse the POST client, cookie jar, headers or private host allowlist.
    backend = transport if transport is not None else guarded_transport(public_only=True)
    try:
        async with httpx.AsyncClient(transport=backend, trust_env=False, follow_redirects=False,
                                    timeout=min(60, body.timeout_seconds)) as client:
            headers = {"Accept": "image/png, image/jpeg", "Accept-Encoding": "identity"}
            async with client.stream("GET", url, headers=headers) as response:
                diagnostics["media_http_status"] = response.status_code
                if response.status_code != 200:
                    raise InvalidImage("image_download_failed")
                mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if (mime not in ("image/png", "image/jpeg") or source.mime_type not in (None, mime)
                        or response.headers.get("content-encoding", "identity").lower() != "identity"):
                    raise InvalidImage("unexpected_image_format")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(content) + len(chunk) > body.decode_limits.image_bytes:
                        raise InvalidImage("image_download_too_large")
                    content.extend(chunk)
                    diagnostics["media_received_bytes"] = len(content)
                return bytes(content), mime
    except httpx.TimeoutException:
        raise InvalidImage("image_download_timeout") from None
    except (httpx.RequestError, httpx.InvalidURL) as exc:
        if socket_egress_denied(exc):
            raise InvalidImage("image_url_rejected") from None
        raise InvalidImage("image_download_failed") from None
