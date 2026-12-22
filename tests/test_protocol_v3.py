"""Tests for Tuya BLE protocol-v3 datapoint transport."""

import asyncio
from unittest.mock import AsyncMock, Mock

from bleak.backends.device import BLEDevice

from custom_components.tuya_ble.tuya_ble import (
    TuyaBLEDataPointType,
    TuyaBLEDevice,
)
from custom_components.tuya_ble.tuya_ble.const import TuyaBLECode


def _make_device() -> TuyaBLEDevice:
    ble_device = BLEDevice(
        name="protocol-v3-test",
        address="11:22:33:44:55:66",
        details="",
        rssi=-50,
    )
    return TuyaBLEDevice(Mock(), ble_device)


async def test_protocol_v3_signed_report_skips_sequence_and_flags() -> None:
    """Command 0x8004 reports its datapoints after the sequence and flags bytes."""
    device = _make_device()
    device._send_response = AsyncMock()
    # dp sequence 3, flags 2, then "switch_1" (dp 1) reported as true.
    report = bytes.fromhex("00030201010101")

    device._handle_command_or_response(23, 0, TuyaBLECode.FUN_RECEIVE_SIGN_DP, report)
    await asyncio.sleep(0)

    datapoint = device.datapoints[1]
    assert datapoint is not None
    assert datapoint.type == TuyaBLEDataPointType.DT_BOOL
    assert datapoint.value is True
    assert datapoint.flags == 2
    assert device.datapoints[2] is None
    device._send_response.assert_awaited_once_with(
        TuyaBLECode.FUN_RECEIVE_SIGN_DP,
        bytes.fromhex("00030200"),
        23,
    )


async def test_protocol_v3_signed_report_parses_every_datapoint() -> None:
    """A signed report carries all of its datapoints, whatever the value type."""
    device = _make_device()
    device._send_response = AsyncMock()
    # dp sequence 4, flags 2, "switch_1" (dp 1) true, "switch_inching" (dp 44).
    report = bytes.fromhex("000402" + "01010101" + "2c030441414143")

    device._handle_command_or_response(24, 0, TuyaBLECode.FUN_RECEIVE_SIGN_DP, report)
    await asyncio.sleep(0)

    switch = device.datapoints[1]
    assert switch is not None
    assert switch.value is True
    inching = device.datapoints[44]
    assert inching is not None
    assert inching.type == TuyaBLEDataPointType.DT_STRING
    assert inching.value == "AAAC"
    device._send_response.assert_awaited_once_with(
        TuyaBLECode.FUN_RECEIVE_SIGN_DP,
        bytes.fromhex("00040200"),
        24,
    )
