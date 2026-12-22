"""The Tuya BLE integration."""

from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Final

import logging
from homeassistant.const import CONF_ADDRESS, CONF_DEVICE_ID, Platform

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import (
    DeviceInfo,
    EntityDescription,
    generate_entity_id,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from home_assistant_bluetooth import BluetoothServiceInfoBleak
from .tuya_ble import (
    AbstaractTuyaBLEDeviceManager,
    TuyaBLEDataPoint,
    TuyaBLEDataPointType,
    TuyaBLEDevice,
    TuyaBLEDeviceCredentials,
    TuyaBLEDeviceFunction,
)

from .cloud import HASSTuyaBLEDeviceManager
from .const import (
    DEVICE_DEF_MANUFACTURER,
    DOMAIN,
    FINGERBOT_BUTTON_EVENT,
    SET_DISCONNECTED_DELAY,
    DPCode,
    DPType,
)


# Data points that identify a socket with energy metering. The Tuya cloud
# specification of such a device always carries the switch plus at least one of
# the metering codes, whichever product id it is sold under, so support can be
# resolved from the device itself instead of a per-product id table.
SMART_PLUG_SWITCH_CODES: Final = (DPCode.SWITCH_1, DPCode.SWITCH)
SMART_PLUG_ENERGY_CODES: Final = (
    DPCode.CUR_POWER,
    DPCode.CUR_VOLTAGE,
    DPCode.CUR_CURRENT,
    DPCode.ADD_ELE,
)
# Categories documented as sockets. The generic mapping is deliberately kept
# to these categories so a heater or fan with metering data points cannot be
# exposed as an outlet by accident.
SMART_PLUG_CATEGORIES: Final = frozenset({"cz", "pc", "tdq"})

from .base import IntegerTypeData, EnumTypeData

_LOGGER = logging.getLogger(__name__)


@dataclass
class TuyaBLEFingerbotInfo:
    """Model a fingerbot"""

    switch: int
    mode: int
    up_position: int
    down_position: int
    hold_time: int
    reverse_positions: int
    manual_control: int = 0
    program: int = 0


@dataclass
class TuyaBLEWaterValveInfo:
    """Model a water valve"""

    switch: bool
    countdown: int
    weather_delay: str
    smart_weather: str
    use_time: int


@dataclass
class TuyaBLEProductInfo:
    """Model product info"""

    name: str
    manufacturer: str = DEVICE_DEF_MANUFACTURER
    fingerbot: TuyaBLEFingerbotInfo | None = None
    watervalve: TuyaBLEWaterValveInfo | None = None
    lock: int | None = None
    model: str | None = None


class TuyaBLEEntity(CoordinatorEntity):
    """Tuya BLE base entity."""

    platform: Platform = Platform.SENSOR

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: TuyaBLECoordinator,
        device: TuyaBLEDevice,
        product: TuyaBLEProductInfo,
        description: EntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self._hass = hass
        self._coordinator = coordinator
        self._device = device
        self._product = product
        if description.translation_key is None:
            self._attr_translation_key = description.key
        self.entity_description = description
        self._attr_has_entity_name = True
        self._attr_device_info = get_device_info(self._device)
        self._attr_unique_id = f"{self._device.device_id}-{description.key}"
        self.entity_id = generate_entity_id(
            f"{self.platform}.{{}}", self._attr_unique_id, hass=hass
        )

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return self._coordinator.connected

    @property
    def device(self) -> TuyaBLEDevice:
        """Return the associated BLE Device."""
        return self._device

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self.async_write_ha_state()

    def send_dp_value(
        self,
        key: DPCode | None,
        dp_type: TuyaBLEDataPointType,
        value: bytes | bool | int | str | None = None,
    ) -> None:
        dpid = self.find_dpid(key)
        if dpid is not None:
            datapoint = self._device.datapoints.get_or_create(
                dpid,
                dp_type,
                value,
            )
            self._hass.create_task(datapoint.set_value(value))

    def _send_command(self, commands: list[dict[str, Any]]) -> None:
        """Send the commands to the device"""
        for command in commands:
            code = command.get("code")
            value = command.get("value")

            if code and value is not None:
                dttype = self.get_dptype(code)
                if isinstance(value, str):
                    # We suppose here that cloud JSON type are sent as string
                    if dttype in (DPType.STRING, DPType.JSON):
                        self.send_dp_value(code, TuyaBLEDataPointType.DT_STRING, value)
                    elif dttype == DPType.ENUM:
                        int_value = 0
                        values = self.device.function[code].values
                        if isinstance(values, dict):
                            values_range = values.get("range")
                            if isinstance(values_range, list):
                                int_value = (
                                    values_range.index(value)
                                    if value in values_range
                                    else None
                                )
                        self.send_dp_value(
                            code, TuyaBLEDataPointType.DT_ENUM, int_value
                        )

                elif isinstance(value, bool):
                    self.send_dp_value(code, TuyaBLEDataPointType.DT_BOOL, value)
                else:
                    self.send_dp_value(code, TuyaBLEDataPointType.DT_VALUE, value)

    def find_dpid(
        self, dpcode: DPCode | None, prefer_function: bool = False
    ) -> int | None:
        """Returns the dp id for the given code"""
        if dpcode is None:
            return None

        order = ["status_range", "function"]
        if prefer_function:
            order = ["function", "status_range"]
        for key in order:
            if dpcode in getattr(self.device, key):
                return getattr(self.device, key)[dpcode].dp_id

        return None

    def find_dpcode(
        self,
        dpcodes: str | DPCode | tuple[DPCode, ...] | None,
        *,
        prefer_function: bool = False,
        dptype: DPType | None = None,
    ) -> DPCode | EnumTypeData | IntegerTypeData | None:
        """Find a matching DP code available on for this device."""
        if dpcodes is None:
            return None

        if isinstance(dpcodes, str):
            dpcodes = (DPCode(dpcodes),)
        elif not isinstance(dpcodes, tuple):
            dpcodes = (dpcodes,)

        order = ["status_range", "function"]
        if prefer_function:
            order = ["function", "status_range"]

        # When we are not looking for a specific datatype, we can append status for
        # searching
        if not dptype:
            order.append("status")

        for dpcode in dpcodes:
            for key in order:
                if dpcode not in getattr(self.device, key):
                    continue
                if (
                    dptype == DPType.ENUM
                    and getattr(self.device, key)[dpcode].type == DPType.ENUM
                ):
                    if not (
                        enum_type := EnumTypeData.from_json(
                            dpcode, getattr(self.device, key)[dpcode].values
                        )
                    ):
                        continue
                    return enum_type

                if (
                    dptype == DPType.INTEGER
                    and getattr(self.device, key)[dpcode].type == DPType.INTEGER
                ):
                    if not (
                        integer_type := IntegerTypeData.from_json(
                            dpcode, getattr(self.device, key)[dpcode].values
                        )
                    ):
                        continue
                    return integer_type

                if dptype not in (DPType.ENUM, DPType.INTEGER):
                    return dpcode

        return None

    def get_dptype(
        self, dpcode: DPCode | None, prefer_function: bool = False
    ) -> DPType | None:
        """Find a matching DPCode data type available on for this device."""
        if dpcode is None:
            return None

        order = ["status_range", "function"]
        if prefer_function:
            order = ["function", "status_range"]
        for key in order:
            if dpcode in getattr(self.device, key):
                return DPType(getattr(self.device, key)[dpcode].type)

        return None


class TuyaBLECoordinator(DataUpdateCoordinator[None]):
    """Data coordinator for receiving Tuya BLE updates."""

    def __init__(self, hass: HomeAssistant, device: TuyaBLEDevice) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
        )
        self._device = device
        self._disconnected: bool = True
        self._unsub_disconnect: CALLBACK_TYPE | None = None
        self.last_updates: list[TuyaBLEDataPoint] | None = None
        device.register_connected_callback(self._async_handle_connect)
        device.register_callback(self._async_handle_update)
        device.register_disconnected_callback(self._async_handle_disconnect)

    @property
    def connected(self) -> bool:
        if not self._device.keep_connection:
            # On-demand mode: the link is dropped on purpose between commands,
            # so availability follows "has been reached", not "is connected".
            return self._device.reachable
        return not self._disconnected

    @callback
    def async_update_device_info(self) -> None:
        """Synchronize version metadata once it has been read over BLE."""
        device = self._device
        sw_version = _get_software_version(device)
        hw_version = device.hardware_version
        if sw_version is None and not hw_version:
            return

        registry = dr.async_get(self.hass)
        entry = registry.async_get_device(identifiers={(DOMAIN, device.address)})
        if entry is None:
            return

        changes = {}
        if sw_version is not None and entry.sw_version != sw_version:
            changes["sw_version"] = sw_version
        if hw_version and entry.hw_version != hw_version:
            changes["hw_version"] = hw_version
        if changes:
            registry.async_update_device(entry.id, **changes)

    @callback
    def _async_handle_connect(self) -> None:
        self.async_update_device_info()
        self.last_updates = None
        if self._unsub_disconnect is not None:
            self._unsub_disconnect()
        if self._disconnected:
            self._disconnected = False
            self.async_update_listeners()

    @callback
    def _async_handle_update(self, updates: list[TuyaBLEDataPoint]) -> None:
        """Just trigger the callbacks."""
        self._async_handle_connect()
        self.last_updates = updates
        self.async_set_updated_data(None)
        self.last_updates = None
        info = get_device_product_info(self._device)
        if info and info.fingerbot and info.fingerbot.manual_control != 0:
            for update in updates:
                if update.id == info.fingerbot.switch and update.changed_by_device:
                    self.hass.bus.fire(
                        FINGERBOT_BUTTON_EVENT,
                        {
                            CONF_ADDRESS: self._device.address,
                            CONF_DEVICE_ID: self._device.device_id,
                        },
                    )

    @callback
    def _set_disconnected(self, _: None) -> None:
        """Invoke the idle timeout callback, called when the alarm fires."""
        self.last_updates = None
        self._disconnected = True
        self._unsub_disconnect = None
        self.async_update_listeners()

    @callback
    def _async_handle_disconnect(self) -> None:
        """Trigger the callbacks for disconnected."""
        if self._unsub_disconnect is None:
            delay: float = SET_DISCONNECTED_DELAY
            self._unsub_disconnect = async_call_later(
                self.hass, delay, self._set_disconnected
            )


