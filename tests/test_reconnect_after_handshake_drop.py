"""A link that drops mid-handshake must not end the reconnect chain.

Seen on a Drawer Lock CTL20H with a weak signal: the lock connected, dropped
while notifications were being started, the disconnect callback cleared
``_client``, and the retry check in ``_start_notify_with_retry`` then raised
AttributeError on ``None.is_connected``. bleak counts AttributeError among its
BLEAK_EXCEPTIONS, so ``_reconnect`` logged "Reconnect failed" as if the next
attempt were queued, but nothing was. The device stayed offline until the
next user command or a reload.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError

from custom_components.tuya_ble.tuya_ble.const import RECONNECT_BACKOFF_MIN
from custom_components.tuya_ble.tuya_ble.tuya_ble import TuyaBLEDevice

MODULE = "custom_components.tuya_ble.tuya_ble.tuya_ble"


def _device(keep_connection: bool = True) -> TuyaBLEDevice:
    ble_device = BLEDevice(
        name="MockTuyaDevice", address="00:11:22:33:44:55", details=None
    )
    return TuyaBLEDevice(MagicMock(), ble_device, keep_connection=keep_connection)


def _client_that_drops_on_notify(device: TuyaBLEDevice) -> AsyncMock:
    client = AsyncMock()
    client.is_connected = True
    client.services.get_characteristic.return_value = MagicMock()

    async def start_notify(*args, **kwargs):
        # The disconnect callback runs and clears the client reference.
        device._client = None
        raise BleakError("Not connected")

    client.start_notify.side_effect = start_notify
    return client


@pytest.mark.asyncio
async def test_start_notify_survives_client_cleared_by_disconnect():
    device = _device()
    device._client = _client_that_drops_on_notify(device)

    assert await device._start_notify_with_retry() is False

    await device.stop()


@pytest.mark.asyncio
async def test_failed_reconnect_always_queues_the_next_one():
    device = _device()
    scheduled: list[float] = []

    def record(delay: float) -> None:
        scheduled.append(delay)

    with patch(
        f"{MODULE}.establish_connection",
        side_effect=lambda *a, **k: _client_that_drops_on_notify(device),
    ), patch(f"{MODULE}.asyncio.sleep", new=AsyncMock()), patch.object(
        device, "_schedule_reconnect", side_effect=record
    ):
        await device._reconnect(0)

    assert scheduled, "a failed reconnect left no follow-up attempt"
    assert scheduled[0] == RECONNECT_BACKOFF_MIN

    await device.stop()


@pytest.mark.asyncio
async def test_unexpected_error_mid_connect_queues_reconnect():
    device = _device()

    with patch(
        f"{MODULE}.establish_connection", side_effect=AttributeError("boom")
    ), patch.object(
        device, "_ensure_connected_once", side_effect=AttributeError("boom")
    ), patch.object(device, "_schedule_reconnect") as schedule:
        with pytest.raises(AttributeError):
            await device._ensure_connected()

    schedule.assert_called_once_with(RECONNECT_BACKOFF_MIN)
    await device.stop()


@pytest.mark.asyncio
async def test_no_extra_reconnect_when_one_is_already_queued():
    device = _device()
    device._reconnect_task = asyncio.create_task(asyncio.sleep(100))
    backoff = device._reconnect_backoff

    with patch.object(
        device, "_ensure_connected_once", side_effect=BleakError("down")
    ), patch.object(device, "_schedule_reconnect") as schedule:
        with pytest.raises(BleakError):
            await device._ensure_connected()

    schedule.assert_not_called()
    assert device._reconnect_backoff == backoff
    await device.stop()


@pytest.mark.asyncio
async def test_on_demand_mode_does_not_start_a_reconnect_chain():
    device = _device(keep_connection=False)

    with patch.object(
        device, "_ensure_connected_once", side_effect=BleakError("down")
    ), patch.object(device, "_schedule_reconnect") as schedule:
        with pytest.raises(BleakError):
            await device._ensure_connected()

    schedule.assert_not_called()
    await device.stop()


@pytest.mark.asyncio
async def test_no_reconnect_when_bluetooth_is_shut_down():
    """Home Assistant is stopping: a dead Bluetooth stack must not be retried."""
    device = _device()

    with patch.object(
        device,
        "_ensure_connected_once",
        side_effect=BleakError("Bluetooth is already shutdown"),
    ), patch.object(device, "_schedule_reconnect") as schedule:
        with pytest.raises(BleakError):
            await device._ensure_connected()

    schedule.assert_not_called()
    await device.stop()
