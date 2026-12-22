"""The Tuya BLE integration."""

from __future__ import annotations

from dataclasses import dataclass, field

import logging
from typing import Any, Callable

from homeassistant.components.switch import (
    SwitchEntityDescription,
    SwitchEntity,
    SwitchDeviceClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN, DPType
from .devices import (
    SMART_PLUG_CATEGORIES,
    SMART_PLUG_SWITCH_CODES,
    TuyaBLEData,
    TuyaBLEEntity,
    TuyaBLEProductInfo,
    find_writable_function,
    is_energy_plug,
)
from .tuya_ble import TuyaBLEDataPointType, TuyaBLEDevice

_LOGGER = logging.getLogger(__name__)


TuyaBLESwitchGetter = (
    Callable[["TuyaBLESwitch", TuyaBLEProductInfo], bool | None] | None
)


TuyaBLESwitchIsAvailable = Callable[["TuyaBLESwitch", TuyaBLEProductInfo], bool] | None


TuyaBLESwitchSetter = Callable[["TuyaBLESwitch", TuyaBLEProductInfo, bool], None] | None


@dataclass
class TuyaBLESwitchMapping:
    """Model a DP, description and default values"""

    dp_id: int
    description: SwitchEntityDescription
    force_add: bool = True
    dp_type: TuyaBLEDataPointType | None = None
    bitmap_mask: bytes | None = None
    is_available: TuyaBLESwitchIsAvailable = None
    getter: TuyaBLESwitchGetter = None
    setter: TuyaBLESwitchSetter = None
    restore_state: bool = False


def is_fingerbot_in_program_mode(
    self: TuyaBLESwitch, product: TuyaBLEProductInfo
) -> bool:
    result: bool = True
    if product.fingerbot:
        datapoint = self._device.datapoints[product.fingerbot.mode]
        if datapoint:
            result = datapoint.value == 2
    return result


def is_fingerbot_in_switch_mode(
    self: TuyaBLESwitch, product: TuyaBLEProductInfo
) -> bool:
    result: bool = True
    if product.fingerbot:
        datapoint = self._device.datapoints[product.fingerbot.mode]
        if datapoint:
            result = datapoint.value == 1
    return result


def is_water_valve_in_switch_mode(
    self: TuyaBLESwitch, product: TuyaBLEProductInfo
) -> bool:
    result: bool = False
    if product.watervalve:
        result = True
    return result


def get_fingerbot_program_repeat_forever(
    self: TuyaBLESwitch, product: TuyaBLEProductInfo
) -> bool | None:
    result: bool | None = None
    if product.fingerbot and product.fingerbot.program:
        datapoint = self._device.datapoints[product.fingerbot.program]
        if datapoint and isinstance(datapoint.value, bytes):
            repeat_count = int.from_bytes(datapoint.value[0:2], "big")
            result = repeat_count == 0xFFFF
    return result


def set_fingerbot_program_repeat_forever(
    self: TuyaBLESwitch, product: TuyaBLEProductInfo, value: bool
) -> None:
    if product.fingerbot and product.fingerbot.program:
        datapoint = self._device.datapoints[product.fingerbot.program]
        if datapoint and isinstance(datapoint.value, bytes):
            new_value = (
                int.to_bytes(0xFFFF if value else 1, 2, "big") + datapoint.value[2:]
            )
            self._hass.create_task(datapoint.set_value(new_value))


def get_inverted_switch(self: TuyaBLESwitch, product: TuyaBLEProductInfo) -> bool:
    """Represent CBF02V2's reported false (pressed) state as on."""
    datapoint = self._device.datapoints[self._mapping.dp_id]
    return not bool(datapoint.value) if datapoint else False


def set_inverted_switch(
    self: TuyaBLESwitch, product: TuyaBLEProductInfo, value: bool
) -> None:
    """Write the CBF02V2 actuator state with inverted polarity."""
    datapoint = self._device.datapoints.get_or_create(
        self._mapping.dp_id,
        TuyaBLEDataPointType.DT_BOOL,
        not value,
    )
    if datapoint:
        self._hass.create_task(datapoint.set_value(not value))


def set_16wgjvck_water_valve(
    self: TuyaBLESwitch, product: TuyaBLEProductInfo, value: bool
) -> None:
    if value:
        # Read the set timer beforehand (DP 15 = use_time or DP 11 = countdown).
        dp_11_val = 60
        dp15 = self._device.datapoints[15]
        dp11 = self._device.datapoints[11]
        if dp15 and dp15.value:
            dp_11_val = int(dp15.value)
        elif dp11 and dp11.value:
            dp_11_val = int(dp11.value)
        if dp_11_val <= 0:
            dp_11_val = 60
        # Read the set valve opening (DP 2)
        dp_2_val = 100
        dp2 = self._device.datapoints[2]
        if dp2 and dp2.value is not None:
            dp_2_val = int(dp2.value)
        if dp_2_val <= 0:
            dp_2_val = 100

        # Create the data points in the cache IF they haven't already been sent by the device,
        # so that "set_multiple_values" doesn't simply ignore them.
        self._device.datapoints.get_or_create(1, TuyaBLEDataPointType.DT_BOOL, True)
        self._device.datapoints.get_or_create(
            2, TuyaBLEDataPointType.DT_VALUE, dp_2_val
        )
        self._device.datapoints.get_or_create(
            11, TuyaBLEDataPointType.DT_VALUE, dp_11_val
        )

        # Atomic Multi-Datapoint Payload for turning on
        dp_updates = {
            1: True,
            2: dp_2_val,
            11: dp_11_val,
        }
        self._hass.create_task(self._device.set_multiple_values(dp_updates))
    else:
        # Just turn off the switch
        self._device.datapoints.get_or_create(1, TuyaBLEDataPointType.DT_BOOL, False)
        self._hass.create_task(self._device.set_multiple_values({1: False}))


@dataclass
class TuyaBLEFingerbotSwitchMapping(TuyaBLESwitchMapping):
    description: SwitchEntityDescription = field(
        default_factory=lambda: SwitchEntityDescription(
            key="switch",
        )
    )
    is_available: TuyaBLESwitchIsAvailable = is_fingerbot_in_switch_mode


@dataclass
class TuyaBLEWaterValveSwitchMapping(TuyaBLESwitchMapping):
    description: SwitchEntityDescription = field(
        default_factory=lambda: SwitchEntityDescription(
            key="water_valve",
        )
    )
    is_available: TuyaBLESwitchIsAvailable = is_water_valve_in_switch_mode


@dataclass
class TuyaLockMotorStateMapping(TuyaBLESwitchMapping):
    description: SwitchEntityDescription = field(
        default_factory=lambda: SwitchEntityDescription(
            key="lock_motor_state",
        )
    )


@dataclass
class TuyaBLEWaterValveWeatherSwitchMapping(TuyaBLESwitchMapping):
    description: SwitchEntityDescription = field(
        default_factory=lambda: SwitchEntityDescription(
            key="weather_switch",
            icon="mdi:cloud-question",
        )
    )


@dataclass
class TuyaBLEReversePositionsMapping(TuyaBLESwitchMapping):
    description: SwitchEntityDescription = field(
        default_factory=lambda: SwitchEntityDescription(
            key="reverse_positions",
            icon="mdi:arrow-up-down-bold",
            entity_category=EntityCategory.CONFIG,
        )
    )
    is_available: TuyaBLESwitchIsAvailable = is_fingerbot_in_switch_mode


def _parkside_rain_delay(self: TuyaBLESwitch) -> bytes | None:
    """Return the rain delay payload once the mower has reported it."""
    datapoint = self._device.datapoints[self._mapping.dp_id]
    value = datapoint.value if datapoint else None
    if isinstance(value, (bytes, bytearray)) and len(value) >= 2:
        return bytes(value)

    return None


def is_parkside_rain_delay_read(
    self: TuyaBLESwitch,
    product: TuyaBLEProductInfo,
) -> bool:
    """Report available once the payload is known.

    The switch and the delay share one payload, so neither may be written
    before the mower has reported the byte the other one owns.
    """
    return _parkside_rain_delay(self) is not None


def get_parkside_rain_delay(
    self: TuyaBLESwitch,
    product: TuyaBLEProductInfo,
) -> bool | None:
    """Read the switch from the first byte of the rain delay DP."""
    payload = _parkside_rain_delay(self)

    return bool(payload[0]) if payload else None


def set_parkside_rain_delay(
    self: TuyaBLESwitch,
    product: TuyaBLEProductInfo,
    value: bool,
) -> None:
    """Write the switch, keeping the delay held in the second byte."""
    payload = _parkside_rain_delay(self)
    if payload is None:
        return

    datapoint = self._device.datapoints.get_or_create(
        self._mapping.dp_id,
        TuyaBLEDataPointType.DT_RAW,
        b"",
    )
    self._hass.create_task(datapoint.set_value(bytes([int(value), payload[1]])))


@dataclass
class TuyaBLECategorySwitchMapping:
    """Models a dict of products and their mappings"""

    products: dict[str, list[TuyaBLESwitchMapping]] | None = None
    mapping: list[TuyaBLESwitchMapping] | None = None


# Pool skimmer V1T (ycjqr / etyv1vi5): DP 5 enum reports the real run state
# (2 = cleaning, 1 = paused).
def get_skimmer_running(
    self: TuyaBLESwitch, product: TuyaBLEProductInfo
) -> bool | None:
    datapoint = self._device.datapoints[5]
    if datapoint is None or datapoint.value is None:
        return None
    return int(datapoint.value) == 2


def set_skimmer_running(
    self: TuyaBLESwitch, product: TuyaBLEProductInfo, value: bool
) -> None:
    # DP 4 (direction_control) = 4 "stop" TOGGLES pause/run, like the pause
    # button of the remote, so it must only be sent while running.
    # DP 3 is the work mode: 0 = auto, 1 = manual. Writing auto resumes cleaning.
    # Idempotent: only send a command when the reported state (DP 5) differs.
    running = get_skimmer_running(self, product)
    if value:
        if running is True:
            return
        datapoint = self._device.datapoints.get_or_create(
            3, TuyaBLEDataPointType.DT_ENUM, 0
        )
        if datapoint:
            self._hass.create_task(datapoint.set_value(0))
    else:
        if running is not True:
            return
        datapoint = self._device.datapoints.get_or_create(
            4, TuyaBLEDataPointType.DT_ENUM, 4
        )
        if datapoint:
            self._hass.create_task(datapoint.set_value(4))


mapping: dict[str, TuyaBLECategorySwitchMapping] = {
    "sfkzq": TuyaBLECategorySwitchMapping(
        products={
            **dict.fromkeys(
                ["0axr5s0b", "46zia2nz", "1fcnd8xk", "e1poaiwa", "d4vpmigg"],
                [
                    TuyaBLESwitchMapping(
                        dp_id=1,
                        description=SwitchEntityDescription(
                            key="water_valve",
                            entity_registry_enabled_default=True,
                        ),
                    ),
                ],
            ),
            "ldcdnigc": [
                TuyaBLESwitchMapping(
                    dp_id=1,
                    description=SwitchEntityDescription(
                        key="water_valve",
                        icon="mdi:valve",
                    ),
                ),
            ],
            "ojrvmfkk": [
                # Valve 1 (z1) switch - DP 1
                TuyaBLESwitchMapping(
                    dp_id=1,
                    description=SwitchEntityDescription(
                        key="water_valve_z1",
                        icon="mdi:valve",
                        entity_registry_enabled_default=True,
                    ),
                ),
                # Use weather switch - DP 14
                TuyaBLESwitchMapping(
                    dp_id=14,
                    description=SwitchEntityDescription(
                        key="weather_switch",
                        icon="mdi:weather-cloudy",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
                # Valve 2 (z2) switch - DP 121
                TuyaBLESwitchMapping(
                    dp_id=121,
                    description=SwitchEntityDescription(
                        key="water_valve_z2",
                        icon="mdi:valve",
                        entity_registry_enabled_default=True,
                    ),
                ),
            ],
            "16wgjvck": [  # Aldi/Ferrex Smart Water Valve
                TuyaBLESwitchMapping(
                    dp_id=1,
                    description=SwitchEntityDescription(
                        key="water_valve",
                        icon="mdi:valve",
                    ),
                    setter=set_16wgjvck_water_valve,
                ),
            ],
            "tqzkwarw": [  # HCT-611 Water Timer
                TuyaBLESwitchMapping(
                    dp_id=1,
                    description=SwitchEntityDescription(
                        key="water_valve",
                        icon="mdi:valve",
                    ),
                ),
                TuyaBLEWaterValveWeatherSwitchMapping(dp_id=14),
            ],
            "8t5hebn0": [  # MoistenLand Water Timer
                TuyaBLESwitchMapping(
                    dp_id=1,
                    description=SwitchEntityDescription(
                        key="water_valve",
                        icon="mdi:valve",
                        entity_registry_enabled_default=True,
                    ),
                ),
            ],
            **dict.fromkeys(
                ["nxquc5lb", "svhikeyq"],
                [  # Smart water timer - SOP10
                    TuyaBLEWaterValveSwitchMapping(dp_id=1),
                    TuyaBLEWaterValveWeatherSwitchMapping(dp_id=14),
                ],
            ),
        },
    ),
    "wkf": TuyaBLECategorySwitchMapping(
        products={
            **dict.fromkeys(
                [
                    "llflaywg",
                ],  # Thermostatic Radiator Valve
                [
                    TuyaBLESwitchMapping(
                        dp_id=8,
                        description=SwitchEntityDescription(
                            key="window_check",
                            icon="mdi:window-closed",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=10,
                        description=SwitchEntityDescription(
                            key="antifreeze",
                            icon="mdi:snowflake-off",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=40,
                        description=SwitchEntityDescription(
                            key="child_lock",
                            icon="mdi:account-lock",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=130,
                        description=SwitchEntityDescription(
                            key="water_scale_proof",
                            icon="mdi:water-check",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=107,
                        description=SwitchEntityDescription(
                            key="programming_mode",
                            icon="mdi:calendar-edit",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=108,
                        description=SwitchEntityDescription(
                            key="programming_switch",
                            icon="mdi:calendar-clock",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
        },
    ),
    "co2bj": TuyaBLECategorySwitchMapping(
        products={
            **dict.fromkeys(
                ["59s19z5m", "wmb2xzj6"],  # CO2 Detector
                [
                    TuyaBLESwitchMapping(
                        dp_id=11,
                        description=SwitchEntityDescription(
                            key="carbon_dioxide_severely_exceed_alarm",
                            icon="mdi:molecule-co2",
                            entity_category=EntityCategory.CONFIG,
                            entity_registry_enabled_default=False,
                        ),
                        bitmap_mask=b"\x01",
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=11,
                        description=SwitchEntityDescription(
                            key="low_battery_alarm",
                            icon="mdi:battery-alert",
                            entity_category=EntityCategory.CONFIG,
                            entity_registry_enabled_default=False,
                        ),
                        bitmap_mask=b"\x02",
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=13,
                        description=SwitchEntityDescription(
                            key="carbon_dioxide_alarm_switch",
                            icon="mdi:molecule-co2",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
        },
    ),
    "jsq": TuyaBLECategorySwitchMapping(
        products={
            "if1nolcm": [
                TuyaBLESwitchMapping(
                    dp_id=1,
                    description=SwitchEntityDescription(
                        key="switch",
                        icon="mdi:power",
                    ),
                ),
                TuyaBLESwitchMapping(
                    dp_id=2,
                    description=SwitchEntityDescription(
                        key="switch_spray",
                        icon="mdi:spray",
                    ),
                ),
            ],
        },
    ),
    "ms": TuyaBLECategorySwitchMapping(
        products={
            "uyf1ewof": [
                TuyaBLESwitchMapping(
                    dp_id=33,
                    description=SwitchEntityDescription(
                        key="automatic_lock",
                        icon="mdi:lock-clock",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
                TuyaBLESwitchMapping(
                    dp_id=46,
                    description=SwitchEntityDescription(
                        key="manual_lock",
                        icon="mdi:lock-plus",
                    ),
                ),
            ],
            **dict.fromkeys(
                [
                    "ludzroix",
                    "isk2p555",
                    "gumrixyt",
                    "sidhzylo",
                    "7a4xvbtt",
                ],  # Smart Lock
                [TuyaLockMotorStateMapping(dp_id=47)],
            ),
            **dict.fromkeys(
                ["uamrw6h3", "mqc2hevy"],
                [
                    TuyaLockMotorStateMapping(dp_id=47),
                    TuyaBLESwitchMapping(
                        dp_id=46,
                        description=SwitchEntityDescription(key="manual_lock"),
                    ),
                ],
            ),
            **dict.fromkeys(
                ["6fibxtph", "99gv5nmz"],
                [
                    TuyaLockMotorStateMapping(dp_id=47),
                    TuyaBLESwitchMapping(
                        dp_id=46,
                        description=SwitchEntityDescription(key="manual_lock"),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=33,
                        description=SwitchEntityDescription(
                            key="automatic_lock",
                            icon="mdi:lock-clock",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
            "a6nttc41": [TuyaLockMotorStateMapping(dp_id=33)],
            "0qxp5u7s": [  # Pulido PLD_P130 Smart Lever Lock
                # DP46 (manual_lock) is not exposed: on this lock it can only
                # lock (off does nothing). Locking is done by the lock entity.
                TuyaBLESwitchMapping(
                    dp_id=33,
                    description=SwitchEntityDescription(
                        key="free_passage_mode",
                        icon="mdi:door-open",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
        }
    ),
    "szjqr": TuyaBLECategorySwitchMapping(
        products={
            **dict.fromkeys(
                ["bo25vaxy"],  # CBF02V2 Finger Robot
                [
                    TuyaBLEFingerbotSwitchMapping(
                        dp_id=1,
                        is_available=None,
                        getter=get_inverted_switch,
                        setter=set_inverted_switch,
                    ),
                ],
            ),
            **dict.fromkeys(
                ["3yqdo5yt", "xhf790if"],  # CubeTouch 1s and II
                [
                    TuyaBLEFingerbotSwitchMapping(dp_id=1),
                    TuyaBLEReversePositionsMapping(dp_id=4),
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
                    TuyaBLEFingerbotSwitchMapping(dp_id=2),
                    TuyaBLEReversePositionsMapping(dp_id=11),
                    TuyaBLESwitchMapping(
                        dp_id=17,
                        description=SwitchEntityDescription(
                            key="manual_control",
                            icon="mdi:gesture-tap-box",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=2,
                        description=SwitchEntityDescription(
                            key="program",
                            icon="mdi:repeat",
                        ),
                        is_available=is_fingerbot_in_program_mode,
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=121,
                        description=SwitchEntityDescription(
                            key="program_repeat_forever",
                            icon="mdi:repeat",
                            entity_category=EntityCategory.CONFIG,
                        ),
                        getter=get_fingerbot_program_repeat_forever,
                        is_available=is_fingerbot_in_program_mode,
                        setter=set_fingerbot_program_repeat_forever,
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
                    TuyaBLEFingerbotSwitchMapping(dp_id=2),
                    TuyaBLEReversePositionsMapping(dp_id=11),
                ],
            ),
            "yn4x5fa7": [
                TuyaBLEFingerbotSwitchMapping(dp_id=1),
                TuyaBLEReversePositionsMapping(dp_id=6),
            ],
        },
    ),
    "jtmspro": TuyaBLECategorySwitchMapping(
        products={
            "6fibxtph": [  # Primebras Athenas Lock
                TuyaLockMotorStateMapping(dp_id=47),
                TuyaBLESwitchMapping(
                    dp_id=46,
                    description=SwitchEntityDescription(key="manual_lock"),
                ),
                TuyaBLESwitchMapping(
                    dp_id=33,
                    description=SwitchEntityDescription(
                        key="automatic_lock",
                        icon="mdi:lock-clock",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
            "djrqe0q6": [  # Smart Lock C-014S
                TuyaBLESwitchMapping(
                    dp_id=33,
                    description=SwitchEntityDescription(
                        key="automatic_lock",
                        icon="mdi:lock-clock",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
            "dappsdq4": [  # 8052F66 Smart Lock
                TuyaBLESwitchMapping(
                    dp_id=33,
                    description=SwitchEntityDescription(
                        key="automatic_lock",
                        icon="mdi:lock-clock",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
            **dict.fromkeys(
                [
                    "y2yaegze",
                    "qcrilcpr",
                    "tkbdvrzr",
                ],
                [
                    TuyaBLESwitchMapping(
                        dp_id=33,
                        description=SwitchEntityDescription(
                            key="automatic_lock",
                            icon="mdi:lock-clock",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
            **dict.fromkeys(
                [
                    "stugc8dl",
                    "xicdxood",
                ],
                [
                    TuyaBLESwitchMapping(
                        dp_id=33,
                        description=SwitchEntityDescription(
                            key="automatic_lock",
                            icon="mdi:lock-clock",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
            "kholoaew": [  # Smart Lock
                TuyaBLESwitchMapping(
                    dp_id=33,
                    description=SwitchEntityDescription(
                        key="automatic_lock",
                        icon="mdi:lock-clock",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
            "ajk32biq": [
                TuyaBLESwitchMapping(
                    dp_id=33,
                    description=SwitchEntityDescription(
                        key="automatic_lock",
                        icon="mdi:lock-clock",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
                TuyaBLESwitchMapping(
                    dp_id=46,
                    description=SwitchEntityDescription(
                        key="manual_lock",
                        icon="mdi:lock-plus",
                    ),
                ),
            ],
            "yfqp0shy": [
                TuyaLockMotorStateMapping(dp_id=47),
                TuyaBLESwitchMapping(
                    dp_id=46,
                    description=SwitchEntityDescription(
                        key="manual_lock",
                        icon="mdi:lock-plus",
                    ),
                ),
                TuyaBLESwitchMapping(
                    dp_id=33,
                    description=SwitchEntityDescription(
                        key="automatic_lock",
                        icon="mdi:lock-clock",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
        }
    ),
    "kg": TuyaBLECategorySwitchMapping(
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
                    TuyaBLEFingerbotSwitchMapping(dp_id=1),
                    TuyaBLEReversePositionsMapping(dp_id=104),
                    TuyaBLESwitchMapping(
                        dp_id=107,
                        description=SwitchEntityDescription(
                            key="manual_control",
                            icon="mdi:gesture-tap-box",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=1,
                        description=SwitchEntityDescription(
                            key="program",
                            icon="mdi:repeat",
                        ),
                        is_available=is_fingerbot_in_program_mode,
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=109,
                        description=SwitchEntityDescription(
                            key="program_repeat_forever",
                            icon="mdi:repeat",
                            entity_category=EntityCategory.CONFIG,
                        ),
                        getter=get_fingerbot_program_repeat_forever,
                        is_available=is_fingerbot_in_program_mode,
                        setter=set_fingerbot_program_repeat_forever,
                    ),
                ],
            ),
            "4ctjfrzq": [
                TuyaBLESwitchMapping(
                    dp_id=1,
                    description=SwitchEntityDescription(
                        key="switch",
                    ),
                ),
            ],
        },
    ),
    "wk": TuyaBLECategorySwitchMapping(
        products={
            **dict.fromkeys(
                [
                    "drlajpqc",
                    "nhj2j7su",
                    "zmachryv",
                ],  # Thermostatic Radiator Valve
                [
                    TuyaBLESwitchMapping(
                        dp_id=8,
                        description=SwitchEntityDescription(
                            key="window_check",
                            icon="mdi:window-closed",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=10,
                        description=SwitchEntityDescription(
                            key="antifreeze",
                            icon="mdi:snowflake-off",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=40,
                        description=SwitchEntityDescription(
                            key="child_lock",
                            icon="mdi:account-lock",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=130,
                        description=SwitchEntityDescription(
                            key="water_scale_proof",
                            icon="mdi:water-check",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=107,
                        description=SwitchEntityDescription(
                            key="programming_mode",
                            icon="mdi:calendar-edit",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=108,
                        description=SwitchEntityDescription(
                            key="programming_switch",
                            icon="mdi:calendar-clock",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
        },
    ),
    "wsdcg": TuyaBLECategorySwitchMapping(
        products={
            **dict.fromkeys(
                ["ojzlzzsw"],  # Soil moisture sensor
                [
                    TuyaBLESwitchMapping(
                        dp_id=21,
                        description=SwitchEntityDescription(
                            key="switch",
                            icon="mdi:thermometer",
                            entity_category=EntityCategory.CONFIG,
                            entity_registry_enabled_default=False,
                        ),
                    ),
                ],
            ),
        },
    ),
    "ggq": TuyaBLECategorySwitchMapping(
        products={
            "6pahkcau": [  # Irrigation computer PARKSIDE PPB A1
                TuyaBLESwitchMapping(
                    dp_id=1,
                    description=SwitchEntityDescription(
                        key="water_valve",
                        entity_registry_enabled_default=True,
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
                    TuyaBLESwitchMapping(
                        dp_id=105,
                        description=SwitchEntityDescription(
                            key="water_valve_z1",
                            name="CH1 Valve",
                            entity_registry_enabled_default=True,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=104,
                        description=SwitchEntityDescription(
                            key="water_valve_z2",
                            name="CH2 Valve",
                            entity_registry_enabled_default=True,
                        ),
                    ),
                ],
            ),
        },
    ),
    "dcb": TuyaBLECategorySwitchMapping(
        products={
            **dict.fromkeys(
                [
                    "ajrhf1aj",
                    "z5ztlw3k",
                    "vllfabvs",
                    "fay1puxy",
                ],
                [  # PARKSIDE Smart battery
                    TuyaBLESwitchMapping(
                        dp_id=12,
                        description=SwitchEntityDescription(
                            key="upper_temp_switch",
                            icon="mdi:thermometer-chevron-up",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=22,
                        description=SwitchEntityDescription(
                            key="security_switch",
                            icon="mdi:shield-lock-outline",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=155,
                        description=SwitchEntityDescription(
                            key="kick_back_switch",
                            icon="mdi:car-esp",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=163,
                        description=SwitchEntityDescription(
                            key="lamp_switch",
                            device_class=SwitchDeviceClass.SWITCH,
                            icon="mdi:lightbulb",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=170,
                        description=SwitchEntityDescription(
                            key="cw_or_ccw_control",
                            icon="mdi:rotate-right",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=185,
                        description=SwitchEntityDescription(
                            key="laser_switch",
                            icon="mdi:laser-pointer",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                    TuyaBLESwitchMapping(
                        dp_id=186,
                        description=SwitchEntityDescription(
                            key="laser_pulse_switch",
                            icon="mdi:pulse",
                            entity_category=EntityCategory.CONFIG,
                        ),
                    ),
                ],
            ),
        },
    ),
    "ycjqr": TuyaBLECategorySwitchMapping(
        products={
            "etyv1vi5": [  # Pool skimmer robot V1T
                TuyaBLESwitchMapping(
                    dp_id=5,
                    getter=get_skimmer_running,
                    setter=set_skimmer_running,
                    description=SwitchEntityDescription(
                        key="skimmer_cleaning",
                        icon="mdi:pool",
                    ),
                ),
            ],
        },
    ),
    "ccjqr": TuyaBLECategorySwitchMapping(
        products={
            "pnxl0r3l": [  # Window Cleaner Robot
                TuyaBLESwitchMapping(
                    dp_id=1,
                    description=SwitchEntityDescription(
                        key="window_cleaner_switch",
                        icon="mdi:window-open",
                        device_class=SwitchDeviceClass.SWITCH,
                    ),
                ),
                TuyaBLESwitchMapping(
                    dp_id=103,
                    description=SwitchEntityDescription(
                        key="water_auto",
                        icon="mdi:water-auto",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
        },
    ),
    "gcj": TuyaBLECategorySwitchMapping(
        products={
            "9hdajpiw": [
                # Generic Tuya vacuum switch, superseded by DP 115 on this
                # mower, so it is disabled by default.
                TuyaBLESwitchMapping(
                    dp_id=2,  # switch_go
                    dp_type=TuyaBLEDataPointType.DT_BOOL,
                    description=SwitchEntityDescription(
                        key="switch_go",
                        icon="mdi:mower",
                        entity_registry_enabled_default=False,
                    ),
                ),
                TuyaBLESwitchMapping(
                    dp_id=139,  # RainTimedelay, the switch in its first byte
                    dp_type=TuyaBLEDataPointType.DT_RAW,
                    description=SwitchEntityDescription(
                        key="rain_delay",
                        icon="mdi:weather-rainy",
                        entity_category=EntityCategory.CONFIG,
                    ),
                    getter=get_parkside_rain_delay,
                    setter=set_parkside_rain_delay,
                    is_available=is_parkside_rain_delay_read,
                ),
                TuyaBLESwitchMapping(
                    dp_id=104,  # MachineRainMode
                    description=SwitchEntityDescription(
                        key="rain_mode",
                        icon="mdi:weather-pouring",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
                TuyaBLESwitchMapping(
                    dp_id=118,  # HedgehogPROT
                    description=SwitchEntityDescription(
                        key="hedgehog_protection",
                        icon="mdi:paw",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
                TuyaBLESwitchMapping(
                    dp_id=121,  # backwardbladestop
                    description=SwitchEntityDescription(
                        key="backward_blade_stop",
                        icon="mdi:saw-blade",
                        entity_category=EntityCategory.CONFIG,
                    ),
                ),
            ],
        },
    ),
    "mt": TuyaBLECategorySwitchMapping(
        products={},
        mapping=[  # Smart toilet / bidet seat (e.g. TopToilet Luxe Silver Connect V2)
            TuyaBLESwitchMapping(
                dp_id=1,
                description=SwitchEntityDescription(
                    key="switch",
                    icon="mdi:power",
                ),
            ),
            TuyaBLESwitchMapping(
                dp_id=6,
                description=SwitchEntityDescription(
                    key="deodorization",
                    icon="mdi:air-filter",
                ),
            ),
            TuyaBLESwitchMapping(
                dp_id=8,
                description=SwitchEntityDescription(
                    key="night_light",
                    icon="mdi:lightbulb-night",
                ),
            ),
            TuyaBLESwitchMapping(
                dp_id=10,
                description=SwitchEntityDescription(
                    key="economy_mode",
                    icon="mdi:leaf",
                ),
            ),
            TuyaBLESwitchMapping(
                dp_id=11,
                description=SwitchEntityDescription(
                    key="auto_lid",
                    icon="mdi:toilet",
                    entity_category=EntityCategory.CONFIG,
                ),
            ),
        ],
    ),
}


def get_mapping_by_device(device: TuyaBLEDevice) -> list[TuyaBLECategorySwitchMapping]:
    """Lookup mapping for a given device"""
    category = mapping.get(device.category)
    if category is not None and category.products is not None:
        product_mapping = category.products.get(device.product_id)
        if product_mapping is not None:
            return product_mapping
        if category.mapping is not None:
            return category.mapping

    if device.category not in SMART_PLUG_CATEGORIES:
        return []
    return get_energy_plug_mapping(device)


def get_energy_plug_mapping(device: TuyaBLEDevice) -> list[TuyaBLESwitchMapping]:
    """Expose the switch of a socket with metering that has no static mapping.

    The data point comes from the device description itself, so a smart plug
    works whatever product id it is sold under and no wrong data point can be
    written. Only the switch is exposed: the metering data points such a device
    declares are never reported over Bluetooth, so no metering entities are
    created for them.
    """
    if not is_energy_plug(device):
        return []
    function = find_writable_function(device, SMART_PLUG_SWITCH_CODES)
    if function is None or function.type != DPType.BOOLEAN:
        return []
    return [
        TuyaBLESwitchMapping(
            dp_id=function.dp_id,
            dp_type=TuyaBLEDataPointType.DT_BOOL,
            description=SwitchEntityDescription(
                key="switch",
                device_class=SwitchDeviceClass.OUTLET,
                icon="mdi:power-socket",
            ),
            # A socket keeps its relay closed while Home Assistant restarts and
            # the device only reports the data point when it changes, so the
            # last known state is restored instead of an invented "off".
            restore_state=True,
        )
    ]


class TuyaBLESwitch(TuyaBLEEntity, SwitchEntity, RestoreEntity):
    """Representation of a Tuya BLE Switch."""

    platform = Platform.SWITCH

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: DataUpdateCoordinator,
        device: TuyaBLEDevice,
        product: TuyaBLEProductInfo,
        mapping: TuyaBLESwitchMapping,
    ) -> None:
        super().__init__(hass, coordinator, device, product, mapping.description)
        self._mapping = mapping

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if not self._mapping.restore_state:
            return
        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state not in (STATE_ON, STATE_OFF):
            return
        self._device.datapoints.get_or_create(
            self._mapping.dp_id,
            TuyaBLEDataPointType.DT_BOOL,
            last_state.state == STATE_ON,
        )

    @property
    def is_on(self) -> bool:
        """Return true if switch is on."""

        if self._mapping.getter:
            return self._mapping.getter(self, self._product)

        datapoint = self._device.datapoints[self._mapping.dp_id]
        if datapoint:
            if (
                datapoint.type
                in [TuyaBLEDataPointType.DT_RAW, TuyaBLEDataPointType.DT_BITMAP]
                and self._mapping.bitmap_mask
            ):
                bitmap_value = bytes(datapoint.value)
                bitmap_mask = self._mapping.bitmap_mask
                for v, m in zip(bitmap_value, bitmap_mask, strict=True):
                    if (v & m) != 0:
                        return True
            else:
                return bool(datapoint.value)
        return False

    def turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        if self._mapping.setter:
            return self._mapping.setter(self, self._product, True)

        new_value: bool | bytes
        if self._mapping.bitmap_mask:
            datapoint = self._device.datapoints.get_or_create(
                self._mapping.dp_id,
                TuyaBLEDataPointType.DT_BITMAP,
                self._mapping.bitmap_mask,
            )
            bitmap_mask = self._mapping.bitmap_mask
            bitmap_value = bytes(datapoint.value)
            new_value = bytes(
                v | m for (v, m) in zip(bitmap_value, bitmap_mask, strict=True)
            )
        else:
            datapoint = self._device.datapoints.get_or_create(
                self._mapping.dp_id,
                TuyaBLEDataPointType.DT_BOOL,
                True,
            )
            new_value = True
        if datapoint:
            self._hass.create_task(datapoint.set_value(new_value))

    def turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        if self._mapping.setter:
            return self._mapping.setter(self, self._product, False)

        new_value: bool | bytes
        if self._mapping.bitmap_mask:
            datapoint = self._device.datapoints.get_or_create(
                self._mapping.dp_id,
                TuyaBLEDataPointType.DT_BITMAP,
                self._mapping.bitmap_mask,
            )
            bitmap_mask = self._mapping.bitmap_mask
            bitmap_value = bytes(datapoint.value)
            new_value = bytes(
                v & ~m for (v, m) in zip(bitmap_value, bitmap_mask, strict=True)
            )
        else:
            datapoint = self._device.datapoints.get_or_create(
                self._mapping.dp_id,
                TuyaBLEDataPointType.DT_BOOL,
                False,
            )
            new_value = False
        if datapoint:
            self._hass.create_task(datapoint.set_value(new_value))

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
    entities: list[TuyaBLESwitch] = []
    for mapping in mappings:
        if mapping.force_add or data.device.datapoints.has_id(
            mapping.dp_id, mapping.dp_type
        ):
            entities.append(
                TuyaBLESwitch(
                    hass,
                    data.coordinator,
                    data.device,
                    data.product,
                    mapping,
                )
            )
    async_add_entities(entities)
