"""Client for the Adax cloud API (https://api-1.adax.no/client-api).

Replaces the `adax` library's cloud client for reads and writes. That library
allows itself one request every 30 seconds, so a button press could wait half
a minute behind the regular poll. Adax's API doesn't need that: this client
sends requests when they're needed and only backs off if Adax says so.

Adax's API runs on two Azure App Service slots and, left alone, Azure sends
each request to either one. The `adax-api-staging` slot lags behind (seen
20 s+ behind, half a degree out), so a poll could undo a change that was just
made. Every request is pinned to the current slot with Azure's routing cookie,
and the pin is dropped if that slot ever goes away.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

API_URL = "https://api-1.adax.no/client-api"
TIMEOUT = aiohttp.ClientTimeout(total=15)
ROUTING_COOKIE = "x-ms-routing-name=slot-1"


class AdaxError(Exception):
    """The Adax cloud couldn't be reached or refused a request."""


class AdaxAuthError(AdaxError):
    """The account ID or API password was rejected."""


class AdaxRateLimited(AdaxError):
    """Adax asked us to slow down."""

    def __init__(self, retry_after: float) -> None:
        """Remember how long Adax asked us to wait."""
        super().__init__(f"Rate limited by Adax; retry in {retry_after:.0f}s")
        self.retry_after = retry_after


class AdaxCloud:
    """Reads rooms and sets their target temperatures."""

    def __init__(
        self, session: aiohttp.ClientSession, account_id: str | int, password: str
    ) -> None:
        """Store the credentials; the token is fetched on first use."""
        self._session = session
        self._account_id = str(account_id)
        self._password = password
        self._token: str | None = None
        self._token_lock = asyncio.Lock()
        self._pinned = True

    def _headers(self, extra: dict[str, str]) -> dict[str, str]:
        headers = {"Accept": "application/json", **extra}
        if self._pinned:
            headers["Cookie"] = ROUTING_COOKIE
        return headers

    def _unpin(self, status: int) -> bool:
        """Stop pinning if the pinned slot is gone. True if it was pinned."""
        if not self._pinned:
            return False
        _LOGGER.warning(
            "Adax's pinned server slot returned HTTP %s; using Adax's default routing",
            status,
        )
        self._pinned = False
        return True

    async def _get_token(self) -> str:
        async with self._token_lock:
            if self._token:
                return self._token
            while True:
                try:
                    async with self._session.post(
                        f"{API_URL}/auth/token",
                        data={
                            "grant_type": "password",
                            "username": self._account_id,
                            "password": self._password,
                        },
                        headers=self._headers({}),
                        timeout=TIMEOUT,
                    ) as response:
                        if response.status == 404 and self._unpin(404):
                            continue
                        if response.status in (400, 401, 403):
                            raise AdaxAuthError(
                                "Adax rejected the account ID or API password"
                            )
                        if response.status != 200:
                            raise AdaxError(
                                f"Adax login failed: HTTP {response.status}"
                            )
                        body = await response.json(content_type=None)
                        break
                except (aiohttp.ClientError, TimeoutError) as err:
                    raise AdaxError(f"Couldn't reach Adax: {err}") from err
            token = body.get("access_token") if isinstance(body, dict) else None
            if not isinstance(token, str) or not token:
                raise AdaxError("Adax login returned no token")
            self._token = token
            return token

    async def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any:
        """Send a request, logging in again once if the token has expired."""
        attempt = 0
        while attempt < 2:
            attempt += 1
            token = await self._get_token()
            try:
                async with self._session.request(
                    method,
                    f"{API_URL}{path}",
                    json=payload,
                    headers=self._headers({"Authorization": f"Bearer {token}"}),
                    timeout=TIMEOUT,
                ) as response:
                    if response.status == 404 and self._unpin(404):
                        attempt -= 1
                        continue
                    if response.status == 401 and attempt == 1:
                        self._token = None
                        continue
                    if response.status == 429:
                        retry = response.headers.get("Retry-After", "")
                        raise AdaxRateLimited(float(retry) if retry.isdigit() else 30.0)
                    if response.status != 200:
                        raise AdaxError(
                            f"Adax returned HTTP {response.status} for {path}"
                        )
                    body = await response.json(content_type=None)
                    # An expired token gets "200 null" from Adax, not a 401.
                    if body is None and attempt == 1:
                        self._token = None
                        continue
                    return body
            except (aiohttp.ClientError, TimeoutError) as err:
                raise AdaxError(f"Couldn't reach Adax: {err}") from err
        raise AdaxAuthError("Adax rejected the login token")

    async def rooms(self) -> list[dict[str, Any]]:
        """Rooms with temperatures in °C and each room's total energy in Wh."""
        body = await self._request("GET", "/rest/v1/content/?withEnergy=1")
        if not isinstance(body, dict):
            raise AdaxError("Unexpected reply from Adax")
        return parse_rooms(body)

    async def set_rooms(self, changes: list[dict[str, Any]]) -> None:
        """Set heating on/off and target temperature (°C) for one or more rooms."""
        await self._request("POST", "/rest/v1/control/", control_payload(changes))


def parse_rooms(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert Adax's hundredths of a degree and add up each room's energy."""
    devices = body.get("devices") or []
    rooms = []
    for raw in body.get("rooms") or []:
        room = dict(raw)
        room["targetTemperature"] = (raw.get("targetTemperature") or 0) / 100.0
        room["temperature"] = (raw.get("temperature") or 0) / 100.0
        # As the built-in integration does: the room's own figure plus its heaters'.
        room["energyWh"] = int(
            (raw.get("energyWh") or 0)
            + sum(
                device.get("energyWh", 0)
                for device in devices
                if device.get("roomId") == raw.get("id")
            )
        )
        rooms.append(room)
    return rooms


def control_payload(changes: list[dict[str, Any]]) -> dict[str, Any]:
    """The body Adax expects for /rest/v1/control/."""
    return {
        "rooms": [
            {
                "id": change["id"],
                "heatingEnabled": change["heatingEnabled"],
                "targetTemperature": str(round(change["targetTemperature"] * 100)),
            }
            for change in changes
        ]
    }
