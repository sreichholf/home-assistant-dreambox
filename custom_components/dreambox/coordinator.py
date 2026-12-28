"""Coordinator and shared data for the Dreambox integration."""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic

from dreamboxapi.api import AuthenticationFailed, DreamboxApi
from dreamboxapi.data import Service, ServiceList
from dreamboxapi.exceptions import DreamboxError
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT, CONF_SSL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DEFAULT_NAME, DOMAIN

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=30)
BOUQUET_CACHE_TTL = timedelta(hours=1)
TIMER_CACHE_TTL = timedelta(minutes=5)
# The storage figures barely move, so they are only refreshed every n-th poll.
STORAGE_EVERY_N_POLLS = 10
MAC_ADDRESS = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")

type DreamboxConfigEntry = ConfigEntry[DreamboxCoordinator]


NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
SIZE = re.compile(r"(-?\d+(?:\.\d+)?)\s*([KMGT]?B)?", re.IGNORECASE)
GIGABYTE_FACTOR = {
    "B": 1 / 1024**3,
    "KB": 1 / 1024**2,
    "MB": 1 / 1024,
    "GB": 1.0,
    "TB": 1024.0,
}


def _text(value: str | None) -> str:
    """Clean a text field from the web interface.

    The placeholders "N/A" and "None" stand for an empty value, and some
    descriptions carry a literal backslash-n instead of a line break.
    """
    text = (value or "").strip()
    if text in ("N/A", "None"):
        return ""
    return text.replace("\\n", "\n")


def _number(text: str | None) -> float | None:
    """Return the first number in a web interface value, None for "N/A"."""
    match = NUMBER.search((text or "").strip().replace(",", "."))
    return float(match.group(0)) if match else None


def _integer(text: str | None) -> int | None:
    """Return the first number in a web interface value as an integer."""
    value = _number(text)
    return None if value is None else int(value)


def _gigabytes(text: str | None) -> float | None:
    """Convert a size such as "500.1 GB" into gigabytes."""
    match = SIZE.match((text or "").strip().replace(",", "."))
    if match is None:
        return None
    factor = GIGABYTE_FACTOR.get((match.group(2) or "GB").upper())
    return None if factor is None else round(float(match.group(1)) * factor, 3)


@dataclass(frozen=True)
class DreamboxSignal:
    """Frontend signal quality reported by the Dreambox."""

    snr_db: float | None
    snr_percent: int | None
    ber: int | None
    agc_percent: int | None


@dataclass(frozen=True)
class DreamboxStorage:
    """A storage device the Dreambox records to."""

    model: str | None
    capacity_gb: float | None
    free_gb: float | None


@dataclass(frozen=True)
class DreamboxTimer:
    """A recording timer programmed on the Dreambox."""

    uid: str
    name: str
    description: str
    service_name: str
    begin: datetime
    end: datetime
    disabled: bool
    just_play: bool
    state: int
    location: str
    repeated: int


@dataclass(frozen=True)
class DreamboxData:
    """State polled from the Dreambox."""

    current: Service | None
    in_standby: bool
    volume: int
    muted: bool | None
    signal: DreamboxSignal | None = None
    storage: DreamboxStorage | None = None


