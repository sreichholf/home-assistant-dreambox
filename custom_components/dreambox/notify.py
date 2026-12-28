"""On-screen messages for the Dreambox integration."""

from __future__ import annotations

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import DreamboxConfigEntry, DreamboxCoordinator

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: DreamboxConfigEntry,
    async_add_entities,
) -> None:
    """Set up the Dreambox notify entity."""
    async_add_entities([DreamboxNotifyEntity(config_entry.runtime_data)])


class DreamboxNotifyEntity(CoordinatorEntity[DreamboxCoordinator], NotifyEntity):
    """Show a message on the TV connected to the Dreambox."""

    _attr_has_entity_name = True
    _attr_supported_features = NotifyEntityFeature.TITLE
    _attr_translation_key = "message"

    def __init__(self, coordinator: DreamboxCoordinator) -> None:
        """Initialize the notify entity."""
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_message"

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Show a message on the screen.

        The Dreambox has a single text field, so a title is placed on its own
        line above the message. The coordinator defaults apply for the message
        type (info) and the display time (10 seconds).

        Args:
            message: Text to show.
            title: Optional heading shown above the text.

        Raises:
            HomeAssistantError: If the Dreambox does not accept the message.
        """
        text = f"{title}\n\n{message}" if title else message
        await self.coordinator.async_send_message(text)
