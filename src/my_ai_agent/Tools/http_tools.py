"""Raw read-only HTTP with bounded, conversation-scoped response pages."""

import ipaddress
import json
import os
import re
import socket
from threading import Lock
import time
from typing import Literal
from uuid import uuid4

import httpx
from langchain.tools import ToolRuntime, tool

from ..Agents.harness_store import thread_key
from ..redaction import redact_secrets
from ._common import check_limit, tool_errors
from .web_tools import _fetch_payload


BODY_LIMIT = 2 * 1024 * 1024
RESPONSE_HEADERS = {"content-type", "location", "link", "retry-after", "etag", "last-modified"}
SENSITIVE_HEADER = re.compile(r"authorization|cookie|token|secret|api[-_]?key", re.I)
HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,80}")
_responses = {}
_lock = Lock()


def request_target(url):
    original = httpx.URL(_fetch_payload(url)["url"])
    host = original.raw_host.decode("ascii")
    port = original.port or (443 if original.scheme == "https" else 80)
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        addresses = [ipaddress.ip_address(result[4][0]) for result in socket.getaddrinfo(
            host, port, type=socket.SOCK_STREAM,
        )]
    if not addresses or any(not address.is_global or address.is_multicast for address in addresses):
        raise ValueError("原始 HTTP 工具仅访问公开地址。")
    return original, original.copy_with(host=str(addresses[0]))


def request_headers(original, custom):
    custom = custom or {}
    if len(custom) > 24:
        raise ValueError("请求头数量过多。")
    for name, value in custom.items():
        if (not HEADER_NAME.fullmatch(name) or len(value) > 2000 or "\r" in value or "\n" in value
                or SENSITIVE_HEADER.search(name)
                or name.lower() in {"host", "connection", "transfer-encoding", "content-length", "upgrade", "accept-encoding"}
                or name.lower().startswith("proxy-")):
            raise ValueError("请求头无效或需由后端配置；认证可用按来源配置的 Bearer 令牌。")
    headers = {**custom, "Host": original.netloc.decode("ascii"), "Accept-Encoding": "identity"}
    origin = f"{original.scheme}://{original.netloc.decode('ascii')}"
    tokens = json.loads(os.getenv("AGENT_HTTP_BEARER_TOKENS", "{}"))
    if not isinstance(tokens, dict):
        raise ValueError("HTTP Bearer 令牌配置须为 JSON 对象。")
    token = tokens.get(origin) if original.scheme == "https" else None
    if token:
        if not isinstance(token, str) or "\r" in token or "\n" in token:
            raise ValueError("HTTP Bearer 令牌配置无效。")
        headers["Authorization"] = "Bearer " + token
    return headers, token


def download(url, method, headers):
    original, target = request_target(url)
    outgoing, token = request_headers(original, headers)
    data = bytearray()
    deadline = time.monotonic() + 25
    with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
        with client.stream(method, target, headers=outgoing,
                           extensions={"sni_hostname": original.raw_host.decode("ascii")}) as response:
            for chunk in response.iter_bytes(chunk_size=32768):
                if time.monotonic() > deadline:
                    raise ValueError("HTTP 请求超时。")
                data.extend(chunk[:BODY_LIMIT + 1 - len(data)])
                if len(data) > BODY_LIMIT:
                    break
            body = data[:BODY_LIMIT].decode(response.encoding or "utf-8", errors="replace")
            if token:
                body = body.replace(token, "[已隐藏]")
            headers = {name: (value.replace(token, "[已隐藏]") if token else value)[:4000]
                       for name, value in response.headers.items()
                       if name in RESPONSE_HEADERS or name.startswith("x-ratelimit-")}
            return redact_secrets(body), {
                "ok": response.is_success, "status_code": response.status_code,
                "headers": headers, "body_truncated": len(data) > BODY_LIMIT,
            }


@tool
@tool_errors
def http_request(
    runtime: ToolRuntime, url: str | None = None, method: Literal["GET", "HEAD"] = "GET",
    headers: dict[str, str] | None = None, response_id: str | None = None,
    offset: int = 0, max_chars: int = 8000,
) -> dict:
    """从本机访问公开 HTTP API，返回状态、关键响应头和未提取正文的 body。

    用 url 发起 GET/HEAD，可传自定义请求头。不自动跳转。用 response_id 和 next_offset
    续读同一响应快照，避免重复请求。API 分页按响应 Link 发起新请求。
    """
    owner = thread_key(runtime)
    check_limit(max_chars, "max_chars", 16000)
    if (url is None) == (response_id is None) or offset < 0 or (url and offset):
        raise ValueError("请提供 URL，或用 response_id 和 next_offset 续读。")
    if response_id is None:
        try:
            body, metadata = download(url, method, headers)
        except httpx.HTTPError:
            raise ValueError("无法从本机完成 HTTP 请求。") from None
        if len(body) > max_chars:
            response_id = uuid4().hex
            with _lock:
                now = time.monotonic()
                for key in [key for key, (_, expires, _, _) in _responses.items() if expires <= now]:
                    del _responses[key]
                if len(_responses) >= 24:
                    del _responses[next(iter(_responses))]
                _responses[response_id] = (owner, now + 600, body, metadata)
    else:
        with _lock:
            saved = _responses.get(response_id)
        if saved is None or saved[0] != owner or saved[1] <= time.monotonic():
            raise ValueError("当前会话找不到该 HTTP 响应快照。")
        _, _, body, metadata = saved
    if offset > len(body):
        raise ValueError("续读游标超出响应范围。")
    end = offset + max_chars
    return {**metadata, "body": body[offset:end], "response_id": response_id,
            "next_offset": end if end < len(body) else None}
