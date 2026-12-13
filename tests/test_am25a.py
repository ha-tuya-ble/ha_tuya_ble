"""Regression tests for the A-OK AM25A roller blind motor."""

from unittest.mock import AsyncMock, Mock

from bleak.backends.device import BLEDevice
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tuya_ble.const import DOMAIN
from custom_components.tuya_ble.cover import TuyaBLECover
from custom_components.tuya_ble.cover import get_mapping_by_device as get_cover_mapping
from custom_components.tuya_ble.devices import (
    TuyaBLECoordinator,
    get_device_info,
    get_device_product_info,
)
from custom_components.tuya_ble.select import TuyaBLESelect
from custom_components.tuya_ble.select import (
    get_mapping_by_device as get_select_mapping,
)
from custom_components.tuya_ble.tuya_ble import (
    TuyaBLEDataPointType,
    TuyaBLEDevice,
    TuyaBLEDeviceCredentials,
)


@pytest.fixture
async def motor() -> TuyaBLEDevice:
    """Create an AM25A with simulated credentials and transport."""
    manager = Mock()
    manager.get_device_credentials = AsyncMock(
        return_value=TuyaBLEDeviceCredentials(
            uuid="1234567890abcdef",
            local_key="0123456789abcdef",
            device_id="test-device",
            category="cl",
            product_id="dmpnppa5",
            device_name="Blind",
            product_model="AM25",
            product_name="BLE Motor",
            functions=[],
            status_range=[],
        )
    )
    device = TuyaBLEDevice(manager, BLEDevice("11:22:33:44:55:66", "Blind", {}, rssi=-50))
    assert await device._update_device_info()
    device._send_datapoints = AsyncMock()
    return device


async def test_cover_creates_enum_command_before_first_report(
    hass: HomeAssistant, motor: TuyaBLEDevice
) -> None:
    """Send enum movement commands and convert position in both directions."""
    (mapping,) = get_cover_mapping(motor)
    cover = TuyaBLECover(
        hass,
        TuyaBLECoordinator(hass, motor),
        motor,
        get_device_product_info(motor),
        mapping,
    )
    cover.async_write_ha_state = Mock()
    cover._validate_data_update_from_device_and_reconnect_if_needed = AsyncMock()

    for command, value in (
        (cover.async_open_cover, 0),
        (cover.async_close_cover, 2),
        (cover.async_stop_cover, 1),
    ):
        await command()
        await hass.async_block_till_done()
        motor._send_datapoints.assert_called_with([1])
        assert motor.datapoints[1].type == TuyaBLEDataPointType.DT_ENUM
        assert motor.datapoints[1].value == value

    motor.datapoints._update_from_device(3, 0, 0, TuyaBLEDataPointType.DT_VALUE, 27)
    cover._handle_coordinator_update()
    assert cover.current_cover_position == 73
    await cover.async_set_cover_position(position=65)
    await hass.async_block_till_done()
    motor._send_datapoints.assert_called_with([2])
    assert motor.datapoints[2].type == TuyaBLEDataPointType.DT_VALUE
    assert motor.datapoints[2].value == 35


@pytest.mark.parametrize(
    ("dp_id", "initial", "selected"),
    [(5, "forward", "back"), (103, "continuous", "micro_adjust")],
)
async def test_motor_config_enum(
    hass: HomeAssistant,
    motor: TuyaBLEDevice,
    dp_id: int,
    initial: str,
    selected: str,
) -> None:
    """Decode the initial setting and send the alternate enum value."""
    mapping = next(
        mapping for mapping in get_select_mapping(motor) if mapping.dp_id == dp_id
    )
    entity = TuyaBLESelect(
        hass,
        TuyaBLECoordinator(hass, motor),
        motor,
        get_device_product_info(motor),
        mapping,
    )
    motor.datapoints._update_from_device(dp_id, 0, 0, TuyaBLEDataPointType.DT_ENUM, 0)
    assert entity.current_option == initial
    entity.select_option(selected)
    await hass.async_block_till_done()
    motor._send_datapoints.assert_called_once_with([dp_id])
    assert motor.datapoints[dp_id].type == TuyaBLEDataPointType.DT_ENUM
    assert motor.datapoints[dp_id].value == 1
    assert entity.current_option == selected


async def test_sync_device_versions(hass: HomeAssistant, motor: TuyaBLEDevice) -> None:
    """Refresh registry metadata after a handshake and preserve known versions."""
    config_entry = MockConfigEntry(domain=DOMAIN)
    config_entry.add_to_hass(hass)
    registry = dr.async_get(hass)
    identifiers = {(DOMAIN, motor.address)}
    device_info = get_device_info(motor)
    assert device_info["model"] == "AM25A (dmpnppa5)"
    assert device_info["manufacturer"] == "A-OK"
    assert "sw_version" not in device_info
    assert "hw_version" not in device_info
    registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers=identifiers,
        sw_version="8.0 (protocol 3.1)",
        hw_version="1.0",
    )
    coordinator = TuyaBLECoordinator(hass, motor)
    coordinator.async_update_device_info()
    assert (
        registry.async_get_device(identifiers=identifiers).sw_version
        == "8.0 (protocol 3.1)"
    )

    motor._device_version = "9.5"
    motor._protocol_version_str = "3.1"
    motor._hardware_version = "0.0"
    coordinator._async_handle_connect()
    entry = registry.async_get_device(identifiers=identifiers)
    assert entry.sw_version == "9.5 (protocol 3.1)"
    assert entry.hw_version == "0.0"
    coordinator.async_update_device_info()
    assert registry.async_get_device(identifiers=identifiers) is entry
