"""Bounded synchronous HTTP transport for model providers."""

from __future__ import annotations

import random
import time
from typing import Any

import httpx


class ProviderHttpError(RuntimeError):
    """A provider request failed without exposing secrets or response bodies."""

    def __init__(self, message: str, *, code: str = "provider_outage", status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _classify_http_status(status_code: int, payload: object) -> tuple[str, str]:
    """Map HTTP status and safe error hints to stable HYDRA error codes."""
    message_hint = ""
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            raw = err.get("message")
            if isinstance(raw, str):
                message_hint = raw.lower()
            err_code = err.get("code")
            if isinstance(err_code, str):
                message_hint = f"{message_hint} {err_code.lower()}"
    if status_code in {401, 403}:
        return "authentication_failure", f"Provider authentication failed (HTTP {status_code})"
    if status_code == 404 or "model_not_found" in message_hint or "model not found" in message_hint:
        return "unavailable_model", f"Configured model is unavailable (HTTP {status_code})"
    if status_code == 408:
        return "timeout", "Provider request timed out (HTTP 408)"
    if status_code == 429:
        return "rate_limited", "Provider rate limit reached (HTTP 429)"
    if status_code in {400, 413, 422} and any(
        token in message_hint
        for token in ("context length", "maximum context", "too many tokens", "context_length_exceeded")
    ):
        return "context_limit", f"Request exceeded provider context limit (HTTP {status_code})"
    if status_code >= 500:
        return "provider_outage", f"Provider outage (HTTP {status_code})"
    return "invalid_response", f"Provider returned HTTP {status_code}"


class HttpTransport:
    """Small, synchronous transport with limits and bounded exponential backoff with jitter."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 30.0,
        max_response_bytes: int = 4 * 1024 * 1024,
        client: httpx.Client | None = None,
        sleep_fn: Any | None = None,
    ) -> None:
        self.max_response_bytes = max_response_bytes
        self._sleep = sleep_fn or time.sleep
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
        last_code = "provider_outage"
        last_message = "provider request failed"
        for attempt in range(retries + 1):
            try:
                response = self._client.request(method, url, headers=headers, json=json)
                content_length = response.headers.get("content-length")
                if content_length is not None and int(content_length) > self.max_response_bytes:
                    raise ProviderHttpError(
                        "Provider response exceeded the size limit", code="invalid_response"
                    )
                if response.status_code in {408, 429} or response.status_code >= 500:
                    last_code, last_message = _classify_http_status(response.status_code, None)
                    if attempt < retries:
                        delay = (0.2 * (2**attempt)) + random.uniform(0.0, 0.1)
                        self._sleep(delay)
                        continue
                    raise ProviderHttpError(
                        last_message, code=last_code, status_code=response.status_code
                    )
                if response.is_error:
                    error_payload: object = None
                    try:
                        error_payload = response.json()
                    except ValueError:
                        error_payload = None
                    code, message = _classify_http_status(response.status_code, error_payload)
                    raise ProviderHttpError(message, code=code, status_code=response.status_code)
                if len(response.content) > self.max_response_bytes:
                    raise ProviderHttpError(
                        "Provider response exceeded the size limit", code="invalid_response"
                    )
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ProviderHttpError(
                        "Provider returned an invalid JSON object", code="invalid_response"
                    )
                return payload
            except ProviderHttpError:
                raise
            except httpx.TimeoutException as error:
                last_code = "timeout"
                last_message = "Provider request timed out"
                if attempt < retries:
                    delay = (0.2 * (2**attempt)) + random.uniform(0.0, 0.1)
                    self._sleep(delay)
                    continue
                raise ProviderHttpError(last_message, code=last_code) from error
            except ValueError as error:
                raise ProviderHttpError(
                    "Provider returned malformed JSON", code="invalid_response"
                ) from error
            except httpx.HTTPError as error:
                last_code = "provider_outage"
                last_message = "provider request failed"
                if attempt < retries:
                    delay = (0.2 * (2**attempt)) + random.uniform(0.0, 0.1)
                    self._sleep(delay)
                    continue
                raise ProviderHttpError(last_message, code=last_code) from error
        raise ProviderHttpError(last_message, code=last_code)
