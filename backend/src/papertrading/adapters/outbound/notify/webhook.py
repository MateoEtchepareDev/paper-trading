"""HttpxNotifier: posts the JSON payload to the person's webhook with httpx (F17).

Every failure becomes a NotifyError with a short reason, so the URL never reaches the logs or
the feed.
"""

from collections.abc import Mapping

import httpx

from papertrading.application.ports import NotifyError

TIMEOUT_S = 5.0


class HttpxNotifier:
    def __init__(self, timeout_s: float = TIMEOUT_S) -> None:
        self._timeout = timeout_s

    async def post(self, url: str, payload: Mapping[str, object]) -> None:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(url, json=dict(payload))
        except httpx.TimeoutException:
            raise NotifyError("timeout") from None
        except httpx.HTTPError as exc:
            raise NotifyError(type(exc).__name__) from None
        if response.status_code >= 400:
            raise NotifyError(f"HTTP {response.status_code}")
