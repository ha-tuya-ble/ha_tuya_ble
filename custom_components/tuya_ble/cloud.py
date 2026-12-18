"""The Tuya BLE integration."""

from __future__ import annotations

import logging

from dataclasses import dataclass, field, replace
import json
from typing import Any, Iterable

from homeassistant.const import (
    CONF_ADDRESS,
    CONF_DEVICE_ID,
    CONF_COUNTRY_CODE,
    CONF_PASSWORD,
    CONF_USERNAME,
)

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from tuya_mobile import TuyaMobileApiError, TuyaPasswordClient

from tuya_iot import (
    TuyaOpenAPI,
    AuthType,
)

from .tuya_ble import (
    AbstaractTuyaBLEDeviceManager,
    TuyaBLEDeviceCredentials,
)

from .const import (
    TUYA_DOMAIN,
    CONF_ACCESS_ID,
    CONF_ACCESS_SECRET,
    CONF_BLE_UNLOCK_CHECK,
    CONF_APP_TYPE,
    CONF_AUTH_TYPE,
    CONF_ENDPOINT,
    CONF_PRODUCT_MODEL,
    CONF_UUID,
    CONF_LOCAL_KEY,
    CONF_MOBILE_APP,
    CONF_SEC_KEY,
    CONF_CATEGORY,
    CONF_PRODUCT_ID,
    CONF_DEVICE_NAME,
    CONF_PRODUCT_NAME,
    CONF_FUNCTIONS,
    CONF_STATUS_RANGE,
    DOMAIN,
    TUYA_API_DEVICES_URL,
    TUYA_API_FACTORY_INFO_URL,
    TUYA_API_DEVICE_SPECIFICATION,
    TUYA_API_DEVICE_STATUS,
    TUYA_FACTORY_INFO_MAC,
    TUYA_RESPONSE_RESULT,
    TUYA_RESPONSE_SUCCESS,
)
from .mobile import get_mobile_endpoint
from .tuya_ble.security import decode_timestamped_ble_unlock_check

_LOGGER = logging.getLogger(__name__)


BLE_UNLOCK_CHECK_STATUS_PRODUCT_IDS = frozenset({"dappsdq4", "tkbdvrzr", "y2yaegze"})
# Categories whose cloud MAC has been observed one octet away from the address
# the device actually advertises. Other categories keep the old strict match.
NEIGHBOUR_MAC_CATEGORIES = frozenset({"cz", "pc", "tdq"})


def extract_ble_unlock_check(status_values: Any) -> str | None:
    """Extract the validated lock secret from a Tuya status response."""
    if not isinstance(status_values, list):
        return None
    for status_value in status_values:
        if status_value.get("code") != CONF_BLE_UNLOCK_CHECK:
            continue
        value = status_value.get("value")
        if isinstance(value, str):
            decode_timestamped_ble_unlock_check(value)
            return value
        break
    return None


@dataclass
class TuyaCloudCacheItem:
    """A cache model for API keys/credentials"""

    api: TuyaOpenAPI | None
    login: dict[str, Any]
    credentials: dict[str, dict[str, Any]]
    # alias -> {source MAC: source device id}, resolved after all devices in
    # the account have been read so an alias cannot hide a real owner.
    neighbour_aliases: dict[str, dict[str, str]] = field(default_factory=dict)


CONF_TUYA_LOGIN_KEYS = [
    CONF_ENDPOINT,
    CONF_ACCESS_ID,
    CONF_ACCESS_SECRET,
    CONF_AUTH_TYPE,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_COUNTRY_CODE,
    CONF_APP_TYPE,
]

CONF_TUYA_DEVICE_KEYS = [
    CONF_UUID,
    CONF_LOCAL_KEY,
    CONF_DEVICE_ID,
    CONF_CATEGORY,
    CONF_PRODUCT_ID,
    CONF_DEVICE_NAME,
    CONF_PRODUCT_NAME,
    CONF_PRODUCT_MODEL,
]

_cache: dict[str, TuyaCloudCacheItem] = {}


def _neighbour_addresses(address: str) -> list[str]:
    """Return the addresses that differ from ``address`` in its last octet.

    Some devices answer on an address derived from the MAC the cloud reports
    rather than on that MAC itself: a socket the cloud lists as
    ``E4:AE:E4:32:E0:03`` is only reachable at ``E4:AE:E4:32:E0:04``, so its
    credentials could never be matched to the scanned device.
    """
    octets = address.split(":")
    if len(octets) != 6 or any(
        len(octet) != 2 or any(char not in "0123456789ABCDEF" for char in octet)
        for octet in octets
    ):
        return []
    last = int(octets[-1], 16)
    return [
        ":".join([*octets[:-1], f"{candidate:02X}"])
        for candidate in ((last + 1) % 0x100, (last - 1) % 0x100)
    ]


