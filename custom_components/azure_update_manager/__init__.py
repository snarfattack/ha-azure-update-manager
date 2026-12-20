"""Azure Update Manager for Home Assistant.

Shows pending OS updates of Azure VMs and Azure Arc-enabled servers as update
entities, installs them through Azure Update Manager, and restarts machines
that need it.
"""
from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntry

from .api import AzureClient
from .const import (
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_SUBSCRIPTIONS,
    CONF_TENANT_ID,
    DOMAIN,
)
from .coordinator import AzureUpdateConfigEntry, AzureUpdateCoordinator

PLATFORMS = [Platform.UPDATE, Platform.SENSOR, Platform.BUTTON]


async def async_setup_entry(hass: HomeAssistant, entry: AzureUpdateConfigEntry) -> bool:
    client = AzureClient(
        async_get_clientsession(hass),
        entry.data[CONF_TENANT_ID],
        entry.data[CONF_CLIENT_ID],
        entry.data[CONF_CLIENT_SECRET],
        entry.data[CONF_SUBSCRIPTIONS],
    )
    coordinator = AzureUpdateCoordinator(hass, entry, client)
    await coordinator.async_load()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: AzureUpdateConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: AzureUpdateConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: AzureUpdateConfigEntry, device: DeviceEntry
) -> bool:
    """Allow removing a machine that Azure no longer reports (or that is excluded)."""
    current = {
        f"{entry.entry_id}_{slug}" for slug in (entry.runtime_data.data or {})
    }
    return not any(
        domain == DOMAIN and ident in current for domain, ident in device.identifiers
    )
