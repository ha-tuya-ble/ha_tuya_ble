"""The Tuya BLE integration."""

from __future__ import annotations

from dataclasses import dataclass

import logging
from typing import Callable

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.const import Platform
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    DOMAIN,
)
from .devices import TuyaBLEData, TuyaBLEEntity, TuyaBLEProductInfo
from .tuya_ble import TuyaBLEDataPointType, TuyaBLEDevice

_LOGGER = logging.getLogger(__name__)

SIGNAL_STRENGTH_DP_ID = -1


TuyaBLEBinarySensorIsAvailable = (
    Callable[["TuyaBLEBinarySensor", TuyaBLEProductInfo], bool] | None
)


def _bitmap_value_to_int(value: bytes | bytearray | int) -> int:
    """Convert a Tuya bitmap datapoint value to an integer bitfield."""
    if isinstance(value, bytes | bytearray):
        return int.from_bytes(value, "big")
    return int(value)


def machine_error_getter(self: TuyaBLEBinarySensor) -> None:
    """Report a problem while any bit of the machine error bitmap is set."""
    datapoint = self._device.datapoints[self._mapping.dp_id]
    if datapoint and datapoint.value is not None:
        self._attr_is_on = _bitmap_value_to_int(datapoint.value) != 0


def door_status_getter(self: TuyaBLEBinarySensor) -> None:
    datapoint = self._device.datapoints[self._mapping.dp_id]
    if datapoint and datapoint.value is not None:
        if datapoint.value == "open":
            self._attr_is_on = True
        elif datapoint.value == "closed":
            self._attr_is_on = False
        else:
            self._attr_is_on = None


@dataclass
class TuyaBLEBinarySensorMapping:
    """Models a BLE binary sensor"""

    dp_id: int
    description: BinarySensorEntityDescription
    force_add: bool = True
    dp_type: TuyaBLEDataPointType | None = None
    getter: Callable[[TuyaBLEBinarySensor], None] | None = None
    bit: int | None = None
    # coefficient: float = 1.0
    # icons: list[str] | None = None
    is_available: TuyaBLEBinarySensorIsAvailable = None
    require_current_report: bool = False


@dataclass
class TuyaBLECategoryBinarySensorMapping:
    """Maps between a dict of products and the sensors"""

    products: dict[str, list[TuyaBLEBinarySensorMapping]] | None = None
    mapping: list[TuyaBLEBinarySensorMapping] | None = None


