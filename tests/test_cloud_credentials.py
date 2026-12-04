"""Tests for matching Tuya cloud credentials to a scanned BLE device.

"Device is not registered in Tuya cloud" is shown whenever the credential
lookup comes back empty, so the cache builder must (a) index and look up by a
normalized address and (b) keep the real reason a lookup failed.
"""

import base64
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant

import custom_components.tuya_ble as integration
from custom_components.tuya_ble import cloud as cloud_module
from custom_components.tuya_ble.cloud import (
    CLOUD_ERROR_NO_DEVICES,
    CLOUD_ERROR_NO_FACTORY_MAC,
    CLOUD_ERROR_PERMISSION_DENIED,
    CLOUD_ERROR_SYNC_FAILED,
    HASSTuyaBLEDeviceManager,
    TuyaCloudCacheItem,
    _normalize_address,
)
from custom_components.tuya_ble.config_flow import _cloud_lookup_error_key
from custom_components.tuya_ble.const import (
    CONF_BLE_UNLOCK_CHECK,
    CONF_CATEGORY,
    CONF_DEVICE_NAME,
    CONF_FUNCTIONS,
    CONF_LOCAL_KEY,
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

PERMISSION_ERROR = {
    "success": False,
    "code": 60009001,
    "msg": "The API package is not authorized for this project",
}

# What every Smart Home API answers once the Cloud Development plan expires.
EXPIRED_SUBSCRIPTION = {
    "success": False,
    "code": 28841002,
    "msg": "The Cloud Development plan has expired",
}

LOCK_PRODUCT_IDS = ("dappsdq4", "tkbdvrzr", "y2yaegze")
LOCK_UNLOCK_CHECK = base64.b64encode(
    b"\x00\x01\xff\xff12345678\x01\x01\x02\x03\x04\x00\x00"
).decode()


class _FakeApi:
    """Minimal stand-in for ``TuyaOpenAPI`` that answers the cache URLs."""

    def __init__(
        self,
        *,
        devices: dict | None = None,
        factory_info: dict | None = None,
        factory_infos: dict[str, dict] | None = None,
        specification: dict | None = None,
        status: dict | None = None,
        status_error: Exception | None = None,
    ) -> None:
        self.token_info = SimpleNamespace(uid="fixture-uid")
        self.calls: list[str] = []
        self._factory_infos = factory_infos
        self._status_error = status_error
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
            "/status": (
                status if status is not None else {"success": True, "result": []}
            ),
        }

    def get(self, url: str) -> dict:
        self.calls.append(url)
        if "factory-infos" in url and self._factory_infos is not None:
            device_id = url.rsplit("=", 1)[-1]
            return self._factory_infos[device_id]
        if "/status" in url and self._status_error is not None:
            raise self._status_error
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


async def _lookup(
    manager: HASSTuyaBLEDeviceManager,
    item: TuyaCloudCacheItem,
    address: str,
):
    with (
        patch.object(manager, "_has_login", return_value=True),
        patch.object(manager, "_get_cache_key", return_value="fixture-cache"),
        patch.dict(cloud_module._cache, {"fixture-cache": item}, clear=True),
        patch.object(manager, "login", new=AsyncMock(return_value={"success": True})),
        patch.object(manager, "_fill_cache_item", new=AsyncMock()),
    ):
        return await manager.get_device_credentials(address)


@pytest.mark.parametrize(
    "raw_mac",
    (
        "DC:23:50:DE:BD:04",
        "dc:23:50:de:bd:04",
        "dc2350debd04",
        "DC-23-50-DE-BD-04",
    ),
)
async def test_mac_is_normalized_to_one_cache_key(
    hass: HomeAssistant, raw_mac: str
) -> None:
    """Every format the cloud returns for a MAC lands on the same key."""
    api = _FakeApi(
        factory_info={"success": True, "result": [{"id": "device-1", "mac": raw_mac}]}
    )

    _, item = await _fill(hass, api)

    assert "DC:23:50:DE:BD:04" in item.credentials
    assert item.credentials["DC:23:50:DE:BD:04"][CONF_CATEGORY] == "cz"
    assert item.credentials["DC:23:50:DE:BD:04"][CONF_DEVICE_NAME] == "Energy plug"
    assert item.credentials["DC:23:50:DE:BD:04"][CONF_LOCAL_KEY] == "0123456789abcdef"


