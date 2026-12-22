from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import logging
import secrets
import time
from collections.abc import Callable, Hashable
from struct import pack, unpack
from dataclasses import dataclass
from typing import Any

import json

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakDBusError
from bleak_retry_connector import BLEAK_BACKOFF_TIME
from bleak_retry_connector import BLEAK_RETRY_EXCEPTIONS
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    BleakError,
    BleakNotFoundError,
    establish_connection,
)
from Crypto.Cipher import AES

from .const import (
    CHARACTERISTIC_NOTIFY,
    CHARACTERISTIC_NOTIFY_FD50,
    CHARACTERISTIC_WRITE,
    CONNECT_ATTEMPTS,
    GATT_MTU,
    MANUFACTURER_DATA_ID,
    NOTIFY_ATTEMPTS,
    NOTIFY_RETRY_DELAY,
    POST_CONNECT_DELAY,
    DEFAULT_IDLE_DISCONNECT_DELAY,
    RECONNECT_BACKOFF_MAX,
    RECONNECT_BACKOFF_MIN,
    RESPONSE_WAIT_TIMEOUT,
    SERVICE_CHARACTERISTICS,
    SERVICE_UUID_TEMP,
    SERVICE_UUIDS,
    TuyaBLECode,
    TuyaBLEDataPointType,
)

from ..const import (
    DPType,
    SENSITIVE_DP71_PRODUCT_IDS,
)

from .exceptions import (
    TuyaBLEError,
    TuyaBLEDataCRCError,
    TuyaBLEDataFormatError,
    TuyaBLEDataLengthError,
    TuyaBLEDeviceError,
    TuyaBLEEnumValueError,
)
from .manager import AbstaractTuyaBLEDeviceManager, TuyaBLEDeviceCredentials
from .security import TuyaBLESecurityMaterial

_LOGGER = logging.getLogger(__name__)


BLEAK_EXCEPTIONS = (*BLEAK_RETRY_EXCEPTIONS, OSError)


FD50_DEVICE_INFO_PRODUCT_IDS = frozenset(
    {
        "6fibxtph",  # Primebras Athenas Lock
        "jntxv3q4",
        "9hdajpiw",
        "2hmqh0ty",
        "qcrilcpr",
        "djrqe0q6",
        "c2twgywo",
        "tkbdvrzr",
        "y2yaegze",
    }
)

# TuyaOS FD50 lock with protocol-v4 framing that advertises its negotiated MTU.
DEVICE_INFO_PAYLOAD_F4_PRODUCT_IDS = frozenset({"dappsdq4"})


# Devices that use legacy key derivation even when the cloud returns a sec_key.
# This is independent of the FD50 payload quirk: mknd4lci uses standard framing.
# cq7xquhj (curtain robot) does not use the FD50 framing, but ignores the
# device-info request when it is encrypted with the v2 (SecKey) login key.
# y2yaegze (Drawer Lock CTL20H) behaves like its sibling qcrilcpr: it stays
# silent unless the FD50 framing and the legacy key derivation are combined.
# vllfabvs and z5ztlw3k (PARKSIDE Smart battery 4Ah) also ignore the
# v2-encrypted device-info request.
# dy4dh1q0 (A-OK AM24 venetian blind motor) only pairs with the legacy key
# derivation.
LEGACY_KEY_DERIVATION_PRODUCT_IDS = frozenset(
    {
        "6fibxtph",  # Primebras Athenas Lock
        "2hmqh0ty",  # EL605A Knob Lock, silent with the v2 login key
        "qcrilcpr",
        "y2yaegze",
        "mknd4lci",
        "gvygg3m8",
        "c2twgywo",
        "cq7xquhj",
        "vllfabvs",
        "z5ztlw3k",
        "tkbdvrzr",
        "axcgw2ox",  # smart toilet seat (category mt), silent with the v2 login key
        "dy4dh1q0",
        "dmpnppa5",  # A-OK AM25A, standard A201 framing with classic keys
        "etyv1vi5",  # Pool skimmer V1T, no response with the v2 login key
    }
)

# Products whose DP 71 carries a secret (unlock check value): never log its value.
SENSITIVE_DP71_PRODUCT_IDS = frozenset({"dappsdq4", "y2yaegze"})


# @dataclass
class TuyaBLEEntityDescription:
    # Added to info that we get from the cloud
    function: list[dict[str, dict]] | None = None
    status_range: list[dict[str, dict]] | None = None

    # Replace the values that we got from the cloud
    values_overrides: dict[str, dict] | None = None

    # Values if nothing was set from the cloud
    values_defaults: dict[str, dict] | None = None


class TuyaBLEDataPoint:
    def __init__(
        self,
        owner: TuyaBLEDataPoints,
        id: int,
        timestamp: float,
        flags: int,
        type: TuyaBLEDataPointType,
        value: bytes | bool | int | str,
    ) -> None:
        self._owner = owner
        self._id = id
        self._value = value
        self._changed_by_device = False
        self._update_from_device(timestamp, flags, type, value)

    def __repr__(self) -> str:
        return f"<TuyaBLEDataPoint id={self.id} timestamp={self.timestamp} type={self.type} flags={self.flags} value={self.value}>"

    def _update_from_device(
        self,
        timestamp: float,
        flags: int,
        type: TuyaBLEDataPointType,
        value: bytes | bool | int | str,
    ) -> None:
        self._timestamp = timestamp
        self._flags = flags
        self._type = type
        self._changed_by_device = self._value != value
        self._value = value

    def _get_value(self) -> bytes:
        match self._type:
            case TuyaBLEDataPointType.DT_RAW | TuyaBLEDataPointType.DT_BITMAP:
                return self._value
            case TuyaBLEDataPointType.DT_BOOL:
                return pack(">B", 1 if self._value else 0)
            case TuyaBLEDataPointType.DT_VALUE:
                return pack(">i", self._value)
            case TuyaBLEDataPointType.DT_ENUM:
                if self._value > 0xFFFF:
                    return pack(">I", self._value)
                if self._value > 0xFF:
                    return pack(">H", self._value)

                return pack(">B", self._value)
            case TuyaBLEDataPointType.DT_STRING:
                return self._value.encode()

    @property
    def id(self) -> int:
        return self._id

    @property
    def timestamp(self) -> float:
        return self._timestamp

    @property
    def flags(self) -> int:
        return self._flags

    @property
    def type(self) -> TuyaBLEDataPointType:
        return self._type

    @property
    def value(self) -> bytes | bool | int | str:
        return self._value

    @property
    def changed_by_device(self) -> bool:
        return self._changed_by_device

    def __str__(self):
        return f"{self}"

    async def set_value(self, value: bytes | bool | int | str) -> bool:
        previous_value = self._value
        match self._type:
            case TuyaBLEDataPointType.DT_RAW | TuyaBLEDataPointType.DT_BITMAP:
                self._value = bytes(value)
            case TuyaBLEDataPointType.DT_BOOL:
                self._value = bool(value)
            case TuyaBLEDataPointType.DT_VALUE:
                self._value = int(value)
            case TuyaBLEDataPointType.DT_ENUM:
                value = int(value)
                if value >= 0:
                    self._value = value
                else:
                    raise TuyaBLEEnumValueError()

            case TuyaBLEDataPointType.DT_STRING:
                self._value = str(value)

        self._changed_by_device = False
        try:
            accepted = await self._owner._update_from_user(self._id)
        except Exception:
            self._value = previous_value
            raise
        if not accepted:
            self._value = previous_value
        return accepted


