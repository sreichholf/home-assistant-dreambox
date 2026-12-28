"""Signal quality and recording storage sensors for the Dreambox integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS,
    EntityCategory,
    UnitOfInformation,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import DreamboxConfigEntry, DreamboxCoordinator, DreamboxData

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class DreamboxSensorEntityDescription(SensorEntityDescription):
    """Describes a Dreambox sensor."""

    value_fn: Callable[[DreamboxData], float | int | None]
    attributes_fn: Callable[[DreamboxData], dict[str, Any] | None] | None = None


def _storage_attributes(data: DreamboxData) -> dict[str, Any] | None:
    """Return the fixed properties of the recording storage."""
    if (storage := data.storage) is None:
        return None
    return {"model": storage.model, "capacity_gb": storage.capacity_gb}


SENSOR_TYPES: tuple[DreamboxSensorEntityDescription, ...] = (
    DreamboxSensorEntityDescription(
        key="snr_db",
        translation_key="snr_db",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=1,
        value_fn=lambda data: data.signal.snr_db if data.signal else None,
    ),
    DreamboxSensorEntityDescription(
        key="snr",
        translation_key="snr",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.signal.snr_percent if data.signal else None,
    ),
    DreamboxSensorEntityDescription(
        key="ber",
        translation_key="ber",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.signal.ber if data.signal else None,
    ),
    DreamboxSensorEntityDescription(
        key="agc",
        translation_key="agc",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.signal.agc_percent if data.signal else None,
    ),
    DreamboxSensorEntityDescription(
        key="storage_free",
        translation_key="storage_free",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.GIGABYTES,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda data: data.storage.free_gb if data.storage else None,
        attributes_fn=_storage_attributes,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: DreamboxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Dreambox sensors."""
    coordinator = config_entry.runtime_data
    async_add_entities(
        DreamboxSensor(coordinator, description) for description in SENSOR_TYPES
    )


class DreamboxSensor(CoordinatorEntity[DreamboxCoordinator], SensorEntity):
    """A value polled from the Dreambox."""

    entity_description: DreamboxSensorEntityDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: DreamboxCoordinator,
        description: DreamboxSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_{description.key}"

    @property
    def native_value(self) -> float | int | None:
        """Return the current value, or None while the box reports none."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return additional attributes of the sensor, if it has any."""
        if (attributes_fn := self.entity_description.attributes_fn) is None:
            return None
        return attributes_fn(self.coordinator.data)