async def test_credentials_are_found_for_a_lowercase_ble_address(
    hass: HomeAssistant,
) -> None:
    """A lower-case address from the Bluetooth stack still resolves."""
    api = _FakeApi()
    manager, item = await _fill(hass, api)

    with (
        patch.object(manager, "_has_login", return_value=True),
        patch.object(manager, "_get_cache_key", return_value="fixture-cache"),
        patch.dict(cloud_module._cache, {"fixture-cache": item}, clear=True),
        patch.object(manager, "login", new=AsyncMock(return_value={"success": True})),
        patch.object(manager, "_fill_cache_item", new=AsyncMock()),
    ):
        credentials = await manager.get_device_credentials("dc:23:50:de:bd:04")

    assert credentials is not None
    assert credentials.device_id == "device-1"
    assert credentials.uuid == "uuid-1"
    assert credentials.product_id == "product-1"


async def test_specification_is_fetched_once_per_device(hass: HomeAssistant) -> None:
    """The duplicated specification request of the cache builder is gone."""
    api = _FakeApi()

    await _fill(hass, api)

    specification_calls = [url for url in api.calls if "/specifications" in url]
    assert len(specification_calls) == 1


@pytest.mark.parametrize("product_id", LOCK_PRODUCT_IDS)
async def test_cache_stores_the_lock_unlock_check(
    hass: HomeAssistant, product_id: str
) -> None:
    """The refactored cache builder keeps the lock timestamped unlock check."""
    api = _FakeApi(
        devices={
            "success": True,
            "result": [{**DEVICE, "product_id": product_id}],
        },
        status={
            "success": True,
            "result": [{"code": CONF_BLE_UNLOCK_CHECK, "value": LOCK_UNLOCK_CHECK}],
        },
    )

    manager, item = await _fill(hass, api)

    assert item.credentials["DC:23:50:DE:BD:04"][CONF_BLE_UNLOCK_CHECK] == (
        LOCK_UNLOCK_CHECK
    )
    with (
        patch.object(manager, "_has_login", return_value=True),
        patch.object(manager, "_get_cache_key", return_value="fixture-cache"),
        patch.dict(cloud_module._cache, {"fixture-cache": item}, clear=True),
        patch.object(manager, "login", new=AsyncMock(return_value={"success": True})),
        patch.object(manager, "_fill_cache_item", new=AsyncMock()),
    ):
        credentials = await manager.get_device_credentials("DC:23:50:DE:BD:04")

    assert credentials is not None
    assert credentials.ble_unlock_check == LOCK_UNLOCK_CHECK


async def test_successful_fill_reports_no_error(hass: HomeAssistant) -> None:
    """A working lookup leaves no failure reason behind."""
    manager, item = await _fill(hass, _FakeApi())

    assert item.credentials
    assert manager.last_cloud_error is None
    assert _cloud_lookup_error_key(manager) == "device_not_registered"


async def test_permission_error_is_recorded_instead_of_an_empty_result(
    hass: HomeAssistant,
) -> None:
    """An unauthorized factory-info call is not reported as 'not registered'."""
    api = _FakeApi(factory_info=PERMISSION_ERROR)

    manager, item = await _fill(hass, api)

    assert item.credentials == {}
    assert manager.last_cloud_error == CLOUD_ERROR_PERMISSION_DENIED
    assert _cloud_lookup_error_key(manager) == "cloud_permission_denied"


async def test_denied_device_list_is_reported_as_a_permission_error(
    hass: HomeAssistant,
) -> None:
    """The device list endpoint can be denied too."""
    manager, item = await _fill(hass, _FakeApi(devices=PERMISSION_ERROR))

    assert item.credentials == {}
    assert manager.last_cloud_error == CLOUD_ERROR_PERMISSION_DENIED


async def test_expired_subscription_is_reported_as_a_permission_error(
    hass: HomeAssistant,
) -> None:
    """An expired Cloud Development plan must not read as 'not registered'."""
    manager, item = await _fill(hass, _FakeApi(devices=EXPIRED_SUBSCRIPTION))

    assert item.credentials == {}
    assert manager.last_cloud_error == CLOUD_ERROR_PERMISSION_DENIED
    assert _cloud_lookup_error_key(manager) == "cloud_permission_denied"


async def test_empty_account_is_reported_as_no_devices(hass: HomeAssistant) -> None:
    """An unlinked or wrongly scoped account returns an empty device list."""
    manager, _ = await _fill(hass, _FakeApi(devices={"success": True, "result": []}))

    assert manager.last_cloud_error == CLOUD_ERROR_NO_DEVICES
    assert _cloud_lookup_error_key(manager) == "cloud_no_devices"


async def test_device_without_a_mac_is_reported(hass: HomeAssistant) -> None:
    """Devices the cloud lists without a MAC can never be matched."""
    manager, item = await _fill(
        hass,
        _FakeApi(factory_info={"success": True, "result": [{"id": "device-1"}]}),
    )

    assert item.credentials == {}
    assert manager.last_cloud_error == CLOUD_ERROR_NO_FACTORY_MAC
    assert _cloud_lookup_error_key(manager) == "cloud_no_factory_mac"


