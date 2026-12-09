"""Heater entities on the cloud connection."""

import asyncio
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import patch

from homeassistant.components.climate import HVACMode
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adax.api import AdaxError
from custom_components.adax.const import ACCOUNT_ID, CLOUD, CONNECTION_TYPE, DOMAIN

ROOMS: list[dict[str, Any]] = [
    {
        "id": 7,
        "homeId": 1,
        "name": "Bedroom",
        "heatingEnabled": True,
        "targetTemperature": 21.0,
        "temperature": 19.5,
        "energyWh": 10,
    },
    {
        "id": 8,
        "homeId": 1,
        "name": "Living Room",
        "heatingEnabled": False,
        "targetTemperature": 0.0,
        "temperature": 23.0,
        "energyWh": 0,
    },
]
BEDROOM = "climate.bedroom"
LIVING = "climate.living_room"


class FakeCloud:
    """Stands in for AdaxCloud; Adax applies changes only when told to."""

    def __init__(self, *_: Any) -> None:
        self.rooms_data = [dict(room) for room in ROOMS]
        self.sent: list[list[dict[str, Any]]] = []
        self.fail = False
        self.lag = False

    async def rooms(self) -> list[dict[str, Any]]:
        return [dict(room) for room in self.rooms_data]

    async def set_rooms(self, changes: list[dict[str, Any]]) -> None:
        if self.fail:
            raise AdaxError("nope")
        self.sent.append(changes)
        if not self.lag:
            for change in changes:
                for room in self.rooms_data:
                    if room["id"] == change["id"]:
                        room["heatingEnabled"] = change["heatingEnabled"]
                        room["targetTemperature"] = (
                            change["targetTemperature"]
                            if change["heatingEnabled"]
                            else 0.0
                        )


@pytest.fixture
async def cloud(hass: HomeAssistant) -> AsyncGenerator[FakeCloud]:
    fake = FakeCloud()
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id="1",
        data={ACCOUNT_ID: 1, "password": "pw", CONNECTION_TYPE: CLOUD},
    )
    entry.add_to_hass(hass)
    with (
        patch("custom_components.adax.coordinator.AdaxCloud", return_value=fake),
        patch("custom_components.adax.coordinator.WRITE_DELAY", 0.01),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield fake


def state(hass: HomeAssistant, entity_id: str) -> State:
    found = hass.states.get(entity_id)
    assert found is not None
    return found


async def call(hass: HomeAssistant, service: str, entity_id: str, **data: Any) -> None:
    await hass.services.async_call(
        "climate", service, {"entity_id": entity_id, **data}, blocking=True
    )


async def test_set_up(hass: HomeAssistant, cloud: FakeCloud) -> None:
    bedroom = hass.states.get(BEDROOM)
    assert bedroom is not None
    assert bedroom.state == HVACMode.HEAT
    assert bedroom.attributes["temperature"] == 21
    living = hass.states.get(LIVING)
    assert living is not None
    assert living.state == HVACMode.OFF
    # Shows what it'll heat to when turned on, not Adax's 0.
    assert living.attributes["temperature"] == 20
    assert hass.states.get("sensor.bedroom_energy") is not None


async def test_quick_taps_become_one_request(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    await asyncio.gather(
        call(hass, "set_temperature", BEDROOM, temperature=22),
        call(hass, "set_temperature", BEDROOM, temperature=23),
    )
    assert cloud.sent == [
        [{"id": 7, "targetTemperature": 23.0, "heatingEnabled": True}]
    ]
    assert state(hass, BEDROOM).attributes["temperature"] == 23


async def test_change_survives_a_stale_poll(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    cloud.lag = True
    await call(hass, "set_temperature", BEDROOM, temperature=24)
    await hass.config_entries.async_entries(DOMAIN)[0].runtime_data.async_refresh()
    assert state(hass, BEDROOM).attributes["temperature"] == 24


async def test_temperature_does_not_turn_on(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    await call(hass, "set_temperature", LIVING, temperature=18)
    assert cloud.sent[-1] == [
        {"id": 8, "targetTemperature": 18.0, "heatingEnabled": False}
    ]
    assert state(hass, LIVING).state == HVACMode.OFF
    await call(hass, "set_hvac_mode", LIVING, hvac_mode="heat")
    assert cloud.sent[-1] == [
        {"id": 8, "targetTemperature": 18.0, "heatingEnabled": True}
    ]
    assert state(hass, LIVING).attributes["temperature"] == 18


async def test_turn_off_and_back_on_keeps_target(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    await call(hass, "turn_off", BEDROOM)
    assert state(hass, BEDROOM).state == HVACMode.OFF
    await hass.config_entries.async_entries(DOMAIN)[0].runtime_data.async_refresh()
    await call(hass, "turn_on", BEDROOM)
    assert cloud.sent[-1] == [
        {"id": 7, "targetTemperature": 21.0, "heatingEnabled": True}
    ]


async def test_failed_change_reverts(hass: HomeAssistant, cloud: FakeCloud) -> None:
    cloud.fail = True
    with pytest.raises(HomeAssistantError):
        await call(hass, "set_temperature", BEDROOM, temperature=30)
    await hass.async_block_till_done()
    await hass.config_entries.async_entries(DOMAIN)[0].runtime_data.async_refresh()
    assert state(hass, BEDROOM).attributes["temperature"] == 21