class TuyaMobileIdentityMismatch(TuyaMobileApiError):
    """Mobile credentials do not belong to the OpenAPI device."""


class HASSTuyaBLEDeviceManager(AbstaractTuyaBLEDeviceManager):
    """Cloud connected manager of the Tuya BLE devices credentials."""

    def __init__(self, hass: HomeAssistant, data: dict[str, Any]) -> None:
        assert hass is not None
        self._hass = hass
        self._data = data

    @staticmethod
    def _is_login_success(response: dict[Any, Any]) -> bool:
        return bool(response.get(TUYA_RESPONSE_SUCCESS, False))

    @staticmethod
    def _get_cache_key(data: dict[str, Any]) -> str:
        key_dict = {key: data.get(key) for key in CONF_TUYA_LOGIN_KEYS}
        return json.dumps(key_dict)

    @staticmethod
    def _has_login(data: dict[Any, Any]) -> bool:
        for key in CONF_TUYA_LOGIN_KEYS:
            if data.get(key) is None:
                return False
        return True

    @staticmethod
    def _has_credentials(data: dict[Any, Any]) -> bool:
        for key in CONF_TUYA_DEVICE_KEYS:
            if data.get(key) is None:
                return False
        return True

    async def _login(self, data: dict[str, Any], add_to_cache: bool) -> dict[Any, Any]:
        """Login into Tuya cloud using credentials from data dictionary."""
        global _cache

        if len(data) == 0 or not self._has_login(data):
            return {}

        api = TuyaOpenAPI(
            endpoint=data.get(CONF_ENDPOINT, ""),
            access_id=data.get(CONF_ACCESS_ID, ""),
            access_secret=data.get(CONF_ACCESS_SECRET, ""),
            auth_type=data.get(CONF_AUTH_TYPE, ""),
        )
        api.set_dev_channel("hass")

        response = await self._hass.async_add_executor_job(
            api.connect,
            data.get(CONF_USERNAME, ""),
            data.get(CONF_PASSWORD, ""),
            data.get(CONF_COUNTRY_CODE, ""),
            data.get(CONF_APP_TYPE, ""),
        )

        if self._is_login_success(response):
            # The account name identifies the user; keep it out of the log.
            _LOGGER.debug("Successful login to Tuya Cloud")
            if add_to_cache:
                auth_type = data[CONF_AUTH_TYPE]
                if isinstance(auth_type, AuthType):
                    data[CONF_AUTH_TYPE] = auth_type.value
                cache_key = self._get_cache_key(data)
                cache_item = _cache.get(cache_key)
                if cache_item:
                    cache_item.api = api
                    cache_item.login = data
                else:
                    _cache[cache_key] = TuyaCloudCacheItem(api, data, {})

        return response

    def _check_login(self) -> bool:
        cache_key = self._get_cache_key(self._data)
        return _cache.get(cache_key) is not None

    async def login(self, add_to_cache: bool = False) -> dict[Any, Any]:
        return await self._login(self._data, add_to_cache)

    async def _fill_cache_item(self, item: TuyaCloudCacheItem) -> None:
        devices_response = await self._hass.async_add_executor_job(
            item.api.get,
            TUYA_API_DEVICES_URL % (item.api.token_info.uid),
        )
        if devices_response.get(TUYA_RESPONSE_RESULT):
            devices = devices_response.get(TUYA_RESPONSE_RESULT)
            if isinstance(devices, Iterable):
                for device in devices:
                    fi_response = await self._hass.async_add_executor_job(
                        item.api.get,
                        TUYA_API_FACTORY_INFO_URL % (device.get("id")),
                    )

                    fi_response_result = fi_response.get(TUYA_RESPONSE_RESULT)
                    if fi_response_result and len(fi_response_result) > 0:
                        factory_info = fi_response_result[0]
                        if factory_info and (TUYA_FACTORY_INFO_MAC in factory_info):
                            raw_mac = factory_info[TUYA_FACTORY_INFO_MAC]
                            if ":" in raw_mac:
                                # API already returned a colon-separated MAC
                                mac = raw_mac.upper()
                            else:
                                mac = ":".join(
                                    raw_mac[i : i + 2] for i in range(0, 12, 2)
                                ).upper()
                            item.credentials[mac] = {
                                CONF_ADDRESS: mac,
                                CONF_UUID: device.get("uuid"),
                                CONF_LOCAL_KEY: device.get("local_key"),
                                CONF_DEVICE_ID: device.get("id"),
                                CONF_CATEGORY: device.get("category"),
                                CONF_PRODUCT_ID: device.get("product_id"),
                                CONF_DEVICE_NAME: device.get("name"),
                                CONF_PRODUCT_MODEL: device.get("model"),
                                CONF_PRODUCT_NAME: device.get("product_name"),
                            }
                            sec_key = device.get("sec_key") or device.get("secKey")
                            if sec_key:
                                item.credentials[mac][CONF_SEC_KEY] = sec_key

                            # Some devices (e.g. jtmspro knob locks) report the
                            # MAC byte-reversed in the cloud factory info
                            # compared to what they advertise over BLE, so the
                            # credentials can never be matched to the scanned
                            # device. Index the same entry under the reversed
                            # address too. Existing keys win, so a device that
                            # genuinely owns that address is never clobbered.
                            reversed_mac = ":".join(reversed(mac.split(":")))
                            item.credentials.setdefault(
                                reversed_mac, item.credentials[mac]
                            )

                            # Some sockets answer one octet away from the MAC
                            # the cloud reports (see _neighbour_addresses).
                            # Collect the candidates here and resolve them once
                            # every direct address is known, so an alias can
                            # never hide a device that genuinely owns it.
                            if device.get("category") in NEIGHBOUR_MAC_CATEGORIES:
                                for neighbour in _neighbour_addresses(mac):
                                    if neighbour != mac:
                                        item.neighbour_aliases.setdefault(
                                            neighbour, {}
                                        )[mac] = device.get("id")

                            spec_response = await self._hass.async_add_executor_job(
                                item.api.get,
                                TUYA_API_DEVICE_SPECIFICATION % device.get("id"),
                            )

                            spec_response_result = spec_response.get(
                                TUYA_RESPONSE_RESULT
                            )
                            if spec_response_result:
                                functions = spec_response_result.get("functions")
                                if functions:
                                    item.credentials[mac][CONF_FUNCTIONS] = functions
                                status = spec_response_result.get("status")
                                if status:
                                    item.credentials[mac][CONF_STATUS_RANGE] = status

                            if (
                                device.get("product_id")
                                in BLE_UNLOCK_CHECK_STATUS_PRODUCT_IDS
                            ):
                                status_response = (
                                    await self._hass.async_add_executor_job(
                                        item.api.get,
                                        TUYA_API_DEVICE_STATUS % device.get("id"),
                                    )
                                )
                                try:
                                    value = extract_ble_unlock_check(
                                        status_response.get(TUYA_RESPONSE_RESULT, [])
                                    )
                                except ValueError:
                                    _LOGGER.warning(
                                        "Invalid timestamped BLE unlock check from Tuya cloud"
                                    )
                                else:
                                    if value:
                                        item.credentials[mac][
                                            CONF_BLE_UNLOCK_CHECK
                                        ] = value

                            spec_response = await self._hass.async_add_executor_job(
                                item.api.get,
                                TUYA_API_DEVICE_SPECIFICATION % device.get("id"),
                            )

                            spec_response_result = spec_response.get(
                                TUYA_RESPONSE_RESULT
                            )
                            if spec_response_result:
                                functions = spec_response_result.get("functions")
                                if functions:
                                    item.credentials[mac][CONF_FUNCTIONS] = functions
                                status = spec_response_result.get("status")
                                if status:
                                    item.credentials[mac][CONF_STATUS_RANGE] = status

            for neighbour, sources in item.neighbour_aliases.items():
                if len(sources) != 1:
                    _LOGGER.debug(
                        "Skipping ambiguous BLE address alias %s claimed by %s",
                        neighbour,
                        sorted(sources),
                    )
                    continue
                source_mac, source_device_id = next(iter(sources.items()))
                source = item.credentials.get(source_mac)
                if (
                    source is None
                    or source.get(CONF_DEVICE_ID) != source_device_id
                    or neighbour in item.credentials
                ):
                    continue
                item.credentials[neighbour] = source

    async def build_cache(self) -> None:
        global _cache
        data = {}
        tuya_config_entries = self._hass.config_entries.async_entries(TUYA_DOMAIN)
        for config_entry in tuya_config_entries:
            data.clear()
            data.update(config_entry.data)
            if not self._has_login(data):
                continue
            key = self._get_cache_key(data)
            item = _cache.get(key)
            if item is None or len(item.credentials) == 0:
                if self._is_login_success(await self._login(data, True)):
                    item = _cache.get(key)
                    if item and len(item.credentials) == 0:
                        await self._fill_cache_item(item)

        ble_config_entries = self._hass.config_entries.async_entries(DOMAIN)
        for config_entry in ble_config_entries:
            data.clear()
            data.update(config_entry.options)
            if not self._has_login(data):
                continue
            key = self._get_cache_key(data)
            item = _cache.get(key)
            if item is None or len(item.credentials) == 0:
                if self._is_login_success(await self._login(data, True)):
                    item = _cache.get(key)
                    if item and len(item.credentials) == 0:
                        await self._fill_cache_item(item)

    def get_login_from_cache(self) -> None:
        global _cache
        for cache_item in _cache.values():
            self._data.update(cache_item.login)
            break

    async def get_device_credentials(
        self,
        address: str,
        force_update: bool = False,
        save_data: bool = False,
    ) -> TuyaBLEDeviceCredentials | None:
        """Get credentials of the Tuya BLE device."""
        global _cache
        item: TuyaCloudCacheItem | None = None
        credentials: dict[str, any] | None = None
        result: TuyaBLEDeviceCredentials | None = None

        if not force_update and self._has_credentials(self._data):
            credentials = self._data.copy()
        else:
            cache_key: str | None = None
            if self._has_login(self._data):
                cache_key = self._get_cache_key(self._data)
            else:
                for key in _cache.keys():
                    if _cache[key].credentials.get(address) is not None:
                        cache_key = key
                        break
            if cache_key:
                item = _cache.get(cache_key)

            if item is None or force_update:
                if self._is_login_success(await self.login(True)):
                    item = _cache.get(cache_key)
                    if item:
                        if force_update:
                            refreshed_item = TuyaCloudCacheItem(
                                item.api,
                                item.login,
                                {},
                            )
                            await self._fill_cache_item(refreshed_item)
                            item.credentials = refreshed_item.credentials
                        else:
                            await self._fill_cache_item(item)

            if item:
                credentials = item.credentials.get(address)

        if credentials:
            sec_key = credentials.get(CONF_SEC_KEY) or self._data.get(CONF_SEC_KEY)
            ble_unlock_check = credentials.get(CONF_BLE_UNLOCK_CHECK) or self._data.get(
                CONF_BLE_UNLOCK_CHECK
            )
            result = TuyaBLEDeviceCredentials(
                credentials.get(CONF_UUID, ""),
                credentials.get(CONF_LOCAL_KEY, ""),
                credentials.get(CONF_DEVICE_ID, ""),
                credentials.get(CONF_CATEGORY, ""),
                credentials.get(CONF_PRODUCT_ID, ""),
                credentials.get(CONF_DEVICE_NAME, ""),
                credentials.get(CONF_PRODUCT_MODEL, ""),
                credentials.get(CONF_PRODUCT_NAME, ""),
                credentials.get(CONF_FUNCTIONS, []),
                credentials.get(CONF_STATUS_RANGE, []),
                sec_key=sec_key,
                ble_unlock_check=ble_unlock_check,
            )
            _LOGGER.debug("Retrieved: %s", result)
            if save_data:
                if item:
                    self._data.update(item.login)
                self._data.update(credentials)
                if sec_key:
                    self._data[CONF_SEC_KEY] = sec_key
                if ble_unlock_check:
                    self._data[CONF_BLE_UNLOCK_CHECK] = ble_unlock_check

        return result

    async def get_mobile_device_credentials(
        self,
        cloud_credentials: TuyaBLEDeviceCredentials,
        save_data: bool = False,
    ) -> TuyaBLEDeviceCredentials:
        """Retrieve and validate an atomic mobile localKey/SecKey pair."""
        mobile_app = self._data.get(CONF_MOBILE_APP)
        if not mobile_app:
            raise TuyaMobileApiError("No Tuya mobile application was selected")

        client = TuyaPasswordClient.for_application(
            mobile_app,
            async_get_clientsession(self._hass),
            username=self._data.get(CONF_USERNAME, ""),
            endpoint=get_mobile_endpoint(self._data.get(CONF_ENDPOINT, "")),
        )
        await client.login_with_password(
            self._data.get(CONF_PASSWORD, ""),
            self._data.get(CONF_COUNTRY_CODE, ""),
        )
        mobile_credentials = await client.get_device_credentials(
            cloud_credentials.device_id
        )

        if mobile_credentials.device_id != cloud_credentials.device_id:
            raise TuyaMobileIdentityMismatch(
                "Tuya mobile device ID does not match the OpenAPI device"
            )
        if (
            mobile_credentials.uuid
            and cloud_credentials.uuid
            and mobile_credentials.uuid != cloud_credentials.uuid
        ):
            raise TuyaMobileIdentityMismatch(
                "Tuya mobile UUID does not match the OpenAPI device"
            )
        if (
            mobile_credentials.product_id
            and cloud_credentials.product_id
            and mobile_credentials.product_id != cloud_credentials.product_id
        ):
            raise TuyaMobileIdentityMismatch(
                "Tuya mobile product does not match the OpenAPI device"
            )

        result = replace(
            cloud_credentials,
            local_key=mobile_credentials.local_key,
            sec_key=mobile_credentials.sec_key,
        )
        if save_data:
            self._data.update(
                {
                    CONF_LOCAL_KEY: mobile_credentials.local_key,
                    CONF_SEC_KEY: mobile_credentials.sec_key,
                }
            )
        return result

    @property
    def data(self) -> dict[str, Any]:
        return self._data
