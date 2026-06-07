"""Local API network boundary helpers.

Chronicle X's HTTP API is designed for local desktop clients. These helpers keep
bind-host, Host-header, and CORS-origin rules in one audited place so packaged
launchers, tests, and the FastAPI app do not drift apart.
"""

from __future__ import annotations

from collections.abc import Iterable
from ipaddress import ip_address
from urllib.parse import ParseResult, urlparse

from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

DEFAULT_API_BIND_HOST = "127.0.0.1"
DEFAULT_API_ALLOWED_HOSTS = (
    "127.0.0.1",
    "localhost",
    "::1",
    "testserver",
)
DEFAULT_API_ALLOWED_ORIGINS = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://[::1]:5173",
    "http://127.0.0.1:8000",
    "http://localhost:8000",
    "http://[::1]:8000",
)


class LocalHostHeaderMiddleware:
    """Reject non-local Host headers before requests reach API routes."""

    def __init__(self, app: ASGIApp, *, allowed_hosts: Iterable[str]) -> None:
        self.app = app
        self.allowed_hosts = frozenset(normalize_allowed_hosts(allowed_hosts))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        if _host_header_is_allowed(Headers(scope=scope).get("host", ""), self.allowed_hosts):
            await self.app(scope, receive, send)
            return

        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return

        response = PlainTextResponse("Invalid host header", status_code=400)
        await response(scope, receive, send)


def configure_local_api_security(
    api: FastAPI,
    *,
    allowed_hosts: Iterable[str],
    allowed_origins: Iterable[str],
) -> None:
    """Install Host-header and CORS restrictions for the local API."""

    normalized_hosts = normalize_allowed_hosts(allowed_hosts)
    normalized_origins = normalize_allowed_origins(allowed_origins)
    api.add_middleware(
        CORSMiddleware,
        allow_origins=list(normalized_origins),
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        allow_credentials=False,
    )
    api.add_middleware(LocalHostHeaderMiddleware, allowed_hosts=normalized_hosts)


def normalize_api_bind_host(host: str) -> str:
    """Return a validated loopback bind host."""

    return _normalize_loopback_host(
        host,
        setting_name="CHRONICLEX_API_BIND_HOST",
        allow_bracketed_ipv6=True,
    )


def normalize_allowed_hosts(hosts: Iterable[str]) -> tuple[str, ...]:
    """Return validated Host-header values for the local API."""

    normalized: list[str] = []
    for host in hosts:
        raw_value = host.strip()
        if not raw_value:
            continue
        if raw_value == "*":
            raise ValueError("CHRONICLEX_API_ALLOWED_HOSTS must not contain '*'")
        value = _host_without_port(raw_value)
        if value.lower() == "testserver":
            normalized.append("testserver")
            continue
        normalized.append(
            _normalize_loopback_host(
                value,
                setting_name="CHRONICLEX_API_ALLOWED_HOSTS",
                allow_bracketed_ipv6=True,
            )
        )
    if not normalized:
        raise ValueError("CHRONICLEX_API_ALLOWED_HOSTS must not be empty")
    return tuple(dict.fromkeys(normalized))


def normalize_allowed_origins(origins: Iterable[str]) -> tuple[str, ...]:
    """Return validated CORS origins for local browser clients."""

    normalized: list[str] = []
    for origin in origins:
        value = origin.strip().rstrip("/")
        if not value:
            continue
        if value == "*":
            raise ValueError("CHRONICLEX_API_ALLOWED_ORIGINS must not contain '*'")
        parsed = urlparse(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError(
                "CHRONICLEX_API_ALLOWED_ORIGINS entries must be explicit http(s) origins"
            )
        if parsed.path or parsed.params or parsed.query or parsed.fragment:
            raise ValueError(
                "CHRONICLEX_API_ALLOWED_ORIGINS entries must not include paths, "
                "queries, or fragments"
            )
        try:
            _port = parsed.port
        except ValueError as exc:
            raise ValueError(
                "CHRONICLEX_API_ALLOWED_ORIGINS entries must include a valid port"
            ) from exc
        _normalize_loopback_host(
            parsed.hostname or "",
            setting_name="CHRONICLEX_API_ALLOWED_ORIGINS",
            allow_bracketed_ipv6=False,
        )
        normalized.append(_origin_without_trailing_slash(parsed))
    if not normalized:
        raise ValueError("CHRONICLEX_API_ALLOWED_ORIGINS must not be empty")
    return tuple(dict.fromkeys(normalized))


def _origin_without_trailing_slash(parsed_origin: ParseResult) -> str:
    scheme = parsed_origin.scheme.lower()
    hostname = parsed_origin.hostname
    if hostname is None:
        raise ValueError("origin hostname is required")
    normalized_host = _normalize_loopback_host(
        hostname,
        setting_name="CHRONICLEX_API_ALLOWED_ORIGINS",
        allow_bracketed_ipv6=False,
    )
    display_host = (
        f"[{normalized_host}]" if ":" in normalized_host else normalized_host
    )
    return (
        f"{scheme}://{display_host}:{parsed_origin.port}"
        if parsed_origin.port is not None
        else f"{scheme}://{display_host}"
    )


def _host_header_is_allowed(
    host_header: str,
    allowed_hosts: frozenset[str],
) -> bool:
    host = _host_without_port(host_header.strip())
    if not host:
        return False
    if host.lower() == "testserver":
        return "testserver" in allowed_hosts
    try:
        normalized_host = _normalize_loopback_host(
            host,
            setting_name="request Host header",
            allow_bracketed_ipv6=True,
        )
    except ValueError:
        return False
    return normalized_host in allowed_hosts


def _normalize_loopback_host(
    host: str,
    *,
    setting_name: str,
    allow_bracketed_ipv6: bool,
) -> str:
    normalized = host.strip()
    if allow_bracketed_ipv6 and normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    if not normalized:
        raise ValueError(f"{setting_name} cannot be empty")

    hostname = normalized.lower()
    if hostname == "localhost":
        return "localhost"

    try:
        address = ip_address(hostname)
    except ValueError as exc:
        raise ValueError(f"{setting_name} may contain only loopback hosts") from exc
    if not address.is_loopback:
        raise ValueError(f"{setting_name} may contain only loopback hosts")
    return address.compressed


def _host_without_port(host: str) -> str:
    if host.startswith("["):
        address, separator, remainder = host[1:].partition("]")
        if not separator or (remainder and not remainder.startswith(":")):
            return host
        return address
    if host.count(":") == 1:
        value, _, _port = host.partition(":")
        return value
    return host