class TuyaBLEDataPoints:
    """Models DPs"""

    def __init__(self, owner: TuyaBLEDevice) -> None:
        self._owner = owner
        self._datapoints: dict[int, TuyaBLEDataPoint] = {}
        self._update_started: int = 0
        self._updated_datapoints: list[int] = []
        self._last_data_received: datetime | None = None

    def __len__(self) -> int:
        return len(self._datapoints)

    def __getitem__(self, key: int) -> TuyaBLEDataPoint | None:
        return self._datapoints.get(key)

    def __dict__(self) -> dict:
        return self._datapoints

    @property
    def last_data_received(self) -> datetime | None:
        """Last data received"""
        return self._last_data_received

    def has_id(self, id: int, type: TuyaBLEDataPointType | None = None) -> bool:
        return (id in self._datapoints) and (
            (type is None) or (self._datapoints[id].type == type)
        )

    def get_or_create(
        self,
        id: int,
        type: TuyaBLEDataPointType,
        value: bytes | bool | int | str | None = None,
    ) -> TuyaBLEDataPoint:
        """Lazy loaded datapoint"""
        datapoint = self._datapoints.get(id)
        if datapoint:
            return datapoint
        datapoint = TuyaBLEDataPoint(self, id, time.time(), 0, type, value)
        self._datapoints[id] = datapoint
        return datapoint

    def begin_update(self) -> None:
        self._update_started += 1

    async def end_update(self) -> None:
        if self._update_started > 0:
            self._update_started -= 1
            if self._update_started == 0 and len(self._updated_datapoints) > 0:
                await self._owner._send_datapoints(self._updated_datapoints)
                self._updated_datapoints = []

    def _update_from_device(
        self,
        dp_id: int,
        timestamp: float,
        flags: int,
        type: TuyaBLEDataPointType,
        value: bytes | bool | int | str,
    ) -> None:
        self._last_data_received = datetime.now(timezone.utc)
        dp = self._datapoints.get(dp_id)
        if dp:
            dp._update_from_device(timestamp, flags, type, value)
        else:
            self._datapoints[dp_id] = TuyaBLEDataPoint(
                self, dp_id, timestamp, flags, type, value
            )

    async def _update_from_user(self, dp_id: int) -> bool:
        if self._update_started > 0:
            if dp_id in self._updated_datapoints:
                self._updated_datapoints.remove(dp_id)
            self._updated_datapoints.append(dp_id)
            return True
        accepted = await self._owner._send_datapoints([dp_id])
        if accepted:
            # The device has accepted the write, so the new value is the current
            # state of the datapoint: notify the listeners, exactly like the
            # atomic write path does. Devices may report the value back over
            # BLE, but some of them never do and the state would stay stale.
            self._owner._fire_callbacks([self._datapoints[dp_id]])
        return accepted


global_connect_lock = asyncio.Lock()


@dataclass
class TuyaBLEDeviceFunction:
    """Models a code, DP and values"""

    code: str
    dp_id: int
    type: DPType
    values: str | dict | list | None

    def __setattr__(self, name: str, value: str | dict | list | None):
        if name == "values":
            # string values are JSON representations of the actual values
            if isinstance(value, str) and (v := json.loads(value)):
                value = v
        super().__setattr__(name, value)


