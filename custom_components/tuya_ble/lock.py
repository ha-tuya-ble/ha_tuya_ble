from __future__ import annotations

import logging
from typing import Any
import time

from homeassistant.components.lock import (
    LockEntity,
    LockEntityFeature,
    LockEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, DPCode
from .devices import (
    TuyaBLEData,
    TuyaBLEEntity,
    TuyaBLEProductInfo,
    TuyaBLECoordinator,
    get_device_product_info,
)
from .tuya_ble import TuyaBLEDataPointType, TuyaBLEDevice
from .tuya_ble.security import decode_timestamped_ble_unlock_check

# Pulido PLD_P130 Smart Lever Lock: momentary lever lock with free passage mode.
PULIDO_PLD_P130 = "0qxp5u7s"

DP71_RAW_UNLOCK_PRODUCT_IDS = frozenset({"2hmqh0ty", "djrqe0q6"})

# Handle locks (category ms) that unlock by writing DP6 (bluetooth_unlock) and
# re-lock by themselves. Their cloud spec has no writable lock_motor_state or
# manual_lock, so the generic path below would write a read-only DP and the
# lock would ignore it. DP47 (lock_motor_state) still reports the state.
# Example: ludzroix ("Bluetooth fingerprint password handle lock", PLD_190).
DP6_UNLOCK_PRODUCT_IDS = frozenset({"ludzroix"})
# Value written to DP6 to unlock. Sibling products that use DP6 (okkyfgfs,
# sidhzylo, a6nttc41, ...) take a bool True; verified on ludzroix.
DP6_UNLOCK_TYPE = TuyaBLEDataPointType.DT_BOOL
DP6_UNLOCK_VALUE: bool | bytes = True
DP33_AUTOMATIC_LOCK_PRODUCT_IDS = frozenset({"dappsdq4"})
DP71_TIMESTAMPED_UNLOCK_PRODUCT_IDS = frozenset({"dappsdq4"})

# Drawer Lock CTL20H: DP47 (lock_motor_state) reports the physical state,
# DP46 (manual_lock) locks, and remote unlock is a DP71 write that replays
# the check code and key stored in the cloud ``ble_unlock_check`` value.
# The cloud lists neither DP46 nor DP47, so they cannot be looked up by code.
DP71_STORED_CHECK_UNLOCK_PRODUCT_IDS = frozenset({"y2yaegze"})


def build_timestamped_unlock_command(ble_unlock_check: str, timestamp: int) -> bytes:
    """Build a DP71 command using the check code and the current timestamp."""
    check = decode_timestamped_ble_unlock_check(ble_unlock_check)
    # The app sends 0xFFFF | member id | check code | 0x01 | unix time | 0x0001;
    # the member id is the one the cloud value was issued for.
    return (
        b"\xff\xff"
        + check[:2]
        + check[4:12]
        + b"\x01"
        + timestamp.to_bytes(4, "big")
        + b"\x00\x01"
    )


def build_stored_check_unlock_command(ble_unlock_check: str) -> bytes:
    """Build a DP71 command from the check code and key the cloud stores."""
    check = decode_timestamped_ble_unlock_check(ble_unlock_check)
    return check[2:4] + b"\x00\x01" + check[4:12] + b"\x01" + check[13:17] + b"\x00\x01"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Tuya BLE sensors."""
    data: TuyaBLEData = hass.data[DOMAIN][entry.entry_id]
    product = get_device_product_info(data.device)
    if product and product.lock:
        async_add_entities(
            [TuyaBLELock(hass, data.coordinator, data.device, product)]
        )


_LOGGER = logging.getLogger(__name__)


class TuyaBLELock(TuyaBLEEntity, LockEntity):
    platform = Platform.LOCK

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: TuyaBLECoordinator,
        device: TuyaBLEDevice,
        product: TuyaBLEProductInfo,
    ) -> None:
        super().__init__(
            hass,
            coordinator,
            device,
            product,
            LockEntityDescription(key="lock", name=product.name),
        )
        self._attr_supported_features = LockEntityFeature.OPEN
        self._assume_relocked = False

    @property
    def is_locked(self) -> bool | None:
        """Return true if lock is locked."""
        if self._device.product_id in DP6_UNLOCK_PRODUCT_IDS:
            motor_state = self._device.datapoints[47]
            if motor_state is None:
                # DP47 is only reported on change, so it is absent after a
                # (re)connect; the handle is almost always locked then.
                return True
            return self._assume_relocked or not motor_state.value
        if self._device.product_id in DP33_AUTOMATIC_LOCK_PRODUCT_IDS:
            automatic_lock = self._device.datapoints[33]
            return bool(automatic_lock.value) if automatic_lock else None
        if self._device.product_id in DP71_STORED_CHECK_UNLOCK_PRODUCT_IDS:
            motor_state = self._device.datapoints[47]
            return None if motor_state is None else not motor_state.value
        if self._device.product_id == PULIDO_PLD_P130:
            # "Unlocked" on this lock is held by free passage mode (DP33),
            # which the lock re-reports on every connect. DP47 (motor state)
            # is only sent on change, so after an HA restart it is absent and
            # must not default the entity to locked.
            free_passage = self._device.datapoints[33]
            motor_state = self._device.datapoints[47]
            if free_passage is None and motor_state is None:
                return None
            if free_passage is not None and free_passage.value:
                return False
            if motor_state is not None and motor_state.value:
                return False  # momentary Open (DP6) in progress
            return True
        dpid = self.find_dpid(DPCode.LOCK_MOTOR_STATE)
        if dpid is None:
            dpid = DPCode.LOCK_MOTOR_STATE
        if motor_state := self._device.datapoints.get_or_create(
            dpid, TuyaBLEDataPointType.DT_BOOL, False
        ):
            return not motor_state.value
        return None

    async def async_lock(self, **kwargs: Any) -> None:
        """Lock the lock."""
        if self._device.product_id in DP6_UNLOCK_PRODUCT_IDS:
            # The handle re-locks by itself. Nothing is known that ends the
            # "stay unlocked" (back button) mode: DP6, DP33, DP46 and DP47
            # writes and reloading the integration were all tried.
            return
        if self._device.product_id in DP33_AUTOMATIC_LOCK_PRODUCT_IDS:
            automatic_lock = self._device.datapoints.get_or_create(
                33, TuyaBLEDataPointType.DT_BOOL, True
            )
            await automatic_lock.set_value(True)
            return
        if self._device.product_id in DP71_STORED_CHECK_UNLOCK_PRODUCT_IDS:
            manual_lock = self._device.datapoints.get_or_create(
                46, TuyaBLEDataPointType.DT_BOOL, True
            )
            await manual_lock.set_value(True)
            return
        if self._device.product_id == PULIDO_PLD_P130:
            # Pulido PLD_P130: DP46 (manual_lock) = True locks and also ends
            # free passage mode (DP33). DP46 = False does nothing on this lock.
            if manual_lock := self._device.datapoints.get_or_create(
                46, TuyaBLEDataPointType.DT_BOOL, True
            ):
                await manual_lock.set_value(True)
            return
        manual_lock_id = self.find_dpid(DPCode.MANUAL_LOCK)
        if manual_lock_id is not None:
            if manual_lock := self._device.datapoints.get_or_create(
                manual_lock_id, TuyaBLEDataPointType.DT_BOOL, True
            ):
                await manual_lock.set_value(True)
        elif self.find_dpid(DPCode.LOCK_MOTOR_STATE) is not None:
            if motor_state := self._device.datapoints.get_or_create(
                self.find_dpid(DPCode.LOCK_MOTOR_STATE),
                TuyaBLEDataPointType.DT_BOOL,
                False,
            ):
                await motor_state.set_value(False)
        elif self._device.product_id == "wgv4haro":
            # Guard Dog Security Smart Lock locks automatically, locking command is no-op
            # NOTE: Other momentary locks in category ms/jtmspro (like okkyfgfs, k53ok3u9,
            # sidhzylo, a6nttc41, stugc8dl, xicdxood, rlyxv7pe, oyqux5vv, hs21i377, kholoaew)
            # may also need updating in the future.
            return
        else:
            if manual_lock := self._device.datapoints.get_or_create(
                DPCode.MANUAL_LOCK, TuyaBLEDataPointType.DT_BOOL, True
            ):
                await manual_lock.set_value(True)

    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock the lock."""
        if self._device.product_id in DP6_UNLOCK_PRODUCT_IDS:
            bluetooth_unlock = self._device.datapoints.get_or_create(
                6, DP6_UNLOCK_TYPE, DP6_UNLOCK_VALUE
            )
            if bluetooth_unlock:
                await bluetooth_unlock.set_value(DP6_UNLOCK_VALUE)
            return
        if self._device.product_id in DP33_AUTOMATIC_LOCK_PRODUCT_IDS:
            automatic_lock = self._device.datapoints.get_or_create(
                33, TuyaBLEDataPointType.DT_BOOL, False
            )
            await automatic_lock.set_value(False)
            return
        if self._device.product_id in DP71_STORED_CHECK_UNLOCK_PRODUCT_IDS:
            await self._async_stored_check_unlock()
            return
        if self._device.product_id == PULIDO_PLD_P130:
            # Pulido PLD_P130 relocks by itself a few seconds after a BLE unlock,
            # so "unlocked" is held by turning on free passage mode (DP33).
            # The lock reports DP47 (motor state) on while it is held open, so
            # is_locked stays accurate. Use Open for a momentary unlock.
            if free_passage := self._device.datapoints.get_or_create(
                33, TuyaBLEDataPointType.DT_BOOL, True
            ):
                await free_passage.set_value(True)
            return
        if self._device.product_id in DP71_RAW_UNLOCK_PRODUCT_IDS:
            # EL605A knob lock: unlock is a DP71 (ble_unlock_check, Raw)
            # trigger; a zero-length payload is enough. It also exposes
            # manual_lock (DP46), so without this branch it would fall into
            # the generic manual_lock path below and write DP46=False, which
            # does not move the bolt. Verified on hardware.
            if ble_unlock := self._device.datapoints.get_or_create(
                71,
                TuyaBLEDataPointType.DT_RAW,
                b"",
            ):
                await ble_unlock.set_value(b"")
            return
        manual_lock_id = self.find_dpid(DPCode.MANUAL_LOCK)
        if manual_lock_id is not None:
            if manual_lock := self._device.datapoints.get_or_create(
                manual_lock_id, TuyaBLEDataPointType.DT_BOOL, False
            ):
                await manual_lock.set_value(False)
        elif self.find_dpid(DPCode.LOCK_MOTOR_STATE) is not None:
            if motor_state := self._device.datapoints.get_or_create(
                self.find_dpid(DPCode.LOCK_MOTOR_STATE),
                TuyaBLEDataPointType.DT_BOOL,
                True,
            ):
                await motor_state.set_value(True)
        elif self._device.product_id == "wgv4haro":
            # Guard Dog Security Smart Lock uses DP 6 for bluetooth unlock
            # NOTE: Other momentary locks (e.g. okkyfgfs, k53ok3u9, sidhzylo, a6nttc41 on DP 6;
            # or stugc8dl, xicdxood, rlyxv7pe, oyqux5vv, hs21i377, kholoaew on DP 71)
            # may also need updating in the future.
            if bluetooth_unlock := self._device.datapoints.get_or_create(
                6, TuyaBLEDataPointType.DT_BOOL, False
            ):
                await bluetooth_unlock.set_value(True)
        else:
            if manual_lock := self._device.datapoints.get_or_create(
                DPCode.MANUAL_LOCK, TuyaBLEDataPointType.DT_BOOL, False
            ):
                await manual_lock.set_value(False)

    @callback
    def _handle_disconnected(self) -> None:
        # DP47 is only reported on change. If the link drops while it reads
        # "open", the re-lock report is probably lost, so assume it re-locked.
        motor_state = self._device.datapoints[47]
        if motor_state is not None and motor_state.value:
            self._assume_relocked = True
            self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._device.product_id in DP6_UNLOCK_PRODUCT_IDS:
            self.async_on_remove(
                self._device.register_disconnected_callback(self._handle_disconnected)
            )
            self.async_on_remove(
                self._device.register_callback(self._handle_datapoints)
            )

    @callback
    def _handle_datapoints(self, datapoints: list[Any]) -> None:
        # Any fresh DP47 report is the truth, including a repeated "open"
        # (the back button pressed while the cached value was already open).
        if any(datapoint.id == 47 for datapoint in datapoints):
            self._assume_relocked = False
            self.async_write_ha_state()

    async def _async_stored_check_unlock(self) -> None:
        """Unlock by writing the stored check code and key to DP71."""
        check = self._device._device_info.ble_unlock_check
        if not check:
            raise HomeAssistantError(
                "BLE unlock check is missing; refresh Tuya cloud credentials or "
                "enter ble_unlock_check in the integration options."
            )
        try:
            command = build_stored_check_unlock_command(check)
        except ValueError as err:
            raise HomeAssistantError(
                "BLE unlock check is invalid; refresh Tuya cloud credentials or "
                "enter ble_unlock_check in the integration options."
            ) from err
        ble_unlock = self._device.datapoints.get_or_create(
            71, TuyaBLEDataPointType.DT_RAW, command
        )
        await ble_unlock.set_value(command)

    async def async_open(self, **kwargs: Any) -> None:
        """Open the covering."""
        if self._device.product_id in DP71_TIMESTAMPED_UNLOCK_PRODUCT_IDS:
            check = self._device._device_info.ble_unlock_check
            if not check:
                raise HomeAssistantError(
                    "BLE unlock check is missing; refresh Tuya cloud credentials or "
                    "enter ble_unlock_check in the integration options."
                )
            try:
                command = build_timestamped_unlock_command(check, int(time.time()))
            except ValueError as err:
                raise HomeAssistantError(
                    "BLE unlock check is invalid; refresh Tuya cloud credentials or "
                    "enter ble_unlock_check in the integration options."
                ) from err
            # The app's undocumented 0x0023 preamble is intentionally omitted.
            ble_unlock = self._device.datapoints.get_or_create(
                71, TuyaBLEDataPointType.DT_RAW, command
            )
            await ble_unlock.set_value(command)
            return
        if self._device.product_id == PULIDO_PLD_P130:
            # Momentary BLE unlock (DP6); the lock relocks after ~3 seconds.
            if bluetooth_unlock := self._device.datapoints.get_or_create(
                6, TuyaBLEDataPointType.DT_BOOL, True
            ):
                await bluetooth_unlock.set_value(True)
            return
        await self.async_unlock(**kwargs)
