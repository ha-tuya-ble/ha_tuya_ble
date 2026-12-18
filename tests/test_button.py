"""Test for tuya_ble button."""

from unittest.mock import Mock, AsyncMock
from homeassistant.core import HomeAssistant
from homeassistant.components.button import ButtonEntityDescription
from custom_components.tuya_ble.button import TuyaBLEButton, TuyaBLEButtonMapping
from custom_components.tuya_ble.tuya_ble import TuyaBLEDataPointType

from . import *

STATE_ON = "activated"
CONFIG = {
    DEVICE_NAME: {
        **DEVICE_CONFIG,
        "entities": [
            {
                "entity_category": "None",
                "friendly_name": "button 1",
                "icon": "",
                "id": "71",
                "platform": "button",
                "restore_on_reconnect": False,
                "address": "12:23:44",
            }
        ],
    }
}


async def test_button(hass: HomeAssistant) -> None:
    # Set up our own custom init for button to avoid mapping issues in __init__.py's init
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.tuya_ble.const import DOMAIN
    from custom_components.tuya_ble.cloud import HASSTuyaBLEDeviceManager
    from custom_components.tuya_ble.devices import (
        TuyaBLEDevice,
        TuyaBLEProductInfo,
        TuyaBLECoordinator,
        TuyaBLEData,
    )
    from bleak.backends.device import BLEDevice

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "devices": CONFIG,
            "address": DEVICE_ADDRESS,
        },
        title="Mock TuyaBLE",
    )
    entry.add_to_hass(hass)

    ble_device = BLEDevice(name="bob", address="11:22:33", details="", rssi=-50)
    manager = HASSTuyaBLEDeviceManager(hass, entry.options.copy())
    device = TuyaBLEDevice(manager, ble_device)
    await device.initialize()
    product_info = TuyaBLEProductInfo("Fake Product", lock=1)

    # Mock _send_datapoints to prevent actual BLE calls and exceptions
    device._send_datapoints = AsyncMock()

    hass.data.setdefault(DOMAIN, {})
    coordinator = TuyaBLECoordinator(hass, device)

    tuya_ble_hass_data = TuyaBLEData(
        title="Hello",
        device=device,
        manager=manager,
        product=product_info,
        coordinator=coordinator,
    )
    hass.data[DOMAIN][entry.entry_id] = tuya_ble_hass_data

    mapping = TuyaBLEButtonMapping(
        dp_id=71,
        description=ButtonEntityDescription(
            key="bluetooth_unlock",
            name="Unlock",
        ),
        force_add=True,
    )
    entity = TuyaBLEButton(hass, coordinator, device, product_info, mapping)
    entity.async_write_ha_state = Mock()

    assert entity.available is False

    coordinator._async_handle_connect()
    assert entity.available is True

    # Call press
    entity.press()
    await hass.async_block_till_done()

    # Verify _send_datapoints was called
    device._send_datapoints.assert_called_once_with([71])

    # DP 71 was created as DT_BOOL and set to True because product_info has lock=1
    dp = device.datapoints[71]
    assert dp is not None
    assert dp.value is True


