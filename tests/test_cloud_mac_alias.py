"""Tests for matching a scanned address one octet away from the cloud MAC.

Some devices answer on an address derived from the MAC the cloud reports, so
their credentials could never be matched to the scanned device. The cache
indexes the two neighbouring addresses to cover that case without shadowing a
device that genuinely owns one of them.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant

from custom_components.tuya_ble import cloud as cloud_module
from custom_components.tuya_ble.cloud import (
    HASSTuyaBLEDeviceManager,
    TuyaCloudCacheItem,
    _neighbour_addresses,
)

DEVICE = {
    "id": "device-1",
    "uuid": "uuid-1",
    "local_key": "0123456789abcdef",
    "category": "cz",
    "product_id": "product-1",
    "name": "Energy plug",
    "model": "Model 1",
    "product_name": "Energy plug",
}


class _FakeApi:
    """Minimal stand-in for ``TuyaOpenAPI`` that answers the cache URLs."""

    def __init__(
        self,
        *,
        devices: dict | None = None,
        factory_info: dict | None = None,
        factory_infos: dict[str, str] | None = None,
        specification: dict | None = None,
    ) -> None:
        self.token_info = SimpleNamespace(uid="fixture-uid")
        self.calls: list[str] = []
        self._factory_infos = factory_infos
        self._responses = {
            "/users/": (
                devices
                if devices is not None
                else {"success": True, "result": [DEVICE]}
            ),
            "factory-infos": (
                factory_info
                if factory_info is not None
                else {
                    "success": True,
                    "result": [{"id": "device-1", "mac": "DC:23:50:DE:BD:04"}],
                }
            ),
            "/specifications": (
                specification
                if specification is not None
                else {"success": True, "result": {"functions": [], "status": []}}
            ),
        }

    def get(self, url: str) -> dict:
        self.calls.append(url)
        if self._factory_infos is not None and "factory-infos" in url:
            device_id = url.split("device_ids=", 1)[1]
            mac = self._factory_infos.get(device_id)
            if mac is None:
                return {"success": True, "result": []}
            return {"success": True, "result": [{"id": device_id, "mac": mac}]}
        for fragment, response in self._responses.items():
            if fragment in url:
                return response
        raise AssertionError(f"unexpected URL: {url}")


async def _fill(
    hass: HomeAssistant, api: _FakeApi
) -> tuple[HASSTuyaBLEDeviceManager, TuyaCloudCacheItem]:
    manager = HASSTuyaBLEDeviceManager(hass, {})
    item = TuyaCloudCacheItem(api=api, login={}, credentials={})
    await manager._fill_cache_item(item)
    return manager, item


async def test_credentials_are_found_one_octet_away_from_the_cloud_mac(
    hass: HomeAssistant,
) -> None:
    """A socket reached at cloud-MAC+1 still resolves to its credentials."""
    api = _FakeApi(
        factory_info={
            "success": True,
            "result": [{"id": "device-1", "mac": "DC:23:50:DE:BD:03"}],
        }
    )
    manager, item = await _fill(hass, api)

    with (
        patch.object(manager, "_has_login", return_value=True),
        patch.object(manager, "_get_cache_key", return_value="fixture-cache"),
        patch.dict(cloud_module._cache, {"fixture-cache": item}, clear=True),
        patch.object(manager, "login", new=AsyncMock(return_value={"success": True})),
        patch.object(manager, "_fill_cache_item", new=AsyncMock()),
    ):
        credentials = await manager.get_device_credentials("DC:23:50:DE:BD:04")

    assert credentials is not None
    assert credentials.device_id == "device-1"
    assert credentials.local_key == "0123456789abcdef"


async def test_a_device_that_owns_the_address_wins_over_the_alias(
    hass: HomeAssistant,
) -> None:
    """The neighbour alias never shadows the device the address belongs to."""
    second = {**DEVICE, "id": "device-2", "uuid": "uuid-2", "name": "Other device"}
    api = _FakeApi(
        devices={"success": True, "result": [DEVICE, second]},
        factory_infos={
            "device-1": "DC:23:50:DE:BD:03",
            "device-2": "DC:23:50:DE:BD:04",
        },
    )

    _, item = await _fill(hass, api)

    assert item.credentials["DC:23:50:DE:BD:04"]["device_id"] == "device-2"
    assert item.credentials["DC:23:50:DE:BD:03"]["device_id"] == "device-1"


def test_neighbour_addresses_are_the_octets_around_the_cloud_mac() -> None:
    """The alias covers the address before and after the cloud MAC."""
    assert _neighbour_addresses("E4:AE:E4:32:E0:03") == [
        "E4:AE:E4:32:E0:04",
        "E4:AE:E4:32:E0:02",
    ]


def test_a_malformed_mac_has_no_neighbours() -> None:
    """A MAC the cloud cannot be trusted to be well formed breaks nothing."""
    assert _neighbour_addresses("nonsense") == []
    assert _neighbour_addresses("E4:AE:E4:32:E0:GG") == []
    assert _neighbour_addresses("E4:AE:E4:32:ZZ:E0") == []


async def test_a_far_away_address_is_still_not_registered(
    hass: HomeAssistant,
) -> None:
    """The alias stays narrow: unrelated addresses keep failing as before."""
    manager, item = await _fill(hass, _FakeApi())

    assert "DC:23:50:DE:BD:07" not in item.credentials
    with (
        patch.object(manager, "_has_login", return_value=True),
        patch.object(manager, "_get_cache_key", return_value="fixture-cache"),
        patch.dict(cloud_module._cache, {"fixture-cache": item}, clear=True),
        patch.object(manager, "login", new=AsyncMock(return_value={"success": True})),
        patch.object(manager, "_fill_cache_item", new=AsyncMock()),
    ):
        assert await manager.get_device_credentials("DC:23:50:DE:BD:07") is None


async def test_non_socket_categories_do_not_get_neighbour_aliases(
    hass: HomeAssistant,
) -> None:
    """The neighbour alias is limited to the documented socket categories."""
    device = {**DEVICE, "category": "jtmspro", "name": "Lock"}
    api = _FakeApi(
        devices={"success": True, "result": [device]},
        factory_info={
            "success": True,
            "result": [{"id": "device-1", "mac": "DC:23:50:DE:BD:03"}],
        },
    )

    _, item = await _fill(hass, api)

    assert "DC:23:50:DE:BD:03" in item.credentials
    assert "DC:23:50:DE:BD:04" not in item.credentials


async def test_an_ambiguous_alias_is_not_indexed(
    hass: HomeAssistant,
) -> None:
    """Two devices claiming the same neighbour must not shadow each other."""
    second = {**DEVICE, "id": "device-2", "uuid": "uuid-2", "name": "Other socket"}
    api = _FakeApi(
        devices={"success": True, "result": [DEVICE, second]},
        factory_infos={
            "device-1": "DC:23:50:DE:BD:03",
            "device-2": "DC:23:50:DE:BD:05",
        },
    )

    _, item = await _fill(hass, api)

    assert "DC:23:50:DE:BD:03" in item.credentials
    assert "DC:23:50:DE:BD:05" in item.credentials
    assert "DC:23:50:DE:BD:04" not in item.credentials