mapping: dict[str, TuyaBLECategoryBinarySensorMapping] = {
    "swtz": TuyaBLECategoryBinarySensorMapping(
        products={
            "o3nnpkat": [
                TuyaBLEBinarySensorMapping(
                    dp_id=dp_id,
                    dp_type=TuyaBLEDataPointType.DT_BITMAP,
                    bit=probe - 1,
                    require_current_report=True,
                    description=BinarySensorEntityDescription(
                        key=f"probe_{probe}_{alarm}_alarm",
                        device_class=BinarySensorDeviceClass.PROBLEM,
                        icon=icon,
                    ),
                )
                for dp_id, alarm, icon in (
                    (22, "countdown", "mdi:timer-alert"),
                    (23, "target_temperature", "mdi:thermometer-alert"),
                )
                for probe in range(1, 7)
            ],
        },
    ),
    "dcb": TuyaBLECategoryBinarySensorMapping(
        products={
            **dict.fromkeys(
                [
                    "ajrhf1aj",
                    "z5ztlw3k",
                    "vllfabvs",
                    "fay1puxy",
                ],  # PARKSIDE Smart battery
                [
                    TuyaBLEBinarySensorMapping(
                        dp_id=171,
                        description=BinarySensorEntityDescription(
                            key="cw_or_ccw_display",
                            icon="mdi:rotate-3d-variant",
                        ),
                    ),
                ],
            ),
        },
    ),
    "wkf": TuyaBLECategoryBinarySensorMapping(
        products={
            **dict.fromkeys(
                [
                    "llflaywg",
                ],
                [  # Thermostatic Radiator Valve
                    TuyaBLEBinarySensorMapping(
                        dp_id=105,
                        description=BinarySensorEntityDescription(
                            key="battery",
                            # icon="mdi:battery-alert",
                            device_class=BinarySensorDeviceClass.BATTERY,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    )
                ],
            ),
        },
    ),
    "wk": TuyaBLECategoryBinarySensorMapping(
        products={
            **dict.fromkeys(
                [
                    "drlajpqc",
                    "nhj2j7su",
                    "zmachryv",
                ],
                [  # Thermostatic Radiator Valve
                    TuyaBLEBinarySensorMapping(
                        dp_id=105,
                        description=BinarySensorEntityDescription(
                            key="battery",
                            # icon="mdi:battery-alert",
                            device_class=BinarySensorDeviceClass.BATTERY,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    )
                ],
            ),
        },
    ),
    "ms": TuyaBLECategoryBinarySensorMapping(
        products={
            "uyf1ewof": [
                TuyaBLEBinarySensorMapping(
                    dp_id=47,
                    description=BinarySensorEntityDescription(
                        key="lock_motor_state",
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLEBinarySensorMapping(
                    dp_id=22,
                    description=BinarySensorEntityDescription(
                        key="hijack",
                        device_class=BinarySensorDeviceClass.TAMPER,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
            # TODO: Review how many of these are better off as a switch only?
            **dict.fromkeys(
                [
                    "okkyfgfs",
                    "sidhzylo",
                    "mqc2hevy",
                    "6fibxtph",
                    "99gv5nmz",
                ],  # Smart Lock
                [
                    TuyaBLEBinarySensorMapping(
                        dp_id=47,
                        description=BinarySensorEntityDescription(
                            key="lock_motor_state",
                        ),
                    ),
                ],
            ),
        }
    ),
    "sfkzq": TuyaBLECategoryBinarySensorMapping(
        products={
            "8t5hebn0": [  # MoistenLand Water Timer
                TuyaBLEBinarySensorMapping(
                    dp_id=4,
                    description=BinarySensorEntityDescription(
                        key="fault",
                        device_class=BinarySensorDeviceClass.PROBLEM,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                    getter=lambda sensor: setattr(
                        sensor,
                        "_attr_is_on",
                        bool(
                            _bitmap_value_to_int(sensor._device.datapoints[4].value)
                            if sensor._device.datapoints[4]
                            and sensor._device.datapoints[4].value is not None
                            else False
                        ),
                    ),
                ),
            ],
            "ldcdnigc": [
                TuyaBLEBinarySensorMapping(
                    dp_id=1,
                    dp_type=TuyaBLEDataPointType.DT_BOOL,
                    description=BinarySensorEntityDescription(
                        key="switch",
                        name="Switch status",
                        device_class=BinarySensorDeviceClass.OPENING,
                    ),
                ),
                TuyaBLEBinarySensorMapping(
                    dp_id=4,
                    dp_type=TuyaBLEDataPointType.DT_BITMAP,
                    bit=0,
                    description=BinarySensorEntityDescription(
                        key="low_battery",
                        name="Low Battery",
                        device_class=BinarySensorDeviceClass.BATTERY,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLEBinarySensorMapping(
                    dp_id=4,
                    dp_type=TuyaBLEDataPointType.DT_BITMAP,
                    bit=1,
                    description=BinarySensorEntityDescription(
                        key="fault",
                        name="Fault",
                        device_class=BinarySensorDeviceClass.PROBLEM,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLEBinarySensorMapping(
                    dp_id=4,
                    dp_type=TuyaBLEDataPointType.DT_BITMAP,
                    bit=2,
                    description=BinarySensorEntityDescription(
                        key="lack_water",
                        name="Lack of Water",
                        device_class=BinarySensorDeviceClass.PROBLEM,
                        icon="mdi:water-off",
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLEBinarySensorMapping(
                    dp_id=4,
                    dp_type=TuyaBLEDataPointType.DT_BITMAP,
                    bit=3,
                    description=BinarySensorEntityDescription(
                        key="sensor_fault",
                        name="Sensor Fault",
                        device_class=BinarySensorDeviceClass.PROBLEM,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLEBinarySensorMapping(
                    dp_id=4,
                    dp_type=TuyaBLEDataPointType.DT_BITMAP,
                    bit=4,
                    description=BinarySensorEntityDescription(
                        key="motor_fault",
                        name="Motor Fault",
                        device_class=BinarySensorDeviceClass.PROBLEM,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLEBinarySensorMapping(
                    dp_id=4,
                    dp_type=TuyaBLEDataPointType.DT_BITMAP,
                    bit=5,
                    description=BinarySensorEntityDescription(
                        key="low_temp",
                        name="Low Temperature",
                        device_class=BinarySensorDeviceClass.COLD,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
        },
    ),
    "jtmspro": TuyaBLECategoryBinarySensorMapping(
        products={
            "6fibxtph": [  # Primebras Athenas Lock
                TuyaBLEBinarySensorMapping(
                    dp_id=47,
                    description=BinarySensorEntityDescription(
                        key="lock_motor_state",
                    ),
                ),
            ],
            "djrqe0q6": [  # Smart Lock C-014S
                TuyaBLEBinarySensorMapping(
                    dp_id=47,
                    description=BinarySensorEntityDescription(
                        key="lock_motor_state",
                        device_class=BinarySensorDeviceClass.LOCK,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
            **dict.fromkeys(
                [
                    "stugc8dl",
                    "xicdxood",
                ],
                [
                    TuyaBLEBinarySensorMapping(
                        dp_id=22,
                        description=BinarySensorEntityDescription(
                            key="duress",
                            device_class=BinarySensorDeviceClass.SAFETY,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLEBinarySensorMapping(
                        dp_id=40,
                        description=BinarySensorEntityDescription(
                            key="door_status",
                            device_class=BinarySensorDeviceClass.DOOR,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                        getter=door_status_getter,
                    ),
                    TuyaBLEBinarySensorMapping(
                        dp_id=102,
                        description=BinarySensorEntityDescription(
                            key="keypad_reset",
                            device_class=BinarySensorDeviceClass.RUNNING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLEBinarySensorMapping(
                        dp_id=107,
                        description=BinarySensorEntityDescription(
                            key="connectivity",
                            device_class=BinarySensorDeviceClass.CONNECTIVITY,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                ],
            ),
            **dict.fromkeys(
                [
                    "hs21i377",
                    "kholoaew",
                ],
                [
                    TuyaBLEBinarySensorMapping(
                        dp_id=47,
                        description=BinarySensorEntityDescription(
                            key="lock_motor_state",
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                ],
            ),
            "yfqp0shy": [
                TuyaBLEBinarySensorMapping(
                    dp_id=47,
                    description=BinarySensorEntityDescription(
                        key="lock_motor_state",
                        device_class=BinarySensorDeviceClass.LOCK,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLEBinarySensorMapping(
                    dp_id=22,
                    description=BinarySensorEntityDescription(
                        key="hijack",
                        device_class=BinarySensorDeviceClass.TAMPER,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
        },
    ),
    # "jtmspro": TuyaBLECategoryBinarySensorMapping(
    #     products={
    #         "ajk32biq": [
    #             TuyaBLEBinarySensorMapping(
    #                 dp_id=24,
    #                 description=BinarySensorEntityDescription(
    #                     key="doorbell",
    #                     device_class=BinarySensorDeviceClass.DOORBELL,
    #                 ),
    #             ),
    #         ],
    #     }
    # ),
    "ccjqr": TuyaBLECategoryBinarySensorMapping(
        products={
            "pnxl0r3l": [  # Window Cleaner Robot - fault bitmap (DP11)
                TuyaBLEBinarySensorMapping(
                    dp_id=11,
                    description=BinarySensorEntityDescription(
                        key="fault",
                        icon="mdi:alert-circle-outline",
                        device_class=BinarySensorDeviceClass.PROBLEM,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                    # bit=None → is_on = bool(value), non-zero bitmap means fault
                    getter=lambda sensor: setattr(
                        sensor,
                        "_attr_is_on",
                        bool(
                            _bitmap_value_to_int(sensor._device.datapoints[11].value)
                            if sensor._device.datapoints[11]
                            else False
                        ),
                    ),
                ),
            ],
        },
    ),
    "jsq": TuyaBLECategoryBinarySensorMapping(
        products={
            "if1nolcm": [
                TuyaBLEBinarySensorMapping(
                    dp_id=12,
                    description=BinarySensorEntityDescription(
                        key="fault",
                        device_class=BinarySensorDeviceClass.PROBLEM,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                    getter=lambda sensor: setattr(
                        sensor,
                        "_attr_is_on",
                        bool(
                            _bitmap_value_to_int(sensor._device.datapoints[12].value)
                            if sensor._device.datapoints[12]
                            else False
                        ),
                    ),
                ),
            ],
        },
    ),
    "gcj": TuyaBLECategoryBinarySensorMapping(
        products={
            "9hdajpiw": [
                TuyaBLEBinarySensorMapping(
                    dp_id=102,  # MachineError
                    description=BinarySensorEntityDescription(
                        key="machine_problem",
                        device_class=BinarySensorDeviceClass.PROBLEM,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                    getter=machine_error_getter,
                ),
                TuyaBLEBinarySensorMapping(
                    dp_id=116,  # MachineCover
                    dp_type=TuyaBLEDataPointType.DT_BOOL,
                    description=BinarySensorEntityDescription(
                        key="machine_cover",
                        device_class=BinarySensorDeviceClass.OPENING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        entity_registry_enabled_default=False,
                    ),
                ),
            ],
        },
    ),
}


def get_mapping_by_device(device: TuyaBLEDevice) -> list[TuyaBLEBinarySensorMapping]:
    category = mapping.get(device.category)
    if category is not None and category.products is not None:
        product_mapping = category.products.get(device.product_id)
        if product_mapping is not None:
            return product_mapping
        if category.mapping is not None:
            return category.mapping

    return []


class TuyaBLEBinarySensor(TuyaBLEEntity, BinarySensorEntity):
    """Representation of a Tuya BLE binary sensor."""

    platform = Platform.BINARY_SENSOR

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: DataUpdateCoordinator,
        device: TuyaBLEDevice,
        product: TuyaBLEProductInfo,
        mapping: TuyaBLEBinarySensorMapping,
    ) -> None:
        super().__init__(hass, coordinator, device, product, mapping.description)
        self._mapping = mapping

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if self._mapping.require_current_report and not (
            self._coordinator.has_current_datapoint(self._mapping.dp_id)
        ):
            self._attr_is_on = None
        elif self._mapping.getter is not None:
            self._mapping.getter(self)
        else:
            datapoint = self._device.datapoints[self._mapping.dp_id]
            if datapoint:
                if self._mapping.bit is not None and datapoint.value is not None:
                    value = _bitmap_value_to_int(datapoint.value)
                    self._attr_is_on = bool((value >> self._mapping.bit) & 1)
                else:
                    self._attr_is_on = bool(datapoint.value)
                """
                if datapoint.type == TuyaBLEDataPointType.DT_ENUM:
                    if self.entity_description.options is not None:
                        if datapoint.value >= 0 and datapoint.value < len(
                            self.entity_description.options
                        ):
                            self._attr_native_value = self.entity_description.options[
                                datapoint.value
                            ]
                        else:
                            self._attr_native_value = datapoint.value
                    if self._mapping.icons is not None:
                        if datapoint.value >= 0 and datapoint.value < len(
                            self._mapping.icons
                        ):
                            self._attr_icon = self._mapping.icons[datapoint.value]
                elif datapoint.type == TuyaBLEDataPointType.DT_VALUE:
                    self._attr_native_value = (
                        datapoint.value / self._mapping.coefficient
                    )
                else:
                    self._attr_native_value = datapoint.value
                """
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        result = super().available
        if result and self._mapping.is_available:
            result = self._mapping.is_available(self, self._product)
        return result


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Tuya BLE sensors."""
    data: TuyaBLEData = hass.data[DOMAIN][entry.entry_id]
    mappings = get_mapping_by_device(data.device)
    entities: list[TuyaBLEBinarySensor] = []
    for mapping in mappings:
        if mapping.force_add or data.device.datapoints.has_id(
            mapping.dp_id, mapping.dp_type
        ):
            entities.append(
                TuyaBLEBinarySensor(
                    hass,
                    data.coordinator,
                    data.device,
                    data.product,
                    mapping,
                )
            )
    async_add_entities(entities)
