from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_EMAIL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import SmartLifeApi, SmartLifeAuthError, SmartLifeError
from .const import (
    CONF_COUNTRY_CODE,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_ECODE,
    CONF_ENDPOINT,
    CONF_PARTNER_IDENTITY,
    CONF_SID,
    DEFAULT_COUNTRY_CODE,
    DOMAIN,
)


class SmartLifeIntercomConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        self._api: SmartLifeApi | None = None
        self._email = ""
        self._country_code = DEFAULT_COUNTRY_CODE
        self._devices: dict[str, dict[str, Any]] = {}
        self._reauth = False
        self._entry: Any = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._email = user_input[CONF_EMAIL].strip()
            self._country_code = str(user_input[CONF_COUNTRY_CODE]).strip()
            self._api = SmartLifeApi(
                async_get_clientsession(self.hass),
                self._email,
                self._country_code,
            )
            try:
                await self._api.async_send_otp()
                return await self.async_step_otp()
            except SmartLifeError:
                errors["base"] = "cannot_connect"

        tuya_entries = self.hass.config_entries.async_entries("tuya")
        email_default = self._email or (tuya_entries[0].title if tuya_entries else "")
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL, default=email_default): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.EMAIL)
                    ),
                    vol.Required(
                        CONF_COUNTRY_CODE, default=self._country_code
                    ): str,
                }
            ),
            errors=errors,
        )

    async def async_step_otp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            assert self._api is not None
            try:
                await self._api.async_login_otp(user_input["otp"])
                if self._reauth:
                    return await self._async_finish_reauth()
                self._devices = await self._api.async_get_intercoms()
                if len(self._devices) == 1:
                    return await self._async_create(next(iter(self._devices)))
                if not self._devices:
                    errors["base"] = "no_devices"
                else:
                    return await self.async_step_device()
            except SmartLifeAuthError:
                errors["base"] = "invalid_otp"
            except SmartLifeError:
                errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="otp",
            data_schema=vol.Schema(
                {
                    vol.Required("otp"): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.TEXT)
                    )
                }
            ),
            description_placeholders={"email": self._email},
            errors=errors,
        )

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return await self._async_create(user_input[CONF_DEVICE_ID])
        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE_ID): vol.In(
                        {
                            device_id: detail.get("name") or device_id
                            for device_id, detail in self._devices.items()
                        }
                    )
                }
            ),
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        self._reauth = True
        self._entry = self._get_reauth_entry()
        return await self._async_start_reauth_or_reconfigure(entry_data)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        self._reauth = True
        self._entry = entry
        if user_input is None:
            return self.async_show_form(
                step_id="reconfigure",
                data_schema=vol.Schema(
                    {
                        vol.Required(
                            CONF_EMAIL, default=entry.data[CONF_EMAIL]
                        ): TextSelector(
                            TextSelectorConfig(type=TextSelectorType.EMAIL)
                        ),
                        vol.Required(
                            CONF_COUNTRY_CODE,
                            default=entry.data[CONF_COUNTRY_CODE],
                        ): str,
                    }
                ),
            )
        return await self._async_start_reauth_or_reconfigure(
            {**entry.data, **user_input}
        )

    async def _async_start_reauth_or_reconfigure(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        self._email = entry_data[CONF_EMAIL]
        self._country_code = entry_data[CONF_COUNTRY_CODE]
        self._api = SmartLifeApi(
            async_get_clientsession(self.hass),
            self._email,
            self._country_code,
            endpoint=entry_data[CONF_ENDPOINT],
        )
        try:
            await self._api.async_send_otp()
        except SmartLifeError:
            return self.async_show_form(
                step_id="reauth_failed",
                data_schema=vol.Schema({}),
                errors={"base": "cannot_connect"},
            )
        return await self.async_step_otp()

    async def async_step_reauth_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return await self._async_start_reauth_or_reconfigure(
                self._entry.data
            )
        return self.async_show_form(
            step_id="reauth_failed",
            data_schema=vol.Schema({}),
        )

    async def _async_create(self, device_id: str) -> ConfigFlowResult:
        assert self._api is not None
        detail = self._devices[device_id]
        await self.async_set_unique_id(device_id)
        data = {
            CONF_EMAIL: self._email,
            CONF_COUNTRY_CODE: self._country_code,
            CONF_SID: self._api.sid,
            CONF_ECODE: self._api.ecode,
            CONF_PARTNER_IDENTITY: self._api.partner_identity,
            CONF_ENDPOINT: self._api.endpoint,
            CONF_DEVICE_ID: device_id,
            CONF_DEVICE_NAME: detail.get("name") or "Intercom",
        }
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.unique_id == device_id:
                return self.async_update_reload_and_abort(
                    entry, data=data
                )
        return self.async_create_entry(
            title=detail.get("name") or "Intercom",
            data=data,
        )

    async def _async_finish_reauth(self) -> ConfigFlowResult:
        assert self._api is not None
        assert self._entry is not None
        entry = self._entry
        try:
            detail = await self._api.async_get_device(entry.data[CONF_DEVICE_ID])
        except SmartLifeAuthError:
            return self.async_show_form(
                step_id="otp",
                data_schema=vol.Schema({vol.Required("otp"): str}),
                errors={"base": "invalid_otp"},
            )
        except SmartLifeError:
            return self.async_show_form(
                step_id="otp",
                data_schema=vol.Schema({vol.Required("otp"): str}),
                errors={"base": "cannot_connect"},
            )
        return self.async_update_reload_and_abort(
            entry,
            data={
                **entry.data,
                CONF_SID: self._api.sid,
                CONF_ECODE: self._api.ecode,
                CONF_PARTNER_IDENTITY: self._api.partner_identity,
                CONF_ENDPOINT: self._api.endpoint,
                CONF_DEVICE_NAME: detail.get("name")
                or entry.data[CONF_DEVICE_NAME],
            },
        )
