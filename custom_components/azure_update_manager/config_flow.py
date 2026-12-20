"""Config and options flow for Azure Update Manager."""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import AzureAuthError, AzureClient, AzureError
from .const import (
    CLASSIFICATIONS,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_SUBSCRIPTIONS,
    CONF_TENANT_ID,
    DOMAIN,
    OPT_ALLOW_AUTOMATIONS,
    OPT_EXCLUDE,
    OPT_IGNORE_CLASSIFICATIONS,
    OPT_NEVER_REBOOT,
    OPT_NOTIFY_SERVICES,
    OPT_NOTIFY_SUCCESS,
    OPT_PERSISTENT_NOTIFICATIONS,
)

_LOGGER = logging.getLogger(__name__)

GUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")


def _split(value: str) -> list[str]:
    return [s.strip() for s in re.split(r"[,\s;]+", value or "") if s.strip()]


async def _validate(hass, data: dict[str, Any]) -> tuple[dict[str, str], int]:
    """Try to sign in and query Resource Graph. Returns (errors, machine count)."""
    errors: dict[str, str] = {}
    subs = data[CONF_SUBSCRIPTIONS]
    if not GUID.match(data[CONF_TENANT_ID]):
        errors[CONF_TENANT_ID] = "invalid_guid"
    if not GUID.match(data[CONF_CLIENT_ID]):
        errors[CONF_CLIENT_ID] = "invalid_guid"
    if not subs or not all(GUID.match(s) for s in subs):
        errors[CONF_SUBSCRIPTIONS] = "invalid_guid"
    if errors:
        return errors, 0
    client = AzureClient(
        async_get_clientsession(hass),
        data[CONF_TENANT_ID],
        data[CONF_CLIENT_ID],
        data[CONF_CLIENT_SECRET],
        subs,
    )
    try:
        rows = await client.assessments()
    except AzureAuthError:
        errors["base"] = "invalid_auth"
    except AzureError as err:
        _LOGGER.debug("Resource Graph query failed: %s", err)
        errors["base"] = "forbidden" if err.status == 403 else "cannot_connect"
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Unexpected error validating Azure credentials")
        errors["base"] = "unknown"
    else:
        return errors, len(rows)
    return errors, 0


class AzureUpdateManagerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up the connection to Azure."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                CONF_TENANT_ID: user_input[CONF_TENANT_ID].strip(),
                CONF_CLIENT_ID: user_input[CONF_CLIENT_ID].strip(),
                CONF_CLIENT_SECRET: user_input[CONF_CLIENT_SECRET],
                CONF_SUBSCRIPTIONS: _split(user_input[CONF_SUBSCRIPTIONS]),
            }
            await self.async_set_unique_id(f"{data[CONF_TENANT_ID]}_{data[CONF_CLIENT_ID]}".lower())
            self._abort_if_unique_id_configured()
            errors, _count = await _validate(self.hass, data)
            if not errors:
                return self.async_create_entry(title="Azure Update Manager", data=data)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_TENANT_ID): str,
                        vol.Required(CONF_CLIENT_ID): str,
                        vol.Required(CONF_CLIENT_SECRET): TextSelector(
                            TextSelectorConfig(type=TextSelectorType.PASSWORD)
                        ),
                        vol.Required(CONF_SUBSCRIPTIONS): str,
                    }
                ),
                user_input,
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """A new client secret (they expire)."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_CLIENT_SECRET: user_input[CONF_CLIENT_SECRET]}
            errors, _count = await _validate(self.hass, data)
            if not errors:
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CLIENT_SECRET): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    )
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return AzureUpdateManagerOptionsFlow()


class AzureUpdateManagerOptionsFlow(OptionsFlow):
    """Restart policy, hidden machines, classifications and notifications."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        opts = self.config_entry.options
        coordinator = getattr(self.config_entry, "runtime_data", None)
        machines = sorted(
            {v.name for v in ((coordinator.data or {}) if coordinator else {}).values()}
            | set(opts.get(OPT_EXCLUDE, []))
            | set(opts.get(OPT_NEVER_REBOOT, []))
        )
        notify = sorted(
            f"notify.{svc}" for svc in self.hass.services.async_services_for_domain("notify")
            if svc not in ("send_message", "persistent_notification")
        ) + list(opts.get(OPT_NOTIFY_SERVICES, []))

        def multi(options: list[str], custom: bool = False) -> SelectSelector:
            return SelectSelector(
                SelectSelectorConfig(
                    options=sorted(set(options)),
                    multiple=True,
                    custom_value=custom,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )

        schema = vol.Schema(
            {
                vol.Optional(OPT_NEVER_REBOOT, default=opts.get(OPT_NEVER_REBOOT, [])):
                    multi(machines, custom=True),
                vol.Optional(OPT_EXCLUDE, default=opts.get(OPT_EXCLUDE, [])):
                    multi(machines, custom=True),
                vol.Optional(
                    OPT_IGNORE_CLASSIFICATIONS, default=opts.get(OPT_IGNORE_CLASSIFICATIONS, [])
                ): multi(CLASSIFICATIONS),
                vol.Optional(
                    OPT_PERSISTENT_NOTIFICATIONS,
                    default=opts.get(OPT_PERSISTENT_NOTIFICATIONS, True),
                ): BooleanSelector(),
                vol.Optional(OPT_NOTIFY_SERVICES, default=opts.get(OPT_NOTIFY_SERVICES, [])):
                    multi(notify, custom=True),
                vol.Optional(OPT_NOTIFY_SUCCESS, default=opts.get(OPT_NOTIFY_SUCCESS, True)):
                    BooleanSelector(),
                vol.Optional(OPT_ALLOW_AUTOMATIONS, default=opts.get(OPT_ALLOW_AUTOMATIONS, False)):
                    BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
