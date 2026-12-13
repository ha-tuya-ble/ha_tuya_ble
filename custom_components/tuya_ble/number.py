"""The Tuya BLE integration."""

from __future__ import annotations

from dataclasses import dataclass, field

import logging
from typing import Callable

from homeassistant.components.number import (
    NumberEntityDescription,
    NumberEntity,
)
from homeassistant.components.number.const import NumberDeviceClass, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfRatio,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN

from .bth08 import is_probe_available
from .devices import TuyaBLEData, TuyaBLEEntity, TuyaBLEProductInfo
from .tuya_ble import TuyaBLEDataPointType, TuyaBLEDevice

_LOGGER = logging.getLogger(__name__)

TuyaBLENumberGetter = (
    Callable[["TuyaBLENumber", TuyaBLEProductInfo], float | None] | None
)


TuyaBLENumberIsAvailable = Callable[["TuyaBLENumber", TuyaBLEProductInfo], bool] | None


TuyaBLENumberSetter = (
    Callable[["TuyaBLENumber", TuyaBLEProductInfo, float], None] | None
)


@dataclass
class TuyaBLENumberMapping:
    """Model a DP, description and default values"""

    dp_id: int
    description: NumberEntityDescription
    force_add: bool = True
    dp_type: TuyaBLEDataPointType | None = None
    coefficient: float = 1.0
    is_available: TuyaBLENumberIsAvailable = None
    getter: TuyaBLENumberGetter = None
    setter: TuyaBLENumberSetter = None
    mode: NumberMode = NumberMode.BOX
    publish_on_change: bool = False
    default_to_minimum: bool = True


def is_fingerbot_in_program_mode(
    self: TuyaBLENumber,
    product: TuyaBLEProductInfo,
) -> bool:
    """Returns if in program mode or not"""
    result: bool = True
    if product.fingerbot:
        datapoint = self._device.datapoints[product.fingerbot.mode]
        if datapoint:
            result = datapoint.value == 2
    return result


def is_fingerbot_not_in_program_mode(
    self: TuyaBLENumber,
    product: TuyaBLEProductInfo,
) -> bool:
    result: bool = True
    if product.fingerbot:
        datapoint = self._device.datapoints[product.fingerbot.mode]
        if datapoint:
            result = datapoint.value != 2
    return result


def is_fingerbot_in_push_mode(
    self: TuyaBLENumber,
    product: TuyaBLEProductInfo,
) -> bool:
    result: bool = True
    if product.fingerbot:
        datapoint = self._device.datapoints[product.fingerbot.mode]
        if datapoint:
            result = datapoint.value == 0
    return result


def is_fingerbot_repeat_count_available(
    self: TuyaBLENumber,
    product: TuyaBLEProductInfo,
) -> bool:
    """Determine if a repeat count is available"""
    result: bool = True
    if product.fingerbot and product.fingerbot.program:
        datapoint = self._device.datapoints[product.fingerbot.mode]
        if datapoint:
            result = datapoint.value == 2
        if result:
            datapoint = self._device.datapoints[product.fingerbot.program]
            if datapoint and isinstance(datapoint.value, bytes):
                repeat_count = int.from_bytes(datapoint.value[0:2], "big")
                result = repeat_count != 0xFFFF

    return result


def get_fingerbot_program_repeat_count(
    self: TuyaBLENumber,
    product: TuyaBLEProductInfo,
) -> float | None:
    result: float | None = None
    if product.fingerbot and product.fingerbot.program:
        datapoint = self._device.datapoints[product.fingerbot.program]
        if datapoint and isinstance(datapoint.value, bytes):
            repeat_count = int.from_bytes(datapoint.value[0:2], "big")
            result = repeat_count * 1.0

    return result


def set_fingerbot_program_repeat_count(
    self: TuyaBLENumber,
    product: TuyaBLEProductInfo,
    value: float,
) -> None:
    if product.fingerbot and product.fingerbot.program:
        datapoint = self._device.datapoints[product.fingerbot.program]
        if datapoint and isinstance(datapoint.value, bytes):
            new_value = int.to_bytes(int(value), 2, "big") + datapoint.value[2:]
            self._hass.create_task(datapoint.set_value(new_value))


def get_fingerbot_program_position(
    self: TuyaBLENumber,
    product: TuyaBLEProductInfo,
) -> float | None:
    result: float | None = None
    if product.fingerbot and product.fingerbot.program:
        datapoint = self._device.datapoints[product.fingerbot.program]
        if datapoint and isinstance(datapoint.value, bytes):
            result = datapoint.value[2] * 1.0

    return result


