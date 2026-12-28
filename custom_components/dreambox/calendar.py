"""Recording timers of the Dreambox as a calendar."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from datetime import datetime, timedelta

from dreamboxapi.exceptions import DreamboxError
from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .coordinator import DreamboxConfigEntry, DreamboxCoordinator, DreamboxTimer

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1

TIMER_STATE_ENDED = 3
# Zap timers only switch the channel. They stay visible but are marked, so they
# are not mistaken for recordings. "Zap" is the Enigma2 term in any language.
ZAP_PREFIX = "Zap: "
# Calendar events need a positive length.
MIN_DURATION = timedelta(minutes=1)
# How far to look for the next run of a repeating timer.
REPEAT_LOOKAHEAD = timedelta(days=8)
# Upper bound for expanding repeating timers in one calendar request.
MAX_REPEAT_RANGE = timedelta(days=366)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: DreamboxConfigEntry,
    async_add_entities,
) -> None:
    """Set up the Dreambox timer calendar."""
    async_add_entities([DreamboxTimerCalendar(config_entry.runtime_data)])


def _occurrence_starts(
    timer: DreamboxTimer, earliest: datetime, latest: datetime
) -> Iterator[datetime]:
    """Yield the start times of a timer between two moments.

    A repeating timer reports its next run in ``begin``. Later runs keep the
    same local wall clock time on the weekdays of the bit mask (bit 0 is
    Monday). Runs before ``begin`` are unknown and therefore not invented.
    """
    begin = dt_util.as_local(timer.begin)
    if earliest <= begin < latest:
        yield begin
    if not timer.repeated:
        return

    day = max(begin.date() + timedelta(days=1), dt_util.as_local(earliest).date())
    last_day = min(
        dt_util.as_local(latest), dt_util.as_local(earliest) + MAX_REPEAT_RANGE
    )
    while day <= last_day.date():
        if timer.repeated & (1 << day.weekday()):
            start = datetime.combine(day, begin.time(), tzinfo=begin.tzinfo)
            if earliest <= start < latest:
                yield start
        day += timedelta(days=1)


def _events(
    timer: DreamboxTimer, range_start: datetime, range_end: datetime
) -> Iterator[CalendarEvent]:
    """Yield the calendar events of a timer that overlap the given range."""
    if timer.disabled:
        return

    duration = max(
        dt_util.as_utc(timer.end) - dt_util.as_utc(timer.begin), MIN_DURATION
    )
    summary = timer.name or timer.service_name
    if timer.name and timer.service_name:
        summary = f"{timer.name} ({timer.service_name})"
    if timer.just_play:
        summary = f"{ZAP_PREFIX}{summary}"
    # The box sends line breaks as a literal backslash-n and "None" as no path.
    description = timer.description.replace("\\n", "\n").strip()
    location = timer.location if timer.location != "None" else ""

    for start in _occurrence_starts(timer, range_start - duration, range_end):
        end = dt_util.as_local(dt_util.as_utc(start) + duration)
        if end <= range_start:
            continue
        yield CalendarEvent(
            start=start,
            end=end,
            summary=summary,
            description=description or None,
            location=location or None,
            uid=timer.uid,
            recurrence_id=start.isoformat() if timer.repeated else None,
        )


class DreamboxTimerCalendar(CoordinatorEntity[DreamboxCoordinator], CalendarEntity):
    """Show the timers of the Dreambox as calendar events."""

    _attr_has_entity_name = True
    _attr_translation_key = "timers"

    def __init__(self, coordinator: DreamboxCoordinator) -> None:
        """Initialize the timer calendar."""
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_timers"
        self._timers: list[DreamboxTimer] = []
        self._refresh_task: asyncio.Task[None] | None = None
        self._refresh_failed = False

    @property
    def event(self) -> CalendarEvent | None:
        """Return the running or next upcoming timer."""
        now = dt_util.now()
        candidates: list[tuple[datetime, bool, CalendarEvent]] = []
        for timer in self._timers:
            # An ended one-off timer may have been stopped before its end time.
            if timer.state == TIMER_STATE_ENDED and not timer.repeated:
                continue
            horizon = max(now, dt_util.as_local(timer.begin)) + REPEAT_LOOKAHEAD
            if (event := next(_events(timer, now, horizon), None)) is not None:
                # On equal start times a recording wins over a zap timer.
                candidates.append((event.start, timer.just_play, event))
        if not candidates:
            return None
        return min(candidates, key=lambda item: item[:2])[2]

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Return the timers within the requested range."""
        events = [
            event
            for timer in await self._async_fetch_timers()
            for event in _events(timer, start_date, end_date)
        ]
        return sorted(events, key=lambda event: event.start)

    async def async_added_to_hass(self) -> None:
        """Load the timers once the entity has been added."""
        await super().async_added_to_hass()
        self._async_schedule_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Pick up timer changes along with each poll.

        The coordinator caches the timer list, so this rarely hits the box.
        """
        super()._handle_coordinator_update()
        if self.coordinator.last_update_success:
            self._async_schedule_refresh()

    @callback
    def _async_schedule_refresh(self) -> None:
        """Refresh the timers in the background, once at a time."""
        if self._refresh_task is not None and not self._refresh_task.done():
            return
        self._refresh_task = self.coordinator.config_entry.async_create_background_task(
            self.hass,
            self._async_refresh_timers(),
            "dreambox timer refresh",
        )

    async def _async_refresh_timers(self) -> None:
        """Update the timers used for the entity state."""
        try:
            timers = await self._async_fetch_timers()
        except HomeAssistantError as err:
            if not self._refresh_failed:
                _LOGGER.warning("Failed to refresh the timer list: %s", err)
            self._refresh_failed = True
            return

        self._refresh_failed = False
        if timers != self._timers:
            self._timers = timers
            self.async_write_ha_state()

    async def _async_fetch_timers(self) -> list[DreamboxTimer]:
        """Return the timers from the coordinator."""
        try:
            return await self.coordinator.async_get_timers()
        except DreamboxError as err:
            raise HomeAssistantError(
                f"Failed to fetch the timers from the Dreambox: {err}"
            ) from err
