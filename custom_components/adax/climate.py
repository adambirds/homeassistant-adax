"""Support for Adax wifi-enabled home heaters."""

from typing import Any, cast, override

from adax_local import Adax as AdaxLocal
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import (
    ATTR_TEMPERATURE,
    CONF_UNIQUE_ID,
    PRECISION_WHOLE,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONNECTION_TYPE, DEFAULT_TARGET, DOMAIN, LOCAL
from .coordinator import AdaxCloudCoordinator, AdaxConfigEntry, AdaxLocalCoordinator

# Home Assistant 2026.12 renamed the climate temperature attributes to
# native_*. On older versions, read the old names from the new ones.
NATIVE_TEMPERATURES = hasattr(ClimateEntity, "native_temperature_unit")


class AdaxClimate(ClimateEntity):
    """Climate entity that works with and without native_* temperatures."""

    _attr_native_current_temperature: float | None = None
    _attr_native_target_temperature: float | None = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS

    if not NATIVE_TEMPERATURES:
        _attr_temperature_unit = UnitOfTemperature.CELSIUS

        @property
        def current_temperature(self) -> float | None:
            """The room temperature (before 2026.12)."""
            return self._attr_native_current_temperature

        @property
        def target_temperature(self) -> float | None:
            """The target temperature (before 2026.12)."""
            return self._attr_native_target_temperature


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AdaxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Adax thermostat with config flow."""
    if entry.data.get(CONNECTION_TYPE) == LOCAL:
        local_coordinator = cast(AdaxLocalCoordinator, entry.runtime_data)
        async_add_entities(
            [LocalAdaxDevice(local_coordinator, entry.data[CONF_UNIQUE_ID])],
        )
    else:
        cloud_coordinator = cast(AdaxCloudCoordinator, entry.runtime_data)
        async_add_entities(
            AdaxDevice(cloud_coordinator, device_id)
            for device_id in cloud_coordinator.data
        )


class AdaxDevice(CoordinatorEntity[AdaxCloudCoordinator], AdaxClimate, RestoreEntity):
    """A room's heaters, controlled through the Adax cloud.

    Differences from the built-in integration:
    - changes show straight away and reach Adax within about a second;
    - changing the temperature doesn't switch a heater that's off on;
    - turning a heater on goes back to its last target, not 5 °C.
    """

    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_max_temp = 35
    _attr_min_temp = 5
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_target_temperature_step = PRECISION_WHOLE

    def __init__(self, coordinator: AdaxCloudCoordinator, device_id: Any) -> None:
        """Initialize the heater."""
        super().__init__(coordinator)
        self._device_id = device_id
        # The target to go back to when turned on; Adax reports 0 while off.
        self._last_target: float = DEFAULT_TARGET

        self._attr_name = self.room["name"]
        self._attr_unique_id = f"{self.room['homeId']}_{self._device_id}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            # Kept as the built-in integration names it, so nothing gets renamed.
            name=cast(str | None, self.name),
            manufacturer="Adax",
        )
        self._apply_data(self.room)

    @property
    @override
    def available(self) -> bool:
        """Whether the entity is available or not."""
        return super().available and self._device_id in self.coordinator.data

    @property
    def room(self) -> dict[str, Any]:
        """Gets the data for this particular device."""
        return self.coordinator.data[self._device_id]

    @override
    async def async_added_to_hass(self) -> None:
        """Remember the last target from before a restart."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            target = last.attributes.get("last_target")
            if (
                isinstance(target, (int, float))
                and self.min_temp <= target <= self.max_temp
            ):
                self._last_target = float(target)
        self._apply_data(self.room)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """The target the heater goes back to when turned on."""
        return {"last_target": self._last_target}

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Turn the heater on (at its last target) or off."""
        if hvac_mode == HVACMode.HEAT:
            await self.coordinator.async_set_room(
                self._device_id, self._last_target, True
            )
        elif hvac_mode == HVACMode.OFF:
            await self.coordinator.async_set_room(
                self._device_id, self._last_target, False
            )

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set a new target, and the mode if one was given."""
        mode = kwargs.get(ATTR_HVAC_MODE)
        heating = (
            self.hvac_mode == HVACMode.HEAT if mode is None else mode == HVACMode.HEAT
        )
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is None:
            if mode is not None:
                await self.async_set_hvac_mode(mode)
            return
        temperature = max(self.min_temp, min(self.max_temp, float(temperature)))
        self._last_target = temperature
        await self.coordinator.async_set_room(self._device_id, temperature, heating)

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if self._device_id in self.coordinator.data:
            self._apply_data(self.room)
        super()._handle_coordinator_update()

    def _apply_data(self, room: dict[str, Any]) -> None:
        """Update the appropriate attributes based on received data."""
        self._attr_native_current_temperature = room.get("temperature")
        target = room.get("targetTemperature")
        if (
            isinstance(target, (int, float))
            and self._attr_min_temp <= target <= self._attr_max_temp
        ) and room.get("heatingEnabled"):
            self._last_target = float(target)
        if room.get("heatingEnabled"):
            self._attr_hvac_mode = HVACMode.HEAT
            self._attr_icon = "mdi:radiator"
            self._attr_native_target_temperature = target
        else:
            self._attr_hvac_mode = HVACMode.OFF
            self._attr_icon = "mdi:radiator-off"
            # Show what it'll heat to when turned on, rather than Adax's 0.
            self._attr_native_target_temperature = self._last_target


class LocalAdaxDevice(CoordinatorEntity[AdaxLocalCoordinator], AdaxClimate):
    """Representation of a heater."""

    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_hvac_mode = HVACMode.OFF
    _attr_icon = "mdi:radiator-off"
    _attr_max_temp = 35
    _attr_min_temp = 5
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _attr_target_temperature_step = PRECISION_WHOLE

    def __init__(self, coordinator: AdaxLocalCoordinator, unique_id: str) -> None:
        """Initialize the heater."""
        super().__init__(coordinator)
        self._adax_data_handler: AdaxLocal = coordinator.adax_data_handler
        self._attr_unique_id = unique_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id)},
            manufacturer="Adax",
        )

    @override
    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set hvac mode."""
        if hvac_mode == HVACMode.HEAT:
            temperature = self._attr_native_target_temperature or self._attr_min_temp
            await self._adax_data_handler.set_target_temperature(temperature)
            self._attr_native_target_temperature = temperature
            self._attr_icon = "mdi:radiator"
        elif hvac_mode == HVACMode.OFF:
            await self._adax_data_handler.set_target_temperature(0)
            self._attr_icon = "mdi:radiator-off"
        else:
            # Ignore unsupported HVAC modes to avoid desynchronizing entity state
            # from the physical device.
            return

        self._attr_hvac_mode = hvac_mode
        self.async_write_ha_state()

    @override
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature."""
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        if self._attr_hvac_mode == HVACMode.HEAT:
            await self._adax_data_handler.set_target_temperature(temperature)

        self._attr_native_target_temperature = temperature
        self.async_write_ha_state()

    def _update_hvac_attributes(self) -> None:
        """Update hvac mode and temperatures from coordinator data.

        The coordinator reports a target temperature of 0 when the heater is
        turned off. In that case, only the hvac mode and icon are updated and
        the previous non-zero target temperature is preserved. When the
        reported target temperature is non-zero, the stored target temperature
        is updated to match the coordinator value.
        """
        if data := self.coordinator.data:
            self._attr_native_current_temperature = data["current_temperature"]
            if (target_temp := data["target_temperature"]) == 0:
                self._attr_hvac_mode = HVACMode.OFF
                self._attr_icon = "mdi:radiator-off"
                if self._attr_native_target_temperature is None:
                    self._attr_native_target_temperature = self._attr_min_temp
            else:
                self._attr_hvac_mode = HVACMode.HEAT
                self._attr_icon = "mdi:radiator"
                self._attr_native_target_temperature = target_temp

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._update_hvac_attributes()
        super()._handle_coordinator_update()

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()
        self._update_hvac_attributes()
