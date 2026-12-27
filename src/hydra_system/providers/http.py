"""Bounded synchronous HTTP transport for model providers."""

from __future__ import annotations

import time
from typing import Any

import httpx


class ProviderHttpError(RuntimeError):
    """A provider request failed without exposing secrets or response bodies."""


class HttpTransport:
    """Small, synchronous transport with limits and safe retry behavior."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 30.0,
        max_response_bytes: int = 4 * 1024 * 1024,
        client: httpx.Client | None = None,
    ) -> None:
        self.max_response_bytes = max_response_bytes
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 10.0)),
            follow_redirects=False,
        )

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        retries: int = 1,
    ) -> dict[str, Any]:
        last_error = "request failed"
        for attempt in range(retries + 1):
            try:
                response = self._client.request(method, url, headers=headers, json=json)
                if response.headers.get("content-length") is not None and int(
                    response.headers["content-length"]
                ) > self.max_response_bytes:
                    raise ProviderHttpError("Provider response exceeded the size limit")
                if response.status_code in {408, 429} or response.status_code >= 500:
                    last_error = f"provider returned HTTP {response.status_code}"
                    if attempt < retries:
                        time.sleep(0.2 * (attempt + 1))
                        continue
                if response.is_error:
                    raise ProviderHttpError(f"Provider returned HTTP {response.status_code}")
                if len(response.content) > self.max_response_bytes:
                    raise ProviderHttpError("Provider response exceeded the size limit")
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ProviderHttpError("Provider returned an invalid JSON object")
                return payload
            except (httpx.HTTPError, ValueError) as error:
                last_error = "provider request failed"
                if attempt >= retries:
                    raise ProviderHttpError(last_error) from error
        raise ProviderHttpError(last_error)