@dataclass
class TuyaBLEData:
    """Data for the Tuya BLE integration."""

    title: str
    device: TuyaBLEDevice
    product: TuyaBLEProductInfo
    manager: HASSTuyaBLEDeviceManager
    coordinator: TuyaBLECoordinator


@dataclass
class TuyaBLECategoryInfo:
    """Defines category info"""

    products: dict[str, TuyaBLEProductInfo]
    info: TuyaBLEProductInfo | None = None


devices_database: dict[str, TuyaBLECategoryInfo] = {
    "co2bj": TuyaBLECategoryInfo(
        products={
            **dict.fromkeys(
                ["59s19z5m", "wmb2xzj6"],  # device product_id
                TuyaBLEProductInfo(
                    name="CO2 Detector",
                ),
            ),
        },
    ),
    "wkf": TuyaBLECategoryInfo(
        products={
            **dict.fromkeys(
                [
                    "llflaywg",
                ],  # device product_id
                TuyaBLEProductInfo(
                    name="Thermostatic Radiator Valve",
                ),
            ),
        },
    ),
    "wxkg": TuyaBLECategoryInfo(
        products={
            "kpzc6pm8": TuyaBLEProductInfo(
                name="Arlec Smart Button",
                manufacturer="Arlec",
            ),
            "ja5osu5g": TuyaBLEProductInfo(
                name="Arlec Smart Button",
                manufacturer="Arlec",
            ),
        }
    ),
    "ms": TuyaBLECategoryInfo(
        products={
            "uyf1ewof": TuyaBLEProductInfo(
                name="Securosmart lock",
                manufacturer="Example Product",
                lock=1,
            ),
            **dict.fromkeys(
                [
                    "ludzroix",
                    "isk2p555",
                    "gumrixyt",
                    "uamrw6h3",
                    "sidhzylo",
                    "mqc2hevy",
                    "a6nttc41",
                    "7a4xvbtt",
                ],
                TuyaBLEProductInfo(  # device product_id
                    name="Smart Lock",
                    lock=1,
                ),
            ),
            "okkyfgfs": TuyaBLEProductInfo(
                name="TEKXDD Fingerprint Smart Lock",
                lock=1,
            ),
            "k53ok3u9": TuyaBLEProductInfo(
                name="Fingerprint Smart Lock",
                lock=1,
            ),
            "6fibxtph": TuyaBLEProductInfo(
                name="Primebras Athenas Lock",
                manufacturer="Primebras",
                lock=1,
            ),
            "99gv5nmz": TuyaBLEProductInfo(
                name="Foxgard Smart Fingerprint Door Lock",
                manufacturer="Foxgard",
                lock=1,
            ),
            "kpn4zaf7": TuyaBLEProductInfo(
                name="Invisible induction lock",
                manufacturer="BSTUOKEY",
                lock=1,
            ),
            "wgv4haro": TuyaBLEProductInfo(
                name="Guard Dog Security Smart Lock",
                manufacturer="Guard Dog Security",
                lock=1,
            ),
            "0qxp5u7s": TuyaBLEProductInfo(
                name="Pulido PLD_P130 Smart Lever Lock",
                lock=1,
            ),
        },
    ),
    "dcb": TuyaBLECategoryInfo(
        products={
            **dict.fromkeys(
                ["vllfabvs"],
                TuyaBLEProductInfo(  # device product_id
                    name="PARKSIDE Smart battery 4Ah",
                ),
            ),
            **dict.fromkeys(
                ["z5ztlw3k"],
                TuyaBLEProductInfo(  # device product_id
                    name="PARKSIDE Smart battery 4Ah",
                ),
            ),
            **dict.fromkeys(
                ["ajrhf1aj"],
                TuyaBLEProductInfo(  # device product_id
                    name="PARKSIDE Smart battery 8Ah",
                ),
            ),
            **dict.fromkeys(
                ["fay1puxy"],
                TuyaBLEProductInfo(  # device product_id
                    name="PARKSIDE Smart battery 12Ah",
                ),
            ),
        },
    ),
    "jtmspro": TuyaBLECategoryInfo(
        products={
            "6fibxtph": TuyaBLEProductInfo(
                name="Primebras Athenas Lock",
                manufacturer="Primebras",
                lock=1,
            ),
            **dict.fromkeys(
                [
                    "y2yaegze",
                    "qcrilcpr",
                ],
                TuyaBLEProductInfo(name="Drawer Lock CTL20H", lock=1),
            ),
            # CTL20 SmartLock: CTL20H datapoints, but no manual_lock or
            # lock_motor_state, so it gets a DP71 unlock button, not a lock.
            "tkbdvrzr": TuyaBLEProductInfo(name="Drawer Lock CTL20"),
            "hc7n0urm": TuyaBLEProductInfo(  # device product_id
                name="A1 Ultra-JM",
            ),
            "stugc8dl": TuyaBLEProductInfo(name="HU06 Smart Lock", lock=1),
            "xicdxood": TuyaBLEProductInfo(name="Raycube K7 Pro+", lock=1),
            "oyqux5vv": TuyaBLEProductInfo(name="LA-01 Smart lock", lock=1),
            "rlyxv7pe": TuyaBLEProductInfo(name="A1 PRO MAX", lock=1),
            "ebd5e0uauqx0vfsp": TuyaBLEProductInfo(name="CentralAcesso"),
            "ajk32biq": TuyaBLEProductInfo(name="B16", lock=1),
            "z7lj676i": TuyaBLEProductInfo(name="Smart Cylinder Lock", lock=1),
            "hs21i377": TuyaBLEProductInfo(name="Smart Cylinder Lock"),
            "kholoaew": TuyaBLEProductInfo(name="Smart Lock"),
            "2hmqh0ty": TuyaBLEProductInfo(name="EL605A Knob Lock", lock=1),
            "djrqe0q6": TuyaBLEProductInfo(name="Smart Lock C-014S", lock=1),
            "dappsdq4": TuyaBLEProductInfo(name="8052F66 Smart Lock", lock=1),
            "pyawczjj": TuyaBLEProductInfo(name="CS-9 Smart Fingerprint Lock", lock=1),
            "yfqp0shy": TuyaBLEProductInfo(
                name="Gainsborough Liberty BLE Lock (GGC01HA)", lock=1
            ),
            "qicggi0m": TuyaBLEProductInfo(
                name="XCase NX-4964 Lock Box",
                manufacturer="XCase",
                lock=1,
            ),
        },
    ),
    "szjqr": TuyaBLECategoryInfo(
        products={
            **dict.fromkeys(
                ["bo25vaxy"],  # CBF02V2 Finger Robot
                TuyaBLEProductInfo(
                    name="Finger Robot CBF02V2",
                    fingerbot=TuyaBLEFingerbotInfo(
                        switch=1,
                        mode=2,
                        up_position=4,
                        down_position=5,
                        hold_time=3,
                        reverse_positions=0,
                    ),
                ),
            ),
            "3yqdo5yt": TuyaBLEProductInfo(  # device product_id
                name="CUBETOUCH 1s",
                fingerbot=TuyaBLEFingerbotInfo(
                    switch=1,
                    mode=2,
                    up_position=5,
                    down_position=6,
                    hold_time=3,
                    reverse_positions=4,
                ),
            ),
            "xhf790if": TuyaBLEProductInfo(  # device product_id
                name="CubeTouch II",
                fingerbot=TuyaBLEFingerbotInfo(
                    switch=1,
                    mode=2,
                    up_position=5,
                    down_position=6,
                    hold_time=3,
                    reverse_positions=4,
                ),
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
                ],  # device product_ids
                TuyaBLEProductInfo(
                    name="Fingerbot Plus",
                    fingerbot=TuyaBLEFingerbotInfo(
                        switch=2,
                        mode=8,
                        up_position=15,
                        down_position=9,
                        hold_time=10,
                        reverse_positions=11,
                        manual_control=17,
                        program=121,
                    ),
                ),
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
                ],  # device product_ids
                TuyaBLEProductInfo(
                    name="Fingerbot",
                    fingerbot=TuyaBLEFingerbotInfo(
                        switch=2,
                        mode=8,
                        up_position=15,
                        down_position=9,
                        hold_time=10,
                        reverse_positions=11,
                        program=121,
                    ),
                ),
            ),
            "yn4x5fa7": TuyaBLEProductInfo(
                name="Nedis SmartLife Finger Robot",
                fingerbot=TuyaBLEFingerbotInfo(
                    switch=1,
                    mode=2,
                    up_position=4,
                    down_position=5,
                    hold_time=3,
                    reverse_positions=6,
                ),
            ),
        },
    ),
    "kg": TuyaBLECategoryInfo(
        products={
            **dict.fromkeys(
                [
                    "mknd4lci",
                    "riecov42",
                    "bs3ubslo",
                    "gnpbj0bq",
                    "6jcvqwh0",
                ],  # device product_ids
                TuyaBLEProductInfo(
                    name="Fingerbot Plus",
                    fingerbot=TuyaBLEFingerbotInfo(
                        switch=1,
                        mode=101,
                        up_position=106,
                        down_position=102,
                        hold_time=103,
                        reverse_positions=104,
                        manual_control=107,
                        program=109,
                    ),
                ),
            ),
            "4ctjfrzq": TuyaBLEProductInfo(
                name="Switch Robot",
            ),
        },
    ),
    "wk": TuyaBLECategoryInfo(
        products={
            **dict.fromkeys(
                [
                    "drlajpqc",
                    "nhj2j7su",
                    "zmachryv",
                ],  # device product_id
                TuyaBLEProductInfo(
                    name="Thermostatic Radiator Valve",
                ),
            ),
        },
    ),
    "qn": TuyaBLECategoryInfo(
        products={
            # Parking diesel heater
            # - 1  switch            (bool)
            # - 2  temp_set          (value, 0-40 C)
            # - 3  temp_current      (value, -20-300 C) heat exchanger, not room
            # - 4  mode              (enum: smart, auto)
            # - 5  level             (enum: 1-5, cloud allows setting 1-3)
            # - 11 work_state        (enum: heating)
            # - 13 temp_unit_convert (enum: c, f)
            "vmdizama": TuyaBLEProductInfo(
                name="Diesel Heater",
                manufacturer="MaXpeedingRods",
            ),
        },
    ),
    "wsdcg": TuyaBLECategoryInfo(
        products={
            "ojzlzzsw": TuyaBLEProductInfo(name="Soil moisture sensor"),
            "iv7hudlj": TuyaBLEProductInfo(name="Temperature Humidity Sensor"),
            "jm6iasmb": TuyaBLEProductInfo(name="Temperature Humidity Sensor"),
            "tv6peegl": TuyaBLEProductInfo(name="Soil Thermo-Hygrometer"),
            "vlzqwckk": TuyaBLEProductInfo(name="Temperature Humidity Sensor"),
            "tr0kabuq": TuyaBLEProductInfo(name="Temperature Humidity Sensor"),
            "6lbesej0": TuyaBLEProductInfo(name="Temperature Humidity Sensor SS302"),
            "vyfoip9h": TuyaBLEProductInfo(name="Temperature Humidity Sensor"),
            "1jvidcsf": TuyaBLEProductInfo(name="Temperature Humidity Sensor"),
        },
    ),
    "znhsb": TuyaBLECategoryInfo(
        products={
            "cdlandip": TuyaBLEProductInfo(name="Smart water bottle"),
        },
    ),
    "sfkzq": TuyaBLECategoryInfo(
        products={
            "16wgjvck": TuyaBLEProductInfo(
                name="Aldi/Ferrex Smart Water Valve",
                watervalve=TuyaBLEWaterValveInfo(
                    switch=1,
                    countdown=11,
                    weather_delay=10,
                    smart_weather=13,
                    use_time=15,
                ),
            ),
            **dict.fromkeys(
                [
                    "6pahkcau",
                    "hfgdqhho",
                    "qycalacn",
                    "fnlw6npo",
                    "jjqi2syk",
                ],  # device product_ids
                TuyaBLEProductInfo(
                    name="Irrigation computer",
                ),
            ),
            **dict.fromkeys(
                [
                    "svhikeyq",
                    "0axr5s0b",
                    "e1poaiwa",
                    "d4vpmigg",
                ],  # device product_id
                TuyaBLEProductInfo(
                    name="Valve controller",
                    watervalve=TuyaBLEWaterValveInfo(
                        switch=1,
                        countdown=11,
                        weather_delay=10,
                        smart_weather=13,
                        use_time=15,
                    ),
                ),
            ),
            **dict.fromkeys(
                [
                    "nxquc5lb",
                    "46zia2nz",
                    "1fcnd8xk",
                ],
                TuyaBLEProductInfo(
                    name="Water valve controller",
                    watervalve=TuyaBLEWaterValveInfo(
                        switch=1,
                        countdown=8,
                        weather_delay=10,
                        smart_weather=13,
                        use_time=9,
                    ),
                ),
            ),
            "ldcdnigc": TuyaBLEProductInfo(
                name="ZX-7378 Smart Irrigation Controller",
            ),
            "ojrvmfkk": TuyaBLEProductInfo(
                name="Unistyle WT-04W Water Timer",
                manufacturer="Unistyle",
            ),
            "tqzkwarw": TuyaBLEProductInfo(
                name="HCT-611 Water Timer",
            ),
            "8t5hebn0": TuyaBLEProductInfo(
                name="MoistenLand Water Timer",
                manufacturer="MoistenLand",
            ),
        },
    ),
    "ggq": TuyaBLECategoryInfo(
        products={
            "jntxv3q4": TuyaBLEProductInfo(
                name="YZD02B dual irrigation timer",
            ),
            **dict.fromkeys(
                ["6pahkcau", "hfgdqhho"],  # PPB A1  # SGW08  # device product_id
                TuyaBLEProductInfo(
                    name="Irrigation computer",
                ),
            ),
        },
    ),
    "dd": TuyaBLECategoryInfo(
        products={
            "nvfrtxlq": TuyaBLEProductInfo(
                name="LGB102 Magic Strip Lights",
                manufacturer="Magiacous",
            ),
            "umzu0c2y": TuyaBLEProductInfo(
                name="Floor Lamp",
                manufacturer="Magiacous",
            ),
            "6jxcdae1": TuyaBLEProductInfo(
                name="Sunset Lamp",
                manufacturer="Comfamoli",
            ),
            "0qgrjxum": TuyaBLEProductInfo(name="RGB Strip Light"),
        },
        info=TuyaBLEProductInfo(
            name="Lights",
        ),
    ),
    "dj": TuyaBLECategoryInfo(
        products={
            "bpqbwf8y": TuyaBLEProductInfo(
                name="LED BULB B509Z2",
            ),
            "c2twgywo": TuyaBLEProductInfo(
                name="BS64 Stair Light Controller",
                manufacturer="MiBoxer",
            ),
        },
    ),
    # Socket and power socket. Every product id is accepted: the switch is
    # built from the data points the device itself declares, so no per-product
    # id table is needed. The metering data points only identify the socket.
    "cz": TuyaBLECategoryInfo(
        products={},
        info=TuyaBLEProductInfo(name="Smart plug"),
    ),
    "pc": TuyaBLECategoryInfo(
        products={},
        info=TuyaBLEProductInfo(name="Smart plug"),
    ),
    "tdq": TuyaBLECategoryInfo(
        products={},
        info=TuyaBLEProductInfo(name="Smart plug"),
    ),
    "cl": TuyaBLECategoryInfo(
        products={
            **dict.fromkeys(
                ["4pbr8eig", "vlwf3ud6", "ousymtkt"],
                TuyaBLEProductInfo(name="Blind Controller"),
            ),
            "kcy0x4pi": TuyaBLEProductInfo(name="Curtain Controller"),
            "cq7xquhj": TuyaBLEProductInfo(name="Curtain Robot"),
            "dy4dh1q0": TuyaBLEProductInfo(name="AOK AM24 Venetian Blinds Motor"),
            "v3fzfd2y": TuyaBLEProductInfo(name="AOK AM25 Roller Blinds Motor"),
            "dmpnppa5": TuyaBLEProductInfo(
                name="A-OK AM25A Roller Blind Motor",
                manufacturer="A-OK",
                model="AM25A",
            ),
        }
    ),
    "ycjqr": TuyaBLECategoryInfo(
        products={
            "etyv1vi5": TuyaBLEProductInfo(
                name="Pool Skimmer V1T",
            ),
        },
    ),
    "ccjqr": TuyaBLECategoryInfo(
        products={
            "pnxl0r3l": TuyaBLEProductInfo(
                name="Window Cleaner Robot",
            ),
        },
    ),
    "zwjcy": TuyaBLECategoryInfo(
        products={
            "gpkyrocn": TuyaBLEProductInfo(
                name="Soil moisture sensor",
            ),
            "gvygg3m8": TuyaBLEProductInfo(
                name="Smartlife Plant Sensor SGS01",
            ),
            "jabotj1z": TuyaBLEProductInfo(
                name="SRB-PM01 Soil Moisture Sensor",
            ),
        },
    ),
    "slj": TuyaBLECategoryInfo(
        products={
            "mqqna0px": TuyaBLEProductInfo(
                name="RESTMO BT Water Meter",
            ),
        },
    ),
    "jsq": TuyaBLECategoryInfo(
        products={
            "if1nolcm": TuyaBLEProductInfo(
                name="DT-T2190A Aroma Diffuser",
                manufacturer="Dituo",
            ),
        },
    ),
    "gcj": TuyaBLECategoryInfo(
        products={
            "9hdajpiw": TuyaBLEProductInfo(  # device product_id
                name="Robot Mower PAMRC 250 A1 (BT) City",
            ),
        },
    ),
    "swtz": TuyaBLECategoryInfo(
        products={
            "iv13iqhf": TuyaBLEProductInfo(  # device product_id
                name="GRILLMEISTER Bluetooth Cooking Thermometer",
            ),
            "3rzngbyy": TuyaBLEProductInfo(  # GTGT 2.4 A2 / BBQ-SHUNKANG
                name="GRILLMEISTER Grill Thermometer",
            ),
        },
    ),
    "mt": TuyaBLECategoryInfo(
        products={},
        info=TuyaBLEProductInfo(
            name="Smart Toilet",
        ),
    ),
}


