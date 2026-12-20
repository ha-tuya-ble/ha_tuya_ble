"""Test the pool skimmer V1T (ycjqr / etyv1vi5) cleaning switch."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.tuya_ble.switch import (
    get_skimmer_running,
    set_skimmer_running,
)
from custom_components.tuya_ble.tuya_ble import TuyaBLEDataPointType


class _Datapoints(dict):
    """Dict of reported datapoints that can also create a command datapoint."""

    def __init__(self, reported: dict, command) -> None:
        super().__init__(reported)
        self.get_or_create = Mock(return_value=command)

    def __getitem__(self, key):
        return self.get(key)


def _entity(run_state):
    command = SimpleNamespace(set_value=AsyncMock())
    reported = {} if run_state is None else {5: SimpleNamespace(value=run_state)}
    datapoints = _Datapoints(reported, command)
    tasks = []

    def create_task(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task

    entity = SimpleNamespace(
        _device=SimpleNamespace(datapoints=datapoints),
        _hass=SimpleNamespace(create_task=create_task),
    )
    return entity, datapoints, command, tasks


@pytest.mark.parametrize(("run_state", "expected"), [(2, True), (1, False)])
def test_skimmer_running_report(run_state: int, expected: bool) -> None:
    """DP 5 = 2 means cleaning, any other value means paused."""
    entity, *_ = _entity(run_state)

    assert get_skimmer_running(entity, None) is expected


def test_skimmer_running_without_report() -> None:
    """A missing DP 5 report gives an unknown state."""
    entity, *_ = _entity(None)

    assert get_skimmer_running(entity, None) is None


async def test_skimmer_turn_on_writes_auto_mode() -> None:
    """Turning on a paused skimmer writes work mode auto (DP 3 = 0)."""
    entity, datapoints, command, tasks = _entity(1)

    set_skimmer_running(entity, None, True)
    await asyncio.gather(*tasks)

    datapoints.get_or_create.assert_called_once_with(3, TuyaBLEDataPointType.DT_ENUM, 0)
    command.set_value.assert_awaited_once_with(0)


async def test_skimmer_turn_off_sends_stop_toggle() -> None:
    """Turning off a running skimmer sends the stop toggle (DP 4 = 4)."""
    entity, datapoints, command, tasks = _entity(2)

    set_skimmer_running(entity, None, False)
    await asyncio.gather(*tasks)

    datapoints.get_or_create.assert_called_once_with(4, TuyaBLEDataPointType.DT_ENUM, 4)
    command.set_value.assert_awaited_once_with(4)


@pytest.mark.parametrize(("run_state", "requested"), [(2, True), (1, False)])
async def test_skimmer_command_is_idempotent(run_state: int, requested: bool) -> None:
    """No command is sent when the reported state already matches.

    The stop command toggles pause/run, so sending it while paused would
    start the skimmer instead of stopping it.
    """
    entity, datapoints, command, tasks = _entity(run_state)

    set_skimmer_running(entity, None, requested)
    await asyncio.gather(*tasks)

    datapoints.get_or_create.assert_not_called()
    command.set_value.assert_not_awaited()