async def test_oyqux5vv_raw_unlock(hass: HomeAssistant) -> None:
    """Test raw bluetooth unlock button for LA-01 (oyqux5vv)."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.tuya_ble.const import DOMAIN
    from custom_components.tuya_ble.cloud import HASSTuyaBLEDeviceManager
    from custom_components.tuya_ble.devices import (
        TuyaBLEDevice,
        TuyaBLEProductInfo,
        TuyaBLECoordinator,
        TuyaBLEData,
    )
    from bleak.backends.device import BLEDevice

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "devices": CONFIG,
            "address": DEVICE_ADDRESS,
        },
        title="Mock TuyaBLE",
    )
    entry.add_to_hass(hass)

    ble_device = BLEDevice(name="bob", address="11:22:33", details="", rssi=-50)
    manager = HASSTuyaBLEDeviceManager(hass, entry.options.copy())
    device = TuyaBLEDevice(manager, ble_device)
    await device.initialize()
    # Explicitly set product_id to oyqux5vv in device_info so button platform uses it
    from custom_components.tuya_ble.tuya_ble.manager import TuyaBLEDeviceCredentials

    device._device_info = TuyaBLEDeviceCredentials(
        uuid="uuid123",
        local_key="wV[NcWGUSFF`dSgO",
        device_id="767823809c9c1f458745",
        category="jtmspro",
        product_id="oyqux5vv",
        device_name="LA-01",
        product_model="LA-01",
        product_name="LA-01",
        functions=[],
        status_range=[],
    )
    product_info = TuyaBLEProductInfo("LA-01 Smart lock", lock=1)

    device._send_datapoints = AsyncMock()

    hass.data.setdefault(DOMAIN, {})
    coordinator = TuyaBLECoordinator(hass, device)

    tuya_ble_hass_data = TuyaBLEData(
        title="Hello",
        device=device,
        manager=manager,
        product=product_info,
        coordinator=coordinator,
    )
    hass.data[DOMAIN][entry.entry_id] = tuya_ble_hass_data

    # Map the button mapping for oyqux5vv
    mapping = TuyaBLEButtonMapping(
        dp_id=71,
        description=ButtonEntityDescription(
            key="bluetooth_unlock",
            name="Unlock",
        ),
        dp_type=TuyaBLEDataPointType.DT_RAW,
        force_add=True,
    )
    entity = TuyaBLEButton(hass, coordinator, device, product_info, mapping)
    entity.async_write_ha_state = Mock()

    coordinator._async_handle_connect()
    assert entity.available is True

    # Press the button
    entity.press()
    await hass.async_block_till_done()

    # Verify _send_datapoints was called with DP 71
    device._send_datapoints.assert_called_once_with([71])

    # DP 71 was created as DT_RAW and should contain the validated bytes payload
    dp = device.datapoints[71]
    assert dp is not None
    assert dp.type == TuyaBLEDataPointType.DT_RAW
    assert dp.value == bytes.fromhex("0001ffff36383538313536320169ab34cd0000")


async def test_button_fixed_enum_value(hass: HomeAssistant) -> None:
    """Test a button writing a fixed enum value instead of toggling a bool."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.tuya_ble.const import DOMAIN, PARKSIDE_MOWER_COMMANDS
    from custom_components.tuya_ble.cloud import HASSTuyaBLEDeviceManager
    from custom_components.tuya_ble.devices import (
        TuyaBLEDevice,
        TuyaBLEProductInfo,
        TuyaBLECoordinator,
        TuyaBLEData,
    )
    from custom_components.tuya_ble.button import mapping as button_mapping
    from bleak.backends.device import BLEDevice

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "devices": CONFIG,
            "address": DEVICE_ADDRESS,
        },
        title="Mock TuyaBLE",
    )
    entry.add_to_hass(hass)

    ble_device = BLEDevice(name="bob", address="11:22:33", details="", rssi=-50)
    manager = HASSTuyaBLEDeviceManager(hass, entry.options.copy())
    device = TuyaBLEDevice(manager, ble_device)
    await device.initialize()
    product_info = TuyaBLEProductInfo("Robot Mower")

    device._send_datapoints = AsyncMock()

    hass.data.setdefault(DOMAIN, {})
    coordinator = TuyaBLECoordinator(hass, device)

    tuya_ble_hass_data = TuyaBLEData(
        title="Hello",
        device=device,
        manager=manager,
        product=product_info,
        coordinator=coordinator,
    )
    hass.data[DOMAIN][entry.entry_id] = tuya_ble_hass_data

    mappings = {
        mapping.description.key: mapping
        for mapping in button_mapping["gcj"].products["9hdajpiw"]
    }

    # Each mower button writes the index of its command value, not a bool
    entity = TuyaBLEButton(
        hass, coordinator, device, product_info, mappings["start_return_station"]
    )
    entity.async_write_ha_state = Mock()

    entity.press()
    await hass.async_block_till_done()

    device._send_datapoints.assert_called_once_with([115])
    datapoint = device.datapoints[115]
    assert datapoint.type is TuyaBLEDataPointType.DT_ENUM
    assert datapoint.value == PARKSIDE_MOWER_COMMANDS.index("StartReturnStation")

    # Pressing a second button overwrites the same DP with its own command
    entity = TuyaBLEButton(
        hass, coordinator, device, product_info, mappings["cancel_work"]
    )
    entity.async_write_ha_state = Mock()

    entity.press()
    await hass.async_block_till_done()

    assert device.datapoints[115].value == PARKSIDE_MOWER_COMMANDS.index("CancelWork")

    # A trigger button writes True on every press instead of toggling
    entity = TuyaBLEButton(
        hass, coordinator, device, product_info, mappings["clear_schedule"]
    )
    entity.async_write_ha_state = Mock()

    for _ in range(2):
        entity.press()
        await hass.async_block_till_done()
        assert device.datapoints[107].value is True