def get_product_info_by_ids(
    category: str, product_id: str
) -> TuyaBLEProductInfo | None:
    category_info = devices_database.get(category)
    if category_info is not None:
        product_info = category_info.products.get(product_id)
        if product_info is not None:
            return product_info
        return category_info.info

    return None


def get_device_product_info(device: TuyaBLEDevice) -> TuyaBLEProductInfo | None:
    return get_product_info_by_ids(device.category, device.product_id)


def find_device_function(
    device: TuyaBLEDevice, codes: tuple[DPCode, ...]
) -> TuyaBLEDeviceFunction | None:
    """Return the device function declared for the first matching data point.

    Until the device is connected, the cloud specification is the only source
    of its data points. Both `function` (writable) and `status_range`
    (read-only) hold the same code -> dp_id mapping.
    """
    for code in codes:
        function = device.function.get(code) or device.status_range.get(code)
        if function is not None:
            return function
    return None


def find_writable_function(
    device: TuyaBLEDevice, codes: tuple[DPCode, ...]
) -> TuyaBLEDeviceFunction | None:
    """Return the first matching writable function, ignoring status ranges."""
    for code in codes:
        function = device.function.get(code)
        if function is not None:
            return function
    return None


def is_energy_plug(device: TuyaBLEDevice) -> bool:
    """Return whether the device describes a socket with energy metering."""
    switch = find_writable_function(device, SMART_PLUG_SWITCH_CODES)
    if switch is None or switch.type != DPType.BOOLEAN:
        return False
    return any(
        find_device_function(device, (code,)) is not None
        for code in SMART_PLUG_ENERGY_CODES
    )


