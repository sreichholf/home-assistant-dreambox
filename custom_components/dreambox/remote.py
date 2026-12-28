"""Remote control for the Dreambox integration."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

from dreamboxapi.exceptions import DreamboxError
from homeassistant.components.remote import (
    ATTR_DELAY_SECS,
    ATTR_NUM_REPEATS,
    DEFAULT_DELAY_SECS,
    DEFAULT_NUM_REPEATS,
    RemoteEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import DreamboxConfigEntry, DreamboxCoordinator

PARALLEL_UPDATES = 1

# Highest key code defined by the Linux input subsystem (KEY_MAX).
MAX_KEY_CODE = 0x2FF

# Command names mapped to Linux input key codes (input-event-codes.h), which
# Enigma2 expects at /web/remotecontrol.
KEY_CODES: dict[str, int] = {
    # Digits
    "0": 11,
    "1": 2,
    "2": 3,
    "3": 4,
    "4": 5,
    "5": 6,
    "6": 7,
    "7": 8,
    "8": 9,
    "9": 10,
    # Navigation
    "up": 103,
    "down": 108,
    "left": 105,
    "right": 106,
    "ok": 352,
    "exit": 174,
    "menu": 139,
    "info": 358,
    "epg": 365,
    "help": 138,
    # Color keys
    "red": 398,
    "green": 399,
    "yellow": 400,
    "blue": 401,
    # Volume and channel
    "volumeup": 115,
    "volumedown": 114,
    "mute": 113,
    "channelup": 402,
    "channeldown": 403,
    # Playback
    "play": 207,
    "pause": 119,
    "stop": 128,
    "record": 167,
    "rewind": 168,
    "forward": 208,
    "previous": 412,
    "next": 407,
    # Modes
    "power": 116,
    "tv": 377,
    "radio": 385,
    "text": 388,
    "subtitle": 370,
}


def _resolve_key_code(command: str) -> int:
    """Translate a command name or a numeric string into a key code.

    Names take precedence, so "0" to "9" press the digit keys instead of
    being sent as raw key codes.

    Args:
        command: A key name from KEY_CODES or a decimal key code.

    Returns:
        The key code to send to the Dreambox.

    Raises:
        HomeAssistantError: If the command is neither a known name nor a
            valid key code.
    """
    name = command.strip().lower()
    if (code := KEY_CODES.get(name)) is not None:
        return code

    if name.isascii() and name.isdecimal() and 0 < int(name) <= MAX_KEY_CODE:
        return int(name)

    names = [key for key in KEY_CODES if not key.isdecimal()]
    examples = ", ".join(["0-9", *names[:12]])
    raise HomeAssistantError(
        f"Unknown remote command: {command!r}. Valid names include {examples}, ...; "
        f"a numeric key code up to {MAX_KEY_CODE} is accepted as well"
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: DreamboxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Dreambox remote."""
    async_add_entities([DreamboxRemote(config_entry.runtime_data)])


class DreamboxRemote(CoordinatorEntity[DreamboxCoordinator], RemoteEntity):
    """Send key presses to the Dreambox web interface."""

    _attr_has_entity_name = True
    _attr_translation_key = "remote"

    def __init__(self, coordinator: DreamboxCoordinator) -> None:
        """Initialize the remote."""
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_remote"

    @property
    def is_on(self) -> bool:
        """Return whether the Dreambox is out of standby."""
        return not self.coordinator.data.in_standby

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Wake the Dreambox from standby."""
        await self._async_change_standby(False)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Put the Dreambox into standby."""
        await self._async_change_standby(True)

    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        """Send key presses to the Dreambox.

        All commands are validated before the first key is sent.

        Args:
            command: Key names or numeric key codes, pressed in order.
            **kwargs: Supports num_repeats and delay_secs.

        Raises:
            HomeAssistantError: If a command is unknown, the Dreambox cannot
                be reached or it rejects a key press.
        """
        codes = [_resolve_key_code(item) for item in command]
        repeats: int = kwargs.get(ATTR_NUM_REPEATS, DEFAULT_NUM_REPEATS)
        delay: float = kwargs.get(ATTR_DELAY_SECS, DEFAULT_DELAY_SECS)

        try:
            for index, code in enumerate(codes * repeats):
                if index:
                    await asyncio.sleep(delay)
                await self._async_press_key(code)
        finally:
            await self.coordinator.async_request_refresh()

    async def _async_press_key(self, code: int) -> None:
        """Send one key press and check the answer of the Dreambox."""
        try:
            result = await self.hass.async_add_executor_job(
                self.coordinator.api.set_remotekeypress, code
            )
        except DreamboxError as err:
            raise HomeAssistantError(
                f"Failed to send remote control command: {err}"
            ) from err
        if not result.state:
            raise HomeAssistantError(f"The Dreambox rejected key code {code}")

    async def _async_change_standby(self, standby: bool) -> None:
        """Change the standby state and refresh the coordinator."""
        try:
            await self.hass.async_add_executor_job(self._set_standby, standby)
        except DreamboxError as err:
            raise HomeAssistantError(
                f"Failed to change the power state of the Dreambox: {err}"
            ) from err
        await self.coordinator.async_request_refresh()

    def _set_standby(self, standby: bool) -> None:
        """Set the standby state through the blocking library property."""
        self.coordinator.api.standby = standby