async def _setup_refresh_button(hass: HomeAssistant):
    """Create a refresh status button on a mocked device."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from custom_components.tuya_ble.const import DOMAIN
    from custom_components.tuya_ble.cloud import HASSTuyaBLEDeviceManager
    from custom_components.tuya_ble.devices import (
        TuyaBLEDevice,
        TuyaBLEProductInfo,
        TuyaBLECoordinator,
        TuyaBLEData,
    )
    from custom_components.tuya_ble.button import TuyaBLERefreshStatusButton
    from bleak.backends.device import BLEDevice

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "devices": CONFIG,
            "address": DEVICE_ADDRESS,
        },
        title="Mock TuyaBLE",
    )
    entry.add_to_hass(hass)

    ble_device = BLEDevice(name="bob", address="11:22:33", details="", rssi=-50)
    manager = HASSTuyaBLEDeviceManager(hass, entry.options.copy())
    device = TuyaBLEDevice(manager, ble_device, keep_connection=False)
    await device.initialize()
    product_info = TuyaBLEProductInfo("Fake Product", lock=1)

    device._send_packet = AsyncMock(return_value=True)
    device._send_datapoints = AsyncMock()

    hass.data.setdefault(DOMAIN, {})
    coordinator = TuyaBLECoordinator(hass, device)
    hass.data[DOMAIN][entry.entry_id] = TuyaBLEData(
        title="Hello",
        device=device,
        manager=manager,
        product=product_info,
        coordinator=coordinator,
    )

    entity = TuyaBLERefreshStatusButton(hass, coordinator, device, product_info)
    entity.async_write_ha_state = Mock()
    return entry, device, coordinator, entity


async def test_refresh_status_button_requests_status(hass: HomeAssistant) -> None:
    """Pressing the button sends the status request and nothing else."""
    from homeassistant.helpers.entity import EntityCategory
    from custom_components.tuya_ble.tuya_ble.const import TuyaBLECode

    _, device, _, entity = await _setup_refresh_button(hass)

    assert entity.entity_description.key == "refresh_status"
    assert entity.entity_description.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.unique_id.endswith("-refresh_status")

    # On-demand mode: available once the device has been reached.
    assert entity.available is False
    device._last_connected_at = 1.0
    assert entity.available is True

    await entity.async_press()

    device._send_packet.assert_awaited_once_with(
        TuyaBLECode.FUN_SENDER_DEVICE_STATUS, bytes()
    )
    # A status request must never write a datapoint (no unlock, no settings).
    device._send_datapoints.assert_not_called()


async def test_refresh_status_button_reports_missing_answer(
    hass: HomeAssistant,
) -> None:
    """An unanswered status request is reported instead of ignored."""
    import pytest
    from homeassistant.exceptions import HomeAssistantError

    _, device, _, entity = await _setup_refresh_button(hass)
    device._send_packet = AsyncMock(return_value=False)

    with pytest.raises(HomeAssistantError, match="did not answer"):
        await entity.async_press()


async def test_refresh_status_button_reports_connection_error(
    hass: HomeAssistant,
) -> None:
    """A device that cannot be reached raises a readable error."""
    import pytest
    from bleak.exc import BleakError
    from homeassistant.exceptions import HomeAssistantError

    _, device, _, entity = await _setup_refresh_button(hass)
    device._send_packet = AsyncMock(side_effect=BleakError("out of range"))

    with pytest.raises(HomeAssistantError, match="BleakError"):
        await entity.async_press()


async def test_refresh_status_button_is_added_for_every_device(
    hass: HomeAssistant,
) -> None:
    """The button is set up even for devices without any button mapping."""
    from custom_components.tuya_ble.button import (
        TuyaBLERefreshStatusButton,
        async_setup_entry,
        get_mapping_by_device,
    )

    entry, device, _, _ = await _setup_refresh_button(hass)
    assert get_mapping_by_device(device) == []

    added = []
    await async_setup_entry(hass, entry, added.extend)

    assert len(added) == 1
    assert isinstance(added[0], TuyaBLERefreshStatusButton)