def set_fingerbot_program_position(
    self: TuyaBLENumber,
    product: TuyaBLEProductInfo,
    value: float,
) -> None:
    if product.fingerbot and product.fingerbot.program:
        datapoint = self._device.datapoints[product.fingerbot.program]
        if datapoint and isinstance(datapoint.value, bytes):
            new_value = bytearray(datapoint.value)
            new_value[2] = int(value)
            self._hass.create_task(datapoint.set_value(new_value))


@dataclass
class TuyaBLEDownPositionDescription(NumberEntityDescription):
    key: str = "down_position"
    icon: str = "mdi:arrow-down-bold"
    native_max_value: float = 100
    native_min_value: float = 51
    native_unit_of_measurement: str = PERCENTAGE
    native_step: float = 1
    entity_category: EntityCategory = EntityCategory.CONFIG


@dataclass
class TuyaBLEUpPositionDescription(NumberEntityDescription):
    key: str = "up_position"
    icon: str = "mdi:arrow-up-bold"
    native_max_value: float = 50
    native_min_value: float = 0
    native_unit_of_measurement: str = PERCENTAGE
    native_step: float = 1
    entity_category: EntityCategory = EntityCategory.CONFIG


@dataclass
class TuyaBLEHoldTimeDescription(NumberEntityDescription):
    key: str = "hold_time"
    icon: str = "mdi:timer"
    native_max_value: float = 10
    native_min_value: float = 0
    native_unit_of_measurement: str = UnitOfTime.SECONDS
    native_step: float = 1
    entity_category: EntityCategory = EntityCategory.CONFIG


@dataclass
class TuyaBLEHoldTimeMapping(TuyaBLENumberMapping):
    description: NumberEntityDescription = field(
        default_factory=lambda: TuyaBLEHoldTimeDescription()
    )
    is_available: TuyaBLENumberIsAvailable = is_fingerbot_in_push_mode


def _parkside_rain_delay(self: TuyaBLENumber) -> bytes | None:
    """Return the rain delay payload once the mower has reported it."""
    datapoint = self._device.datapoints[self._mapping.dp_id]
    value = datapoint.value if datapoint else None
    if isinstance(value, (bytes, bytearray)) and len(value) >= 2:
        return bytes(value)

    return None


def is_parkside_rain_delay_read(
    self: TuyaBLENumber,
    product: TuyaBLEProductInfo,
) -> bool:
    """Report available once the payload is known.

    The switch and the delay share one payload, so neither may be written
    before the mower has reported the byte the other one owns.
    """
    return _parkside_rain_delay(self) is not None


def get_parkside_rain_delay_time(
    self: TuyaBLENumber,
    product: TuyaBLEProductInfo,
) -> float | None:
    """Read the delay from the second byte of the rain delay DP."""
    payload = _parkside_rain_delay(self)

    return float(payload[1]) if payload else None


def set_parkside_rain_delay_time(
    self: TuyaBLENumber,
    product: TuyaBLEProductInfo,
    value: float,
) -> None:
    """Write the delay, keeping the switch held in the first byte."""
    payload = _parkside_rain_delay(self)
    if payload is None:
        return

    datapoint = self._device.datapoints.get_or_create(
        self._mapping.dp_id,
        TuyaBLEDataPointType.DT_RAW,
        b"",
    )
    self._hass.create_task(datapoint.set_value(bytes([payload[0], int(value)])))


@dataclass
class TuyaBLECategoryNumberMapping:
    """Models a dict of products and their mappings"""

    products: dict[str, list[TuyaBLENumberMapping]] | None = None
    mapping: list[TuyaBLENumberMapping] | None = None


