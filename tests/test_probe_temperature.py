"""Tests for the grill thermometer probe temperature getter."""

from types import SimpleNamespace

import pytest

from custom_components.tuya_ble.devices import get_product_info_by_ids
from custom_components.tuya_ble.sensor import (
    TuyaBLETemperatureMapping,
    get_mapping_by_device,
    probe_temperature_getter,
)


def _sensor(raw):
    datapoint = None if raw is None else SimpleNamespace(value=raw)
    return SimpleNamespace(
        _device=SimpleNamespace(datapoints={2: datapoint}),
        _mapping=TuyaBLETemperatureMapping(dp_id=2, coefficient=10.0),
        _attr_native_value="unchanged",
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (240, 24.0),
        (0, 0.0),
        (-55, -5.5),
        (2500, 250.0),
        (655350, 0.0),  # probe unplugged
        (-655350, 0.0),  # probe unplugged, other sign interpretation
        (20000, 0.0),  # physically impossible value
    ],
)
def test_probe_temperature_getter(raw, expected) -> None:
    sensor = _sensor(raw)
    probe_temperature_getter(sensor)
    assert sensor._attr_native_value == expected


def test_probe_temperature_getter_missing_datapoint() -> None:
    sensor = _sensor(None)
    probe_temperature_getter(sensor)
    assert sensor._attr_native_value == "unchanged"


@pytest.mark.parametrize("product_id", ["iv13iqhf", "3rzngbyy"])
def test_grillmeister_mapping(product_id) -> None:
    assert get_product_info_by_ids("swtz", product_id) is not None
    device = SimpleNamespace(category="swtz", product_id=product_id)
    keys = [m.description.key for m in get_mapping_by_device(device)]
    assert keys == ["battery", "probe_1_temperature", "probe_2_temperature"]
