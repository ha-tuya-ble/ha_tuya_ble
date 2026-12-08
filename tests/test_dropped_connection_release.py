"""Tests for releasing a connection that dropped unexpectedly."""

import asyncio

import pytest
from unittest.mock import AsyncMock, Mock, patch

from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tuya_ble.cloud import HASSTuyaBLEDeviceManager
from custom_components.tuya_ble.const import DOMAIN
from custom_components.tuya_ble.tuya_ble import TuyaBLEDevice

CONFIG = {
    "1234": {
        "address": "11:22:33:44:55:66",
        "device_id": "767823809c9c1f458745",
        "protocol_version": "3.3",
        "local_key": "wV[NcWGUSFF`dSgO",
        "friendly_name": "Local 3G",
    }
}


async def _make_device(hass: HomeAssistant) -> TuyaBLEDevice:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "devices": CONFIG,
            "address": "11:22:33:44:55:66",
        },
        title="Mock TuyaBLE",
    )
    entry.add_to_hass(hass)

    ble_device = BLEDevice(
        name="bob", address="11:22:33:44:55:66", details="", rssi=-50
    )
    manager = HASSTuyaBLEDeviceManager(hass, entry.options.copy())
    device = TuyaBLEDevice(manager, ble_device)
    await device.initialize()
    return device


async def test_unexpected_disconnect_releases_the_dropped_client(
    hass: HomeAssistant,
) -> None:
    """A connection that drops on us has to be released, not just forgotten.

    bleak removes its per-device notification watcher when the client is
    disconnected. Forgetting the client leaves the watcher registered, the next
    connection adds another, and every notification is then delivered once per
    watcher.
    """
    device = await _make_device(hass)
    dropped = Mock()
    dropped.disconnect = AsyncMock()
    device._client = dropped
    device._is_paired = True
    device._expected_disconnect = False

    with patch.object(device, "_reconnect", AsyncMock()):
        device._disconnected(dropped)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    dropped.disconnect.assert_awaited_once()


async def test_dropped_client_is_released_before_reconnecting(
    hass: HomeAssistant,
) -> None:
    """Order matters: the old watcher must go before a new one is registered."""
    device = await _make_device(hass)
    dropped = Mock()
    calls: list[str] = []

    async def _disconnect() -> None:
        calls.append("release")

    async def _reconnect(delay: float = 0) -> None:
        calls.append("reconnect")

    dropped.disconnect = _disconnect

    with patch.object(device, "_reconnect", _reconnect):
        await device._release_and_reconnect(dropped)
        await asyncio.sleep(0)

    assert calls == ["release", "reconnect"]


async def test_release_survives_a_failing_disconnect(hass: HomeAssistant) -> None:
    """The link is already gone, so a failing disconnect must not stop us."""
    device = await _make_device(hass)
    dropped = Mock()
    dropped.disconnect = AsyncMock(side_effect=BleakError("not connected"))

    await device._release_client(dropped)

    dropped.disconnect.assert_awaited_once()


async def test_planned_disconnect_does_not_release_again(
    hass: HomeAssistant,
) -> None:
    """_execute_disconnect() already cleans up; do not double up on its path."""
    device = await _make_device(hass)
    client = Mock()
    client.disconnect = AsyncMock()
    device._client = client
    device._expected_disconnect = True

    device._disconnected(client)
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    client.disconnect.assert_not_awaited()


@pytest.mark.parametrize("lost_state", ("no_client", "disconnected", "unpaired"))
async def test_watchdog_releases_then_reconnects(hass, lost_state):
    """A missed callback must recover once, releasing the old client first."""
    device = await _make_device(hass)
    device._last_connected_at = 1.0
    device._is_paired = lost_state != "unpaired"
    released = asyncio.Event()
    order = []

    async def disconnect():
        order.append("release")
        await released.wait()

    async def reconnect(delay=0):
        order.append("reconnect")

    client = Mock(is_connected=lost_state == "unpaired", disconnect=disconnect)
    device._client = None if lost_state == "no_client" else client
    with patch.object(device, "_reconnect", side_effect=reconnect) as attempt:
        device.reconnect_if_needed()
        recovery = device._reconnect_task
        assert recovery is not None
        device.reconnect_if_needed()
        assert device._reconnect_task is recovery
        await asyncio.sleep(0)
        if lost_state != "no_client":
            assert order == ["release"]
            attempt.assert_not_awaited()
            device.reconnect_if_needed()
            assert device._reconnect_task is recovery
        released.set()
        await recovery
        await asyncio.sleep(0)
        attempt.assert_awaited_once_with(0)
        assert order == (
            ["reconnect"] if lost_state == "no_client" else ["release", "reconnect"]
        )
        assert device._client is None
        assert not device._is_paired


@pytest.mark.parametrize(
    "state", ("healthy", "on_demand", "unseen", "stopped", "planned", "connecting")
)
async def test_watchdog_leaves_active_or_intentional_connections_alone(hass, state):
    """The watchdog must not interrupt pairing, intentional disconnects, or shutdown."""
    device = await _make_device(hass)
    device._last_connected_at = None if state == "unseen" else 1.0
    device._client = Mock(is_connected=state == "healthy")
    device._is_paired = state == "healthy"
    device._keep_connection = state != "on_demand"
    device._stopped = state == "stopped"
    device._expected_disconnect = state == "planned"
    if state == "connecting":
        await device._connect_lock.acquire()
    try:
        with patch.object(device, "_release_and_reconnect", AsyncMock()) as recover:
            device.reconnect_if_needed()
            assert device._reconnect_task is None
            recover.assert_not_called()
    finally:
        if device._connect_lock.locked():
            device._connect_lock.release()
