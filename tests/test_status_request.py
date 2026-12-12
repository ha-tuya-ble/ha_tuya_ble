"""Tests for the status request (FUN_SENDER_DEVICE_STATUS)."""

import asyncio
from unittest.mock import AsyncMock

from bleak.backends.device import BLEDevice

from custom_components.tuya_ble.tuya_ble import TuyaBLEDevice
from custom_components.tuya_ble.tuya_ble.const import TuyaBLECode


async def _cancel_idle_timer(device: TuyaBLEDevice) -> None:
    """Stop the on-demand idle timer a successful send leaves running."""
    if device._idle_task:
        device._idle_task.cancel()
        try:
            await device._idle_task
        except asyncio.CancelledError:
            pass


def _device() -> TuyaBLEDevice:
    ble_device = BLEDevice(name="bob", address="11:22:33", details="", rssi=-50)
    device = TuyaBLEDevice(None, ble_device, keep_connection=False)
    device._ensure_connected = AsyncMock()
    return device


async def test_update_returns_true_when_acknowledged() -> None:
    """update() reports that the device acknowledged the request."""
    device = _device()
    device._send_packet_while_connected = AsyncMock(return_value=True)

    assert await device.update() is True
    await _cancel_idle_timer(device)

    device._ensure_connected.assert_awaited_once()
    device._send_packet_while_connected.assert_awaited_once_with(
        TuyaBLECode.FUN_SENDER_DEVICE_STATUS, bytes(), 0, True
    )


async def test_update_returns_false_without_answer() -> None:
    """update() reports a status request that timed out."""
    device = _device()
    device._send_packet_while_connected = AsyncMock(return_value=False)

    assert await device.update() is False
    await _cancel_idle_timer(device)


async def test_update_returns_false_when_stopped() -> None:
    """A stopped device neither connects nor claims success."""
    device = _device()
    device._stopped = True
    device._send_packet_while_connected = AsyncMock(return_value=True)

    assert await device.update() is False

    device._ensure_connected.assert_not_awaited()
    device._send_packet_while_connected.assert_not_awaited()