class DreamboxCoordinator(DataUpdateCoordinator[DreamboxData]):
    """Poll a Dreambox and share its API client with the platforms."""

    config_entry: DreamboxConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: DreamboxConfigEntry,
        api: DreamboxApi,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} {config_entry.title}",
            update_interval=UPDATE_INTERVAL,
        )
        self.api = api
        self._device_info: DeviceInfo | None = None
        self._bouquets: list[ServiceList] | None = None
        self._bouquets_updated: float | None = None
        self._bouquet_lock = asyncio.Lock()
        self._bouquet_refresh_task: asyncio.Task[None] | None = None
        self._shutdown_done = False
        self._timers: list[DreamboxTimer] | None = None
        self._timers_updated: float | None = None
        self._timer_lock = asyncio.Lock()
        self._storage: DreamboxStorage | None = None
        self._poll_count = 0

    @property
    def unique_id(self) -> str:
        """Return the stable identifier for this Dreambox."""
        mac = self.api.mac
        if mac and MAC_ADDRESS.match(mac) and mac != "00:00:00:00:00:00":
            return mac
        return self.config_entry.unique_id or self.config_entry.entry_id

    def _normalized_mac(self) -> str:
        """Return the normalized MAC address, if the box reports a valid one."""
        mac = self.api.mac
        if not mac or not MAC_ADDRESS.match(mac):
            return ""
        normalized = format_mac(mac)
        if normalized == "00:00:00:00:00:00":
            return ""
        return normalized

    @property
    def device_info(self) -> DeviceInfo | None:
        """Return the device registry information for this Dreambox."""
        return self._device_info

    async def _async_setup(self) -> None:
        """Fetch the device information once during setup."""
        try:
            await self.hass.async_add_executor_job(self.api.get_deviceinfo)
        except AuthenticationFailed as err:
            raise ConfigEntryAuthFailed("Authentication failed") from err
        except DreamboxError as err:
            raise ConfigEntryNotReady(str(err)) from err

        if self.api.deviceinfo is None:
            raise ConfigEntryNotReady("Failed to obtain device information")

        self._device_info = self._build_device_info()

    def _build_device_info(self) -> DeviceInfo:
        """Build the canonical device registry entry."""
        device = self.api.deviceinfo
        if device is None:
            raise ConfigEntryNotReady("Failed to obtain device information")

        unique_id = self.unique_id
        if not unique_id:
            raise ConfigEntryNotReady("Failed to determine the device identifier")

        config_entry = self.config_entry
        mac = self._normalized_mac()
        scheme = "https" if config_entry.data[CONF_SSL] else "http"
        model = device.deviceName.rstrip() or DEFAULT_NAME
        return DeviceInfo(
            configuration_url=(
                f"{scheme}://{config_entry.data[CONF_HOST]}"
                f":{config_entry.data[CONF_PORT]}/"
            ),
            connections={(CONNECTION_NETWORK_MAC, mac)} if mac else set(),
            identifiers={(DOMAIN, unique_id)},
            manufacturer="Dream Property",
            model=f"Dreambox {model}",
            name=config_entry.data.get(CONF_NAME, config_entry.title or DEFAULT_NAME),
            sw_version=device.enigmaVersion,
        )

    async def _async_update_data(self) -> DreamboxData:
        """Poll the box state, signal and storage in one executor job."""
        try:
            return await self.hass.async_add_executor_job(self._poll)
        except AuthenticationFailed as err:
            raise ConfigEntryAuthFailed("Authentication failed") from err
        except DreamboxError as err:
            raise UpdateFailed(str(err)) from err

    def _poll(self) -> DreamboxData:
        """Run the blocking part of a poll.

        Only the service and power state are mandatory. Signal and storage are
        extras: a failure there is logged and skipped, it must not drop the
        whole update. The signal is meaningless in standby, and the storage
        figures barely move, so both are fetched sparingly.
        """
        self.api.update_status()
        in_standby = self.api.standby

        signal = None if in_standby else self._fetch_signal()

        if self._storage is None or self._poll_count % STORAGE_EVERY_N_POLLS == 0:
            storage = self._fetch_storage()
            if storage is not None:
                self._storage = storage
        self._poll_count += 1

        return DreamboxData(
            current=self.api.current,
            in_standby=in_standby,
            volume=self.api.volume,
            muted=self.api.muted,
            signal=signal,
            storage=self._storage,
        )

    def _call_web(self, path: str, data: dict | None = None):
        """Call a web interface endpoint that the library does not wrap.

        DreamboxApi handles the session id and the HTTP 412 retry, but it only
        exposes the endpoints it uses itself. Lifting these calls into
        python-dreamboxapi would remove the need for this helper.
        """
        return self.api._call(self.api._url(path), data)  # noqa: SLF001

    def _fetch_signal(self) -> DreamboxSignal | None:
        """Read the frontend signal quality, or None when it is unavailable."""
        try:
            root = self._call_web("/web/signal")
        except DreamboxError as err:
            _LOGGER.debug("Signal request failed: %s", err)
            return None
        if root is None:
            return None

        signal = DreamboxSignal(
            snr_db=_number(root.findtext("e2snrdb")),
            snr_percent=_integer(root.findtext("e2snr")),
            ber=_integer(root.findtext("e2ber")),
            agc_percent=_integer(root.findtext("e2acg")),
        )
        values = (signal.snr_db, signal.snr_percent, signal.ber, signal.agc_percent)
        if all(value is None for value in values):
            return None
        return signal

    def _fetch_storage(self) -> DreamboxStorage | None:
        """Read the recording storage with the largest capacity.

        A box can report several devices, for instance a USB stick next to the
        internal disk. The largest one is the recording disk in practice; the
        web interface does not expose the mount point to match it exactly.
        """
        try:
            root = self._call_web("/web/about")
        except DreamboxError as err:
            _LOGGER.debug("About request failed: %s", err)
            return None
        if root is None:
            return None

        devices = []
        for hdd in root.iter("e2hddinfo"):
            capacity = _gigabytes(hdd.findtext("capacity"))
            if capacity is None:
                continue
            devices.append(
                DreamboxStorage(
                    model=_text(hdd.findtext("model")) or None,
                    capacity_gb=capacity,
                    free_gb=_gigabytes(hdd.findtext("free")),
                )
            )
        if not devices:
            return None
        return max(devices, key=lambda device: device.capacity_gb or 0.0)

    async def async_get_bouquets(self, force: bool = False) -> list[ServiceList]:
        """Return the bouquets, loading them lazily.

        A stale cache is served immediately while a refresh runs in the
        background, so browsing never waits for the bouquet request.
        """
        if not force and self._bouquets is not None:
            if self._bouquets_are_stale():
                self._async_schedule_bouquet_refresh()
            return list(self._bouquets)
        return await self._async_refresh_bouquets(force=force)

    def find_service(self, ref: str) -> tuple[Service, ServiceList] | None:
        """Return a service and its bouquet from the cached bouquet list."""
        for bouquet in self._bouquets or []:
            for service in bouquet.services:
                if service.ref == ref:
                    return service, bouquet
        return None

    async def async_play_service(self, ref: str) -> None:
        """Zap to a service, refreshing the bouquets once when it is unknown."""
        found = self.find_service(ref)
        if found is None:
            await self.async_get_bouquets(force=True)
            found = self.find_service(ref)
        if found is None:
            raise HomeAssistantError(f"Channel not found: {ref}")

        service, bouquet = found
        try:
            result = await self.hass.async_add_executor_job(
                self.api.playService, service, bouquet
            )
        except DreamboxError as err:
            raise HomeAssistantError(f"Failed to switch channel: {err}") from err

        if result is None or not result.state:
            raise HomeAssistantError(f"Failed to switch channel: {ref}")

    def _bouquets_are_stale(self) -> bool:
        """Return whether the cached bouquets are missing or expired."""
        if self._bouquets is None or self._bouquets_updated is None:
            return True
        return monotonic() - self._bouquets_updated > BOUQUET_CACHE_TTL.total_seconds()

    async def _async_refresh_bouquets(self, force: bool = False) -> list[ServiceList]:
        """Load the bouquets, sharing one request between concurrent callers."""
        async with self._bouquet_lock:
            if (
                not force
                and self._bouquets is not None
                and not self._bouquets_are_stale()
            ):
                return list(self._bouquets)

            try:
                await self.hass.async_add_executor_job(self.api.get_bouquets)
            except DreamboxError as err:
                raise HomeAssistantError(
                    f"Failed to fetch bouquets from the Dreambox: {err}"
                ) from err

            bouquets = list(self.api.bouquets)
            if bouquets or self._bouquets is None:
                self._bouquets = bouquets
            else:
                _LOGGER.warning("Dreambox returned no bouquets; keeping cached list")
            self._bouquets_updated = monotonic()
            return list(self._bouquets)

    @callback
    def _async_schedule_bouquet_refresh(self) -> None:
        """Refresh stale bouquets in the background, once at a time."""
        if (
            self._bouquet_refresh_task is not None
            and not self._bouquet_refresh_task.done()
        ):
            return

        self._bouquet_refresh_task = self.config_entry.async_create_background_task(
            self.hass,
            self._async_background_refresh_bouquets(),
            "dreambox bouquet refresh",
        )

    async def _async_background_refresh_bouquets(self) -> None:
        """Refresh stale bouquets without failing the browse request."""
        try:
            await self._async_refresh_bouquets()
        except HomeAssistantError as err:
            _LOGGER.warning("Failed to refresh the bouquet list: %s", err)
        finally:
            self._bouquet_refresh_task = None

    async def async_get_timers(self, force: bool = False) -> list[DreamboxTimer]:
        """Return the recording timers, cached for a few minutes."""
        async with self._timer_lock:
            if (
                not force
                and self._timers is not None
                and self._timers_updated is not None
                and monotonic() - self._timers_updated
                <= TIMER_CACHE_TTL.total_seconds()
            ):
                return list(self._timers)

            try:
                timers = await self.hass.async_add_executor_job(self._fetch_timers)
            except DreamboxError as err:
                raise HomeAssistantError(
                    f"Failed to fetch the timer list from the Dreambox: {err}"
                ) from err

            self._timers = timers
            self._timers_updated = monotonic()
            return list(self._timers)

    def _fetch_timers(self) -> list[DreamboxTimer]:
        """Read and parse the timer list."""
        root = self._call_web("/web/timerlist")
        if root is None:
            return []

        timers: list[DreamboxTimer] = []
        for entry in root.iter("e2timer"):
            begin = _integer(entry.findtext("e2timebegin"))
            end = _integer(entry.findtext("e2timeend"))
            if begin is None or end is None or end <= begin:
                continue

            reference = (entry.findtext("e2servicereference") or "").strip()
            timers.append(
                DreamboxTimer(
                    uid=f"{reference}_{begin}",
                    name=_text(entry.findtext("e2name")),
                    description=_text(entry.findtext("e2description")),
                    service_name=_text(entry.findtext("e2servicename")),
                    begin=dt_util.as_local(dt_util.utc_from_timestamp(begin)),
                    end=dt_util.as_local(dt_util.utc_from_timestamp(end)),
                    disabled=_integer(entry.findtext("e2disabled")) == 1,
                    just_play=_integer(entry.findtext("e2justplay")) == 1,
                    state=_integer(entry.findtext("e2state")) or 0,
                    location=_text(entry.findtext("e2location")),
                    repeated=_integer(entry.findtext("e2repeated")) or 0,
                )
            )
        return timers

    async def async_send_message(
        self, text: str, message_type: int = 1, timeout: int = 10
    ) -> None:
        """Show a message on the screen attached to the Dreambox."""
        try:
            root = await self.hass.async_add_executor_job(
                self._send_message, text, message_type, timeout
            )
        except DreamboxError as err:
            raise HomeAssistantError(
                f"Failed to send the message to the Dreambox: {err}"
            ) from err

        state = root.findtext("e2state") if root is not None else None
        if state is not None and state.strip().lower() == "false":
            reason = (root.findtext("e2statetext") or "").strip()
            raise HomeAssistantError(
                f"The Dreambox rejected the message: {reason or 'unknown reason'}"
            )

    def _send_message(self, text: str, message_type: int, timeout: int):
        """Post a message to the web interface."""
        return self._call_web(
            "/web/message",
            {"text": text, "type": message_type, "timeout": timeout},
        )

    async def async_shutdown(self) -> None:
        """Stop polling, cancel background work and close the API session."""
        if self._shutdown_done:
            return
        self._shutdown_done = True
        await super().async_shutdown()
        if (
            self._bouquet_refresh_task is not None
            and not self._bouquet_refresh_task.done()
        ):
            self._bouquet_refresh_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._bouquet_refresh_task
        await self.hass.async_add_executor_job(self.api.close)