mapping: dict[str, TuyaBLECategoryNumberMapping] = {
    "co2bj": TuyaBLECategoryNumberMapping(
        products={
            **dict.fromkeys(
                ["59s19z5m", "wmb2xzj6"],  # CO2 Detector
                [
                    TuyaBLENumberMapping(
                        dp_id=17,
                        description=NumberEntityDescription(
                            key="brightness",
                            icon="mdi:brightness-percent",
                            native_max_value=100,
                            native_min_value=0,
                            native_unit_of_measurement=PERCENTAGE,
                            native_step=1,
                            entity_category=EntityCategory.CONFIG,
                        ),
                        mode=NumberMode.SLIDER,
                    ),
                    TuyaBLENumberMapping(
                        dp_id=26,
                        description=NumberEntityDescription(
                            key="carbon_dioxide_alarm_level",
                            icon="mdi:molecule-co2",
                            native_max_value=5000,
                            native_min_value=400,
                            native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
                            native_step=100,
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
            "8t5hebn0": [  # MoistenLand Water Timer
                TuyaBLENumberMapping(
                    dp_id=11,
                    description=NumberEntityDescription(
                        key="countdown",
                        icon="mdi:timer",
                        native_max_value=86400,
                        native_min_value=0,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                    ),
                ),
            ],
        },
    ),
    "dcb": TuyaBLECategoryNumberMapping(
        products={
            **dict.fromkeys(
                [
                    "ajrhf1aj",
                    "z5ztlw3k",
                    "vllfabvs",
                    "fay1puxy",
                ],  # PARKSIDE Smart battery
                [
                    TuyaBLENumberMapping(
                        dp_id=116,
                        description=NumberEntityDescription(
                            key="low_discharge_voltage",
                            device_class=NumberDeviceClass.VOLTAGE,
                            native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLENumberMapping(
                        dp_id=117,
                        description=NumberEntityDescription(
                            key="discharge_current_limit",
                            device_class=NumberDeviceClass.CURRENT,
                            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLENumberMapping(
                        dp_id=118,
                        description=NumberEntityDescription(
                            key="power_indicator_time",
                            device_class=NumberDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLENumberMapping(
                        dp_id=164,
                        description=NumberEntityDescription(
                            key="lamp_brightness_percentage",
                            native_unit_of_measurement=PERCENTAGE,
                            icon="mdi:brightness-percent",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLENumberMapping(
                        dp_id=165,
                        description=NumberEntityDescription(
                            key="lamp_delay_time",
                            device_class=NumberDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            icon="mdi:camera-timer",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLENumberMapping(
                        dp_id=173,
                        description=NumberEntityDescription(
                            key="kick_back_adjust",
                            icon="mdi:car-esp",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLENumberMapping(
                        dp_id=178,
                        description=NumberEntityDescription(
                            key="speed_percentage",
                            native_unit_of_measurement=PERCENTAGE,
                            icon="mdi:speedometer",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
        },
    ),
    "wkf": TuyaBLECategoryNumberMapping(
        products={
            **dict.fromkeys(
                [
                    "llflaywg",
                ],  # Thermostatic Radiator Valve
                [
                    TuyaBLENumberMapping(
                        dp_id=27,
                        description=NumberEntityDescription(
                            key="temperature_calibration",
                            icon="mdi:thermometer-lines",
                            native_max_value=6,
                            native_min_value=-6,
                            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                            native_step=1,
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
        },
    ),
    "szjqr": TuyaBLECategoryNumberMapping(
        products={
            **dict.fromkeys(
                ["bo25vaxy"],  # CBF02V2 Finger Robot
                [
                    TuyaBLEHoldTimeMapping(
                        dp_id=3,
                        description=TuyaBLEHoldTimeDescription(
                            native_min_value=0.3,
                            native_step=0.1,
                        ),
                        coefficient=10.0,
                    ),
                    TuyaBLENumberMapping(
                        dp_id=4,
                        description=TuyaBLEUpPositionDescription(
                            native_max_value=30,
                        ),
                    ),
                    TuyaBLENumberMapping(
                        dp_id=5,
                        description=TuyaBLEDownPositionDescription(
                            native_min_value=0,
                            native_max_value=30,
                        ),
                    ),
                ],
            ),
            **dict.fromkeys(
                ["3yqdo5yt", "xhf790if"],  # CubeTouch 1s and II
                [
                    TuyaBLEHoldTimeMapping(dp_id=3),
                    TuyaBLENumberMapping(
                        dp_id=5,
                        description=TuyaBLEUpPositionDescription(
                            native_max_value=100,
                        ),
                    ),
                    TuyaBLENumberMapping(
                        dp_id=6,
                        description=TuyaBLEDownPositionDescription(
                            native_min_value=0,
                        ),
                    ),
                ],
            ),
            **dict.fromkeys(
                [
                    "blliqpsj",
                    "ndvkgsrm",
                    "yiihr7zh",
                    "neq16kgd",
                    "6jcvqwh0",
                    "riecov42",
                    "h8kdwywx",
                ],  # Fingerbot Plus
                [
                    TuyaBLENumberMapping(
                        dp_id=9,
                        description=TuyaBLEDownPositionDescription(),
                        is_available=is_fingerbot_not_in_program_mode,
                    ),
                    TuyaBLEHoldTimeMapping(dp_id=10),
                    TuyaBLENumberMapping(
                        dp_id=15,
                        description=TuyaBLEUpPositionDescription(),
                        is_available=is_fingerbot_not_in_program_mode,
                    ),
                    TuyaBLENumberMapping(
                        dp_id=121,
                        description=NumberEntityDescription(
                            key="program_repeats_count",
                            icon="mdi:repeat",
                            native_max_value=0xFFFE,
                            native_min_value=1,
                            native_step=1,
                            entity_category=EntityCategory.CONFIG,
                        ),
                        is_available=is_fingerbot_repeat_count_available,
                        getter=get_fingerbot_program_repeat_count,
                        setter=set_fingerbot_program_repeat_count,
                    ),
                    TuyaBLENumberMapping(
                        dp_id=121,
                        description=NumberEntityDescription(
                            key="program_idle_position",
                            icon="mdi:repeat",
                            native_max_value=100,
                            native_min_value=0,
                            native_step=1,
                            native_unit_of_measurement=PERCENTAGE,
                            entity_category=EntityCategory.CONFIG,
                        ),
                        is_available=is_fingerbot_in_program_mode,
                        getter=get_fingerbot_program_position,
                        setter=set_fingerbot_program_position,
                    ),
                ],
            ),
            **dict.fromkeys(
                [
                    "ltak7e1p",
                    "y6kttvd6",
                    "yrnk7mnn",
                    "nvr2rocq",
                    "bnt7wajf",
                    "rvdceqjh",
                    "5xhbk964",
                ],  # Fingerbot
                [
                    TuyaBLENumberMapping(
                        dp_id=9,
                        description=TuyaBLEDownPositionDescription(),
                        is_available=is_fingerbot_not_in_program_mode,
                    ),
                    TuyaBLENumberMapping(
                        dp_id=10,
                        description=TuyaBLEHoldTimeDescription(
                            native_step=0.1,
                        ),
                        coefficient=10.0,
                        is_available=is_fingerbot_in_push_mode,
                    ),
                    TuyaBLENumberMapping(
                        dp_id=15,
                        description=TuyaBLEUpPositionDescription(),
                        is_available=is_fingerbot_not_in_program_mode,
                    ),
                ],
            ),
            "yn4x5fa7": [
                TuyaBLEHoldTimeMapping(
                    dp_id=3,
                    description=TuyaBLEHoldTimeDescription(
                        native_min_value=0.3,
                        native_max_value=10.0,
                        native_step=0.1,
                    ),
                    coefficient=10.0,
                ),
                TuyaBLENumberMapping(
                    dp_id=4,
                    description=NumberEntityDescription(
                        key="up_position",
                        icon="mdi:arrow-up-bold",
                        native_max_value=30,
                        native_min_value=0,
                        native_unit_of_measurement=PERCENTAGE,
                        native_step=1,
                        entity_category=EntityCategory.CONFIG,
                    ),
                    is_available=is_fingerbot_not_in_program_mode,
                ),
                TuyaBLENumberMapping(
                    dp_id=5,
                    description=NumberEntityDescription(
                        key="down_position",
                        icon="mdi:arrow-down-bold",
                        native_max_value=30,
                        native_min_value=0,
                        native_unit_of_measurement=PERCENTAGE,
                        native_step=1,
                        entity_category=EntityCategory.CONFIG,
                    ),
                    is_available=is_fingerbot_not_in_program_mode,
                ),
            ],
        },
    ),
    "kg": TuyaBLECategoryNumberMapping(
        products={
            **dict.fromkeys(
                [
                    "mknd4lci",
                    "riecov42",
                    "bs3ubslo",
                    "gnpbj0bq",
                    "6jcvqwh0",
                ],  # Fingerbot Plus
                [
                    TuyaBLENumberMapping(
                        dp_id=102,
                        description=TuyaBLEDownPositionDescription(),
                        is_available=is_fingerbot_not_in_program_mode,
                    ),
                    TuyaBLEHoldTimeMapping(dp_id=103),
                    TuyaBLENumberMapping(
                        dp_id=106,
                        description=TuyaBLEUpPositionDescription(),
                        is_available=is_fingerbot_not_in_program_mode,
                    ),
                    TuyaBLENumberMapping(
                        dp_id=109,
                        description=NumberEntityDescription(
                            key="program_repeats_count",
                            icon="mdi:repeat",
                            native_max_value=0xFFFE,
                            native_min_value=1,
                            native_step=1,
                            entity_category=EntityCategory.CONFIG,
                        ),
                        is_available=is_fingerbot_repeat_count_available,
                        getter=get_fingerbot_program_repeat_count,
                        setter=set_fingerbot_program_repeat_count,
                    ),
                    TuyaBLENumberMapping(
                        dp_id=109,
                        description=NumberEntityDescription(
                            key="program_idle_position",
                            icon="mdi:repeat",
                            native_max_value=100,
                            native_min_value=0,
                            native_step=1,
                            native_unit_of_measurement=PERCENTAGE,
                            entity_category=EntityCategory.CONFIG,
                        ),
                        is_available=is_fingerbot_in_program_mode,
                        getter=get_fingerbot_program_position,
                        setter=set_fingerbot_program_position,
                    ),
                ],
            ),
        },
    ),
    "wk": TuyaBLECategoryNumberMapping(
        products={
            **dict.fromkeys(
                [
                    "drlajpqc",
                    "nhj2j7su",
                    "zmachryv",
                ],  # Thermostatic Radiator Valve
                [
                    TuyaBLENumberMapping(
                        dp_id=27,
                        description=NumberEntityDescription(
                            key="temperature_calibration",
                            icon="mdi:thermometer-lines",
                            native_max_value=6,
                            native_min_value=-6,
                            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                            native_step=1,
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
        },
    ),
    "wsdcg": TuyaBLECategoryNumberMapping(
        products={
            **dict.fromkeys(
                ["ojzlzzsw"],  # Soil moisture sensor
                [
                    TuyaBLENumberMapping(
                        dp_id=17,
                        description=NumberEntityDescription(
                            key="reporting_period",
                            icon="mdi:timer",
                            native_max_value=120,
                            native_min_value=1,
                            native_unit_of_measurement=UnitOfTime.MINUTES,
                            native_step=1,
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
            **dict.fromkeys(
                ["vyfoip9h", "1jvidcsf"],
                [
                    TuyaBLENumberMapping(
                        dp_id=23,
                        description=NumberEntityDescription(
                            key="temperature_calibration",
                            icon="mdi:thermometer-lines",
                            native_max_value=2.0,
                            native_min_value=-2.0,
                            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                            native_step=0.1,
                            entity_category=EntityCategory.CONFIG,
                        ),
                        coefficient=10.0,
                    ),
                    TuyaBLENumberMapping(
                        dp_id=24,
                        description=NumberEntityDescription(
                            key="humidity_calibration",
                            icon="mdi:water-check",
                            native_max_value=10,
                            native_min_value=-10,
                            native_unit_of_measurement=PERCENTAGE,
                            native_step=1,
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
        },
    ),
    "znhsb": TuyaBLECategoryNumberMapping(
        products={
            "cdlandip": [  # Smart water bottle
                TuyaBLENumberMapping(
                    dp_id=103,
                    description=NumberEntityDescription(
                        key="recommended_water_intake",
                        device_class=NumberDeviceClass.WATER,
                        native_max_value=5000,
                        native_min_value=0,
                        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
                        native_step=1,
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
        },
    ),
    "ggq": TuyaBLECategoryNumberMapping(
        products={
            "6pahkcau": [  # Irrigation computer PARKSIDE PPB A1
                TuyaBLENumberMapping(
                    dp_id=5,
                    description=NumberEntityDescription(
                        key="countdown_duration",
                        icon="mdi:timer",
                        native_max_value=1440,
                        native_min_value=1,
                        native_unit_of_measurement=UnitOfTime.MINUTES,
                        native_step=1,
                    ),
                ),
            ],
            "hfgdqhho": [  # Irrigation computer - SGW02, SGW08
                TuyaBLENumberMapping(
                    dp_id=106,
                    description=NumberEntityDescription(
                        key="countdown_duration_z1",
                        name="CH1 Countdown",
                        icon="mdi:timer",
                        native_max_value=1440,
                        native_min_value=1,
                        native_unit_of_measurement=UnitOfTime.MINUTES,
                        native_step=1,
                    ),
                ),
                TuyaBLENumberMapping(
                    dp_id=103,
                    description=NumberEntityDescription(
                        key="countdown_duration_z2",
                        name="CH2 Countdown",
                        icon="mdi:timer",
                        native_max_value=1440,
                        native_min_value=1,
                        native_unit_of_measurement=UnitOfTime.MINUTES,
                        native_step=1,
                    ),
                ),
            ],
            **dict.fromkeys(
                [
                    "hfgdqhho",
                    "qycalacn",
                    "fnlw6npo",
                    "jjqi2syk",
                    "jntxv3q4",
                ],  # Irrigation computer - dual outlet
                [
                    TuyaBLENumberMapping(
                        dp_id=106,
                        description=NumberEntityDescription(
                            key="countdown_duration_z1",
                            icon="mdi:timer",
                            native_max_value=1440,
                            native_min_value=1,
                            native_unit_of_measurement=UnitOfTime.MINUTES,
                            native_step=1,
                        ),
                    ),
                    TuyaBLENumberMapping(
                        dp_id=103,
                        description=NumberEntityDescription(
                            key="countdown_duration_z2",
                            icon="mdi:timer",
                            native_max_value=1440,
                            native_min_value=1,
                            native_unit_of_measurement=UnitOfTime.MINUTES,
                            native_step=1,
                        ),
                    ),
                ],
            ),
        },
    ),
    "sfkzq": TuyaBLECategoryNumberMapping(
        products={
            "ojrvmfkk": [
                # Valve 1 countdown - DP 11 (0 to 86400)
                TuyaBLENumberMapping(
                    dp_id=11,
                    description=NumberEntityDescription(
                        key="countdown_duration_z1",
                        icon="mdi:timer",
                        native_max_value=86400,
                        native_min_value=0,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                    ),
                ),
                # Valve 2 countdown - DP 122 (0 to 86400)
                TuyaBLENumberMapping(
                    dp_id=122,
                    description=NumberEntityDescription(
                        key="countdown_duration_z2",
                        icon="mdi:timer",
                        native_max_value=86400,
                        native_min_value=0,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                    ),
                ),
            ],
            "16wgjvck": [
                TuyaBLENumberMapping(
                    dp_id=2,
                    description=NumberEntityDescription(
                        key="valve_opening_percentage",
                        icon="mdi:valve",
                        native_max_value=100,
                        native_min_value=0,
                        native_unit_of_measurement=PERCENTAGE,
                        native_step=1,
                    ),
                ),
                TuyaBLENumberMapping(
                    dp_id=11,
                    description=NumberEntityDescription(
                        key="countdown",
                        icon="mdi:timer",
                        native_max_value=86400,
                        native_min_value=0,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                    ),
                ),
                TuyaBLENumberMapping(
                    dp_id=15,
                    description=NumberEntityDescription(
                        key="use_time",
                        icon="mdi:timer",
                        native_max_value=86400,
                        native_min_value=0,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                    ),
                ),
            ],
            "tqzkwarw": [  # HCT-611 Water Timer
                TuyaBLENumberMapping(
                    dp_id=11,
                    description=NumberEntityDescription(
                        key="countdown",
                        icon="mdi:timer",
                        native_max_value=86400,
                        native_min_value=0,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                    ),
                ),
            ],
            **dict.fromkeys(
                ["46zia2nz", "1fcnd8xk", "0axr5s0b", "d4vpmigg"],
                [
                    TuyaBLENumberMapping(
                        dp_id=11,
                        description=NumberEntityDescription(
                            key="countdown_duration",
                            icon="mdi:timer",
                            native_max_value=86400,
                            native_min_value=1,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            native_step=1,
                        ),
                    ),
                ],
            ),
            **dict.fromkeys(
                ["ldcdnigc", "e1poaiwa"],  # ZX-7378 / Rainpoint TTV102B
                [
                    TuyaBLENumberMapping(
                        dp_id=11,
                        description=NumberEntityDescription(
                            key="countdown",
                            icon="mdi:timer",
                            native_max_value=86400,
                            native_min_value=0,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            native_step=1,
                        ),
                    ),
                ],
            ),
            "svhikeyq": [
                TuyaBLENumberMapping(
                    dp_id=11,
                    description=NumberEntityDescription(
                        key="countdown",
                        icon="mdi:timer",
                        native_max_value=86400,
                        native_min_value=1,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                    ),
                ),
                TuyaBLENumberMapping(
                    dp_id=9,
                    description=NumberEntityDescription(
                        key="countdown_duration",
                        icon="mdi:timer",
                        native_max_value=2592000,
                        native_min_value=1,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                    ),
                ),
            ],
            "nxquc5lb": [  # Smart water timer - SOP10
                TuyaBLENumberMapping(
                    dp_id=11,
                    description=NumberEntityDescription(
                        key="countdown",
                        icon="mdi:timer",
                        native_max_value=86400,
                        native_min_value=60,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                    ),
                ),
            ],
        },
    ),
    "ms": TuyaBLECategoryNumberMapping(
        products={
            **dict.fromkeys(
                ["6fibxtph", "99gv5nmz"],
                [
                    TuyaBLENumberMapping(
                        dp_id=36,
                        description=NumberEntityDescription(
                            key="auto_lock_time",
                            icon="mdi:lock-clock",
                            native_max_value=1800,
                            native_min_value=0,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            native_step=1,
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
        },
    ),
    "jtmspro": TuyaBLECategoryNumberMapping(
        products={
            "6fibxtph": [  # Primebras Athenas Lock
                TuyaBLENumberMapping(
                    dp_id=36,
                    description=NumberEntityDescription(
                        key="auto_lock_time",
                        icon="mdi:lock-clock",
                        native_max_value=1800,
                        native_min_value=0,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
            "djrqe0q6": [  # Smart Lock C-014S
                TuyaBLENumberMapping(
                    dp_id=36,
                    description=NumberEntityDescription(
                        key="auto_lock_time",
                        icon="mdi:lock-clock",
                        native_max_value=600,
                        native_min_value=3,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
            "dappsdq4": [  # 8052F66 Smart Lock
                TuyaBLENumberMapping(
                    dp_id=36,
                    description=NumberEntityDescription(
                        key="auto_lock_time",
                        icon="mdi:lock-clock",
                        native_max_value=20,
                        native_min_value=5,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
            **dict.fromkeys(
                [
                    "stugc8dl",
                    "xicdxood",
                ],
                [
                    TuyaBLENumberMapping(
                        dp_id=27,
                        description=NumberEntityDescription(
                            key="doorbell_volume",
                            icon="mdi:volume-high",
                            native_max_value=100,
                            native_min_value=0,
                            native_unit_of_measurement=PERCENTAGE,
                            native_step=1,
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLENumberMapping(
                        dp_id=36,
                        description=NumberEntityDescription(
                            key="auto_lock_time",
                            icon="mdi:lock-clock",
                            native_max_value=180,
                            native_min_value=10,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            native_step=10,
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
            "yfqp0shy": [
                TuyaBLENumberMapping(
                    dp_id=36,
                    description=NumberEntityDescription(
                        key="auto_lock_time",
                        icon="mdi:lock-clock",
                        native_max_value=1800,
                        native_min_value=0,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
        },
    ),
    "cl": TuyaBLECategoryNumberMapping(
        products={
            **dict.fromkeys(
                ["4pbr8eig", "qqdxfdht", "kcy0x4pi", "vlwf3ud6"],
                [
                    TuyaBLENumberMapping(
                        dp_id=105,
                        description=NumberEntityDescription(
                            key="cover_speed",
                            icon="mdi:speedometer",
                            native_max_value=40,
                            native_min_value=1,
                            native_step=1,
                            mode=NumberMode.BOX,
                        ),
                    )
                ],
            )
        },
    ),
    "dj": TuyaBLECategoryNumberMapping(
        products={
            "bpqbwf8y": [  # LED BULB B509Z2
                TuyaBLENumberMapping(
                    dp_id=0,
                    description=NumberEntityDescription(
                        key="countdown",
                        icon="mdi:timer",
                        native_max_value=86400,
                        native_min_value=0,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                    ),
                ),
            ],
            "c2twgywo": [  # MiBoxer BS64 stair controller (ranges assumed)
                TuyaBLENumberMapping(
                    dp_id=103,  # in 0.1 s units
                    coefficient=10.0,
                    description=NumberEntityDescription(
                        key="step_time",
                        icon="mdi:stairs",
                        native_max_value=10,
                        native_min_value=0.1,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=0.1,
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
                TuyaBLENumberMapping(
                    dp_id=105,
                    description=NumberEntityDescription(
                        key="off_delay",
                        icon="mdi:timer-outline",
                        native_max_value=600,
                        native_min_value=1,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        native_step=1,
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
        },
    ),
    "swtz": TuyaBLECategoryNumberMapping(
        products={
            "o3nnpkat": [
                # Probe target temperatures
                *[
                    TuyaBLENumberMapping(
                        dp_id=dp_id,
                        description=NumberEntityDescription(
                            key=f"probe_{probe}_target_temperature",
                            device_class=NumberDeviceClass.TEMPERATURE,
                            icon="mdi:thermometer-check",
                            native_min_value=-30.0,
                            native_max_value=300.0,
                            native_step=1.0,
                            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        ),
                        coefficient=10.0,
                        default_to_minimum=False,
                    )
                    for probe, dp_id in enumerate((10, 11, 12, 13, 36, 37), start=1)
                ],
                # Runtime timing agrees with the Tuya schema: raw values are
                # whole minutes. Do not scale reads or writes by 60.
                *[
                    TuyaBLENumberMapping(
                        dp_id=dp_id,
                        description=NumberEntityDescription(
                            key=f"probe_{probe}_countdown",
                            device_class=NumberDeviceClass.DURATION,
                            icon="mdi:timer",
                            native_min_value=0,
                            native_max_value=1440,
                            native_step=1,
                            native_unit_of_measurement=UnitOfTime.MINUTES,
                        ),
                        is_available=is_probe_available,
                        publish_on_change=True,
                        default_to_minimum=False,
                    )
                    for probe, dp_id in enumerate((24, 25, 26, 27, 40, 41), start=1)
                ],
            ],
        },
    ),
    "gcj": TuyaBLECategoryNumberMapping(
        products={
            "9hdajpiw": [
                TuyaBLENumberMapping(
                    dp_id=139,  # RainTimedelay
                    dp_type=TuyaBLEDataPointType.DT_RAW,
                    description=NumberEntityDescription(
                        key="rain_delay_time",
                        icon="mdi:weather-rainy",
                        device_class=NumberDeviceClass.DURATION,
                        native_max_value=120,
                        native_min_value=10,
                        native_step=5,
                        native_unit_of_measurement=UnitOfTime.MINUTES,
                        entity_category=EntityCategory.CONFIG,
                    ),
                    getter=get_parkside_rain_delay_time,
                    setter=set_parkside_rain_delay_time,
                    is_available=is_parkside_rain_delay_read,
                ),
                TuyaBLENumberMapping(
                    dp_id=105,  # MachineWorktime
                    description=NumberEntityDescription(
                        key="work_time",
                        icon="mdi:timer",
                        device_class=NumberDeviceClass.DURATION,
                        # The device model declares a range of 1 to 99, but
                        # documents 1 to 24 as the usable range.
                        native_max_value=24,
                        native_min_value=1,
                        native_step=1,
                        native_unit_of_measurement=UnitOfTime.HOURS,
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
        },
    ),
}


def get_mapping_by_device(device: TuyaBLEDevice) -> list[TuyaBLECategoryNumberMapping]:
    category = mapping.get(device.category)
    if category is not None and category.products is not None:
        product_mapping = category.products.get(device.product_id)
        if product_mapping is not None:
            return product_mapping
        if category.mapping is not None:
            return category.mapping

    return []


class TuyaBLENumber(TuyaBLEEntity, NumberEntity):
    """Representation of a Tuya BLE Number."""

    platform = Platform.NUMBER

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: DataUpdateCoordinator,
        device: TuyaBLEDevice,
        product: TuyaBLEProductInfo,
        mapping: TuyaBLENumberMapping,
    ) -> None:
        super().__init__(hass, coordinator, device, product, mapping.description)
        self._mapping = mapping
        self._attr_mode = mapping.mode
        self._last_published_state: tuple[bool, float | None] | None = None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Suppress unchanged reports for numbers that opt into this behavior."""
        if self._mapping.publish_on_change:
            available = self.available
            state = (available, self.native_value if available else None)
            if state == self._last_published_state:
                return
            self._last_published_state = state
        super()._handle_coordinator_update()

    @property
    def native_value(self) -> float | None:
        """Return the entity value to represent the entity state."""
        if self._mapping.getter:
            return self._mapping.getter(self, self._product)

        datapoint = self._device.datapoints[self._mapping.dp_id]
        if datapoint:
            return datapoint.value / self._mapping.coefficient

        if self._mapping.default_to_minimum:
            return self._mapping.description.native_min_value
        return None

    def set_native_value(self, value: float) -> None:
        """Set new value."""
        if self._mapping.setter:
            self._mapping.setter(self, self._product, value)
            return
        int_value = int(value * self._mapping.coefficient)
        datapoint = self._device.datapoints.get_or_create(
            self._mapping.dp_id,
            TuyaBLEDataPointType.DT_VALUE,
            int(int_value),
        )
        if datapoint:
            self._hass.create_task(datapoint.set_value(int_value))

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
    entities: list[TuyaBLENumber] = []
    for mapping in mappings:
        if mapping.force_add or data.device.datapoints.has_id(
            mapping.dp_id, mapping.dp_type
        ):
            entities.append(
                TuyaBLENumber(
                    hass,
                    data.coordinator,
                    data.device,
                    data.product,
                    mapping,
                )
            )
    async_add_entities(entities)
