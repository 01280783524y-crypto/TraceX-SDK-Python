from __future__ import annotations

import traceback
from typing import Any, Awaitable, Callable, Dict, MutableMapping, Optional

from tracex.client import Hub, set_current_request_context

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def _extract_headers(scope: Scope) -> Dict[str, str]:
    raw_headers = scope.get("headers") or []
    headers: Dict[str, str] = {}
    for pair in raw_headers:
        try:
            k_bytes, v_bytes = pair
            key = k_bytes.decode("latin-1").lower()
            val = v_bytes.decode("latin-1")
            headers[key] = val
        except Exception:
            continue
    return headers


def _extract_client_ip(scope: Scope, headers: Dict[str, str]) -> Optional[str]:
    xff = headers.get("x-forwarded-for")
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first
    client = scope.get("client")
    if isinstance(client, (list, tuple)) and len(client) >= 1 and client[0]:
        return str(client[0])
    return None


def _build_request_context(scope: Scope) -> Dict[str, Any]:
    headers = _extract_headers(scope)
    method = str(scope.get("method", "GET"))
    path = str(scope.get("path", "/"))
    raw_query = scope.get("query_string", b"")
    query_string = (
        raw_query.decode("latin-1")
        if isinstance(raw_query, (bytes, bytearray))
        else str(raw_query)
    )
    scheme = str(scope.get("scheme", "http"))
    host = headers.get("host", "")
    full_url = f"{scheme}://{host}{path}" if host else path
    if query_string:
        full_url = f"{full_url}?{query_string}"

    req_ctx: Dict[str, Any] = {
        "method": method,
        "path": path,
        "url": full_url,
        "query_string": query_string,
        "headers": headers,
    }
    client_ip = _extract_client_ip(scope, headers)
    if client_ip:
        req_ctx["client_ip"] = client_ip
    return req_ctx


class TraceXASGIMiddleware:
    """Zero-dependency ASGI middleware compatible with FastAPI, Starlette, Litestar, and Quart."""

    def __init__(self, app: ASGIApp, capture_http_500: bool = True) -> None:
        self.app = app
        self.capture_http_500 = capture_http_500

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        req_ctx = _build_request_context(scope)
        req_token = set_current_request_context(req_ctx)

        client = Hub.current().client
        if client is not None:
            client.add_breadcrumb(
                message=f"{req_ctx['method']} {req_ctx['path']}",
                category="http",
                action="http.request",
                target=req_ctx["path"],
                data={"method": req_ctx["method"], "url": req_ctx["url"]},
            )

        status_holder: Dict[str, Optional[int]] = {"status": None}

        async def send_wrapper(message: Message) -> None:
            if message.get("type") == "http.response.start":
                status_holder["status"] = int(message.get("status", 200))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            active_client = Hub.current().client
            if active_client is not None:
                active_client.capture_exception(
                    exc,
                    extra_context={"http_status": 500, "framework": "asgi"},
                    handled=False,
                )
            raise
        else:
            status_code = status_holder["status"]
            if self.capture_http_500 and status_code is not None and status_code >= 500:
                active_client = Hub.current().client
                if active_client is not None:
                    synthetic_exc = RuntimeError(
                        f"HTTP {status_code} response on {req_ctx['method']} {req_ctx['path']}"
                    )
                    tb_str = "".join(traceback.format_stack(limit=15))
                    active_client.capture_exception(
                        synthetic_exc,
                        extra_context={
                            "http_status": status_code,
                            "framework": "asgi",
                            "synthetic_stack": tb_str,
                        },
                        handled=False,
                    )
        finally:
            if req_token is not None:
                try:
                    from tracex.client import _CURRENT_REQUEST

                    _CURRENT_REQUEST.reset(req_token)
                except Exception:
                    pass


TraceXMiddleware = TraceXASGIMiddleware