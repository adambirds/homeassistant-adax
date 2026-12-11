"""The Adax cloud client."""

import json
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.adax.api import (
    API_URL,
    ROUTING_COOKIE,
    AdaxAuthError,
    AdaxCloud,
    AdaxRateLimited,
    control_payload,
    parse_rooms,
)

CONTENT: dict[str, Any] = {
    "rooms": [
        {
            "energyWh": 6,
            "id": 7,
            "homeId": 1,
            "name": "Bedroom",
            "heatingEnabled": True,
            "targetTemperature": 2100,
            "temperature": 1987,
        },
        {
            "id": 8,
            "homeId": 1,
            "name": "Living Room",
            "heatingEnabled": False,
            "targetTemperature": 0,
            "temperature": 2300,
        },
    ],
    "devices": [
        {"id": 1, "roomId": 7, "energyWh": 1000},
        {"id": 2, "roomId": 7, "energyWh": 234},
        {"id": 3, "roomId": 8, "energyWh": 5},
    ],
}


def test_parse_rooms() -> None:
    rooms = parse_rooms(CONTENT)
    assert rooms[0]["targetTemperature"] == 21.0
    assert rooms[0]["temperature"] == 19.87
    assert rooms[0]["energyWh"] == 1240
    assert rooms[1]["energyWh"] == 5


def test_control_payload() -> None:
    assert control_payload(
        [{"id": 7, "heatingEnabled": True, "targetTemperature": 21.5}]
    ) == {"rooms": [{"id": 7, "heatingEnabled": True, "targetTemperature": "2150"}]}


async def test_logs_in_once_and_reads(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{API_URL}/auth/token", json={"access_token": "t"})
    aioclient_mock.get(f"{API_URL}/rest/v1/content/?withEnergy=1", json=CONTENT)
    client = AdaxCloud(async_get_clientsession(hass), 1, "pw")
    await client.rooms()
    await client.rooms()
    tokens = [
        call
        for call in aioclient_mock.mock_calls
        if call[1].path.endswith("/auth/token")
    ]
    assert len(tokens) == 1


async def test_bad_login(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{API_URL}/auth/token", status=401)
    client = AdaxCloud(async_get_clientsession(hass), 1, "pw")
    with pytest.raises(AdaxAuthError):
        await client.rooms()


async def test_rate_limited(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{API_URL}/auth/token", json={"access_token": "t"})
    aioclient_mock.post(
        f"{API_URL}/rest/v1/control/", status=429, headers={"Retry-After": "12"}
    )
    client = AdaxCloud(async_get_clientsession(hass), 1, "pw")
    with pytest.raises(AdaxRateLimited) as err:
        await client.set_rooms(
            [{"id": 7, "heatingEnabled": True, "targetTemperature": 20}]
        )
    assert err.value.retry_after == 12


async def test_pins_requests_to_the_current_slot(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.post(f"{API_URL}/auth/token", json={"access_token": "t"})
    aioclient_mock.get(f"{API_URL}/rest/v1/content/?withEnergy=1", json=CONTENT)
    client = AdaxCloud(async_get_clientsession(hass), 1, "pw")
    await client.rooms()
    assert all(
        call[3]["Cookie"] == ROUTING_COOKIE for call in aioclient_mock.mock_calls
    )


async def test_drops_the_pin_if_the_slot_is_gone(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    replies = iter([404, 200])

    async def content(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        status = next(replies)
        return AiohttpClientMockResponse(
            method, url, status=status, json=CONTENT if status == 200 else None
        )

    aioclient_mock.post(f"{API_URL}/auth/token", json={"access_token": "t"})
    aioclient_mock.get(f"{API_URL}/rest/v1/content/?withEnergy=1", side_effect=content)
    client = AdaxCloud(async_get_clientsession(hass), 1, "pw")
    assert len(await client.rooms()) == 2
    assert "Cookie" not in aioclient_mock.mock_calls[-1][3]


async def test_logs_in_again_when_adax_answers_null(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Adax answers an expired token with 200 and a null body."""
    replies = iter(["null", json.dumps(CONTENT)])

    async def content(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(method, url, text=next(replies))

    aioclient_mock.post(f"{API_URL}/auth/token", json={"access_token": "t"})
    aioclient_mock.get(f"{API_URL}/rest/v1/content/?withEnergy=1", side_effect=content)
    client = AdaxCloud(async_get_clientsession(hass), 1, "pw")
    assert len(await client.rooms()) == 2
    tokens = [c for c in aioclient_mock.mock_calls if c[1].path.endswith("/auth/token")]
    assert len(tokens) == 2