class TuyaBLEDevice:
    """Abstract model of a device"""

    def __init__(
        self,
        device_manager: AbstaractTuyaBLEDeviceManager,
        ble_device: BLEDevice,
        advertisement_data: AdvertisementData | None = None,
        keep_connection: bool = True,
        idle_disconnect_delay: int = DEFAULT_IDLE_DISCONNECT_DELAY,
    ) -> None:
        """Init the TuyaBLE."""
        self._device_manager = device_manager
        self._device_info: TuyaBLEDeviceCredentials | None = None
        self._ble_device = ble_device
        self._advertisement_data = advertisement_data
        self._operation_lock = asyncio.Lock()
        self._connect_lock = asyncio.Lock()
        self._client: BleakClientWithServiceCache | None = None
        self._characteristic_notify = CHARACTERISTIC_NOTIFY
        self._characteristic_write = CHARACTERISTIC_WRITE
        self._expected_disconnect = False
        self._connected_callbacks: list[Callable[[], None]] = []
        self._callbacks: list[Callable[[list[TuyaBLEDataPoint]], None]] = []
        self._disconnected_callbacks: list[Callable[[], None]] = []
        self._current_seq_num = 1
        self._seq_num_lock = asyncio.Lock()

        self._is_bound = False
        self._flags = 0
        self._protocol_version = 2

        self._device_version: str = ""
        self._protocol_version_str: str = ""
        self._hardware_version: str = ""

        self._device_info: TuyaBLEDeviceCredentials | None = None

        self._auth_key: bytes | None = None
        self._local_key: bytes | None = None
        self._login_key: bytes | None = None
        self._session_key: bytes | None = None
        self._security_material: TuyaBLESecurityMaterial | None = None

        self._is_paired = False
        self._stopped = False
        self._reconnect_backoff = RECONNECT_BACKOFF_MIN
        self._reconnect_task: asyncio.Task | None = None
        self._last_connect_error: str | None = None
        self._last_connected_at: float | None = None

        # Connection policy: hold the link open, or connect on demand and
        # drop it again after idle_disconnect_delay seconds of inactivity.
        self._keep_connection = keep_connection
        self._idle_disconnect_delay = idle_disconnect_delay
        self._idle_task: asyncio.Task | None = None
        self._idle_disconnecting = False

        self._input_buffer: bytearray | None = None
        self._input_expected_packet_num = 0
        self._input_expected_length = 0
        self._input_expected_responses: dict[int, asyncio.Future[int] | None] = {}
        # self._input_future: asyncio.Future[int] | None = None

        self._datapoints = TuyaBLEDataPoints(self)

        self._function = {}
        self._status_range = {}

    def set_ble_device_and_advertisement_data(
        self, ble_device: BLEDevice, advertisement_data: AdvertisementData
    ) -> None:
        """Set the ble device."""
        self._ble_device = ble_device
        self._advertisement_data = advertisement_data

    async def initialize(self) -> None:
        _LOGGER.debug("%s: Initializing", self.address)
        if await self._update_device_info():
            self._decode_advertisement_data()

    def _requires_fd50_device_info_handshake(self) -> bool:
        """Return whether this device needs the TuyaOS FD50 login framing."""
        return (
            self._characteristic_notify == CHARACTERISTIC_NOTIFY_FD50
            and self.product_id in FD50_DEVICE_INFO_PRODUCT_IDS
        )

    def _device_info_payload(self) -> bytes:
        """Return the product-specific DEVICE_INFO payload, if required."""
        if self.product_id in DEVICE_INFO_PAYLOAD_F4_PRODUCT_IDS:
            return b"\x00\xf4"
        if self._requires_fd50_device_info_handshake():
            return b"\x00\xf3"
        return b""

    def _build_pairing_request(self) -> bytes:
        result = bytearray()

        result += self._device_info.uuid.encode()
        result += self._local_key
        result += self._device_info.device_id.encode()
        for _ in range(44 - len(result)):
            result += b"\x00"

        return result

    async def pair(self) -> None:
        """
        _LOGGER.debug("%s: Sending pairing request: %s",
            self.address, data.hex()
        )
        """
        await self._send_packet(
            TuyaBLECode.FUN_SENDER_PAIR, self._build_pairing_request()
        )

    async def update(self) -> bool:
        """Ask the device to report all of its datapoints.

        Return whether the device acknowledged the request. The datapoints
        themselves arrive separately and reach the registered callbacks.
        """
        _LOGGER.debug("%s: Updating", self.address)
        return await self._send_packet(TuyaBLECode.FUN_SENDER_DEVICE_STATUS, bytes())

    async def _update_device_info(self) -> bool:
        if self._device_info is None:
            if self._device_manager:
                self._device_info = await self._device_manager.get_device_credentials(
                    self._ble_device.address, False
                )
            if self._device_info:
                self._security_material = TuyaBLESecurityMaterial(
                    self._device_info.local_key,
                    (
                        None
                        if self.product_id in LEGACY_KEY_DERIVATION_PRODUCT_IDS
                        else self._device_info.sec_key
                    ),
                )
                self._local_key = self._security_material.pairing_login_key
                self._login_key = self._security_material.login_key

                self.append_functions(
                    self._device_info.functions, self._device_info.status_range
                )

        return self._device_info is not None

    def append_functions(self, function: list[dict], status_range: list[dict]) -> None:
        if function:
            for f in function:
                dpcode = f.get("code")
                if dpcode:
                    self.function[dpcode] = TuyaBLEDeviceFunction(**f)
            for f in status_range:
                dpcode = f.get("code")
                if dpcode:
                    self.status_range[dpcode] = TuyaBLEDeviceFunction(**f)

    def update_description(self, description: TuyaBLEEntityDescription | None) -> None:
        if not description:
            return
        self.append_functions(description.function, description.status_range)

        if description.values_overrides:
            for key in description.values_overrides:
                values = description.values_overrides.values
                if f := self.function.get(key):
                    f.values = values

                if f := self.status_range.get(key):
                    f.values = values

        if description.values_defaults:
            for key in description.values_defaults:
                values = description.values_defaults.values
                if f := self.function.get(key) and not f.values:
                    f.values = values

                if f := self.status_range.get(key) and not f.values:
                    f.values = values

    def _decode_advertisement_data(self) -> None:
        raw_product_id: bytes | None = None
        # raw_product_key: bytes | None = None
        raw_uuid: bytes | None = None
        if self._advertisement_data:
            if self._advertisement_data.service_data:
                service_data = None
                for service_uuid in SERVICE_UUIDS:
                    service_data = self._advertisement_data.service_data.get(
                        service_uuid
                    )
                    if service_data:
                        break
                if service_data and len(service_data) > 1:
                    match service_data[0]:
                        case 0:
                            raw_product_id = service_data[1:]
                        # case 1:
                        #    raw_product_key = service_data[1:]

            if self._advertisement_data.manufacturer_data:
                manufacturer_data = self._advertisement_data.manufacturer_data.get(
                    MANUFACTURER_DATA_ID
                )
                if manufacturer_data and len(manufacturer_data) > 6:
                    self._is_bound = (manufacturer_data[0] & 0x80) != 0
                    self._protocol_version = manufacturer_data[1]
                    raw_uuid = manufacturer_data[6:]
                    if raw_product_id:
                        key = hashlib.md5(raw_product_id).digest()
                        cipher = AES.new(key, AES.MODE_CBC, key)
                        raw_uuid = cipher.decrypt(raw_uuid)
                        self._uuid = raw_uuid.decode("utf-8")

    @property
    def address(self) -> str:
        """Return the address."""
        return self._ble_device.address

    @property
    def name(self) -> str:
        """Get the name of the device."""
        if self._device_info:
            return self._device_info.device_name

        return self._ble_device.name or self._ble_device.address

    @property
    def rssi(self) -> int | None:
        """Get the rssi of the device."""
        if self._advertisement_data:
            return self._advertisement_data.rssi
        return None

    @property
    def uuid(self) -> str:
        """UUID"""
        if self._device_info is not None:
            return self._device_info.uuid

        if self._uuid is not None:
            return self._uuid

        return ""

    @property
    def local_key(self) -> str:
        """Local key"""
        if self._device_info is not None:
            return self._device_info.local_key

        return ""

    @property
    def category(self) -> str:
        if self._device_info is not None:
            return self._device_info.category

        return ""

    @property
    def device_id(self) -> str:
        if self._device_info is not None:
            return self._device_info.device_id

        return ""

    @property
    def product_id(self) -> str:
        """Product ID"""
        if self._device_info is not None:
            return self._device_info.product_id

        return ""

    @property
    def product_model(self) -> str:
        """Produce model"""
        if self._device_info is not None:
            return self._device_info.product_model

        return ""

    @property
    def product_name(self) -> str:
        if self._device_info is not None:
            return self._device_info.product_name

        return ""

    @property
    def function(self) -> dict(str, dict):
        return self._function

    @property
    def status_range(self) -> dict(str, dict):
        return self._status_range

    @property
    def device_version(self) -> str:
        return self._device_version

    @property
    def hardware_version(self) -> str:
        return self._hardware_version

    @property
    def protocol_version(self) -> str:
        return self._protocol_version_str

    @property
    def datapoints(self) -> TuyaBLEDataPoints:
        """Get datapoints exposed by device."""
        return self._datapoints

    @property
    def status(self) -> dict[str, Any]:
        """Get current datapoints values."""

        result = {}
        dps = self.datapoints._datapoints
        if dps:
            order = [self.status_range, self.function]
            for functions in order:
                for dpcode in functions:
                    f = functions[dpcode]
                    dpid = f.dp_id
                    v = dps.get(dpid)
                    if v:
                        result[dpcode] = v.value
        return result

    def datapoint_log_payload(self) -> dict[Hashable, Any]:
        """Creates a dict of printable values"""
        item = {}
        for key, value in self.datapoints.__dict__().items():
            if isinstance(value, TuyaBLEDataPoint):
                printable_value = value.value
            else:
                printable_value = value
            item[key] = printable_value
        return item

    @property
    def last_data_received(self) -> datetime | None:
        """Last data received"""
        return self._datapoints.last_data_received

    def get_or_create_datapoint(
        self,
        id: int,
        type: TuyaBLEDataPointType,
        value: bytes | bool | int | str | None = None,
    ) -> TuyaBLEDataPoint:
        """Get datapoints exposed by device."""

    def _fire_connected_callbacks(self) -> None:
        """Fire the callbacks."""
        for callback in self._connected_callbacks:
            callback()

    def register_connected_callback(
        self, callback: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a callback to be called when device disconnected."""

        def unregister_callback() -> None:
            self._connected_callbacks.remove(callback)

        self._connected_callbacks.append(callback)
        return unregister_callback

    def _fire_callbacks(self, datapoints: list[TuyaBLEDataPoint]) -> None:
        """Fire the callbacks."""
        for callback in self._callbacks:
            callback(datapoints)

    def register_callback(
        self,
        callback: Callable[[list[TuyaBLEDataPoint]], None],
    ) -> Callable[[], None]:
        """Register a callback to be called when the state changes."""

        def unregister_callback() -> None:
            self._callbacks.remove(callback)

        self._callbacks.append(callback)
        return unregister_callback

    def _fire_disconnected_callbacks(self) -> None:
        """Fire the callbacks."""
        for callback in self._disconnected_callbacks:
            callback()

    def register_disconnected_callback(
        self, callback: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a callback to be called when device disconnected."""

        def unregister_callback() -> None:
            self._disconnected_callbacks.remove(callback)

        self._disconnected_callbacks.append(callback)
        return unregister_callback

    async def start(self):
        """Start the TuyaBLE."""
        _LOGGER.debug("%s: Starting...", self.address)
        # await self._send_packet()

    async def stop(self) -> None:
        """Stop the TuyaBLE."""
        _LOGGER.debug("%s: Stop", self.address)
        self._stopped = True
        for task in (self._reconnect_task, self._idle_task):
            if task and not task.done():
                task.cancel()
        self._idle_task = None
        await self._execute_disconnect()

    def _disconnected(self, client: BleakClientWithServiceCache) -> None:
        """Disconnected callback."""
        was_paired = self._is_paired
        self._is_paired = False
        self._clean_input()
        if self._expected_disconnect:
            _LOGGER.debug(
                "%s: Disconnected from device; RSSI: %s",
                self.address,
                self.rssi,
            )
            self._fire_disconnected_callbacks()
            return
        dropped_client = self._client
        self._client = None
        _LOGGER.warning(
            "%s: Device unexpectedly disconnected; RSSI: %s",
            self.address,
            self.rssi,
        )
        if was_paired:
            _LOGGER.debug(
                "%s: Scheduling reconnect; RSSI: %s",
                self.address,
                self.rssi,
            )
            if self._keep_connection:
                asyncio.create_task(self._release_and_reconnect(dropped_client))
            else:
                asyncio.create_task(self._release_client(dropped_client))
        elif dropped_client is not None:
            asyncio.create_task(self._release_client(dropped_client))

    # ---- on-demand connection handling ----

    def _touch(self) -> None:
        """Note activity; (re)start the idle timer in on-demand mode."""
        if self._keep_connection or self._stopped:
            return
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
        self._idle_task = asyncio.create_task(self._idle_disconnect())

    async def _idle_disconnect(self) -> None:
        """Drop the link after a period without traffic."""
        try:
            await asyncio.sleep(self._idle_disconnect_delay)
            while self._operation_lock.locked() or self._input_expected_responses:
                await asyncio.sleep(1)
            if self._stopped or not (self._client and self._client.is_connected):
                return
            _LOGGER.debug(
                "%s: Idle for %ss, disconnecting",
                self.address,
                self._idle_disconnect_delay,
            )
            self._idle_disconnecting = True
            try:
                await asyncio.wait_for(self._execute_disconnect(), 10)
            except Exception:  # pylint: disable=broad-except
                _LOGGER.debug("%s: Idle disconnect failed", self.address, exc_info=True)
            finally:
                await asyncio.sleep(0.5)
                self._idle_disconnecting = False
                self._expected_disconnect = False
                self._is_paired = False
        except asyncio.CancelledError:
            pass

    @property
    def keep_connection(self) -> bool:
        """Return whether the BLE link is held open permanently."""
        return self._keep_connection

    @property
    def idle_disconnect_delay(self) -> int:
        """Return the idle timeout used in on-demand mode."""
        return self._idle_disconnect_delay

    @property
    def reachable(self) -> bool:
        """Return whether the device has been reached at least once."""
        return self._last_connected_at is not None

    async def _release_client(self, client: BleakClientWithServiceCache | None) -> None:
        """Let go of a connection that dropped on us.

        bleak routes notifications through a per-device watcher registered on
        the shared BlueZ manager at connect time, and only removes it when the
        client is disconnected. A planned disconnect goes through
        _execute_disconnect() and cleans up; an unexpected one used to just drop
        our reference, leaving the watcher registered forever.

        Every reconnect then added another watcher, and each of them delivers
        every notification to the callback the newest connection registered. So
        after n connections the parser sees each packet n times, which breaks
        reassembly: it waits for packet n+1 while copies of packet n arrive,
        _clean_input() discards the partial response and then takes a copy as
        the start of a fresh one. Past a handful of reconnects nothing is ever
        assembled -- the device still shows as connected, commands are accepted
        and silently do nothing, and only a restart clears it. See #170.
        """
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001 - the link is already gone
            _LOGGER.debug(
                "%s: Releasing the dropped connection failed",
                self.address,
                exc_info=True,
            )

    async def _release_and_reconnect(
        self, client: BleakClientWithServiceCache | None
    ) -> None:
        """Release the dropped connection, then reconnect.

        Ordered deliberately: the watcher has to go before a new connection
        registers its own, and doing both in one task is what guarantees it.
        Releasing is safe at this point precisely because the old link is
        already down and the new one does not exist yet -- BlueZ's Disconnect
        acts on the device, so there is nothing here for it to disturb.
        """
        await self._release_client(client)
        self._schedule_reconnect(0)

    def _disconnect(self) -> None:
        """Disconnect from device."""
        asyncio.create_task(self._execute_timed_disconnect())

    async def _execute_timed_disconnect(self) -> None:
        """Execute timed disconnection."""
        _LOGGER.debug(
            "%s: Disconnecting",
            self.address,
        )
        await self._execute_disconnect()

    async def _execute_disconnect(self) -> None:
        """Execute disconnection."""
        async with self._connect_lock:
            client = self._client
            self._expected_disconnect = True
            self._client = None
            if client and client.is_connected:
                await client.stop_notify(self._characteristic_notify)
                await client.disconnect()
        self._clean_input()
        async with self._seq_num_lock:
            self._current_seq_num = 1

    async def _ensure_connected(self) -> None:
        """Ensure connection to device is established.

        Every failure that leaves this method must leave a reconnect behind
        when the link is meant to be held. The connect loop schedules one on
        its regular exit, but an exception raised part-way (for example an
        AttributeError from a client that dropped mid-handshake; bleak counts
        AttributeError among its BLEAK_EXCEPTIONS) used to skip that, and
        _reconnect() then logged "Reconnect failed" with nothing scheduled.
        The device stayed offline until the next user command or a reload.
        A Bluetooth stack that is already shut down is the exception: Home
        Assistant is stopping, so no reconnect is queued then.
        """
        try:
            await self._ensure_connected_once()
        except asyncio.CancelledError:
            raise
        except Exception as ex:
            if (
                self._keep_connection
                and not self._stopped
                and "Bluetooth is already shutdown" not in str(ex)
                and not self._reconnect_pending()
            ):
                self._schedule_reconnect(self._next_backoff())
            raise

    def _reconnect_pending(self) -> bool:
        """Return whether a reconnect other than the running one is queued."""
        task = self._reconnect_task
        return (
            task is not None and not task.done() and task is not asyncio.current_task()
        )

    async def _ensure_connected_once(self) -> None:
        """Run one connect cycle (see _ensure_connected)."""
        global global_connect_lock
        if self._stopped:
            return
        # An idle disconnect may be in flight; let it finish before reconnecting.
        while self._idle_disconnecting:
            await asyncio.sleep(0.05)
        if not self._keep_connection:
            self._expected_disconnect = False
        if self._expected_disconnect:
            return
        if self._connect_lock.locked():
            _LOGGER.debug(
                "%s: Connection already in progress,"
                " waiting for it to complete; RSSI: %s",
                self.address,
                self.rssi,
            )
        if self._client and self._client.is_connected and self._is_paired:
            return
        async with self._connect_lock:
            # Check again while holding the lock
            await asyncio.sleep(0.01)
            if self._client and self._client.is_connected and self._is_paired:
                return
            attempts_count = CONNECT_ATTEMPTS
            attempt = 0
            while True:
                if self._stopped:
                    return
                if attempt >= attempts_count:
                    _LOGGER.error(
                        "%s: Connecting, all %s attempts failed; RSSI: %s",
                        self.address,
                        attempts_count,
                        self.rssi,
                    )
                    break
                attempt += 1
                try:
                    async with global_connect_lock:
                        _LOGGER.debug(
                            "%s: Connecting; RSSI: %s", self.address, self.rssi
                        )
                        client = await establish_connection(
                            BleakClientWithServiceCache,
                            self._ble_device,
                            self.address,
                            self._disconnected,
                            use_services_cache=True,
                            ble_device_callback=lambda: self._ble_device,
                        )
                except BleakNotFoundError as ex:
                    self._last_connect_error = str(ex) or "Device not found"
                    _LOGGER.error(
                        "%s: device not found, not in range, or poor RSSI: %s",
                        self.address,
                        self.rssi,
                        exc_info=True,
                    )
                    continue
                except BLEAK_EXCEPTIONS as ex:
                    self._last_connect_error = str(ex)
                    if "Bluetooth is already shutdown" in str(ex):
                        _LOGGER.debug(
                            "%s: Bluetooth is already shutdown, terminating connection attempts",
                            self.address,
                        )
                        raise
                    _LOGGER.debug(
                        "%s: communication failed", self.address, exc_info=True
                    )
                    continue
                except Exception as ex:
                    self._last_connect_error = str(ex)
                    if "Bluetooth is already shutdown" in str(ex):
                        _LOGGER.debug(
                            "%s: Bluetooth is already shutdown, terminating connection attempts",
                            self.address,
                        )
                        raise
                    _LOGGER.debug("%s: unexpected error", self.address, exc_info=True)
                    continue

                if client and client.is_connected:
                    _LOGGER.debug("%s: Connected; RSSI: %s", self.address, self.rssi)
                    self._client = client
                    self._characteristic_notify = CHARACTERISTIC_NOTIFY
                    self._characteristic_write = CHARACTERISTIC_WRITE
                    # Support for additional GATT characteristics from @Shirkamdev
                    for notify_uuid, write_uuid in SERVICE_CHARACTERISTICS.values():
                        if client.services.get_characteristic(notify_uuid):
                            self._characteristic_notify = notify_uuid
                            self._characteristic_write = write_uuid
                            break
                    await asyncio.sleep(POST_CONNECT_DELAY)
                    if not await self._start_notify_with_retry():
                        await self._drop_client()
                        continue
                else:
                    await self._drop_client()
                    continue

                if self._client and self._client.is_connected:
                    _LOGGER.debug("%s: Sending device info request", self.address)
                    try:
                        if not await self._send_packet_while_connected(
                            TuyaBLECode.FUN_SENDER_DEVICE_INFO,
                            self._device_info_payload(),
                            0,
                            True,
                        ):
                            _LOGGER.error(
                                "%s: Sending device info request failed",
                                self.address,
                            )
                            await self._drop_client()
                            continue
                    except Exception as ex:
                        if "Bluetooth is already shutdown" in str(ex):
                            _LOGGER.debug(
                                "%s: Bluetooth is already shutdown, terminating connection attempts",
                                self.address,
                            )
                            raise
                        _LOGGER.error(
                            "%s: Sending device info request failed",
                            self.address,
                            exc_info=True,
                        )
                        await self._drop_client()
                        continue
                else:
                    continue

                if self._client and self._client.is_connected:
                    _LOGGER.debug("%s: Sending pairing request", self.address)
                    try:
                        if not await self._send_packet_while_connected(
                            TuyaBLECode.FUN_SENDER_PAIR,
                            self._build_pairing_request(),
                            0,
                            True,
                        ):
                            _LOGGER.error(
                                "%s: Sending pairing request failed",
                                self.address,
                            )
                            await self._drop_client()
                            continue
                    except Exception as ex:
                        if "Bluetooth is already shutdown" in str(ex):
                            _LOGGER.debug(
                                "%s: Bluetooth is already shutdown, terminating connection attempts",
                                self.address,
                            )
                            raise
                        _LOGGER.error(
                            "%s: Sending pairing request failed",
                            self.address,
                            exc_info=True,
                        )
                        await self._drop_client()
                        continue
                else:
                    continue

                break

        if self._stopped:
            return
        if self._client:
            if self._client.is_connected:
                if self._is_paired:
                    _LOGGER.debug("%s: Successfully connected", self.address)
                    self._reconnect_backoff = RECONNECT_BACKOFF_MIN
                    self._last_connect_error = None
                    self._last_connected_at = time.monotonic()
                    self._fire_connected_callbacks()
                    self._touch()
                else:
                    _LOGGER.error("%s: Connected but not paired", self.address)
            else:
                _LOGGER.error("%s: Not connected", self.address)
        else:
            _LOGGER.error("%s: No client device", self.address)

        if not (self._client and self._client.is_connected and self._is_paired):
            self._schedule_reconnect(self._next_backoff())
            raise BleakNotFoundError()

    async def _start_notify_with_retry(self) -> bool:
        """Subscribe to notifications; retry transient GATT errors (e.g. 133)."""
        for attempt in range(1, NOTIFY_ATTEMPTS + 1):
            if self._stopped or not (self._client and self._client.is_connected):
                return False
            try:
                notify_kwargs = (
                    {"bluez": {"use_start_notify": True}}
                    if self._requires_fd50_device_info_handshake()
                    else {}
                )
                await self._client.start_notify(
                    self._characteristic_notify,
                    self._notification_handler,
                    **notify_kwargs,
                )
                return True
            except BLEAK_EXCEPTIONS as ex:
                # The disconnect callback clears self._client, so the link
                # may be gone by the time we get here.
                client = self._client
                if (
                    attempt < NOTIFY_ATTEMPTS
                    and client is not None
                    and client.is_connected
                ):
                    _LOGGER.warning(
                        "%s: starting notifications failed (attempt %s/%s, retrying): %s",
                        self.address,
                        attempt,
                        NOTIFY_ATTEMPTS,
                        ex,
                    )
                    await asyncio.sleep(NOTIFY_RETRY_DELAY)
                    continue
                _LOGGER.error(
                    "%s: starting notifications failed",
                    self.address,
                    exc_info=True,
                )
                return False
            except Exception:  # pylint: disable=broad-except
                _LOGGER.error(
                    "%s: starting notifications failed",
                    self.address,
                    exc_info=True,
                )
                return False
        return False

    async def _drop_client(self) -> None:
        """Forget the current client and really close the link so the
        adapter/proxy slot is freed before the next attempt."""
        client = self._client
        self._client = None
        self._is_paired = False
        if client is None:
            return
        try:
            self._expected_disconnect = True
            await asyncio.wait_for(client.disconnect(), 5)
        except Exception:  # pylint: disable=broad-except
            _LOGGER.debug("%s: dropping client failed", self.address, exc_info=True)
        finally:
            if not self._stopped:
                self._expected_disconnect = False

    def _next_backoff(self) -> float:
        delay = self._reconnect_backoff
        self._reconnect_backoff = min(
            self._reconnect_backoff * 2, RECONNECT_BACKOFF_MAX
        )
        return delay

    def _schedule_reconnect(self, delay: float) -> None:
        """Schedule a single reconnect attempt after delay (deduplicated)."""
        if self._stopped:
            return
        if (
            self._reconnect_task
            and not self._reconnect_task.done()
            and asyncio.current_task() != self._reconnect_task
        ):
            return
        self._reconnect_task = asyncio.create_task(self._reconnect(delay))

    async def _reconnect(self, delay: float = 0) -> None:
        """Attempt a reconnect after an optional delay."""
        if delay > 0:
            _LOGGER.debug("%s: Reconnect in %.0f s", self.address, delay)
            await asyncio.sleep(delay)
        if self._stopped:
            return
        _LOGGER.debug("%s: Reconnect, ensuring connection", self.address)
        async with self._seq_num_lock:
            self._current_seq_num = 1
        try:
            await self._ensure_connected()
            if self._stopped:
                return
            _LOGGER.debug("%s: Reconnect, connection ensured", self.address)
        except BLEAK_EXCEPTIONS:
            # _ensure_connected already scheduled the next attempt with backoff
            _LOGGER.debug("%s: Reconnect failed", self.address)
        except Exception:  # pylint: disable=broad-except
            _LOGGER.debug(
                "%s: Reconnect, unexpected error", self.address, exc_info=True
            )

    @property
    def is_connected(self) -> bool:
        return bool(self._client and self._client.is_connected and self._is_paired)

    @property
    def last_connect_error(self) -> str | None:
        return self._last_connect_error

    @property
    def last_connected_at(self) -> float | None:
        return self._last_connected_at

    @staticmethod
    def _calc_crc16(data: bytes) -> int:
        crc = 0xFFFF
        for byte in data:
            crc ^= byte & 255
            for _ in range(8):
                tmp = crc & 1
                crc >>= 1
                if tmp != 0:
                    crc ^= 0xA001
        return crc

    @staticmethod
    def _pack_int(value: int) -> bytearray:
        curr_byte: int
        result = bytearray()
        while True:
            curr_byte = value & 0x7F
            value >>= 7
            if value != 0:
                curr_byte |= 0x80
            result += pack(">B", curr_byte)
            if value == 0:
                break
        return result

    @staticmethod
    def _unpack_int(data: bytes, start_pos: int) -> tuple(int, int):
        result: int = 0
        offset: int = 0
        while offset < 5:
            pos: int = start_pos + offset
            if pos >= len(data):
                raise TuyaBLEDataFormatError()
            curr_byte: int = data[pos]
            result |= (curr_byte & 0x7F) << (offset * 7)
            offset += 1
            if (curr_byte & 0x80) == 0:
                break
        if offset > 4:
            raise TuyaBLEDataFormatError()
        else:
            return (result, start_pos + offset)

    def _build_packets(
        self,
        seq_num: int,
        code: TuyaBLECode,
        data: bytes,
        response_to: int = 0,
    ) -> list[bytes]:
        key: bytes
        iv = secrets.token_bytes(16)
        security_flag: bytes
        fd50_device_info = (
            code == TuyaBLECode.FUN_SENDER_DEVICE_INFO
            and self._requires_fd50_device_info_handshake()
        )
        if code == TuyaBLECode.FUN_SENDER_DEVICE_INFO:
            key = self._login_key
            security_flag = pack(">B", self._security_material.login_flag)
        else:
            key = self._session_key
            security_flag = pack(">B", self._security_material.session_flag)

        raw = bytearray()
        raw += pack(">IIHH", seq_num, response_to, code.value, len(data))
        raw += data
        crc = self._calc_crc16(raw)
        raw += pack(">H", crc)
        while len(raw) % 16 != 0:
            raw += b"\x00"

        cipher = AES.new(key, AES.MODE_CBC, iv)
        encrypted = security_flag + iv + cipher.encrypt(raw)

        command = []
        packet_num = 0
        pos = 0
        length = len(encrypted)
        while pos < length:
            packet = bytearray()
            packet += self._pack_int(packet_num)

            if packet_num == 0:
                packet += self._pack_int(length)
                packet_protocol_version = (
                    2 if fd50_device_info else self._protocol_version
                )
                packet += pack(">B", packet_protocol_version << 4)

            data_part = encrypted[
                pos:pos + GATT_MTU - len(packet)  # fmt: skip
            ]
            packet += data_part
            command.append(packet)

            pos += len(data_part)
            packet_num += 1

        return command

    async def _get_seq_num(self) -> int:
        async with self._seq_num_lock:
            result = self._current_seq_num
            self._current_seq_num += 1
        return result

    async def _send_packet(
        self,
        code: TuyaBLECode,
        data: bytes,
        wait_for_response: bool = True,
        # retry: int | None = None,
    ) -> bool:
        """Send packet to device and optional read response.

        Return False when the device is stopped or an awaited response did
        not arrive in time.
        """
        if self._stopped:
            return False
        await self._ensure_connected()
        if self._stopped:
            return False
        result = await self._send_packet_while_connected(
            code, data, 0, wait_for_response
        )
        self._touch()
        return result

    async def _send_response(
        self,
        code: TuyaBLECode,
        data: bytes,
        response_to: int,
    ) -> None:
        """Send response to received packet."""
        if self._client and self._client.is_connected:
            await self._send_packet_while_connected(code, data, response_to, False)

    async def _send_packet_while_connected(
        self,
        code: TuyaBLECode,
        data: bytes,
        response_to: int,
        wait_for_response: bool,
        # retry: int | None = None
    ) -> bool:
        """Send packet to device and optional read response."""
        result = True
        future: asyncio.Future | None = None
        seq_num = await self._get_seq_num()
        if wait_for_response:
            future = asyncio.Future()
            self._input_expected_responses[seq_num] = future

        if response_to > 0:
            _LOGGER.debug(
                "%s: Sending packet: #%s %s in response to #%s",
                self.address,
                seq_num,
                code.name,
                response_to,
            )
        else:
            _LOGGER.debug(
                "%s: Sending packet: #%s %s",
                self.address,
                seq_num,
                code.name,
            )
        packets: list[bytes] = self._build_packets(seq_num, code, data, response_to)
        await self._int_send_packet_while_connected(packets)
        if future:
            try:
                await asyncio.wait_for(future, RESPONSE_WAIT_TIMEOUT)
            except asyncio.TimeoutError:
                _LOGGER.error(
                    "%s: timeout receiving response, RSSI: %s",
                    self.address,
                    self.rssi,
                )
                result = False
            self._input_expected_responses.pop(seq_num, None)
            if self._stopped:
                result = False

        return result

    async def _int_send_packet_while_connected(
        self,
        packets: list[bytes],
    ) -> None:
        if self._operation_lock.locked():
            _LOGGER.debug(
                "%s: Operation already in progress, "
                "waiting for it to complete; RSSI: %s",
                self.address,
                self.rssi,
            )
        async with self._operation_lock:
            try:
                await self._send_packets_locked(packets)
            except BleakNotFoundError:
                _LOGGER.error(
                    "%s: device not found, no longer in range, or poor RSSI: %s",
                    self.address,
                    self.rssi,
                    exc_info=True,
                )
                raise
            except BLEAK_EXCEPTIONS:
                _LOGGER.error(
                    "%s: communication failed",
                    self.address,
                    exc_info=True,
                )
                raise

    async def _resend_packets(self, packets: list[bytes]) -> None:
        if self._stopped:
            return
        await self._ensure_connected()
        if self._stopped:
            return
        await self._int_send_packet_while_connected(packets)

    async def _send_packets_locked(self, packets: list[bytes]) -> None:
        """Send command to device and read response."""
        try:
            await self._int_send_packets_locked(packets)
        except BleakDBusError as ex:
            if "Bluetooth is already shutdown" in str(ex):
                _LOGGER.debug(
                    "%s: Bluetooth is already shutdown, not resending packets or reconnecting",
                    self.address,
                )
                raise BleakError("Bluetooth is already shutdown") from ex
            # Disconnect so we can reset state and try again
            await asyncio.sleep(BLEAK_BACKOFF_TIME)
            _LOGGER.debug(
                "%s: RSSI: %s; Backing off %ss; Disconnecting due to error: %s",
                self.address,
                self.rssi,
                BLEAK_BACKOFF_TIME,
                ex,
            )
            if self._is_paired:
                asyncio.create_task(self._resend_packets(packets))
            else:
                self._schedule_reconnect(0)
            raise BleakError from ex
        except BleakError as ex:
            if "Bluetooth is already shutdown" in str(ex):
                _LOGGER.debug(
                    "%s: Bluetooth is already shutdown, not resending packets or reconnecting",
                    self.address,
                )
                raise
            # Disconnect so we can reset state and try again
            _LOGGER.debug(
                "%s: RSSI: %s; Disconnecting due to error: %s",
                self.address,
                self.rssi,
                ex,
            )
            if self._is_paired:
                asyncio.create_task(self._resend_packets(packets))
            else:
                self._schedule_reconnect(0)
            raise

    async def _int_send_packets_locked(self, packets: list[bytes]) -> None:
        """Execute command and read response."""
        for packet in packets:
            if self._client:
                try:
                    # _LOGGER.debug("%s: Sending packet: %s", self.address, packet.hex())
                    await self._client.write_gatt_char(
                        self._characteristic_write,
                        packet,
                        False,
                    )
                except Exception as ex:
                    if "Bluetooth is already shutdown" in str(ex):
                        _LOGGER.debug(
                            "%s: Bluetooth is already shutdown during sending packet",
                            self.address,
                        )
                        raise BleakError("Bluetooth is already shutdown") from ex
                    _LOGGER.error(
                        "%s: Error during sending packet",
                        self.address,
                        exc_info=True,
                    )
                    if self._client and self._client.is_connected:
                        self._disconnected(self._client)
                    raise BleakError()
            else:
                _LOGGER.error(
                    "%s: Client disconnected during sending packet",
                    self.address,
                    exc_info=True,
                )
                raise BleakError()

    def _get_key(self, security_flag: int) -> bytes:
        if security_flag == 1:
            return self._auth_key
        if security_flag == 4:
            return self._login_key
        if security_flag == 5:
            return self._session_key
        if security_flag == 14:
            return self._login_key
        if security_flag == 15:
            return self._session_key

    def _parse_timestamp(self, data: bytes, start_pos: int) -> tuple(float, int):
        timestamp: float
        pos = start_pos
        if pos >= len(data):
            raise TuyaBLEDataLengthError()
        time_type = data[pos]
        pos += 1
        end_pos = pos
        match time_type:
            case 0:
                end_pos += 13
                if end_pos > len(data):
                    raise TuyaBLEDataLengthError()
                timestamp = int(data[pos:end_pos].decode()) / 1000
                pass
            case 1:
                end_pos += 4
                if end_pos > len(data):
                    raise TuyaBLEDataLengthError()
                timestamp = int.from_bytes(data[pos:end_pos], "big") * 1.0
                pass
            case _:
                raise TuyaBLEDataFormatError()

        _LOGGER.debug(
            "%s: Received timestamp: %s",
            self.address,
            time.ctime(timestamp),
        )
        return (timestamp, end_pos)

    def _parse_datapoints(
        self,
        timestamp: float,
        flags: int,
        data: bytes,
        start_pos: int,
        length_size: int,
    ) -> int:
        """Parse Tuya KLV datapoints with the requested value-length width."""
        if length_size not in (1, 2):
            raise ValueError("Tuya KLV length width must be one or two bytes")

        datapoints: list[TuyaBLEDataPoint] = []

        pos = start_pos
        header_size = 2 + length_size
        while len(data) - pos >= header_size:
            id: int = data[pos]
            pos += 1
            _type: int = data[pos]
            if _type > TuyaBLEDataPointType.DT_BITMAP.value:
                raise TuyaBLEDataFormatError()
            type: TuyaBLEDataPointType = TuyaBLEDataPointType(_type)
            pos += 1
            data_len = int.from_bytes(data[pos : pos + length_size], "big")
            pos += length_size
            next_pos = pos + data_len
            if next_pos > len(data):
                raise TuyaBLEDataLengthError()
            raw_value = data[pos:next_pos]
            match type:
                case TuyaBLEDataPointType.DT_RAW | TuyaBLEDataPointType.DT_BITMAP:
                    value = raw_value
                case TuyaBLEDataPointType.DT_BOOL:
                    value = int.from_bytes(raw_value, "big") != 0
                case TuyaBLEDataPointType.DT_VALUE | TuyaBLEDataPointType.DT_ENUM:
                    value = int.from_bytes(raw_value, "big", signed=True)
                case TuyaBLEDataPointType.DT_STRING:
                    value = raw_value.decode()

            _LOGGER.debug(
                "%s: Received datapoint update, id: %s, type: %s: value: %s",
                self.address,
                id,
                type.name,
                (
                    "<redacted>"
                    if self.product_id in SENSITIVE_DP71_PRODUCT_IDS and id == 71
                    else value
                ),
            )
            self._datapoints._update_from_device(id, timestamp, flags, type, value)
            datapoints.append(self._datapoints[id])
            pos = next_pos

        self._fire_callbacks(datapoints)
        return pos

    def _parse_datapoints_v3(
        self, timestamp: float, flags: int, data: bytes, start_pos: int
    ) -> int:
        """Parse Tuya BLE protocol-v3 datapoints."""
        return self._parse_datapoints(timestamp, flags, data, start_pos, 1)

    def _parse_datapoints_v4(
        self, timestamp: float, flags: int, data: bytes, start_pos: int
    ) -> int:
        """Parse Tuya BLE protocol-v4 datapoints."""
        return self._parse_datapoints(timestamp, flags, data, start_pos, 2)

    def _handle_command_or_response(
        self, seq_num: int, response_to: int, code: TuyaBLECode, data: bytes
    ) -> None:
        result: int = 0

        match code:
            case TuyaBLECode.FUN_SENDER_DEVICE_INFO:
                if len(data) < 46:
                    raise TuyaBLEDataLengthError()

                self._device_version = ("%s.%s") % (data[0], data[1])
                self._protocol_version_str = ("%s.%s") % (data[2], data[3])
                self._hardware_version = ("%s.%s") % (data[12], data[13])

                self._protocol_version = data[2]
                self._flags = data[4]
                self._is_bound = data[5] != 0

                srand = data[6:12]
                self._session_key = self._security_material.session_key(srand)
                self._auth_key = data[14:46]

            case TuyaBLECode.FUN_SENDER_PAIR:
                if len(data) != 1:
                    raise TuyaBLEDataLengthError()
                result = data[0]
                if result == 2:
                    _LOGGER.debug(
                        "%s: Device is already paired",
                        self.address,
                    )
                    result = 0
                self._is_paired = result == 0

            case TuyaBLECode.FUN_SENDER_DEVICE_STATUS:
                if len(data) != 1:
                    raise TuyaBLEDataLengthError()
                result = data[0]

            case TuyaBLECode.FUN_SENDER_DPS_V4:
                if len(data) != 6:
                    raise TuyaBLEDataLengthError()
                result = data[5]

            case TuyaBLECode.FUN_RECEIVE_TIME1_REQ:
                if len(data) != 0:
                    raise TuyaBLEDataLengthError()

                timestamp = int(time.time_ns() / 1000000)
                timezone = -int(time.timezone / 36)
                data = str(timestamp).encode() + pack(">h", timezone)
                asyncio.create_task(self._send_response(code, data, seq_num))

            case TuyaBLECode.FUN_RECEIVE_TIME2_REQ:
                if len(data) != 0:
                    raise TuyaBLEDataLengthError()

                time_str: time.struct_time = time.localtime()
                timezone = -int(time.timezone / 36)
                data = pack(
                    ">BBBBBBBh",
                    time_str.tm_year % 100,
                    time_str.tm_mon,
                    time_str.tm_mday,
                    time_str.tm_hour,
                    time_str.tm_min,
                    time_str.tm_sec,
                    time_str.tm_wday,
                    timezone,
                )
                asyncio.create_task(self._send_response(code, data, seq_num))

            case TuyaBLECode.FUN_RECEIVE_DP:
                self._parse_datapoints_v3(time.time(), 0, data, 0)
                asyncio.create_task(self._send_response(code, bytes(0), seq_num))

            case TuyaBLECode.FUN_RECEIVE_SIGN_DP:
                dp_seq_num = int.from_bytes(data[:2], "big")
                flags = data[2]
                # The datapoints start after the sequence number and the flags
                # byte; starting at the flags byte hides the real datapoints.
                self._parse_datapoints_v3(time.time(), flags, data, 3)
                data = pack(">HBB", dp_seq_num, flags, 0)
                asyncio.create_task(self._send_response(code, data, seq_num))

            case TuyaBLECode.FUN_RECEIVE_TIME_DP:
                timestamp: float
                pos: int
                timestamp, pos = self._parse_timestamp(data, 0)
                self._parse_datapoints_v3(timestamp, 0, data, pos)
                asyncio.create_task(self._send_response(code, bytes(0), seq_num))

            case TuyaBLECode.FUN_RECEIVE_SIGN_TIME_DP:
                timestamp: float
                pos: int
                dp_seq_num = int.from_bytes(data[:2], "big")
                flags = data[2]
                timestamp, pos = self._parse_timestamp(data, 3)
                self._parse_datapoints_v3(time.time(), flags, data, pos)
                data = pack(">HBB", dp_seq_num, flags, 0)
                asyncio.create_task(self._send_response(code, data, seq_num))

            case TuyaBLECode.FUN_RECEIVE_DP_V4:
                if len(data) < 7:
                    raise TuyaBLEDataLengthError()
                if data[0] != 0:
                    raise TuyaBLEDataFormatError()
                send_flags = data[5]
                mode = data[6]
                self._parse_datapoints_v4(time.time(), mode, data, 7)
                if (send_flags & 0x80) == 0:
                    asyncio.create_task(
                        self._send_response(code, data[:7] + b"\x00", seq_num)
                    )

            case TuyaBLECode.FUN_RECEIVE_TIME_DP_V4:
                if len(data) < 8:
                    raise TuyaBLEDataLengthError()
                if data[0] != 0:
                    raise TuyaBLEDataFormatError()
                send_flags = data[5]
                mode = data[6]
                timestamp, pos = self._parse_timestamp(data, 7)
                self._parse_datapoints_v4(timestamp, mode, data, pos)
                if (send_flags & 0x80) == 0:
                    asyncio.create_task(
                        self._send_response(code, data[:7] + b"\x00", seq_num)
                    )

        if response_to != 0:
            future = self._input_expected_responses.pop(response_to, None)
            if future:
                _LOGGER.debug(
                    "%s: Received expected response to #%s, result: %s",
                    self.address,
                    response_to,
                    result,
                )
                if result == 0:
                    future.set_result(result)
                else:
                    future.set_exception(TuyaBLEDeviceError(result))

    def _clean_input(self) -> None:
        self._input_buffer = None
        self._input_expected_packet_num = 0
        self._input_expected_length = 0

    def _parse_input(self) -> None:
        security_flag = self._input_buffer[0]
        key = self._get_key(security_flag)
        iv = self._input_buffer[1:17]
        encrypted = self._input_buffer[17:]

        self._clean_input()

        cipher = AES.new(key, AES.MODE_CBC, iv)
        raw = cipher.decrypt(encrypted)

        seq_num: int
        response_to: int
        _code: int
        length: int
        seq_num, response_to, _code, length = unpack(">IIHH", raw[:12])

        data_end_pos = length + 12
        raw_length = len(raw)
        if raw_length < data_end_pos:
            raise TuyaBLEDataLengthError()
        if raw_length > data_end_pos:
            calc_crc = self._calc_crc16(raw[:data_end_pos])
            (data_crc,) = unpack(
                ">H",
                raw[data_end_pos:data_end_pos + 2]  # fmt: skip
            )
            if calc_crc != data_crc:
                raise TuyaBLEDataCRCError()
        data = raw[12:data_end_pos]

        code: TuyaBLECode
        try:
            code = TuyaBLECode(_code)
        except ValueError:
            _LOGGER.debug(
                "%s: Received unknown message: #%s %x, response to #%s, data %s",
                self.address,
                seq_num,
                _code,
                response_to,
                data.hex(),
            )
            return

        if response_to != 0:
            _LOGGER.debug(
                "%s: Received: #%s %s, response to #%s",
                self.address,
                seq_num,
                code.name,
                response_to,
            )
        else:
            _LOGGER.debug(
                "%s: Received: #%s %s",
                self.address,
                seq_num,
                code.name,
            )

        self._handle_command_or_response(seq_num, response_to, code, data)

    def _notification_handler(self, _sender: int, data: bytearray) -> None:
        """Handle notification responses."""
        _LOGGER.debug("%s: Packet received: %s", self.address, data.hex())

        pos: int = 0
        packet_num: int

        packet_num, pos = self._unpack_int(data, pos)

        if packet_num < self._input_expected_packet_num:
            if packet_num != 0:
                _LOGGER.warning(
                    "%s: Unexpected packet (number %s) in notifications, expected %s. Ignoring.",
                    self.address,
                    packet_num,
                    self._input_expected_packet_num,
                )
                return
            _LOGGER.error(
                "%s: Unexpected packet (number %s) in notifications, " "expected %s",
                self.address,
                packet_num,
                self._input_expected_packet_num,
            )
            self._clean_input()

        if packet_num == self._input_expected_packet_num:
            if packet_num == 0:
                self._input_buffer = bytearray()
                self._input_expected_length, pos = self._unpack_int(data, pos)
                pos += 1
            self._input_buffer += data[pos:]
            self._input_expected_packet_num += 1
        else:
            _LOGGER.error(
                "%s: Missing packet (number %s) in notifications, received %s",
                self.address,
                self._input_expected_packet_num,
                packet_num,
            )
            self._clean_input()
            return

        if len(self._input_buffer) > self._input_expected_length:
            _LOGGER.error(
                "%s: Unexpected length of data in notifications, "
                "received %s expected %s",
                self.address,
                len(self._input_buffer),
                self._input_expected_length,
            )
            self._clean_input()
            return

        if len(self._input_buffer) == self._input_expected_length:
            try:
                self._parse_input()
            except TuyaBLEError as err:
                _LOGGER.error(
                    "%s: Error parsing input: %s",
                    self.address,
                    err,
                    exc_info=True,
                )
                self._clean_input()
                return

    def _encode_datapoints(self, datapoint_ids: list[int], length_size: int) -> bytes:
        """Encode datapoints with the requested Tuya KLV value-length width."""
        if length_size not in (1, 2):
            raise ValueError("Tuya KLV length width must be one or two bytes")

        data = bytearray()
        for dp_id in datapoint_ids:
            dp = self._datapoints[dp_id]
            value = dp._get_value()
            _LOGGER.debug(
                "%s: Sending datapoint update, id: %s, type: %s: value: %s",
                self.address,
                dp.id,
                dp.type.name,
                (
                    "<redacted>"
                    if self.product_id in SENSITIVE_DP71_PRODUCT_IDS and dp.id == 71
                    else dp.value
                ),
            )
            if length_size == 1:
                data += pack(">BBB", dp.id, int(dp.type.value), len(value))
            else:
                data += pack(">BBH", dp.id, int(dp.type.value), len(value))
            data += value

        return bytes(data)

    async def _send_datapoints_v3(self, datapoint_ids: list[int]) -> bool:
        """Send new values using the protocol-v3 DP command."""
        data = self._encode_datapoints(datapoint_ids, 1)
        return await self._send_packet(TuyaBLECode.FUN_SENDER_DPS, data)

    async def _send_datapoints_v4(self, datapoint_ids: list[int]) -> bool:
        """Send new values using the protocol-v4 DP command."""
        dp_seq_num = await self._get_seq_num()
        data = pack(">BI", 0, dp_seq_num)
        data += self._encode_datapoints(datapoint_ids, 2)
        return await self._send_packet(TuyaBLECode.FUN_SENDER_DPS_V4, data)

    async def _send_datapoints(self, datapoint_ids: list[int]) -> bool:
        """Send new values of datapoints to the device."""
        if self._protocol_version == 3:
            return await self._send_datapoints_v3(datapoint_ids)
        if self._protocol_version >= 4:
            return await self._send_datapoints_v4(datapoint_ids)
        raise TuyaBLEDeviceError(0)

    async def set_multiple_values(self, dp_updates: dict[int, Any]) -> bool:
        """Set multiple datapoint values in a single atomic BLE payload."""
        updated_dps = []
        previous_values: dict[int, Any] = {}
        for dp_id, value in dp_updates.items():
            dp = self._datapoints[dp_id]
            if not dp:
                continue

            previous_values[dp.id] = dp._value
            # Update the internal state safely
            if dp.type in [TuyaBLEDataPointType.DT_RAW, TuyaBLEDataPointType.DT_BITMAP]:
                dp._value = bytes(value)
            elif dp.type == TuyaBLEDataPointType.DT_BOOL:
                dp._value = bool(value)
            elif dp.type == TuyaBLEDataPointType.DT_VALUE:
                dp._value = int(value)
            elif dp.type == TuyaBLEDataPointType.DT_ENUM:
                dp._value = int(value)
            elif dp.type == TuyaBLEDataPointType.DT_STRING:
                dp._value = str(value)
            dp._changed_by_device = False
            updated_dps.append(dp)

        if not updated_dps:
            return True
        try:
            accepted = await self._send_datapoints([dp.id for dp in updated_dps])
        except Exception:
            for dp in updated_dps:
                dp._value = previous_values[dp.id]
            raise
        if accepted:
            self._fire_callbacks(updated_dps)
        else:
            for dp in updated_dps:
                dp._value = previous_values[dp.id]
        return accepted
