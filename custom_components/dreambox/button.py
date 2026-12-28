"""Power buttons for the Dreambox integration."""

from __future__ import annotations

from dataclasses import dataclass

from dreamboxapi.exceptions import DreamboxError
from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import POWER_DEEP_STANDBY, POWER_REBOOT, POWER_RESTART_GUI
from .coordinator import DreamboxConfigEntry, DreamboxCoordinator

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class DreamboxButtonEntityDescription(ButtonEntityDescription):
    """Describes a Dreambox power button."""

    power_state: int


BUTTON_TYPES: tuple[DreamboxButtonEntityDescription, ...] = (
    DreamboxButtonEntityDescription(
        key="deep_standby",
        translation_key="deep_standby",
        power_state=POWER_DEEP_STANDBY,
    ),
    DreamboxButtonEntityDescription(
        key="reboot",
        translation_key="reboot",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        power_state=POWER_REBOOT,
    ),
    DreamboxButtonEntityDescription(
        key="restart_gui",
        translation_key="restart_gui",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        power_state=POWER_RESTART_GUI,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: DreamboxConfigEntry,
    async_add_entities,
) -> None:
    """Set up the Dreambox power buttons."""
    coordinator = config_entry.runtime_data
    async_add_entities(
        DreamboxPowerButton(coordinator, description) for description in BUTTON_TYPES
    )


class DreamboxPowerButton(CoordinatorEntity[DreamboxCoordinator], ButtonEntity):
    """Send a power state to the Dreambox web interface."""

    entity_description: DreamboxButtonEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: DreamboxCoordinator,
        description: DreamboxButtonEntityDescription,
    ) -> None:
        """Initialize the power button."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_{description.key}"

    async def async_press(self) -> None:
        """Send the configured power state to the Dreambox."""
        try:
            await self.hass.async_add_executor_job(
                self.coordinator.api.set_powerstate,
                self.entity_description.power_state,
            )
        except DreamboxError as err:
            raise HomeAssistantError(
                f"Failed to change the power state of the Dreambox: {err}"
            ) from err
        await self.coordinator.async_request_refresh()
