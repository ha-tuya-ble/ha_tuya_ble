"""Tests for datapoint write acknowledgement and listener notification."""

from unittest.mock import AsyncMock, Mock

from bleak.backends.device import BLEDevice
import pytest

from custom_components.tuya_ble.tuya_ble import TuyaBLEDataPointType, TuyaBLEDevice


def _device() -> TuyaBLEDevice:
    return TuyaBLEDevice(
        Mock(),
        BLEDevice(
            name="write-test",
            address="11:22:33:44:55:66",
            details="",
            rssi=-50,
        ),
    )


async def test_failed_write_does_not_fire_callbacks_and_reverts_the_value() -> None:
    """A timeout or rejected packet must not look like an accepted write."""
    device = _device()
    device._protocol_version = 3
    device._send_packet = AsyncMock(return_value=False)
    datapoint = device.datapoints.get_or_create(1, TuyaBLEDataPointType.DT_BOOL, False)
    updates: list[int] = []
    device.register_callback(
        lambda datapoints: updates.extend(d.id for d in datapoints)
    )

    accepted = await datapoint.set_value(True)

    assert accepted is False
    assert datapoint.value is False
    assert updates == []


async def test_transport_exception_reverts_the_value_and_propagates() -> None:
    """A failed BLE write must not leave an optimistic datapoint behind."""
    device = _device()
    device._protocol_version = 3
    device._send_packet = AsyncMock(side_effect=RuntimeError("BLE write failed"))
    datapoint = device.datapoints.get_or_create(1, TuyaBLEDataPointType.DT_BOOL, False)

    with pytest.raises(RuntimeError, match="BLE write failed"):
        await datapoint.set_value(True)

    assert datapoint.value is False


async def test_stopped_device_does_not_fire_callbacks() -> None:
    """A stopped integration cannot send a packet and must not claim it did."""
    device = _device()
    device._protocol_version = 3
    device._stopped = True
    datapoint = device.datapoints.get_or_create(1, TuyaBLEDataPointType.DT_BOOL, False)
    updates: list[int] = []
    device.register_callback(
        lambda datapoints: updates.extend(d.id for d in datapoints)
    )

    accepted = await datapoint.set_value(True)

    assert accepted is False
    assert datapoint.value is False
    assert updates == []


async def test_failed_atomic_write_reverts_all_values() -> None:
    """An atomic write that never reaches the device leaves no optimistic state."""
    device = _device()
    device._protocol_version = 3
    device._send_packet = AsyncMock(return_value=False)
    switch = device.datapoints.get_or_create(1, TuyaBLEDataPointType.DT_BOOL, False)
    level = device.datapoints.get_or_create(2, TuyaBLEDataPointType.DT_VALUE, 0)
    updates: list[int] = []
    device.register_callback(
        lambda datapoints: updates.extend(d.id for d in datapoints)
    )

    accepted = await device.set_multiple_values({1: True, 2: 42})

    assert accepted is False
    assert switch.value is False
    assert level.value == 0
    assert updates == []


async def test_accepted_write_fires_callbacks_once() -> None:
    """The happy path still notifies listeners exactly once."""
    device = _device()
    device._protocol_version = 3
    device._send_packet = AsyncMock(return_value=True)
    datapoint = device.datapoints.get_or_create(1, TuyaBLEDataPointType.DT_BOOL, False)
    updates: list[int] = []
    device.register_callback(
        lambda datapoints: updates.extend(d.id for d in datapoints)
    )

    accepted = await datapoint.set_value(True)

    assert accepted is True
    assert datapoint.value is True
    assert updates == [1]
