"""DataUpdateCoordinators for the Adax integration."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, cast, override

from adax_local import Adax as AdaxLocal
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_IP_ADDRESS, CONF_PASSWORD, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AdaxAuthError, AdaxCloud, AdaxError
from .const import (
    ACCOUNT_ID,
    CLOUD_SCAN_INTERVAL,
    CONFIRM_WINDOW,
    SCAN_INTERVAL,
    WRITE_DELAY,
)

_LOGGER = logging.getLogger(__name__)

type AdaxConfigEntry = ConfigEntry[AdaxCloudCoordinator | AdaxLocalCoordinator]
# Keyed by Adax's room id as Adax returns it, as the built-in integration does,
# so device identifiers stay the same.
type Rooms = dict[Any, dict[str, Any]]


class AdaxCloudCoordinator(DataUpdateCoordinator[Rooms]):
    """Polls the Adax cloud and sends changes with little delay.

    Changes show in Home Assistant straight away. Taps that arrive close
    together are gathered into one request. For a short while after a change,
    a poll that still shows the old value is ignored for that room, because
    Adax can take a moment to report a change it has accepted.
    """

    def __init__(self, hass: HomeAssistant, entry: AdaxConfigEntry) -> None:
        """Set up the cloud client."""
        super().__init__(
            hass,
            config_entry=entry,
            logger=_LOGGER,
            name="AdaxCloud",
            update_interval=CLOUD_SCAN_INTERVAL,
        )
        self.client = AdaxCloud(
            async_get_clientsession(hass),
            entry.data[ACCOUNT_ID],
            entry.data[CONF_PASSWORD],
        )
        self._pending: dict[Any, dict[str, Any]] = {}
        self._flush: asyncio.Task[None] | None = None
        # Room id → (change sent, monotonic time it was accepted).
        self._sent: dict[Any, tuple[dict[str, Any], float]] = {}

    @override
    async def _async_update_data(self) -> Rooms:
        try:
            rooms = await self.client.rooms()
        except AdaxAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except AdaxError as err:
            raise UpdateFailed(str(err)) from err
        if not rooms:
            raise UpdateFailed("Adax returned no rooms")
        return self._keep_recent_changes({room["id"]: room for room in rooms})

    def _keep_recent_changes(self, rooms: Rooms) -> Rooms:
        """Show changes Adax accepted but doesn't report yet, for a short while."""
        now = time.monotonic()
        for room_id, (change, sent_at) in list(self._sent.items()):
            room = rooms.get(room_id)
            if room is None or now - sent_at > CONFIRM_WINDOW or matches(room, change):
                del self._sent[room_id]
                continue
            rooms[room_id] = apply(room, change)
        for room_id, change in self._pending.items():
            if room_id in rooms:
                rooms[room_id] = apply(rooms[room_id], change)
        return rooms

    async def async_set_room(self, room_id: Any, target: float, heating: bool) -> None:
        """Change a room. Returns once Adax has accepted it (or raises)."""
        change = {"id": room_id, "targetTemperature": target, "heatingEnabled": heating}
        self._pending[room_id] = change
        self.async_set_updated_data(
            {**self.data, room_id: apply(self.data[room_id], change)}
        )
        if self._flush is None:
            self._flush = self.hass.async_create_background_task(
                self._send_soon(), "adax_send_changes"
            )
        await asyncio.shield(self._flush)

    async def _send_soon(self) -> None:
        await asyncio.sleep(WRITE_DELAY)
        batch, self._pending = self._pending, {}
        self._flush = None
        try:
            await self.client.set_rooms(list(batch.values()))
        except AdaxError as err:
            # Put back what Adax really has.
            await self.async_request_refresh()
            raise HomeAssistantError(f"Adax didn't accept the change: {err}") from err
        now = time.monotonic()
        for room_id, change in batch.items():
            self._sent[room_id] = (change, now)


def apply(room: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
    """A copy of a room with a change applied."""
    return {
        **room,
        "targetTemperature": change["targetTemperature"]
        if change["heatingEnabled"]
        else room["targetTemperature"],
        "heatingEnabled": change["heatingEnabled"],
    }


def matches(room: dict[str, Any], change: dict[str, Any]) -> bool:
    """Whether Adax now reports the change."""
    if bool(room.get("heatingEnabled")) != change["heatingEnabled"]:
        return False
    if not change["heatingEnabled"]:
        return True
    return (
        abs(
            float(room.get("targetTemperature") or 0)
            - float(change["targetTemperature"])
        )
        < 0.01
    )


class AdaxLocalCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
    """Coordinator for updating data to and from Adax (local)."""

    def __init__(self, hass: HomeAssistant, entry: AdaxConfigEntry) -> None:
        """Initialize the Adax coordinator used for Local mode."""
        super().__init__(
            hass,
            config_entry=entry,
            logger=_LOGGER,
            name="AdaxLocal",
            update_interval=SCAN_INTERVAL,
        )

        self.adax_data_handler = AdaxLocal(
            entry.data[CONF_IP_ADDRESS],
            entry.data[CONF_TOKEN],
            websession=async_get_clientsession(hass, verify_ssl=False),
        )

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from the Adax."""
        if result := await self.adax_data_handler.get_status():
            return cast(dict[str, Any], result)
        raise UpdateFailed("Got invalid status from device")
