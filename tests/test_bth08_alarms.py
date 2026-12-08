"""Test BTH08 countdown and target-temperature alarm reporting."""

from unittest.mock import Mock

from bleak.backends.device import BLEDevice
import pytest

from custom_components.tuya_ble.binary_sensor import TuyaBLEBinarySensor, mapping
from custom_components.tuya_ble.devices import TuyaBLECoordinator, TuyaBLEProductInfo
from custom_components.tuya_ble.tuya_ble import TuyaBLEDataPointType, TuyaBLEDevice


@pytest.mark.parametrize(
    "dp_id, alarm", [(22, "countdown"), (23, "target_temperature")]
)
@pytest.mark.parametrize("probe", range(1, 7))
async def test_alarm_bitmap_lifecycle(hass, probe, dp_id, alarm):
    """Decode the correct bitmap and wait for its own report after reconnect."""
    device = TuyaBLEDevice(
        Mock(), BLEDevice("11:22:33:44:55:66", "BTH08", {}, rssi=-50)
    )
    device._device_info = Mock(category="swtz", product_id="o3nnpkat")
    coordinator = TuyaBLECoordinator(hass, device)
    entity = TuyaBLEBinarySensor(
        hass,
        coordinator,
        device,
        TuyaBLEProductInfo("BTH08"),
        next(
            alarm_mapping
            for alarm_mapping in mapping["swtz"].products["o3nnpkat"]
            if alarm_mapping.description.key == f"probe_{probe}_{alarm}_alarm"
        ),
    )
    entity.async_write_ha_state = Mock()
    unsubscribe = coordinator.async_add_listener(entity._handle_coordinator_update)
    try:
        assert not entity.available
        coordinator._async_handle_connect()
        assert entity.available
        assert entity.is_on is None
        # Replay observed individual alarm bits and hypothetical combined bitmaps.
        for mask in (0, 8, 32, 40, 1, 2, 4, 16, 63, 0):
            device.datapoints._update_from_device(
                dp_id, 0, 0, TuyaBLEDataPointType.DT_BITMAP, bytes([mask])
            )
            coordinator._async_handle_update([device.datapoints[dp_id]])
            assert entity.is_on == bool(mask & (1 << (probe - 1)))
        device.datapoints._update_from_device(
            dp_id, 0, 0, TuyaBLEDataPointType.DT_BITMAP, bytes([1 << (probe - 1)])
        )
        coordinator._async_handle_update([device.datapoints[dp_id]])
        coordinator._async_handle_disconnect()
        assert not entity.available
        assert device.datapoints[dp_id].value == bytes([1 << (probe - 1)])
        coordinator._async_handle_connect()
        assert entity.available
        assert entity.is_on is None  # Do not publish a cached alarm after reconnect.
        other_dp_id = 23 if dp_id == 22 else 22
        device.datapoints._update_from_device(
            other_dp_id, 0, 0, TuyaBLEDataPointType.DT_BITMAP, b"\x3f"
        )
        coordinator._async_handle_update([device.datapoints[other_dp_id]])
        assert entity.is_on is None  # The other bitmap does not restore the stale bit.
        device.datapoints._update_from_device(
            dp_id, 0, 0, TuyaBLEDataPointType.DT_BITMAP, b"\x00"
        )
        coordinator._async_handle_update([device.datapoints[dp_id]])
        assert entity.is_on is False
    finally:
        unsubscribe()
        await coordinator.async_shutdown()
