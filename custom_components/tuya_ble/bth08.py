"""BTH08 probe availability shared by its sensors and countdowns."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .tuya_ble import TuyaBLEDataPointType

if TYPE_CHECKING:
    from .devices import TuyaBLEProductInfo
    from .number import TuyaBLENumber
    from .sensor import TuyaBLESensor


def is_probe_available(
    entity: TuyaBLESensor | TuyaBLENumber, product: TuyaBLEProductInfo
) -> bool:
    """Use DP16 presence, falling back to temperature before its first report."""
    dp_id = entity._mapping.dp_id
    temperature_dp = {24: 2, 25: 3, 26: 4, 27: 5, 40: 28, 41: 29}.get(dp_id, dp_id)
    datapoint = entity._device.datapoints[16]
    if datapoint is None:
        temperature = entity._device.datapoints[temperature_dp]
        return (
            temperature is not None
            and temperature.type == TuyaBLEDataPointType.DT_VALUE
        )
    if datapoint.type != TuyaBLEDataPointType.DT_RAW:
        return False
    value = datapoint.value
    if not isinstance(value, (bytes, bytearray)) or len(value) != 1:
        return False
    probe_bit = {2: 0, 3: 1, 4: 2, 5: 3, 28: 4, 29: 5}[temperature_dp]
    return bool(value[0] & (1 << probe_bit))
