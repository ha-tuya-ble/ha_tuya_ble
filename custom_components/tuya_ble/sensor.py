"""The Tuya BLE integration."""

from __future__ import annotations
from dataclasses import dataclass, field
import logging
from typing import Callable
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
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
from homeassistant.util import dt as dt_util
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from .const import (
    BATTERY_STATE_HIGH,
    BATTERY_STATE_LOW,
    BATTERY_STATE_NORMAL,
    BATTERY_CHARGED,
    BATTERY_CHARGING,
    BATTERY_NOT_CHARGING,
    CO2_LEVEL_ALARM,
    CO2_LEVEL_NORMAL,
    DOMAIN,
    PARKSIDE_MOWER_ERRORS,
    PARKSIDE_MOWER_STATUSES,
    PARKSIDE_MOWER_WARNINGS,
)
from .devices import (
    TuyaBLEData,
    TuyaBLEEntity,
    TuyaBLEProductInfo,
    bth08_probe_connected,
)
from .tuya_ble import TuyaBLEDataPointType, TuyaBLEDevice

_LOGGER = logging.getLogger(__name__)
SIGNAL_STRENGTH_DP_ID = -1
TuyaBLESensorIsAvailable = Callable[["TuyaBLESensor", TuyaBLEProductInfo], bool] | None


@dataclass
class TuyaBLESensorMapping:
    """Model a DP, description and default values"""

    dp_id: int
    description: SensorEntityDescription
    force_add: bool = True
    dp_type: TuyaBLEDataPointType | None = None
    getter: Callable[[TuyaBLESensor], None] | None = None
    coefficient: float = 1.0
    icons: list[str] | None = None
    is_available: TuyaBLESensorIsAvailable = None


@dataclass
class TuyaBLEBatteryMapping(TuyaBLESensorMapping):
    description: SensorEntityDescription = field(
        default_factory=lambda: SensorEntityDescription(
            key="battery",
            device_class=SensorDeviceClass.BATTERY,
            native_unit_of_measurement=PERCENTAGE,
            entity_category=EntityCategory.DIAGNOSTIC,
            state_class=SensorStateClass.MEASUREMENT,
        )
    )


@dataclass
class TuyaBLETemperatureMapping(TuyaBLESensorMapping):
    description: SensorEntityDescription = field(
        default_factory=lambda: SensorEntityDescription(
            key="temperature",
            device_class=SensorDeviceClass.TEMPERATURE,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            state_class=SensorStateClass.MEASUREMENT,
        )
    )


def is_bth08_probe_connected(self: TuyaBLESensor, product: TuyaBLEProductInfo) -> bool:
    """Read probe presence from DP16; temperature DPs retain unplugged readings."""
    return bth08_probe_connected(self._device, self._mapping.dp_id)


def is_co2_alarm_enabled(self: TuyaBLESensor, product: TuyaBLEProductInfo) -> bool:
    """For a given sensor, read the datapoints and determine if co2 alarm is enabled"""
    result: bool = True
    datapoint = self._device.datapoints[13]
    if datapoint:
        result = bool(datapoint.value)
    return result


def battery_enum_getter(self: TuyaBLESensor) -> None:
    """For a given sensor, read the datapoints and determine battery info"""
    datapoint = self._device.datapoints[104]
    if datapoint:
        self._attr_native_value = datapoint.value * 20.0


def bstuokey_battery_getter(self: TuyaBLESensor) -> None:
    """Get battery percentage from string values for BSTUOKEY."""
    datapoint = self._device.datapoints[9]
    if datapoint and datapoint.value is not None:
        self._attr_native_value = {
            "high": 90,
            "medium": 60,
            "low": 30,
            "poweroff": 0,
        }.get(datapoint.value)


# The Parkside mower reports its logs, schedules and zones as raw datapoints.
# The layouts below follow the structures declared by the device model, with
# multi byte integers in network byte order.


def _parkside_entries(self: TuyaBLESensor, size: int) -> list[bytes]:
    """Split the mapped raw DP into its fixed size entries."""
    datapoint = self._device.datapoints[self._mapping.dp_id]
    value = datapoint.value if datapoint else None
    if not isinstance(value, (bytes, bytearray)):
        return []

    return [
        bytes(value[pos : pos + size]) for pos in range(0, len(value) - size + 1, size)
    ]


def _parkside_error_name(index: int) -> str:
    """Name an error by its index in the machine error bitmap."""
    if 0 <= index < len(PARKSIDE_MOWER_ERRORS):
        return PARKSIDE_MOWER_ERRORS[index]

    return str(index)


def _parkside_report(self: TuyaBLESensor, entries: list[dict], key: str) -> None:
    """Report the entry count and expose the entries as an attribute."""
    self._attr_native_value = len(entries)
    self._attr_extra_state_attributes = {key: entries}


def machine_error_log_getter(self: TuyaBLESensor) -> None:
    """Decode DP 111: 10 entries of a uint32 epoch and an error index."""
    entries = []
    for entry in _parkside_entries(self, 5):
        timestamp = int.from_bytes(entry[:4], "big")
        if timestamp == 0:
            continue
        entries.append(
            {
                "time": dt_util.utc_from_timestamp(timestamp).isoformat(),
                "error": _parkside_error_name(entry[4]),
            }
        )
    _parkside_report(self, entries, "errors")


def machine_work_log_getter(self: TuyaBLESensor) -> None:
    """Decode DP 112: 10 entries of a uint32 start, a duration and a mode."""
    modes = {1: "auto_mowing", 2: "spot_mowing"}
    entries = []
    for entry in _parkside_entries(self, 9):
        start = int.from_bytes(entry[:4], "big")
        if start == 0:
            continue
        entries.append(
            {
                "start": dt_util.utc_from_timestamp(start).isoformat(),
                "duration_seconds": int.from_bytes(entry[4:8], "big"),
                "mode": modes.get(entry[8], str(entry[8])),
            }
        )
    _parkside_report(self, entries, "sessions")


def machine_schedule_getter(self: TuyaBLESensor) -> None:
    """Decode DP 110: two slots of eight days, each a weekday and a period.

    Every field other than the weekday holds 0x88 when the slot is unused.
    """
    entries = []
    for entry in _parkside_entries(self, 5):
        weekday, start_hour, start_minute, end_hour, end_minute = entry
        if 0x88 in entry[1:]:
            continue
        entries.append(
            {
                "weekday": weekday,
                "start": f"{start_hour:02d}:{start_minute:02d}",
                "end": f"{end_hour:02d}:{end_minute:02d}",
            }
        )
    _parkside_report(self, entries, "slots")


def machine_zones_getter(self: TuyaBLESensor) -> None:
    """Decode DP 113: five zones of a uint32 passage length and a share."""
    entries = []
    for entry in _parkside_entries(self, 5):
        length = int.from_bytes(entry[:4], "big")
        if length == 0:
            continue
        entries.append(
            {
                "passage_length_m": length,
                "area_share_percent": entry[4],
            }
        )
    _parkside_report(self, entries, "zones")


# Grill thermometers report +/-655350 (+/-65535.0 degrees) on a probe
# temperature datapoint while that probe is unplugged. Report 0 instead
# of the sentinel so history graphs keep a usable Y axis.
PROBE_DISCONNECTED_RAW = 655350
PROBE_RAW_MIN = -1000  # -100.0 degrees
PROBE_RAW_MAX = 10000  # 1000.0 degrees


def probe_temperature_getter(self: TuyaBLESensor) -> None:
    """Read a probe temperature, mapping the "probe unplugged" sentinel to 0."""
    datapoint = self._device.datapoints[self._mapping.dp_id]
    if datapoint is None or datapoint.value is None:
        return
    try:
        raw = int(datapoint.value)
    except (TypeError, ValueError):
        return
    if abs(raw) == PROBE_DISCONNECTED_RAW or not PROBE_RAW_MIN <= raw <= PROBE_RAW_MAX:
        self._attr_native_value = 0.0
    else:
        self._attr_native_value = raw / self._mapping.coefficient


@dataclass
class TuyaBLECategorySensorMapping:
    """Models a dict of products and their mappings"""

    products: dict[str, list[TuyaBLESensorMapping]] | None = None
    mapping: list[TuyaBLESensorMapping] | None = None


@dataclass
class TuyaBLEWorkStateMapping(TuyaBLESensorMapping):
    description: SensorEntityDescription = field(
        default_factory=lambda: SensorEntityDescription(
            key="work_state",
            device_class=SensorDeviceClass.ENUM,
            options=[
                "auto",
                "manual",
                "idle",
            ],
        )
    )