def test_normalize_address_pads_octets_without_truncating() -> None:
    """Short octets are padded, but malformed values are never truncated."""
    assert _normalize_address("DC:23:50:DE:BD:4") == "DC:23:50:DE:BD:04"
    assert _normalize_address("DC2350DEBD0412") == "DC2350DEBD0412"
    assert _normalize_address("GG:23:50:DE:BD:04") == "GG:23:50:DE:BD:04"


async def test_status_failure_does_not_drop_the_specification(
    hass: HomeAssistant,
) -> None:
    """A failing lock status request must not prevent caching the functions."""
    functions = [{"code": "switch", "dp_id": 1, "type": "Boolean", "values": "{}"}]
    api = _FakeApi(
        devices={
            "success": True,
            "result": [{**DEVICE, "product_id": LOCK_PRODUCT_IDS[0]}],
        },
        specification={"success": True, "result": {"functions": functions}},
        status_error=RuntimeError("status endpoint unavailable"),
    )

    _, item = await _fill(hass, api)

    assert item.credentials["DC:23:50:DE:BD:04"][CONF_FUNCTIONS] == functions


async def test_partial_account_failure_does_not_apply_to_other_addresses(
    hass: HomeAssistant,
) -> None:
    """A failure for one device must not label an unrelated missing address."""
    api = _FakeApi(
        devices={
            "success": True,
            "result": [
                DEVICE,
                {**DEVICE, "id": "device-2", "name": "Broken device"},
            ],
        },
        factory_infos={
            "device-1": {
                "success": True,
                "result": [{"id": "device-1", "mac": "DC:23:50:DE:BD:04"}],
            },
            "device-2": PERMISSION_ERROR,
        },
    )

    manager, item = await _fill(hass, api)
    assert item.credentials
    assert manager.last_cloud_error == CLOUD_ERROR_PERMISSION_DENIED

    credentials = await _lookup(manager, item, "AA:BB:CC:DD:EE:FF")
    assert credentials is None
    assert manager.last_cloud_error is None
    assert _cloud_lookup_error_key(manager) == "device_not_registered"

    credentials = await _lookup(manager, item, "DC:23:50:DE:BD:04")
    assert credentials is not None
    assert manager.last_cloud_error is None


async def test_error_codes_are_classified_as_strings(
    hass: HomeAssistant,
) -> None:
    """The API may serialize numeric codes as strings."""
    manager, _ = await _fill(
        hass,
        _FakeApi(factory_info={**PERMISSION_ERROR, "code": "60009001"}),
    )

    assert manager.last_cloud_error == CLOUD_ERROR_PERMISSION_DENIED


async def test_permission_message_fallback_is_still_honored(
    hass: HomeAssistant,
) -> None:
    """Older API responses only expose the failure in their message."""
    manager, _ = await _fill(
        hass,
        _FakeApi(
            factory_info={
                "success": False,
                "code": 1,
                "msg": "permission denied by the cloud service",
            }
        ),
    )

    assert manager.last_cloud_error == CLOUD_ERROR_PERMISSION_DENIED


async def test_unknown_failure_is_reported_as_sync_failed(
    hass: HomeAssistant,
) -> None:
    """Unknown cloud failures get their own message instead of 'not registered'."""
    manager, item = await _fill(
        hass,
        _FakeApi(
            factory_info={
                "success": False,
                "code": 1,
                "msg": "unexpected backend error",
            }
        ),
    )

    assert item.last_cloud_error == CLOUD_ERROR_SYNC_FAILED
    assert _cloud_lookup_error_key(manager) == "cloud_sync_failed"


def test_unknown_reason_falls_back_to_not_registered() -> None:
    """An unset or unknown reason keeps the previous message."""
    assert _cloud_lookup_error_key(None) == "device_not_registered"
    assert (
        _cloud_lookup_error_key(SimpleNamespace(last_cloud_error="other"))
        == "device_not_registered"
    )


def test_new_errors_are_translated_in_every_language() -> None:
    """New config-flow errors are translated everywhere."""
    component_dir = Path(integration.__file__).parent
    paths = [component_dir / "strings.json", *component_dir.glob("translations/*.json")]

    assert len(paths) > 1
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        for section in ("config", "options"):
            errors = data[section]["error"]
            for key in (
                "cloud_permission_denied",
                "cloud_no_devices",
                "cloud_no_factory_mac",
                "cloud_sync_failed",
            ):
                assert key in errors, f"{key} missing from {path.name}"
