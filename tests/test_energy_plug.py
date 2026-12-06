"""Tests for the socket support resolved from the device description.

A Tuya BLE socket carries the switch plus the metering data points in its cloud
specification whichever product id it is sold under, so the switch entity is
built from that description instead of a product id table. The metering data
points are only what identifies the socket: no socket reports them over
Bluetooth, so no metering entities are exposed for them.
"""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

from bleak.backends.device import BLEDevice

from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, State

from custom_components.tuya_ble.devices import (
    TuyaBLECoordinator,
    TuyaBLEProductInfo,
    find_device_function,
    is_energy_plug,
)
from custom_components.tuya_ble.sensor import (
    get_mapping_by_device as get_plug_sensor_mapping,
)
from custom_components.tuya_ble.switch import TuyaBLESwitch
from custom_components.tuya_ble.switch import (
    get_energy_plug_mapping as get_plug_switch_mapping,
    get_mapping_by_device as get_switch_mapping,
)
from custom_components.tuya_ble.tuya_ble import TuyaBLEDevice
from custom_components.tuya_ble.tuya_ble.const import TuyaBLEDataPointType

ADDRESS = "00:11:22:33:44:55"


def _function(code: str, dp_id: int, dtype: str = "Value", **values) -> dict:
    return {
        "code": code,
        "dp_id": dp_id,
        "type": dtype,
        "values": json.dumps(values) if values else "{}",
    }


def _device(*functions: dict) -> TuyaBLEDevice:
    device = TuyaBLEDevice(Mock(), BLEDevice(name="plug", address=ADDRESS, details=""))
    device.append_functions(list(functions), [])
    return device


def _plug_device() -> TuyaBLEDevice:
    """A typical socket with metering: switch, voltage, current, power, energy."""
    return _device(
        _function("switch_1", 1, "Boolean"),
        _function("cur_voltage", 20, unit="V", min=0, max=30000, scale=1, step=1),
        _function("cur_current", 18, unit="mA", min=0, max=30000, scale=0, step=1),
        _function("cur_power", 19, unit="W", min=0, max=50000, scale=1, step=1),
        _function("add_ele", 17, unit="kWh", min=0, max=50000, scale=3, step=1),
        _function("countdown_1", 9),
    )


def test_energy_plug_is_detected_from_the_data_points() -> None:
    """The switch plus a metering code is what makes a device a plug."""
    assert is_energy_plug(_plug_device())


def test_a_bare_switch_is_not_a_plug() -> None:
    """A switch without metering is not treated as a socket."""
    assert not is_energy_plug(_device(_function("switch", 1, "Boolean")))


def test_metering_without_a_switch_is_not_a_plug() -> None:
    """Metering data points alone are not enough."""
    assert not is_energy_plug(_device(_function("cur_power", 19, unit="W", scale=1)))


def test_other_products_are_not_treated_as_plugs() -> None:
    """A temperature/humidity sensor is left alone."""
    sensor = _device(
        _function("temp_current", 1, unit="℃", scale=1),
        _function("humidity_value", 2, unit="%", scale=0),
        _function("battery_percentage", 4, unit="%", scale=0),
        _function("switch", 9, "Boolean"),
    )

    assert not is_energy_plug(sensor)


def test_plug_switch_uses_the_device_data_point() -> None:
    """The switch entity is bound to the dp_id the device declares."""
    mappings = get_plug_switch_mapping(_plug_device())

    assert len(mappings) == 1
    mapping = mappings[0]
    assert mapping.dp_id == 1
    assert mapping.dp_type == TuyaBLEDataPointType.DT_BOOL
    assert mapping.description.key == "switch"


def test_plug_switch_is_absent_without_the_signature() -> None:
    """Nothing is exposed for a device that is not a socket."""
    assert get_plug_switch_mapping(_device(_function("switch", 1, "Boolean"))) == []


def test_generic_mapping_is_limited_to_socket_categories() -> None:
    """A heater with metering data points is not turned into an outlet."""
    device = _plug_device()
    device._device_info = Mock(category="kt", product_id="heater")

    assert is_energy_plug(device)
    assert get_switch_mapping(device) == []


def test_read_only_switch_is_not_treated_as_a_plug() -> None:
    """A switch declared only in status_range cannot be written."""
    device = TuyaBLEDevice(
        Mock(), BLEDevice(name="readonly", address=ADDRESS, details="")
    )
    device.append_functions(
        [],
        [
            _function("switch_1", 1, "Boolean"),
            _function("cur_power", 19, unit="W", scale=1),
        ],
    )

    assert not is_energy_plug(device)


def test_a_socket_exposes_no_metering_sensors() -> None:
    """The metering data points are not exposed, as no socket reports them."""
    assert get_plug_sensor_mapping(_plug_device()) == []


async def test_switch_write_refreshes_the_exposed_state(hass: HomeAssistant) -> None:
    """An accepted write reaches the entities without waiting for a report.

    Sockets are not obliged to report their switch data point back over BLE,
    so an accepted write has to notify the listeners on its own; otherwise the
    switch stays at its previous state while the plug is really toggling.
    """
    device = _plug_device()
    device._protocol_version = 3
    device._send_datapoints = AsyncMock()
    updates: list[int] = []
    device.register_callback(
        lambda datapoints: updates.extend(d.id for d in datapoints)
    )
    mapping = get_plug_switch_mapping(device)[0]
    coordinator = TuyaBLECoordinator(hass, device)
    entity = TuyaBLESwitch(
        hass,
        coordinator,
        device,
        TuyaBLEProductInfo(name="Smart plug"),
        mapping,
    )
    entity.async_write_ha_state = Mock()
    # CoordinatorEntity subscribes to the coordinator in async_added_to_hass,
    # which this test never reaches, so subscribe the entity the same way.
    coordinator.async_add_listener(entity._handle_coordinator_update)

    entity.turn_on()
    await asyncio.sleep(0)

    assert device.datapoints[1].value is True
    assert updates == [1]
    assert entity.is_on is True
    assert entity.async_write_ha_state.called


async def test_plug_switch_restores_its_last_state(hass: HomeAssistant) -> None:
    """The relay keeps its position while Home Assistant restarts.

    The device does not announce its switch data point on connecting, so the
    state Home Assistant last saw is used instead of an invented "off".
    """
    device = _plug_device()
    mapping = get_plug_switch_mapping(device)[0]
    entity = TuyaBLESwitch(
        hass,
        TuyaBLECoordinator(hass, device),
        device,
        TuyaBLEProductInfo(name="Smart plug"),
        mapping,
    )
    entity.async_get_last_state = AsyncMock(return_value=State("switch.plug", STATE_ON))

    await entity.async_added_to_hass()

    assert device.datapoints[1].value is True
    assert entity.is_on is True


def test_documented_codes_are_reused_from_status_range() -> None:
    """A read only data point is still found in the status range."""
    device = TuyaBLEDevice(Mock(), BLEDevice(name="plug", address=ADDRESS, details=""))
    device.append_functions(
        [_function("switch_1", 1, "Boolean")],
        [_function("cur_power", 19, unit="W", scale=1)],
    )

    assert find_device_function(device, ("cur_power",)).dp_id == 19
    assert is_energy_plug(device)
    assert get_plug_sensor_mapping(device) == []