@dataclass
class TuyaBLEAlarmLockStateMapping(TuyaBLESensorMapping):
    description: SensorEntityDescription = field(
        default_factory=lambda: SensorEntityDescription(
            key="alarm_lock",
            device_class=SensorDeviceClass.ENUM,
            options=[
                "wrong_finger",
                "wrong_password",
                "wrong_card",
                "wrong_face",
                "tongue_bad",
                "too_hot",
                "unclosed_time",
                "tongue_not_out",
                "pry",
                "key_in",
                "low_battery",
                "power_off",
                "shock",
                "defense",
            ],
        )
    )


HEATER_SWITCH_DP_ID = 1
HEATER_EXCHANGER_TEMP_DP_ID = 3
HEATER_WORK_STATE_DP_ID = 11
HEATER_WORK_STATES = ["heating"]
HEATER_TEMP_MIN_CHANGE = 5.0
HEATER_TEMP_MAX_INTERVAL = 30.0


def heater_exchanger_temperature_getter(self: TuyaBLESensor) -> None:
    """Heat exchanger temperature of a parking heater.

    Blank while the heater is switched off (the device stops reporting and the
    last value would otherwise stick). While running the device reports about
    once a second, so the value is only updated after a change of at least
    HEATER_TEMP_MIN_CHANGE degrees or HEATER_TEMP_MAX_INTERVAL seconds.
    """
    switch = self._device.datapoints[HEATER_SWITCH_DP_ID]
    if switch is not None and not switch.value:
        self._attr_native_value = None
        self._heater_last_update = None
        return

    datapoint = self._device.datapoints[HEATER_EXCHANGER_TEMP_DP_ID]
    if not datapoint or datapoint.value is None:
        return

    value = float(datapoint.value)
    now = dt_util.utcnow()
    last_update = getattr(self, "_heater_last_update", None)
    previous = self._attr_native_value
    if (
        previous is None
        or last_update is None
        or abs(value - float(previous)) >= HEATER_TEMP_MIN_CHANGE
        or (now - last_update).total_seconds() >= HEATER_TEMP_MAX_INTERVAL
    ):
        self._attr_native_value = value
        self._heater_last_update = now


def heater_work_state_getter(self: TuyaBLESensor) -> None:
    """Work state of a parking heater; unknown codes are shown as state_<n>."""
    datapoint = self._device.datapoints[HEATER_WORK_STATE_DP_ID]
    if not datapoint or datapoint.value is None:
        return
    value = datapoint.value
    if isinstance(value, int) and 0 <= value < len(HEATER_WORK_STATES):
        self._attr_native_value = HEATER_WORK_STATES[value]
    else:
        self._attr_native_value = f"state_{value}"


