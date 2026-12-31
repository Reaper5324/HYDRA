"""Approval-gated, bounded HTTP GET/HEAD fetching."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import urlparse

import httpx

from hydra_system.tools.protocol import ToolError

HostResolver = Callable[[str], set[ipaddress.IPv4Address | ipaddress.IPv6Address]]


def _default_resolve(hostname: str) -> set[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return {ipaddress.ip_address(hostname)}
    except ValueError:
        try:
            infos = socket.getaddrinfo(hostname, None)
        except OSError as error:
            raise ToolError("Unable to resolve web destination") from error
        addresses: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
        for item in infos:
            raw = item[4][0]
            if isinstance(raw, str):
                # Strip IPv6 zone index if present (e.g. fe80::1%eth0).
                cleaned = raw.split("%", 1)[0]
                addresses.add(ipaddress.ip_address(cleaned))
        return addresses


def _is_disallowed_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return _is_disallowed_ip(address.ipv4_mapped)
    return (
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


def validate_public_url(url: str, *, resolver: HostResolver | None = None) -> tuple[str, str]:
    """Validate scheme, absence of credentials, and public IP resolution."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ToolError("web.fetch requires an absolute HTTP or HTTPS URL")
    if parsed.username or parsed.password:
        raise ToolError("URLs containing credentials are not allowed")
    resolve = resolver or _default_resolve
    addresses = resolve(parsed.hostname)
    if not addresses:
        raise ToolError("Unable to resolve web destination")
    if any(_is_disallowed_ip(address) for address in addresses):
        raise ToolError("Private, loopback, link-local, and reserved web destinations are denied")
    return parsed.scheme, parsed.hostname


class WebTool:
    def __init__(
        self,
        *,
        max_bytes: int = 2_000_000,
        timeout_seconds: float = 20.0,
        client: httpx.Client | None = None,
        resolver: HostResolver | None = None,
    ) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes must be positive")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.max_bytes = max_bytes
        self.timeout_seconds = timeout_seconds
        self._client = client
        self._resolver = resolver

    def fetch(self, url: str, *, method: str = "GET") -> dict[str, object]:
        normalized_method = method.upper()
        if normalized_method not in {"GET", "HEAD"}:
            raise ToolError("web.fetch only permits GET and HEAD")
        _, hostname = validate_public_url(url, resolver=self._resolver)

        timeout = httpx.Timeout(
            self.timeout_seconds,
            connect=min(self.timeout_seconds, 10.0),
            read=self.timeout_seconds,
            write=min(self.timeout_seconds, 10.0),
            pool=min(self.timeout_seconds, 10.0),
        )
        owns_client = self._client is None
        client = (
            self._client
            if self._client is not None
            else httpx.Client(timeout=timeout, follow_redirects=False, verify=True)
        )
        try:
            try:
                with client.stream(normalized_method, url, timeout=timeout) as response:
                    if response.is_redirect:
                        location = response.headers.get("location", "")
                        raise ToolError(
                            "Redirects require a separately approved request"
                            + (f" (location host: {urlparse(location).hostname or 'relative'})" if location else "")
                        )
                    chunks: list[bytes] = []
                    total = 0
                    truncated = False
                    if normalized_method == "GET":
                        for chunk in response.iter_bytes():
                            remaining = self.max_bytes - total
                            if len(chunk) > remaining:
                                chunks.append(chunk[:remaining])
                                total += remaining
                                truncated = True
                                break
                            chunks.append(chunk)
                            total += len(chunk)
                    raw_body = b"".join(chunks)
                    return {
                        "untrusted": True,
                        "url": url,
                        "host": hostname,
                        "method": normalized_method,
                        "status": response.status_code,
                        "content_type": response.headers.get("content-type", ""),
                        "body": raw_body.decode("utf-8", errors="replace"),
                        "bytes_read": total,
                        "truncated": truncated,
                    }
            except httpx.TimeoutException as error:
                raise ToolError("web.fetch timed out") from error
            except httpx.HTTPError as error:
                raise ToolError(f"web.fetch request failed: {type(error).__name__}") from error
        finally:
            if owns_client:
                client.close()
