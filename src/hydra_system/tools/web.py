"""Approval-gated, bounded HTTP GET/HEAD fetching."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

import httpx

from hydra_system.tools.protocol import ToolError


class WebTool:
    def __init__(self, *, max_bytes: int = 2_000_000, timeout_seconds: float = 20.0) -> None:
        self.max_bytes = max_bytes
        self.timeout_seconds = timeout_seconds

    def fetch(self, url: str, *, method: str = "GET") -> dict[str, object]:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ToolError("web.fetch requires an absolute HTTP or HTTPS URL")
        if parsed.username or parsed.password:
            raise ToolError("URLs containing credentials are not allowed")
        self._reject_private_host(parsed.hostname)
        if method not in {"GET", "HEAD"}:
            raise ToolError("web.fetch only permits GET and HEAD")
        try:
            with httpx.Client(
                timeout=httpx.Timeout(self.timeout_seconds, connect=min(self.timeout_seconds, 10.0)),
                follow_redirects=False,
            ) as client:
                response = client.request(method, url)
        except httpx.HTTPError as error:
            raise ToolError("web.fetch request failed") from error
        if response.is_redirect:
            raise ToolError("Redirects require a separately approved request")
        body = response.content[: self.max_bytes]
        return {
            "url": url, "status": response.status_code,
            "content_type": response.headers.get("content-type", ""),
            "body": body.decode("utf-8", errors="replace"),
            "truncated": len(response.content) > self.max_bytes,
        }

    @staticmethod
    def _reject_private_host(hostname: str) -> None:
        try:
            addresses = {ipaddress.ip_address(hostname)}
        except ValueError:
            try:
                addresses = {ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(hostname, None)}
            except OSError as error:
                raise ToolError("Unable to resolve web destination") from error
        if any(address.is_private or address.is_loopback or address.is_link_local or address.is_reserved for address in addresses):
            raise ToolError("Private, loopback, link-local, and reserved web destinations are denied")