def get_short_address(address: str) -> str:
    """Short address"""
    results = address.replace("-", ":").upper().split(":")
    return f"{results[-3]}{results[-2]}{results[-1]}"[-6:]


async def get_device_readable_name(
    discovery_info: BluetoothServiceInfoBleak,
    manager: AbstaractTuyaBLEDeviceManager | None,
) -> str:
    """Readable name"""
    credentials: TuyaBLEDeviceCredentials | None = None
    product_info: TuyaBLEProductInfo | None = None
    if manager:
        credentials = await manager.get_device_credentials(discovery_info.address)
        if credentials:
            product_info = get_product_info_by_ids(
                credentials.category,
                credentials.product_id,
            )
    short_address = get_short_address(discovery_info.address)
    if product_info:
        return "%s %s" % (product_info.name, short_address)
    if credentials:
        return "%s %s" % (credentials.device_name, short_address)
    return "%s %s" % (discovery_info.device.name, short_address)


def _get_software_version(device: TuyaBLEDevice) -> str | None:
    if device.device_version and device.protocol_version:
        return f"{device.device_version} (protocol {device.protocol_version})"
    return None


def get_device_info(device: TuyaBLEDevice) -> DeviceInfo | None:
    product_info = None
    if device.category and device.product_id:
        product_info = get_product_info_by_ids(device.category, device.product_id)
    product_name: str
    if product_info:
        product_name = product_info.name
    else:
        product_name = device.name
    result = DeviceInfo(
        connections={(dr.CONNECTION_BLUETOOTH, device.address)},
        identifiers={(DOMAIN, device.address)},
        manufacturer=(
            product_info.manufacturer if product_info else DEVICE_DEF_MANUFACTURER
        ),
        model=("%s (%s)")
        % (
            (product_info.model if product_info else None)
            or device.product_model
            or product_name,
            device.product_id,
        ),
        name=("%s %s")
        % (
            product_name,
            get_short_address(device.address),
        ),
    )
    if device.hardware_version:
        result["hw_version"] = device.hardware_version
    if (sw_version := _get_software_version(device)) is not None:
        result["sw_version"] = sw_version
    return result
