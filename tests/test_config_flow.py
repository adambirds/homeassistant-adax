"""Adding the cloud connection and replacing its API password."""

from unittest.mock import AsyncMock, patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adax.api import AdaxAuthError
from custom_components.adax.const import ACCOUNT_ID, CLOUD, CONNECTION_TYPE, DOMAIN

ROOMS = AsyncMock(return_value=[{"id": 7}])


async def test_cloud_setup(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: CLOUD}
    )
    assert result["step_id"] == "cloud"
    with (
        patch("custom_components.adax.config_flow.AdaxCloud.rooms", ROOMS),
        patch("custom_components.adax.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {ACCOUNT_ID: 123, "password": "pass word"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        ACCOUNT_ID: 123,
        "password": "password",
        CONNECTION_TYPE: CLOUD,
    }


async def test_cloud_bad_password(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONNECTION_TYPE: CLOUD}
    )
    with patch(
        "custom_components.adax.config_flow.AdaxCloud.rooms",
        AsyncMock(side_effect=AdaxAuthError),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {ACCOUNT_ID: 123, "password": "x"}
        )
    assert result["errors"] == {"base": "invalid_auth"}


async def test_reauth(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id="123",
        data={ACCOUNT_ID: 123, "password": "old", CONNECTION_TYPE: CLOUD},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    with (
        patch("custom_components.adax.config_flow.AdaxCloud.rooms", ROOMS),
        patch("custom_components.adax.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"password": "new"}
        )
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "new"