mapping: dict[str, TuyaBLECategorySensorMapping] = {
    "qn": TuyaBLECategorySensorMapping(
        products={
            "vmdizama": [  # Parking diesel heater
                TuyaBLESensorMapping(
                    dp_id=HEATER_EXCHANGER_TEMP_DP_ID,
                    description=SensorEntityDescription(
                        key="heat_exchanger_temperature",
                        icon="mdi:fire",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                    getter=heater_exchanger_temperature_getter,
                ),
                TuyaBLESensorMapping(
                    dp_id=HEATER_WORK_STATE_DP_ID,
                    description=SensorEntityDescription(
                        key="heater_work_state",
                        icon="mdi:state-machine",
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                    getter=heater_work_state_getter,
                ),
            ],
        },
    ),
    "co2bj": TuyaBLECategorySensorMapping(
        products={
            **dict.fromkeys(
                ["59s19z5m", "wmb2xzj6"],  # CO2 Detector
                [
                    TuyaBLESensorMapping(
                        dp_id=1,
                        description=SensorEntityDescription(
                            key="carbon_dioxide_alarm",
                            icon="mdi:molecule-co2",
                            device_class=SensorDeviceClass.ENUM,
                            options=[
                                CO2_LEVEL_ALARM,
                                CO2_LEVEL_NORMAL,
                            ],
                        ),
                        is_available=is_co2_alarm_enabled,
                    ),
                    TuyaBLESensorMapping(
                        dp_id=2,
                        description=SensorEntityDescription(
                            key="carbon_dioxide",
                            device_class=SensorDeviceClass.CO2,
                            native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLEBatteryMapping(dp_id=15),
                    TuyaBLETemperatureMapping(dp_id=18),
                    TuyaBLESensorMapping(
                        dp_id=19,
                        description=SensorEntityDescription(
                            key="humidity",
                            device_class=SensorDeviceClass.HUMIDITY,
                            native_unit_of_measurement=PERCENTAGE,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                ],
            ),
        }
    ),
    "wxkg": TuyaBLECategorySensorMapping(
        products={
            **dict.fromkeys(
                ["kpzc6pm8", "ja5osu5g"],
                [
                    TuyaBLEBatteryMapping(dp_id=10),
                ],
            ),
        }
    ),
    "ms": TuyaBLECategorySensorMapping(
        products={
            **dict.fromkeys(
                [
                    "ludzroix",
                    "isk2p555",
                    "gumrixyt",
                    "uamrw6h3",
                    "okkyfgfs",
                    "sidhzylo",
                    "bvclwu9b",
                    "k53ok3u9",
                    "7a4xvbtt",
                    "6fibxtph",
                    "99gv5nmz",
                ],  # Smart Lock
                [
                    TuyaBLEAlarmLockStateMapping(dp_id=21),
                    TuyaBLEBatteryMapping(dp_id=8),
                    TuyaBLESensorMapping(
                        dp_id=40,
                        description=SensorEntityDescription(
                            key="lock_door_status",
                            entity_category=EntityCategory.DIAGNOSTIC,
                            device_class=SensorDeviceClass.ENUM,
                            options=[
                                "door_status_unknown",
                                "door_status_open",
                                "door_status_closed",
                            ],
                        ),
                    ),
                ],
            ),
            "wgv4haro": [
                TuyaBLEAlarmLockStateMapping(dp_id=21),
                TuyaBLEBatteryMapping(dp_id=8),
                TuyaBLESensorMapping(
                    dp_id=12,  # Retrieve last fingerprint used
                    description=SensorEntityDescription(
                        key="unlock_fingerprint",
                        icon="mdi:fingerprint",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=13,  # Retrieve last password used
                    description=SensorEntityDescription(
                        key="unlock_password",
                        icon="mdi:keyboard-outline",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=14,  # Retrieve last dynamic password used
                    description=SensorEntityDescription(
                        key="unlock_dynamic",
                        icon="mdi:cellphone-key",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=19,  # Retrieve last BLE used
                    description=SensorEntityDescription(
                        key="unlock_ble",
                        icon="mdi:bluetooth",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=55,  # Retrieve last temporary password unlock used
                    description=SensorEntityDescription(
                        key="unlock_temp_pwd",
                        icon="mdi:lock-clock",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=62,  # Retrieve last app unlock used
                    description=SensorEntityDescription(
                        key="unlock_app",
                        icon="mdi:cellphone-lock",
                    ),
                ),
            ],
            "mqc2hevy": [  # Smart Lock - YSG_T8_8G_htr
                # TODO: TuyaBLEAlarmLockStateMapping(dp_id=21) ?
                TuyaBLESensorMapping(
                    dp_id=21,
                    description=SensorEntityDescription(
                        key="alarm_lock",
                        icon="mdi:alert",
                        device_class=SensorDeviceClass.ENUM,
                        options=[
                            "wrong_finger",
                            "wrong_password",
                            "low_battery",
                        ],
                    ),
                ),
                TuyaBLEBatteryMapping(dp_id=8),
                TuyaBLESensorMapping(
                    dp_id=19,
                    description=SensorEntityDescription(
                        key="unlock_ble",
                        icon="mdi:bluetooth",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=12,
                    description=SensorEntityDescription(
                        key="unlock_fingerprint",
                        icon="mdi:fingerprint",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=62,
                    description=SensorEntityDescription(
                        key="unlock_phone_remote",
                        icon="mdi:cellphone-lock",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=13,
                    description=SensorEntityDescription(
                        key="unlock_password",
                        icon="mdi:numeric-0-box-multiple-outline",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=14,
                    description=SensorEntityDescription(
                        key="unlock_dynamic",
                        icon="mdi:lock-reset",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
            "0qxp5u7s": [  # Pulido PLD_P130 Smart Lever Lock
                TuyaBLEAlarmLockStateMapping(dp_id=21),
                TuyaBLEBatteryMapping(dp_id=8),
                TuyaBLESensorMapping(
                    dp_id=12,
                    description=SensorEntityDescription(
                        key="unlock_fingerprint",
                        icon="mdi:fingerprint",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=19,
                    description=SensorEntityDescription(
                        key="unlock_ble",
                        icon="mdi:bluetooth",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
            "a6nttc41": [  # ORION Smart Lock
                TuyaBLEBatteryMapping(dp_id=8),
                TuyaBLESensorMapping(
                    dp_id=19,
                    description=SensorEntityDescription(
                        key="unlock_ble",
                        icon="mdi:bluetooth",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=12,
                    description=SensorEntityDescription(
                        key="unlock_fingerprint",
                        icon="mdi:fingerprint",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
            "uyf1ewof": [
                TuyaBLEAlarmLockStateMapping(dp_id=21),
                TuyaBLESensorMapping(
                    dp_id=12,  # Retrieve last fingerprint used
                    description=SensorEntityDescription(
                        key="unlock_fingerprint",
                        icon="mdi:fingerprint",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=19,  # Retrieve last BLE used
                    description=SensorEntityDescription(
                        key="unlock_ble",
                        icon="mdi:bluetooth",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=30,
                    description=SensorEntityDescription(
                        key="key_tone",
                        icon="mdi:volume-high",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=62,  # Retrieve last remote phone used
                    description=SensorEntityDescription(
                        key="unlock_phone_remote",
                        icon="mdi:cellphone-lock",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=63,  # Retrieve last voice unlock used
                    description=SensorEntityDescription(
                        key="unlock_voice",
                        icon="mdi:microphone",
                    ),
                ),
                TuyaBLEBatteryMapping(dp_id=8),
            ],
            "kpn4zaf7": [
                TuyaBLEAlarmLockStateMapping(dp_id=21),
                TuyaBLEBatteryMapping(
                    dp_id=9,
                    getter=bstuokey_battery_getter,
                    dp_type=TuyaBLEDataPointType.DT_STRING,
                ),
                TuyaBLESensorMapping(
                    dp_id=15,  # Retrieve last card used
                    description=SensorEntityDescription(
                        key="unlock_card",
                        icon="mdi:nfc-variant",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=19,  # Retrieve last bluetooth unlock used
                    description=SensorEntityDescription(
                        key="unlock_ble",
                        icon="mdi:bluetooth",
                    ),
                ),
            ],
        }
    ),
    "jtmspro": TuyaBLECategorySensorMapping(
        products={
            "2hmqh0ty": [  # EL605A Knob Lock
                TuyaBLEBatteryMapping(dp_id=8),
            ],
            "djrqe0q6": [  # Smart Lock C-014S
                TuyaBLEBatteryMapping(dp_id=8),
                TuyaBLESensorMapping(
                    dp_id=21,
                    description=SensorEntityDescription(
                        key="alarm_lock",
                        icon="mdi:alert",
                        device_class=SensorDeviceClass.ENUM,
                        options=[
                            "wrong_finger",
                            "wrong_password",
                            "wrong_card",
                            "wrong_face",
                            "tongue_bad",
                            "too_hot",
                            "unclosed_time",
                            "tongue_not_out",
                            "pry",
                            "key_in",
                            "low_battery",
                            "power_off",
                            "shock",
                            "defense",
                            "wrong_unlock",
                        ],
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=12,
                    description=SensorEntityDescription(
                        key="unlock_fingerprint",
                        icon="mdi:fingerprint",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=13,
                    description=SensorEntityDescription(
                        key="unlock_password",
                        icon="mdi:numeric-0-box-multiple-outline",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=15,
                    description=SensorEntityDescription(
                        key="unlock_card",
                        icon="mdi:nfc-variant",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=19,
                    description=SensorEntityDescription(
                        key="unlock_ble",
                        icon="mdi:bluetooth",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=55,
                    description=SensorEntityDescription(
                        key="unlock_temporary",
                        icon="mdi:lock-clock",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=62,
                    description=SensorEntityDescription(
                        key="unlock_phone_remote",
                        icon="mdi:cellphone-lock",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=63,
                    description=SensorEntityDescription(
                        key="unlock_voice_remote",
                        icon="mdi:microphone",
                        suggested_display_precision=0,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
            "dappsdq4": [
                TuyaBLEBatteryMapping(dp_id=8),
                TuyaBLESensorMapping(
                    dp_id=21,
                    description=SensorEntityDescription(
                        key="alarm_lock",
                        icon="mdi:alert",
                        device_class=SensorDeviceClass.ENUM,
                        options=[
                            "wrong_finger",
                            "wrong_password",
                            "wrong_card",
                            "wrong_face",
                            "tongue_bad",
                            "too_hot",
                            "unclosed_time",
                            "tongue_not_out",
                            "pry",
                            "key_in",
                            "low_battery",
                            "power_off",
                            "shock",
                            "defense",
                        ],
                        entity_registry_enabled_default=False,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=12,
                    description=SensorEntityDescription(
                        key="unlock_fingerprint",
                        icon="mdi:fingerprint",
                        entity_registry_enabled_default=False,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=13,
                    description=SensorEntityDescription(
                        key="unlock_password",
                        icon="mdi:keyboard-outline",
                        entity_registry_enabled_default=False,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=14,
                    description=SensorEntityDescription(
                        key="unlock_dynamic",
                        icon="mdi:form-textbox-password",
                        entity_registry_enabled_default=False,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=15,
                    description=SensorEntityDescription(
                        key="unlock_card",
                        icon="mdi:nfc-variant",
                        entity_registry_enabled_default=False,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=19,
                    description=SensorEntityDescription(
                        key="unlock_ble",
                        icon="mdi:bluetooth",
                        entity_registry_enabled_default=False,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=55,
                    description=SensorEntityDescription(
                        key="unlock_temporary",
                        icon="mdi:lock-clock",
                        entity_registry_enabled_default=False,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=62,
                    description=SensorEntityDescription(
                        key="unlock_phone_remote",
                        icon="mdi:cellphone-lock",
                        entity_registry_enabled_default=False,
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
                    TuyaBLEAlarmLockStateMapping(dp_id=21),
                    TuyaBLESensorMapping(
                        dp_id=15,  # Retrieve last card used
                        description=SensorEntityDescription(
                            key="unlock_card",
                            icon="mdi:nfc-variant",
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=19,  # Retrieve last BLE used
                        description=SensorEntityDescription(
                            key="unlock_ble",
                            icon="mdi:bluetooth",
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=62,  # Retrieve last remote phone used
                        description=SensorEntityDescription(
                            key="unlock_phone_remote",
                            icon="mdi:cellphone-lock",
                            suggested_display_precision=0,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLEBatteryMapping(dp_id=8),
                ],
            ),
            "hc7n0urm": [  # A1 Ultra-JM
                TuyaBLESensorMapping(
                    dp_id=21,  # Alarm event
                    description=SensorEntityDescription(
                        key="alarm_lock",
                        icon="mdi:alarm-light-outline",
                        device_class=SensorDeviceClass.ENUM,
                        options=[
                            "low_battery",
                            "power_off",
                        ],
                    ),
                ),
            ],
            **dict.fromkeys(
                [
                    "stugc8dl",  # HU06 Smart Lock
                    "xicdxood",  # Raycube K7 Pro+ / Impression ImSmart C502
                ],
                [
                    TuyaBLEAlarmLockStateMapping(dp_id=21),
                    TuyaBLESensorMapping(
                        dp_id=43,  # Retrieve last fingerprint used
                        description=SensorEntityDescription(
                            key="unlock_fingerprint",
                            icon="mdi:fingerprint",
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=13,  # Retrieve last code used
                        description=SensorEntityDescription(
                            key="unlock_password",
                            icon="mdi:keyboard-outline",
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=16,  # Retrieve last physical key unlock used
                        description=SensorEntityDescription(
                            key="unlock_key",
                            icon="mdi:key",
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=19,  # Retrieve last bluetooth unlock used
                        description=SensorEntityDescription(
                            key="unlock_ble",
                            icon="mdi:bluetooth",
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=62,  # Retrieve last app unlock used
                        description=SensorEntityDescription(
                            key="unlock_app",
                            icon="mdi:cellphone-lock",
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=63,  # Retrieve last voice unlock used
                        description=SensorEntityDescription(
                            key="unlock_voice",
                            icon="mdi:microphone",
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=105,  # Lock record
                        description=SensorEntityDescription(
                            key="lock_record",
                            icon="mdi:history",
                        ),
                    ),
                    TuyaBLEBatteryMapping(dp_id=8),
                    TuyaBLEBatteryMapping(
                        dp_id=103,
                        description=SensorEntityDescription(
                            key="keypad_battery",
                            device_class=SensorDeviceClass.BATTERY,
                            native_unit_of_measurement=PERCENTAGE,
                            entity_category=EntityCategory.DIAGNOSTIC,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                ],
            ),
            **dict.fromkeys(
                [
                    "rlyxv7pe",  # A1 PRO MAX - Experimental
                    "oyqux5vv",  # LA-01 - Experimental
                    "z7lj676i",  # Smart Cylinder Lock - Experimental
                    "hs21i377",  # Smart Cylinder Lock (LVD11_BK)
                    "kholoaew",  # Smart Lock
                    "pyawczjj",  # CS-9 Smart Fingerprint Lock - Experimental
                ],
                [
                    TuyaBLEAlarmLockStateMapping(dp_id=21),
                    TuyaBLESensorMapping(
                        dp_id=12,  # Retrieve last fingerprint used
                        description=SensorEntityDescription(
                            key="unlock_fingerprint",
                            icon="mdi:fingerprint",
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=15,  # Retrieve last card used
                        description=SensorEntityDescription(
                            key="unlock_card",
                            icon="mdi:nfc-variant",
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=13,  # Retrieve last code used
                        description=SensorEntityDescription(
                            key="unlock_password",
                            icon="mdi:keyboard-outline",
                        ),
                    ),
                    TuyaBLEBatteryMapping(dp_id=8),
                ],
            ),
            "ajk32biq": [
                TuyaBLEAlarmLockStateMapping(dp_id=21),
                TuyaBLESensorMapping(
                    dp_id=12,  # Retrieve last fingerprint used
                    description=SensorEntityDescription(
                        key="unlock_fingerprint",
                        icon="mdi:fingerprint",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=15,  # Retrieve last card used
                    description=SensorEntityDescription(
                        key="unlock_card",
                        icon="mdi:nfc-variant",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=13,  # Retrieve last code used
                    description=SensorEntityDescription(
                        key="unlock_password",
                        icon="mdi:keyboard-outline",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=19,  # Retrieve last bluetooth unlock used
                    description=SensorEntityDescription(
                        key="unlock_ble",
                        icon="mdi:bluetooth",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=14,  # Retrieve last dynamic password used
                    description=SensorEntityDescription(
                        key="unlock_dynamic",
                        icon="mdi:lock-reset",
                    ),
                ),
                TuyaBLEBatteryMapping(dp_id=8),
            ],
            "yfqp0shy": [
                TuyaBLEAlarmLockStateMapping(dp_id=21),
                TuyaBLESensorMapping(
                    dp_id=12,  # Retrieve last fingerprint used
                    description=SensorEntityDescription(
                        key="unlock_fingerprint",
                        icon="mdi:fingerprint",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=15,  # Retrieve last card used
                    description=SensorEntityDescription(
                        key="unlock_card",
                        icon="mdi:nfc-variant",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=13,  # Retrieve last code used
                    description=SensorEntityDescription(
                        key="unlock_password",
                        icon="mdi:keyboard-outline",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=19,  # Retrieve last bluetooth unlock used
                    description=SensorEntityDescription(
                        key="unlock_ble",
                        icon="mdi:bluetooth",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=14,  # Retrieve last dynamic password used
                    description=SensorEntityDescription(
                        key="unlock_dynamic",
                        icon="mdi:lock-reset",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=16,  # Retrieve last physical key unlock used
                    description=SensorEntityDescription(
                        key="unlock_key",
                        icon="mdi:key",
                    ),
                ),
                TuyaBLEBatteryMapping(dp_id=8),
            ],
            "qicggi0m": [
                TuyaBLEAlarmLockStateMapping(dp_id=21),
                TuyaBLESensorMapping(
                    dp_id=13,  # Retrieve last code used
                    description=SensorEntityDescription(
                        key="unlock_password",
                        icon="mdi:keyboard-outline",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=14,  # Retrieve last dynamic password used
                    description=SensorEntityDescription(
                        key="unlock_dynamic",
                        icon="mdi:lock-reset",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=19,  # Retrieve last bluetooth unlock used
                    description=SensorEntityDescription(
                        key="unlock_ble",
                        icon="mdi:bluetooth",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=55,  # Retrieve last temporary password unlock used
                    description=SensorEntityDescription(
                        key="unlock_temp_pwd",
                        icon="mdi:lock-clock",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=62,  # Retrieve last app unlock used
                    description=SensorEntityDescription(
                        key="unlock_app",
                        icon="mdi:cellphone-lock",
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=63,  # Retrieve last voice unlock used
                    description=SensorEntityDescription(
                        key="unlock_voice",
                        icon="mdi:microphone",
                    ),
                ),
                TuyaBLEBatteryMapping(dp_id=8),
            ],
        }
    ),
    "szjqr": TuyaBLECategorySensorMapping(
        products={
            **dict.fromkeys(
                ["bo25vaxy"],  # CBF02V2 Finger Robot
                [
                    TuyaBLESensorMapping(
                        dp_id=7,
                        description=SensorEntityDescription(
                            key="battery_charging",
                            device_class=SensorDeviceClass.ENUM,
                            entity_category=EntityCategory.DIAGNOSTIC,
                            options=["none", "charging", "charge_done"],
                        ),
                        icons=[
                            "mdi:power-plug-off",
                            "mdi:power-plug-battery",
                            "mdi:battery-check",
                        ],
                    ),
                    TuyaBLEBatteryMapping(dp_id=8),
                ],
            ),
            **dict.fromkeys(
                ["3yqdo5yt", "xhf790if", "okkyfgfs"],  # CubeTouch 1s and II
                [
                    TuyaBLESensorMapping(
                        dp_id=7,
                        description=SensorEntityDescription(
                            key="battery_charging",
                            device_class=SensorDeviceClass.ENUM,
                            entity_category=EntityCategory.DIAGNOSTIC,
                            options=[
                                BATTERY_NOT_CHARGING,
                                BATTERY_CHARGING,
                                BATTERY_CHARGED,
                            ],
                        ),
                        icons=[
                            "mdi:battery",
                            "mdi:power-plug-battery",
                            "mdi:battery-check",
                        ],
                    ),
                    TuyaBLEBatteryMapping(dp_id=8),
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
                    TuyaBLEBatteryMapping(dp_id=12),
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
                    TuyaBLEBatteryMapping(dp_id=12),
                ],
            ),
        },
    ),
    "kg": TuyaBLECategorySensorMapping(
        products={
            **dict.fromkeys(
                ["mknd4lci", "riecov42", "gnpbj0bq", "6jcvqwh0"],  # Fingerbot Plus
                [
                    TuyaBLEBatteryMapping(dp_id=105),
                ],
            ),
        },
    ),
    "wsdcg": TuyaBLECategorySensorMapping(
        products={
            **dict.fromkeys(
                ["ojzlzzsw"],  # Soil moisture sensor
                [
                    TuyaBLETemperatureMapping(
                        dp_id=1,
                        coefficient=10.0,
                    ),
                    TuyaBLESensorMapping(
                        dp_id=2,
                        description=SensorEntityDescription(
                            key="moisture",
                            device_class=SensorDeviceClass.MOISTURE,
                            native_unit_of_measurement=PERCENTAGE,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=3,
                        description=SensorEntityDescription(
                            key="battery_state",
                            icon="mdi:battery",
                            device_class=SensorDeviceClass.ENUM,
                            entity_category=EntityCategory.DIAGNOSTIC,
                            options=[
                                BATTERY_STATE_LOW,
                                BATTERY_STATE_NORMAL,
                                BATTERY_STATE_HIGH,
                            ],
                        ),
                        icons=[
                            "mdi:battery-alert",
                            "mdi:battery-50",
                            "mdi:battery-check",
                        ],
                    ),
                    TuyaBLEBatteryMapping(dp_id=4),
                ],
            ),
            "iv7hudlj": [  # Bluetooth Temperature Humidity Sensor
                TuyaBLETemperatureMapping(
                    dp_id=1,
                    coefficient=10.0,
                    description=SensorEntityDescription(
                        key="va_temperature",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=2,
                    description=SensorEntityDescription(
                        key="va_moisture",
                        device_class=SensorDeviceClass.MOISTURE,
                        native_unit_of_measurement=PERCENTAGE,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLEBatteryMapping(
                    dp_id=4,
                    description=SensorEntityDescription(
                        key="battery_percentage",
                        device_class=SensorDeviceClass.BATTERY,
                        native_unit_of_measurement=PERCENTAGE,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
            "6lbesej0": [  # Temperature Humidity Sensor SS302
                TuyaBLETemperatureMapping(
                    dp_id=1,
                    coefficient=10.0,
                    description=SensorEntityDescription(
                        key="temp_current",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=2,
                    description=SensorEntityDescription(
                        key="humidity_value",
                        device_class=SensorDeviceClass.HUMIDITY,
                        native_unit_of_measurement=PERCENTAGE,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLEBatteryMapping(
                    dp_id=4,
                    description=SensorEntityDescription(
                        key="battery_percentage",
                        device_class=SensorDeviceClass.BATTERY,
                        native_unit_of_measurement=PERCENTAGE,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
            **dict.fromkeys(
                ["6lbesej0", "vyfoip9h", "1jvidcsf"],
                [
                    TuyaBLETemperatureMapping(
                        dp_id=1,
                        coefficient=10.0,
                        description=SensorEntityDescription(
                            key="temp_current",
                            device_class=SensorDeviceClass.TEMPERATURE,
                            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=2,
                        description=SensorEntityDescription(
                            key="humidity_value",
                            device_class=SensorDeviceClass.HUMIDITY,
                            native_unit_of_measurement=PERCENTAGE,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLEBatteryMapping(
                        dp_id=4,
                        description=SensorEntityDescription(
                            key="battery_percentage",
                            device_class=SensorDeviceClass.BATTERY,
                            native_unit_of_measurement=PERCENTAGE,
                            entity_category=EntityCategory.DIAGNOSTIC,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                ],
            ),
            "jm6iasmb": [  # Bluetooth Temperature Humidity Sensor
                TuyaBLETemperatureMapping(
                    dp_id=1,
                    coefficient=10.0,
                    description=SensorEntityDescription(
                        key="va_temperature",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=2,
                    description=SensorEntityDescription(
                        key="va_moisture",
                        device_class=SensorDeviceClass.MOISTURE,
                        native_unit_of_measurement=PERCENTAGE,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLEBatteryMapping(
                    dp_id=4,
                    description=SensorEntityDescription(
                        key="battery_percentage",
                        device_class=SensorDeviceClass.BATTERY,
                        native_unit_of_measurement=PERCENTAGE,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
            "tv6peegl": [  # Soil moisture sensor
                TuyaBLETemperatureMapping(dp_id=101),
                TuyaBLESensorMapping(
                    dp_id=102,
                    description=SensorEntityDescription(
                        key="moisture",
                        device_class=SensorDeviceClass.MOISTURE,
                        native_unit_of_measurement=PERCENTAGE,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
            "vlzqwckk": [
                TuyaBLETemperatureMapping(
                    dp_id=1,
                    coefficient=10.0,
                    description=SensorEntityDescription(
                        key="va_temperature",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=2,
                    description=SensorEntityDescription(
                        key="va_humidity",
                        device_class=SensorDeviceClass.HUMIDITY,
                        native_unit_of_measurement=PERCENTAGE,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLEBatteryMapping(
                    dp_id=4,
                    description=SensorEntityDescription(
                        key="battery_percentage",
                        device_class=SensorDeviceClass.BATTERY,
                        native_unit_of_measurement=PERCENTAGE,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
            "tr0kabuq": [  # Bluetooth Temperature Humidity Sensor
                TuyaBLETemperatureMapping(
                    dp_id=1,
                    coefficient=10.0,
                    description=SensorEntityDescription(
                        key="temp_current",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=2,
                    description=SensorEntityDescription(
                        key="humidity_value",
                        device_class=SensorDeviceClass.MOISTURE,
                        native_unit_of_measurement=PERCENTAGE,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLEBatteryMapping(
                    dp_id=4,
                    description=SensorEntityDescription(
                        key="battery_percentage",
                        device_class=SensorDeviceClass.BATTERY,
                        native_unit_of_measurement=PERCENTAGE,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
        },
    ),
    "dcb": TuyaBLECategorySensorMapping(
        products={
            **dict.fromkeys(
                [
                    "vllfabvs",
                    "z5ztlw3k",
                    "fay1puxy",
                ],  # PARKSIDE Smart battery 4Ah
                [
                    TuyaBLEBatteryMapping(dp_id=16),
                    TuyaBLETemperatureMapping(dp_id=11),
                    TuyaBLESensorMapping(
                        dp_id=172,
                        description=SensorEntityDescription(
                            key="battery_temp_current",
                            device_class=SensorDeviceClass.TEMPERATURE,
                            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=102,
                        description=SensorEntityDescription(
                            key="battery_status",
                            device_class=SensorDeviceClass.ENUM,
                            options=[
                                "Charging",
                                "Ready",
                                "Sleep",
                                "Discharging",
                                "Full",
                                "Error",
                            ],
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=2,
                        description=SensorEntityDescription(
                            key="charge_current",
                            device_class=SensorDeviceClass.CURRENT,
                            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=3,
                        description=SensorEntityDescription(
                            key="charge_voltage",
                            device_class=SensorDeviceClass.VOLTAGE,
                            native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=101,
                        coefficient=0.001,
                        description=SensorEntityDescription(
                            key="discharging_current",
                            device_class=SensorDeviceClass.CURRENT,
                            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=103,
                        description=SensorEntityDescription(
                            key="charge_to_full_time",
                            device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.MINUTES,
                            state_class=SensorStateClass.MEASUREMENT,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=104,
                        description=SensorEntityDescription(
                            key="discharge_to_empty_time",
                            device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            state_class=SensorStateClass.MEASUREMENT,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=8,
                        description=SensorEntityDescription(
                            key="charge_times",
                            icon="mdi:counter",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=9,
                        description=SensorEntityDescription(
                            key="discharge_times",
                            icon="mdi:counter",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=14,
                        description=SensorEntityDescription(
                            key="use_time",
                            device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.MINUTES,
                            state_class=SensorStateClass.MEASUREMENT,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=15,
                        description=SensorEntityDescription(
                            key="runtime_total",
                            device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.MINUTES,
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=10,
                        description=SensorEntityDescription(
                            key="peak_current_times",
                            icon="mdi:counter",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=21,
                        description=SensorEntityDescription(
                            key="fault",
                            icon="mdi:alert-circle-outline",
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=107,
                        description=SensorEntityDescription(
                            key="over_voltage_times",
                            icon="mdi:counter",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=108,
                        description=SensorEntityDescription(
                            key="under_voltage_times",
                            icon="mdi:counter",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=109,
                        description=SensorEntityDescription(
                            key="overtemp_discharge_times",
                            icon="mdi:counter",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=110,
                        description=SensorEntityDescription(
                            key="overtemp_charge_times",
                            icon="mdi:counter",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=111,
                        description=SensorEntityDescription(
                            key="undertemp_discharge_times",
                            icon="mdi:counter",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=112,
                        description=SensorEntityDescription(
                            key="undertemp_charge_times",
                            icon="mdi:counter",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=113,
                        description=SensorEntityDescription(
                            key="short_circuit_times",
                            icon="mdi:counter",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=114,
                        description=SensorEntityDescription(
                            key="over_current_times",
                            icon="mdi:counter",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=19,
                        description=SensorEntityDescription(
                            key="product_type",
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=150,
                        description=SensorEntityDescription(
                            key="tool_product_type",
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=152,
                        description=SensorEntityDescription(
                            key="tool_rotation_speed",
                            icon="mdi:rotate-3d-variant",
                            state_class=SensorStateClass.MEASUREMENT,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=153,
                        description=SensorEntityDescription(
                            key="tool_torque",
                            icon="mdi:screw-lag",
                            state_class=SensorStateClass.MEASUREMENT,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=154,
                        description=SensorEntityDescription(
                            key="tool_runtime_total",
                            device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.MINUTES,
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=156,
                        description=SensorEntityDescription(
                            key="tool_fault",
                            icon="mdi:alert-circle-outline",
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=157,
                        description=SensorEntityDescription(
                            key="tools_current",
                            device_class=SensorDeviceClass.CURRENT,
                            state_class=SensorStateClass.MEASUREMENT,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=158,
                        description=SensorEntityDescription(
                            key="tool_ot_times",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=159,
                        description=SensorEntityDescription(
                            key="tool_locked_times",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=160,
                        description=SensorEntityDescription(
                            key="tool_oc_times",
                            state_class=SensorStateClass.TOTAL_INCREASING,
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                ],
            ),
            "ajrhf1aj": [  # PARKSIDE Smart battery 8Ah
                TuyaBLEBatteryMapping(dp_id=16),
                TuyaBLETemperatureMapping(dp_id=11),
                TuyaBLESensorMapping(
                    dp_id=172,
                    description=SensorEntityDescription(
                        key="battery_temp_current",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=102,
                    description=SensorEntityDescription(
                        key="battery_status",
                        device_class=SensorDeviceClass.ENUM,
                        options=[
                            "Charging",
                            "Ready",
                            "Sleep",
                            "Discharging",
                            "Full",
                            "Error",
                        ],
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=2,
                    description=SensorEntityDescription(
                        key="charge_current",
                        device_class=SensorDeviceClass.CURRENT,
                        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=3,
                    coefficient=122.6,
                    description=SensorEntityDescription(
                        key="charge_voltage",
                        device_class=SensorDeviceClass.VOLTAGE,
                        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=101,
                    coefficient=0.001,
                    description=SensorEntityDescription(
                        key="discharging_current",
                        device_class=SensorDeviceClass.CURRENT,
                        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=103,
                    description=SensorEntityDescription(
                        key="charge_to_full_time",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.MINUTES,
                        state_class=SensorStateClass.MEASUREMENT,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=104,
                    description=SensorEntityDescription(
                        key="discharge_to_empty_time",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        state_class=SensorStateClass.MEASUREMENT,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=8,
                    description=SensorEntityDescription(
                        key="charge_times",
                        icon="mdi:counter",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=9,
                    description=SensorEntityDescription(
                        key="discharge_times",
                        icon="mdi:counter",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=14,
                    description=SensorEntityDescription(
                        key="use_time",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.MINUTES,
                        state_class=SensorStateClass.MEASUREMENT,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=15,
                    description=SensorEntityDescription(
                        key="runtime_total",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.MINUTES,
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=10,
                    description=SensorEntityDescription(
                        key="peak_current_times",
                        icon="mdi:counter",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=21,
                    description=SensorEntityDescription(
                        key="fault",
                        icon="mdi:alert-circle-outline",
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=107,
                    description=SensorEntityDescription(
                        key="over_voltage_times",
                        icon="mdi:counter",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=108,
                    description=SensorEntityDescription(
                        key="under_voltage_times",
                        icon="mdi:counter",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=109,
                    description=SensorEntityDescription(
                        key="overtemp_discharge_times",
                        icon="mdi:counter",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=110,
                    description=SensorEntityDescription(
                        key="overtemp_charge_times",
                        icon="mdi:counter",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=111,
                    description=SensorEntityDescription(
                        key="undertemp_discharge_times",
                        icon="mdi:counter",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=112,
                    description=SensorEntityDescription(
                        key="undertemp_charge_times",
                        icon="mdi:counter",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=113,
                    description=SensorEntityDescription(
                        key="short_circuit_times",
                        icon="mdi:counter",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=114,
                    description=SensorEntityDescription(
                        key="over_current_times",
                        icon="mdi:counter",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=19,
                    description=SensorEntityDescription(
                        key="product_type",
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=150,
                    description=SensorEntityDescription(
                        key="tool_product_type",
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=152,
                    description=SensorEntityDescription(
                        key="tool_rotation_speed",
                        icon="mdi:rotate-3d-variant",
                        state_class=SensorStateClass.MEASUREMENT,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=153,
                    description=SensorEntityDescription(
                        key="tool_torque",
                        icon="mdi:screw-lag",
                        state_class=SensorStateClass.MEASUREMENT,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=154,
                    description=SensorEntityDescription(
                        key="tool_runtime_total",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.MINUTES,
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=156,
                    description=SensorEntityDescription(
                        key="tool_fault",
                        icon="mdi:alert-circle-outline",
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=157,
                    description=SensorEntityDescription(
                        key="tools_current",
                        device_class=SensorDeviceClass.CURRENT,
                        state_class=SensorStateClass.MEASUREMENT,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=158,
                    description=SensorEntityDescription(
                        key="tool_ot_times",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=159,
                    description=SensorEntityDescription(
                        key="tool_locked_times",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=160,
                    description=SensorEntityDescription(
                        key="tool_oc_times",
                        state_class=SensorStateClass.TOTAL_INCREASING,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
        },
    ),
    "zwjcy": TuyaBLECategorySensorMapping(
        products={
            **dict.fromkeys(
                [
                    "gpkyrocn",  # SGS01B Soil moisture sensor
                    "gvygg3m8",  # Smartlife Plant Sensor SGS01
                    "jabotj1z",  # SRB-PM01 Soil Moisture Sensor
                ],
                [
                    TuyaBLETemperatureMapping(
                        dp_id=5,
                        coefficient=10.0,
                        description=SensorEntityDescription(
                            key="temp_current",
                            device_class=SensorDeviceClass.TEMPERATURE,
                            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=3,
                        description=SensorEntityDescription(
                            key="moisture",
                            device_class=SensorDeviceClass.MOISTURE,
                            native_unit_of_measurement=PERCENTAGE,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=14,
                        description=SensorEntityDescription(
                            key="battery_state",
                            icon="mdi:battery",
                            device_class=SensorDeviceClass.ENUM,
                            entity_category=EntityCategory.DIAGNOSTIC,
                            options=[
                                BATTERY_STATE_LOW,
                                BATTERY_STATE_NORMAL,
                                BATTERY_STATE_HIGH,
                            ],
                        ),
                        icons=[
                            "mdi:battery-alert",
                            "mdi:battery-50",
                            "mdi:battery-check",
                        ],
                    ),
                    TuyaBLEBatteryMapping(
                        dp_id=15,
                        description=SensorEntityDescription(
                            key="battery_percentage",
                            device_class=SensorDeviceClass.BATTERY,
                            native_unit_of_measurement=PERCENTAGE,
                            entity_category=EntityCategory.DIAGNOSTIC,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                ],
            ),
        },
    ),
    "znhsb": TuyaBLECategorySensorMapping(
        products={
            "cdlandip": [  # Smart water bottle
                TuyaBLETemperatureMapping(dp_id=101),
                TuyaBLESensorMapping(
                    dp_id=102,
                    description=SensorEntityDescription(
                        key="water_intake",
                        device_class=SensorDeviceClass.WATER,
                        native_unit_of_measurement=UnitOfVolume.MILLILITERS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=104,
                    description=SensorEntityDescription(
                        key="battery",
                        device_class=SensorDeviceClass.BATTERY,
                        native_unit_of_measurement=PERCENTAGE,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                    getter=battery_enum_getter,
                ),
            ],
        },
    ),
    "ggq": TuyaBLECategorySensorMapping(
        products={
            "6pahkcau": [  # Irrigation computer PARKSIDE PPB A1
                TuyaBLEBatteryMapping(dp_id=11),
                TuyaBLESensorMapping(
                    dp_id=6,
                    description=SensorEntityDescription(
                        key="time_left",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.MINUTES,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
            "jntxv3q4": [  # YZD02B dual irrigation timer
                TuyaBLEBatteryMapping(dp_id=11),
                TuyaBLESensorMapping(
                    dp_id=111,
                    description=SensorEntityDescription(
                        key="use_time_z1",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=110,
                    description=SensorEntityDescription(
                        key="use_time_z2",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=112,
                    dp_type=TuyaBLEDataPointType.DT_ENUM,
                    description=SensorEntityDescription(
                        key="work_state_z1",
                        device_class=SensorDeviceClass.ENUM,
                        options=["manual", "auto", "idle"],
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=113,
                    dp_type=TuyaBLEDataPointType.DT_ENUM,
                    description=SensorEntityDescription(
                        key="work_state_z2",
                        device_class=SensorDeviceClass.ENUM,
                        options=["manual", "auto", "idle"],
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
            **dict.fromkeys(
                [
                    "hfgdqhho",
                    "qycalacn",
                    "fnlw6npo",
                    "jjqi2syk",
                ],  # Irrigation computer - dual outlet
                [
                    TuyaBLEBatteryMapping(dp_id=11),
                    TuyaBLESensorMapping(
                        dp_id=111,
                        description=SensorEntityDescription(
                            key="use_time_z1",
                            device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=110,
                        description=SensorEntityDescription(
                            key="use_time_z2",
                            device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                ],
            ),
        },
    ),
    "sfkzq": TuyaBLECategorySensorMapping(
        products={
            "16wgjvck": [
                TuyaBLEBatteryMapping(dp_id=7),
                TuyaBLESensorMapping(
                    dp_id=7,
                    dp_type=TuyaBLEDataPointType.DT_VALUE,
                    description=SensorEntityDescription(
                        key="battery_percentage",
                        name="Battery Percentage",
                        device_class=SensorDeviceClass.BATTERY,
                        native_unit_of_measurement=PERCENTAGE,
                        state_class=SensorStateClass.MEASUREMENT,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=8,
                    dp_type=TuyaBLEDataPointType.DT_ENUM,
                    description=SensorEntityDescription(
                        key="battery_state",
                        name="Battery State",
                        device_class=SensorDeviceClass.ENUM,
                        options=["low", "middle", "high"],
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=104,
                    dp_type=TuyaBLEDataPointType.DT_VALUE,
                    description=SensorEntityDescription(
                        key="battery_percentage_alt",
                        name="Battery Percentage (Alt)",
                        device_class=SensorDeviceClass.BATTERY,
                        native_unit_of_measurement=PERCENTAGE,
                        state_class=SensorStateClass.MEASUREMENT,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
            "tqzkwarw": [  # HCT-611 Water Timer
                TuyaBLEBatteryMapping(
                    dp_id=7,
                    coefficient=20.0,
                ),
                TuyaBLESensorMapping(
                    dp_id=8,
                    dp_type=TuyaBLEDataPointType.DT_ENUM,
                    description=SensorEntityDescription(
                        key="battery_state",
                        name="Battery State",
                        device_class=SensorDeviceClass.ENUM,
                        options=["low", "middle", "high"],
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLEWorkStateMapping(dp_id=12),
            ],
            "8t5hebn0": [  # MoistenLand Water Timer
                TuyaBLEBatteryMapping(dp_id=7),
                TuyaBLESensorMapping(
                    dp_id=8,
                    dp_type=TuyaBLEDataPointType.DT_STRING,
                    description=SensorEntityDescription(
                        key="battery_state",
                        device_class=SensorDeviceClass.ENUM,
                        options=["low", "middle", "high"],
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLEWorkStateMapping(dp_id=12),
                TuyaBLESensorMapping(
                    dp_id=15,
                    description=SensorEntityDescription(
                        key="use_time_one",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
            "0axr5s0b": [  # Valve Controller
                TuyaBLEBatteryMapping(dp_id=7),
                TuyaBLESensorMapping(
                    # dp_id=15,
                    dp_id=11,
                    description=SensorEntityDescription(
                        key="time_left",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
            "ojrvmfkk": [  # Unistyle WT-04W Water Timer
                TuyaBLEBatteryMapping(dp_id=101),
                # Valve 1 remaining time (DP 103)
                TuyaBLESensorMapping(
                    dp_id=103,
                    description=SensorEntityDescription(
                        key="time_left_z1",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                # Valve 2 remaining time (DP 124)
                TuyaBLESensorMapping(
                    dp_id=124,
                    description=SensorEntityDescription(
                        key="time_left_z2",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                # Valve 1 status (DP 12)
                TuyaBLESensorMapping(
                    dp_id=12,
                    dp_type=TuyaBLEDataPointType.DT_ENUM,
                    description=SensorEntityDescription(
                        key="work_state_z1",
                        device_class=SensorDeviceClass.ENUM,
                        options=["auto", "manual", "idle", "working", "rain_delay"],
                    ),
                ),
                # Valve 2 status (DP 123)
                TuyaBLESensorMapping(
                    dp_id=123,
                    dp_type=TuyaBLEDataPointType.DT_ENUM,
                    description=SensorEntityDescription(
                        key="work_state_z2",
                        device_class=SensorDeviceClass.ENUM,
                        options=["auto", "manual", "idle", "working", "rain_delay"],
                    ),
                ),
            ],
            **dict.fromkeys(
                ["ldcdnigc", "e1poaiwa"],  # ZX-7378 / Rainpoint TTV102B
                [
                    TuyaBLESensorMapping(
                        dp_id=12,
                        dp_type=TuyaBLEDataPointType.DT_ENUM,
                        description=SensorEntityDescription(
                            key="work_state",
                            device_class=SensorDeviceClass.ENUM,
                            options=["auto", "manual", "idle"],
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=8,
                        dp_type=TuyaBLEDataPointType.DT_ENUM,
                        description=SensorEntityDescription(
                            key="battery_state",
                            name="Battery State",
                            device_class=SensorDeviceClass.ENUM,
                            options=["low", "middle", "high"],
                            entity_category=EntityCategory.DIAGNOSTIC,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=7,
                        dp_type=TuyaBLEDataPointType.DT_VALUE,
                        description=SensorEntityDescription(
                            key="battery_percentage",
                            name="Battery Percentage",
                            device_class=SensorDeviceClass.BATTERY,
                            native_unit_of_measurement=PERCENTAGE,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=15,
                        description=SensorEntityDescription(
                            key="use_time_one",
                            device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            entity_category=EntityCategory.DIAGNOSTIC,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                ],
            ),
            "hfgdqhho": [  # Irrigation computer - SGW02/SGW08
                TuyaBLEBatteryMapping(dp_id=11),
                TuyaBLESensorMapping(
                    # dp_id=15,
                    dp_id=11,
                    description=SensorEntityDescription(
                        key="time_left",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.SECONDS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
            **dict.fromkeys(
                ["46zia2nz", "1fcnd8xk", "nxquc5lb", "svhikeyq", "d4vpmigg"],
                [
                    TuyaBLEBatteryMapping(dp_id=7),
                    TuyaBLEWorkStateMapping(dp_id=12),
                    TuyaBLESensorMapping(
                        dp_id=15,
                        description=SensorEntityDescription(
                            key="use_time_one",
                            device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                    TuyaBLESensorMapping(
                        dp_id=9,
                        description=SensorEntityDescription(
                            key="time_use",
                            device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.SECONDS,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                    ),
                ],
            ),
        },
    ),
    "cl": TuyaBLECategorySensorMapping(
        products={
            **dict.fromkeys(
                [
                    "4pbr8eig",
                    "qqdxfdht",
                    "kcy0x4pi",
                    "vlwf3ud6",
                    "v3fzfd2y",
                ],  # Blind Controller
                [
                    TuyaBLEBatteryMapping(dp_id=13),
                    TuyaBLESensorMapping(
                        dp_id=7,
                        description=SensorEntityDescription(
                            key="cover_work_state",
                            entity_category=EntityCategory.DIAGNOSTIC,
                            device_class=SensorDeviceClass.ENUM,
                            options=["STANDBY", "SUCCESS", "LEARNING"],
                        ),
                    ),
                ],
            ),
            "ousymtkt": [  # Blind Controller
                TuyaBLEBatteryMapping(dp_id=13),
            ],
            "cq7xquhj": [  # Curtain Robot (rechargeable)
                TuyaBLEBatteryMapping(dp_id=13),
            ],
        }
    ),
    "ccjqr": TuyaBLECategorySensorMapping(
        products={
            "pnxl0r3l": [  # Window Cleaner Robot
                TuyaBLESensorMapping(
                    dp_id=4,
                    description=SensorEntityDescription(
                        key="status",
                        icon="mdi:robot",
                        device_class=SensorDeviceClass.ENUM,
                        options=[
                            "standby",
                            "cleaning",
                            "smart_clean",
                            "z_clean",
                            "n_clean",
                            "edge_clean",
                            "spot_clean",
                            "pause",
                            "stop",
                            "charge",
                        ],
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=6,
                    description=SensorEntityDescription(
                        key="clean_time",
                        icon="mdi:timer-outline",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.MINUTES,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
        },
    ),
    "slj": TuyaBLECategorySensorMapping(
        products={
            "mqqna0px": [
                TuyaBLEBatteryMapping(dp_id=4),
                TuyaBLESensorMapping(
                    dp_id=5,
                    description=SensorEntityDescription(
                        key="flow_velocity",
                        icon="mdi:water-pump",
                        native_unit_of_measurement="L/min",
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                    coefficient=10.0,
                ),
                TuyaBLESensorMapping(
                    dp_id=2,
                    description=SensorEntityDescription(
                        key="water_once",
                        icon="mdi:water",
                        native_unit_of_measurement=UnitOfVolume.LITERS,
                        device_class=SensorDeviceClass.WATER,
                        state_class=SensorStateClass.TOTAL_INCREASING,
                    ),
                    coefficient=10.0,
                ),
                TuyaBLESensorMapping(
                    dp_id=1,
                    description=SensorEntityDescription(
                        key="water_use_data",
                        icon="mdi:water",
                        native_unit_of_measurement=UnitOfVolume.LITERS,
                        device_class=SensorDeviceClass.WATER,
                        state_class=SensorStateClass.TOTAL_INCREASING,
                    ),
                    coefficient=10.0,
                ),
                TuyaBLESensorMapping(
                    dp_id=101,
                    description=SensorEntityDescription(
                        key="day_water_usage",
                        icon="mdi:water",
                        native_unit_of_measurement=UnitOfVolume.LITERS,
                        device_class=SensorDeviceClass.WATER,
                        state_class=SensorStateClass.TOTAL_INCREASING,
                    ),
                    coefficient=10.0,
                ),
                TuyaBLESensorMapping(
                    dp_id=107,
                    description=SensorEntityDescription(
                        key="total_usage_after_reset",
                        icon="mdi:water",
                        native_unit_of_measurement=UnitOfVolume.LITERS,
                        device_class=SensorDeviceClass.WATER,
                        state_class=SensorStateClass.TOTAL_INCREASING,
                    ),
                    coefficient=10.0,
                ),
                TuyaBLESensorMapping(
                    dp_id=108,
                    description=SensorEntityDescription(
                        key="day_usage_after_reset",
                        icon="mdi:water",
                        native_unit_of_measurement=UnitOfVolume.LITERS,
                        device_class=SensorDeviceClass.WATER,
                        state_class=SensorStateClass.TOTAL_INCREASING,
                    ),
                    coefficient=10.0,
                ),
            ]
        }
    ),
    "jsq": TuyaBLECategorySensorMapping(
        products={
            "if1nolcm": [
                TuyaBLESensorMapping(
                    dp_id=6,
                    description=SensorEntityDescription(
                        key="time_remaining",
                        device_class=SensorDeviceClass.DURATION,
                        native_unit_of_measurement=UnitOfTime.MINUTES,
                        state_class=SensorStateClass.MEASUREMENT,
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
            ],
        },
    ),
    "swtz": TuyaBLECategorySensorMapping(
        products={
            "o3nnpkat": [
                TuyaBLEBatteryMapping(
                    dp_id=1,
                    description=SensorEntityDescription(
                        key="battery_percentage",
                        translation_key="battery",
                        device_class=SensorDeviceClass.BATTERY,
                        native_unit_of_measurement=PERCENTAGE,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLETemperatureMapping(
                    dp_id=2,
                    coefficient=10.0,
                    is_available=is_bth08_probe_connected,
                    description=SensorEntityDescription(
                        key="probe_1_temperature",
                        translation_key="bth08_probe_1_temperature",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLETemperatureMapping(
                    dp_id=3,
                    coefficient=10.0,
                    is_available=is_bth08_probe_connected,
                    description=SensorEntityDescription(
                        key="probe_2_temperature",
                        translation_key="bth08_probe_2_temperature",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLETemperatureMapping(
                    dp_id=4,
                    coefficient=10.0,
                    is_available=is_bth08_probe_connected,
                    description=SensorEntityDescription(
                        key="probe_3_temperature",
                        translation_key="bth08_probe_3_temperature",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLETemperatureMapping(
                    dp_id=5,
                    coefficient=10.0,
                    is_available=is_bth08_probe_connected,
                    description=SensorEntityDescription(
                        key="probe_4_temperature",
                        translation_key="bth08_probe_4_temperature",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=14,
                    description=SensorEntityDescription(
                        key="battery_state",
                        device_class=SensorDeviceClass.ENUM,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        options=[
                            "idle",
                            "charging",
                            "low_battery",
                        ],
                    ),
                ),
                TuyaBLETemperatureMapping(
                    dp_id=28,
                    coefficient=10.0,
                    is_available=is_bth08_probe_connected,
                    description=SensorEntityDescription(
                        key="probe_5_temperature",
                        translation_key="bth08_probe_5_temperature",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
                TuyaBLETemperatureMapping(
                    dp_id=29,
                    coefficient=10.0,
                    is_available=is_bth08_probe_connected,
                    description=SensorEntityDescription(
                        key="probe_6_temperature",
                        translation_key="bth08_probe_6_temperature",
                        device_class=SensorDeviceClass.TEMPERATURE,
                        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                        state_class=SensorStateClass.MEASUREMENT,
                    ),
                ),
            ],
            **dict.fromkeys(
                [
                    "iv13iqhf",  # Lidl GRILLMEISTER Bluetooth Cooking Thermometer
                    "3rzngbyy",  # Lidl GRILLMEISTER Grill Thermometer GTGT 2.4 A2
                ],
                [
                    TuyaBLEBatteryMapping(dp_id=1),
                    TuyaBLETemperatureMapping(
                        dp_id=2,
                        coefficient=10.0,
                        description=SensorEntityDescription(
                            key="probe_1_temperature",
                            device_class=SensorDeviceClass.TEMPERATURE,
                            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                        getter=probe_temperature_getter,
                    ),
                    TuyaBLETemperatureMapping(
                        dp_id=3,
                        coefficient=10.0,
                        description=SensorEntityDescription(
                            key="probe_2_temperature",
                            device_class=SensorDeviceClass.TEMPERATURE,
                            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                            state_class=SensorStateClass.MEASUREMENT,
                        ),
                        getter=probe_temperature_getter,
                    ),
                ],
            ),
        },
    ),
    "gcj": TuyaBLECategorySensorMapping(
        products={
            "9hdajpiw": [
                TuyaBLEBatteryMapping(
                    dp_id=13,
                    dp_type=TuyaBLEDataPointType.DT_VALUE,
                    # This device returns both DP_VALUE and DP_RAW for this DP,
                    # but the DP_VALUE is what we need for battery percentage.
                    getter=lambda self: (
                        setattr(self, "_attr_native_value", dp.value)
                        if (dp := self._device.datapoints[self._mapping.dp_id])
                        and dp.type == self._mapping.dp_type
                        else None
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=101,  # MachineStatus
                    description=SensorEntityDescription(
                        key="activity",
                        device_class=SensorDeviceClass.ENUM,
                        options=[status.lower() for status in PARKSIDE_MOWER_STATUSES],
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=111,  # MachineErrorLog
                    description=SensorEntityDescription(
                        key="error_log",
                        icon="mdi:alert-box-outline",
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                    getter=machine_error_log_getter,
                ),
                TuyaBLESensorMapping(
                    dp_id=112,  # MachineWorkLog
                    description=SensorEntityDescription(
                        key="work_log",
                        icon="mdi:history",
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                    getter=machine_work_log_getter,
                ),
                TuyaBLESensorMapping(
                    dp_id=110,  # MachineAppointment
                    description=SensorEntityDescription(
                        key="schedule",
                        icon="mdi:calendar-clock",
                        entity_category=EntityCategory.DIAGNOSTIC,
                        entity_registry_enabled_default=False,
                    ),
                    getter=machine_schedule_getter,
                ),
                TuyaBLESensorMapping(
                    dp_id=113,  # MachinePartition
                    description=SensorEntityDescription(
                        key="zones",
                        icon="mdi:map-marker-multiple",
                        entity_category=EntityCategory.DIAGNOSTIC,
                        entity_registry_enabled_default=False,
                    ),
                    getter=machine_zones_getter,
                ),
                TuyaBLESensorMapping(
                    dp_id=134,  # VersionEeportMCU
                    description=SensorEntityDescription(
                        key="firmware_version",
                        icon="mdi:chip",
                        entity_category=EntityCategory.DIAGNOSTIC,
                    ),
                ),
                TuyaBLESensorMapping(
                    dp_id=103,  # MachineWarning
                    description=SensorEntityDescription(
                        key="machine_warning",
                        device_class=SensorDeviceClass.ENUM,
                        entity_category=EntityCategory.DIAGNOSTIC,
                        options=[
                            warning.lower() for warning in PARKSIDE_MOWER_WARNINGS
                        ],
                    ),
                ),
            ],
        },
    ),
    "mt": TuyaBLECategorySensorMapping(
        products={},
        mapping=[  # Smart toilet / bidet seat
            TuyaBLESensorMapping(
                dp_id=25,
                description=SensorEntityDescription(
                    key="seat_temperature",
                    device_class=SensorDeviceClass.TEMPERATURE,
                    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                    state_class=SensorStateClass.MEASUREMENT,
                ),
            ),
            TuyaBLESensorMapping(
                dp_id=17,
                description=SensorEntityDescription(
                    key="water_temperature",
                    device_class=SensorDeviceClass.TEMPERATURE,
                    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                    state_class=SensorStateClass.MEASUREMENT,
                ),
            ),
        ],
    ),
}


def rssi_getter(sensor: TuyaBLESensor) -> None:
    sensor._attr_native_value = sensor._device.rssi


rssi_mapping = TuyaBLESensorMapping(
    dp_id=SIGNAL_STRENGTH_DP_ID,
    description=SensorEntityDescription(
        key="signal_strength",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    getter=rssi_getter,
)


def get_mapping_by_device(device: TuyaBLEDevice) -> list[TuyaBLESensorMapping]:
    category = mapping.get(device.category)
    if category is not None and category.products is not None:
        product_mapping = category.products.get(device.product_id)
        if product_mapping is not None:
            return product_mapping
        if category.mapping is not None:
            return category.mapping

    return []


class TuyaBLESensor(TuyaBLEEntity, SensorEntity):
    """Representation of a Tuya BLE sensor."""

    platform = Platform.SENSOR

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: DataUpdateCoordinator,
        device: TuyaBLEDevice,
        product: TuyaBLEProductInfo,
        mapping: TuyaBLESensorMapping,
    ) -> None:
        super().__init__(hass, coordinator, device, product, mapping.description)
        self._mapping = mapping

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if self._mapping.getter is not None:
            self._mapping.getter(self)
        else:
            datapoint = self._device.datapoints[self._mapping.dp_id]
            if datapoint:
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
    entities: list[TuyaBLESensor] = [
        TuyaBLESensor(
            hass,
            data.coordinator,
            data.device,
            data.product,
            rssi_mapping,
        )
    ]
    for mapping in mappings:
        if mapping.force_add or data.device.datapoints.has_id(
            mapping.dp_id, mapping.dp_type
        ):
            entities.append(
                TuyaBLESensor(
                    hass,
                    data.coordinator,
                    data.device,
                    data.product,
                    mapping,
                )
            )
    async_add_entities(entities)
